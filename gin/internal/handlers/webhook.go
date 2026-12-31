package handlers

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"io"
	"log"
	"net/http"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/gin-gonic/gin"
	"github.com/sentdm-examples/webhook-receivers/gin/internal/db"
	"github.com/sentdm-examples/webhook-receivers/gin/internal/refused"
	"github.com/sentdm-examples/webhook-receivers/gin/internal/verify"
)

const (
	MaxBodyBytes = 1 << 20
	maxNesting   = 64
	// maxSkewInput bounds the timestamp header that is turned into skewSeconds.
	maxSkewInput = 1000000000000
)

type Webhook struct {
	DB      *sql.DB
	Secret  string
	Alerts  bool
	Refused *refused.Buffer
}

func (w *Webhook) Receive(c *gin.Context) {
	h := c.Request.Header
	version := 2
	// Several lines of the same signature header form one list, so join them before matching.
	signatureOf := func(name string) string {
		return strings.Join(h.Values(name), " ")
	}
	signedID, dedupeID := h.Get("Webhook-Id"), h.Get("Webhook-Id")
	timestamp, signature := h.Get("Webhook-Timestamp"), signatureOf("Webhook-Signature")
	if _, v2 := h["Webhook-Id"]; !v2 {
		version = 1
		signedID, dedupeID = h.Get("X-Webhook-Id"), h.Get("X-Webhook-Event-Id")
		timestamp, signature = h.Get("X-Webhook-Timestamp"), signatureOf("X-Webhook-Signature")
	}

	// bodyBytes stays nil until the whole body has been read.
	var bodyBytes *int
	refuse := func(status int, code, message string) {
		w.record(c.Request, version, timestamp, bodyBytes, status, code)
		Fail(c, status, code, message)
	}

	if w.Secret == "" {
		refuse(http.StatusServiceUnavailable, "secret_not_configured", "SENT_DM_WEBHOOK_SECRET is not set.")
		return
	}
	body, err := readBody(c)
	if errors.Is(err, errTooLarge) {
		refuse(http.StatusRequestEntityTooLarge, "payload_too_large", "The body is larger than 1 MiB.")
		return
	}
	n := len(body)
	bodyBytes = &n
	if err != nil {
		refuse(http.StatusBadRequest, "invalid_payload", "The body could not be read.")
		return
	}

	if signedID == "" || dedupeID == "" || timestamp == "" || signature == "" {
		refuse(http.StatusBadRequest, "missing_headers", "Required webhook headers are missing.")
		return
	}

	valid, inRange := verify.TimestampInWindow(timestamp, time.Now().Unix())
	if !valid {
		refuse(http.StatusBadRequest, "invalid_timestamp", "The webhook timestamp is not an integer.")
		return
	}
	if !inRange {
		refuse(http.StatusUnauthorized, "timestamp_out_of_range", "The webhook timestamp is outside the allowed window.")
		return
	}
	if !verify.Signature(w.Secret, signedID, timestamp, body, signature) {
		refuse(http.StatusUnauthorized, "signature_mismatch", "The webhook signature does not match.")
		return
	}

	event, ok := parseEvent(body)
	if !ok {
		refuse(http.StatusBadRequest, "invalid_payload", "The body must be a JSON object with a string field.")
		return
	}
	event.ID = dedupeID
	event.ReceivedAt = db.Stamp(time.Now())
	event.Time = eventTime(event.Timestamp, event.ReceivedAt)
	event.Alerts = w.Alerts

	ctx := context.WithoutCancel(c.Request.Context())
	duplicate := false
	err = db.Immediate(ctx, w.DB, func(tx db.Querier) error {
		inserted, err := insertEvent(ctx, tx, event, version, string(body))
		if err != nil {
			return err
		}
		if !inserted {
			duplicate = true
			return errDuplicate
		}
		return Process(ctx, tx, event)
	})
	switch {
	case duplicate:
		c.JSON(http.StatusOK, gin.H{"result": "duplicate", "eventId": dedupeID})
	case err != nil:
		log.Printf("webhook %s: %v", dedupeID, err)
		refuse(http.StatusInternalServerError, "processing_failed", "The event could not be processed. Try again later.")
	default:
		c.JSON(http.StatusOK, gin.H{"result": "processed", "eventId": dedupeID})
	}
}

var (
	errDuplicate = errors.New("duplicate event")
	errTooLarge  = errors.New("body too large")
)

