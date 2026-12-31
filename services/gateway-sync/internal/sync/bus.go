package syncengine

import (
	"context"
	"errors"
	"fmt"
	"sync"
	"time"

	"know-ai/gateway-sync/internal/model"
)

// EventHandler processes a single sync event.
type EventHandler func(ctx context.Context, ev model.SyncEvent) error

// BusStats summarizes EventBus telemetry.
type BusStats struct {
	Published      int64
	Applied        int64
	DedupSkipped   int64
	ConsumerOffset int64
	DLQSize        int
}

// EventBus defines the incremental sync transport interface (Phase 1: MemoryEventBus; Phase 2: Kafka).
type EventBus interface {
	Publish(ctx context.Context, ev model.SyncEvent) (published bool, err error)
	Consume(ctx context.Context, handler EventHandler) (applied int, failed int, err error)
	ClearDedupForDoc(tenantID, docID string)
	Offset() int64
	DLQ() []model.DLQRecord
	Stats() BusStats
}

// BackendReporter optionally exposes EventBus backend configuration and health metadata.
type BackendReporter interface {
	BackendName() string
	BackendInfo() map[string]any
}

// BackendInfoOf returns backend metadata for any EventBus implementation.
func BackendInfoOf(bus EventBus) (string, map[string]any) {
	if rep, ok := bus.(BackendReporter); ok {
		return rep.BackendName(), rep.BackendInfo()
	}
	return "memory", map[string]any{"backend": "memory", "status": "ok"}
}

// MemoryEventBus is a thread-safe, deterministic local EventBus with offset tracking,
// idempotent deduplication (doc_id + content_hash + op), retries, and DLQ quarantine.
type MemoryEventBus struct {
	mu          sync.Mutex
	maxRetries  int
	queue       []model.SyncEvent
	offset      int64
	seq         int64
	dedupKeys   map[string]struct{}
	docKeys     map[string]map[string]struct{} // tenant|doc -> set[idempotencyKey]
	dlq         []model.DLQRecord
	published   int64
	applied     int64
	dedupSkip   int64
}

// NewMemoryEventBus creates a deterministic in-memory EventBus.
func NewMemoryEventBus(maxRetries int) *MemoryEventBus {
	if maxRetries < 1 {
		maxRetries = 1
	}
	return &MemoryEventBus{
		maxRetries: maxRetries,
		dedupKeys:  make(map[string]struct{}),
		docKeys:    make(map[string]map[string]struct{}),
	}
}

// Publish enqueues an event if its idempotency key has not already been accepted.
func (b *MemoryEventBus) Publish(ctx context.Context, ev model.SyncEvent) (bool, error) {
	if err := ctx.Err(); err != nil {
		return false, err
	}
	if ev.DocID == "" || ev.TenantID == "" {
		return false, errors.New("sync event requires tenant_id and doc_id")
	}
	if ev.Op != model.OpUpsert && ev.Op != model.OpDelete && ev.Op != model.OpReindex {
		return false, fmt.Errorf("unsupported sync op: %q", ev.Op)
	}

	b.mu.Lock()
	defer b.mu.Unlock()

	if ev.IdempotencyKey == "" {
		ev.IdempotencyKey = model.MakeIdempotencyKey(ev.TenantID, ev.DocID, ev.ContentHash, ev.Op)
	}
	if ev.Op != model.OpReindex {
		if _, exists := b.dedupKeys[ev.IdempotencyKey]; exists {
			b.dedupSkip++
			return false, nil
		}
		b.dedupKeys[ev.IdempotencyKey] = struct{}{}
		docBucket := ev.TenantID + "|" + ev.DocID
		if b.docKeys[docBucket] == nil {
			b.docKeys[docBucket] = make(map[string]struct{})
		}
		b.docKeys[docBucket][ev.IdempotencyKey] = struct{}{}
	}

	b.seq++
	if ev.EventID == "" {
		ev.EventID = fmt.Sprintf("evt-%06d", b.seq)
	}
	if ev.OccurredAt.IsZero() {
		ev.OccurredAt = time.Now().UTC()
	}
	b.queue = append(b.queue, ev)
	b.published++
	return true, nil
}

