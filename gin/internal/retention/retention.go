package retention

import (
	"context"
	"database/sql"
	"log"
	"time"

	"github.com/sentdm-examples/webhook-receivers/gin/internal/db"
)

const (
	batchSize = 1000
	pause     = 5 * time.Millisecond
)

func cutoff(days int) string {
	return db.Stamp(time.Now().Add(-time.Duration(days) * 24 * time.Hour))
}

func pruneBatch(ctx context.Context, database *sql.DB, before string) (int64, error) {
	result, err := database.ExecContext(ctx,
		"DELETE FROM events WHERE seq IN (SELECT seq FROM events WHERE received_at < ? ORDER BY received_at LIMIT ?)",
		before, batchSize)
	if err != nil {
		return 0, err
	}
	return result.RowsAffected()
}

// Prune deletes expired events in small batches and stops early when ctx ends.
func Prune(ctx context.Context, database *sql.DB, days int) error {
	if days <= 0 {
		return nil
	}
	before := cutoff(days)
	for {
		deleted, err := pruneBatch(ctx, database, before)
		if err != nil || deleted < batchSize {
			return err
		}
		select {
		case <-ctx.Done():
			return nil
		case <-time.After(pause):
		}
	}
}

// PruneFirstBatch deletes one batch, so a small backlog is gone before the server listens.
func PruneFirstBatch(ctx context.Context, database *sql.DB, days int) {
	if days <= 0 {
		return
	}
	if _, err := pruneBatch(ctx, database, cutoff(days)); err != nil {
		log.Printf("retention: %v", err)
	}
}

// Run prunes now and then every hour until ctx ends.
func Run(ctx context.Context, database *sql.DB, days int) {
	if days <= 0 {
		return
	}
	ticker := time.NewTicker(time.Hour)
	defer ticker.Stop()
	for {
		if err := Prune(ctx, database, days); err != nil && ctx.Err() == nil {
			log.Printf("retention: %v", err)
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}
