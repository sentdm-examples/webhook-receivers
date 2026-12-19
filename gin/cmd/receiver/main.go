package main

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"log"
	"net/http"
	"os"
	"os/signal"
	"sync"
	"syscall"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/sentdm-examples/webhook-receivers/gin/internal/admin"
	"github.com/sentdm-examples/webhook-receivers/gin/internal/config"
	"github.com/sentdm-examples/webhook-receivers/gin/internal/db"
	"github.com/sentdm-examples/webhook-receivers/gin/internal/handlers"
	"github.com/sentdm-examples/webhook-receivers/gin/internal/outbox"
	"github.com/sentdm-examples/webhook-receivers/gin/internal/refused"
	"github.com/sentdm-examples/webhook-receivers/gin/internal/retention"
)

func exitWith(message string) {
	fmt.Fprintln(os.Stderr, message)
	os.Exit(1)
}

func main() {
	cfg, err := config.Load()
	if err != nil {
		exitWith(err.Error())
	}
	if cfg.WebhookSecret == "" {
		log.Print("SENT_DM_WEBHOOK_SECRET is not set. The webhook route answers 503 until you run the register command and restart.")
	}
	if cfg.AdminToken == "" {
		log.Print("ADMIN_TOKEN is not set. The admin API and the dashboard stay switched off.")
	}
	database, err := db.Open(cfg.DatabasePath)
	if err != nil {
		exitWith(fmt.Sprintf("Cannot open the database at %s: %v", cfg.DatabasePath, err))
	}
	defer database.Close()

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	retention.PruneFirstBatch(ctx, database, cfg.RetentionDays)

	// The database must stay open until the workers have stopped.
	var worker sync.WaitGroup
	worker.Go(func() { retention.Run(ctx, database, cfg.RetentionDays) })
	if cfg.AlertURL != "" {
		alerts := &outbox.Worker{
			DB: database, URL: cfg.AlertURL,
			Attempts: cfg.AlertAttempts, BackoffMS: cfg.AlertBackoffMS, TimeoutMS: cfg.AlertTimeoutMS,
		}
		worker.Go(func() { alerts.Run(ctx) })
	}

	server := &http.Server{
		Addr:              ":" + cfg.Port,
		Handler:           newEngine(cfg, database),
		ReadHeaderTimeout: 10 * time.Second,
		ReadTimeout:       30 * time.Second,
		WriteTimeout:      30 * time.Second,
		IdleTimeout:       60 * time.Second,
	}
	drained := make(chan struct{})
	go func() {
		<-ctx.Done()
		shutdown, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		_ = server.Shutdown(shutdown)
		close(drained)
	}()
	log.Printf("listening on %s", server.Addr)
	err = server.ListenAndServe()
	if errors.Is(err, syscall.EADDRINUSE) {
		exitWith(fmt.Sprintf("Port %s is already in use. Set PORT to a free port.", cfg.Port))
	}
	if err != nil && !errors.Is(err, http.ErrServerClosed) {
		exitWith(err.Error())
	}
	<-drained
	worker.Wait()
}

func newEngine(cfg config.Config, database *sql.DB) *gin.Engine {
	gin.SetMode(gin.ReleaseMode)
	engine := gin.New()
	engine.RedirectTrailingSlash = false
	engine.RedirectFixedPath = false
	engine.HandleMethodNotAllowed = true
	engine.Use(handlers.Logger, handlers.Recovery, handlers.SecurityHeaders)
	engine.NoRoute(handlers.NotFound)
	engine.NoMethod(handlers.MethodNotAllowed)

	reads := []string{http.MethodGet, http.MethodHead}
	engine.Match(reads, "/healthz", func(c *gin.Context) { c.JSON(http.StatusOK, gin.H{"ok": true}) })
	engine.Match(reads, "/", func(c *gin.Context) {
		c.JSON(http.StatusOK, gin.H{"service": "webhook-receiver", "stack": "gin"})
	})
	refusals := refused.New()
	alertsOn := cfg.AlertURL != ""
	webhook := &handlers.Webhook{DB: database, Secret: cfg.WebhookSecret, Alerts: alertsOn, Refused: refusals}
	engine.POST("/webhooks/sent", webhook.Receive)
	api := &admin.API{DB: database, Token: cfg.AdminToken, AlertsEnabled: alertsOn, Refused: refusals}
	api.Register(engine.Group("/api"))
	return engine
}