// ClearDedupForDoc resets prior dedup entries for a document (used when a doc is deleted or mutated
// so future re-creation with an identical hash is never erroneously dropped).
func (b *MemoryEventBus) ClearDedupForDoc(tenantID, docID string) {
	b.mu.Lock()
	defer b.mu.Unlock()
	bucket := tenantID + "|" + docID
	keys := b.docKeys[bucket]
	for k := range keys {
		delete(b.dedupKeys, k)
	}
	delete(b.docKeys, bucket)
}

// Consume drains all queued events from the current offset, retrying transient errors
// and routing permanently failing events to the DLQ without stalling subsequent offsets.
func (b *MemoryEventBus) Consume(ctx context.Context, handler EventHandler) (int, int, error) {
	if handler == nil {
		return 0, 0, errors.New("event handler is required")
	}
	applied := 0
	failed := 0

	for {
		if err := ctx.Err(); err != nil {
			return applied, failed, err
		}
		b.mu.Lock()
		if int(b.offset) >= len(b.queue) {
			b.mu.Unlock()
			break
		}
		ev := b.queue[b.offset]
		b.offset++
		b.mu.Unlock()

		var lastErr error
		for attempt := 1; attempt <= b.maxRetries; attempt++ {
			ev.Attempt = attempt
			if err := handler(ctx, ev); err == nil {
				lastErr = nil
				break
			} else {
				lastErr = err
			}
		}

		b.mu.Lock()
		if lastErr == nil {
			b.applied++
			applied++
		} else {
			// Failed event goes to DLQ and its dedup key is freed so replay/reconcile can retry it.
			delete(b.dedupKeys, ev.IdempotencyKey)
			b.dlq = append(b.dlq, model.DLQRecord{
				Event:    ev,
				Reason:   lastErr.Error(),
				FailedAt: time.Now().UTC(),
			})
			failed++
		}
		b.mu.Unlock()
	}

	return applied, failed, nil
}

func (b *MemoryEventBus) Offset() int64 {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.offset
}

func (b *MemoryEventBus) DLQ() []model.DLQRecord {
	b.mu.Lock()
	defer b.mu.Unlock()
	out := make([]model.DLQRecord, len(b.dlq))
	copy(out, b.dlq)
	return out
}

func (b *MemoryEventBus) Stats() BusStats {
	b.mu.Lock()
	defer b.mu.Unlock()
	return BusStats{
		Published:      b.published,
		Applied:        b.applied,
		DedupSkipped:   b.dedupSkip,
		ConsumerOffset: b.offset,
		DLQSize:        len(b.dlq),
	}
}

func (b *MemoryEventBus) BackendName() string {
	return "memory"
}

func (b *MemoryEventBus) BackendInfo() map[string]any {
	return map[string]any{
		"backend":     "memory",
		"status":      "ok",
		"max_retries": b.maxRetries,
	}
}

// KafkaConfig holds Phase 2 Kafka adapter settings.
type KafkaConfig struct {
	Brokers           []string
	SyncTopic         string
	DLQTopic          string
	GroupID           string
	MaxRetries        int
	ReadTimeout       time.Duration
	WriteTimeout      time.Duration
	DrainEmptyTimeout time.Duration
}

// KafkaEventBusStub is the Phase 2 adapter stub implementing EventBus for Apache Kafka.
type KafkaEventBusStub struct {
	Config KafkaConfig
}

func NewKafkaEventBusStub(cfg KafkaConfig) *KafkaEventBusStub {
	return &KafkaEventBusStub{Config: cfg}
}

func (k *KafkaEventBusStub) notEnabled() error {
	return fmt.Errorf("KafkaEventBusStub (brokers=%v, topic=%s) is a Phase 2 adapter stub; use MemoryEventBus in Phase 1", k.Config.Brokers, k.Config.SyncTopic)
}

func (k *KafkaEventBusStub) Publish(ctx context.Context, ev model.SyncEvent) (bool, error) {
	return false, k.notEnabled()
}

func (k *KafkaEventBusStub) Consume(ctx context.Context, handler EventHandler) (int, int, error) {
	return 0, 0, k.notEnabled()
}

func (k *KafkaEventBusStub) ClearDedupForDoc(tenantID, docID string) {}
func (k *KafkaEventBusStub) Offset() int64                            { return 0 }
func (k *KafkaEventBusStub) DLQ() []model.DLQRecord                   { return nil }
func (k *KafkaEventBusStub) Stats() BusStats                          { return BusStats{} }