var integer = regexp.MustCompile(`^-?[0-9]+$`)

// record keeps the facts about a refused delivery that help to find the cause.
// It reads header names and one timestamp, never a signature or a secret.
func (w *Webhook) record(r *http.Request, version int, timestamp string, bodyBytes *int, status int, code string) {
	if w.Refused == nil {
		return
	}
	now := time.Now()
	names := map[string]bool{}
	for name := range r.Header {
		lower := strings.ToLower(name)
		switch {
		case strings.HasPrefix(lower, "webhook-"), strings.HasPrefix(lower, "x-webhook-"),
			lower == "content-type", lower == "content-encoding", lower == "content-length":
			names[lower] = true
		}
	}
	// net/http moves Transfer-Encoding out of the header map.
	if len(r.TransferEncoding) > 0 {
		names["transfer-encoding"] = true
	}
	headers := make([]string, 0, len(names))
	for name := range names {
		headers = append(headers, name)
	}
	sort.Strings(headers)

	var skew *int64
	if integer.MatchString(timestamp) {
		if sent, err := strconv.ParseInt(timestamp, 10, 64); err == nil && sent >= -maxSkewInput && sent <= maxSkewInput {
			value := now.Unix() - sent
			skew = &value
		}
	}
	w.Refused.Add(refused.Entry{
		At: db.Stamp(now), Code: code, Status: status, Check: refused.Check(code), Version: version,
		Headers: headers, BodyBytes: bodyBytes, SkewSeconds: skew,
	})
}

// readBody returns errTooLarge when the body is over the limit. Any other error
// comes with the bytes read so far.
func readBody(c *gin.Context) ([]byte, error) {
	if c.Request.ContentLength > MaxBodyBytes {
		return nil, errTooLarge
	}
	body, err := io.ReadAll(http.MaxBytesReader(c.Writer, c.Request.Body, MaxBodyBytes))
	var tooBig *http.MaxBytesError
	if errors.As(err, &tooBig) {
		return nil, errTooLarge
	}
	return body, err
}

func nesting(value any) int {
	var children []any
	switch v := value.(type) {
	case map[string]any:
		for _, child := range v {
			children = append(children, child)
		}
	case []any:
		children = v
	default:
		return 0
	}
	deepest := 0
	for _, child := range children {
		deepest = max(deepest, nesting(child))
	}
	return 1 + deepest
}

func parseEvent(body []byte) (Event, bool) {
	var envelope map[string]any
	if !utf8.Valid(body) || json.Unmarshal(body, &envelope) != nil || envelope == nil || nesting(envelope) > maxNesting {
		return Event{}, false
	}
	field, ok := envelope["field"].(string)
	if !ok {
		return Event{}, false
	}
	event := Event{Field: field, Payload: map[string]any{}}
	event.Name, event.Named = envelope["event"].(string)
	event.Timestamp, _ = envelope["timestamp"].(string)
	if raw, present := envelope["payload"]; present {
		if event.Payload, ok = raw.(map[string]any); !ok {
			return Event{}, false
		}
	}
	return event, true
}

func insertEvent(ctx context.Context, tx db.Querier, e Event, version int, body string) (bool, error) {
	var name, messageID any
	if e.Named {
		name = e.Name
	}
	if id, ok := e.Payload["message_id"].(string); ok {
		messageID = id
	}
	result, err := tx.ExecContext(ctx,
		`INSERT INTO events (id, field, event, message_id, event_timestamp, received_at, signature_version, body)
		 VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING`,
		e.ID, e.Field, name, messageID, e.Time, e.ReceivedAt, version, body)
	if err != nil {
		return false, err
	}
	n, err := result.RowsAffected()
	return n > 0, err
}

var rfc3339 = regexp.MustCompile(`^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])T([01]\d|2[0-3]):[0-5]\d:[0-5]\d(\.\d+)?(Z|[+-]([01]\d|2[0-3]):[0-5]\d)$`)

func eventTime(value, fallback string) string {
	if !rfc3339.MatchString(value) {
		return fallback
	}
	t, err := time.Parse(time.RFC3339, value)
	if year := t.UTC().Year(); err != nil || year < 1 || year > 9999 {
		return fallback
	}
	return db.Stamp(t)
}

func isNoRows(err error) bool { return errors.Is(err, sql.ErrNoRows) }
