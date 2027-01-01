package syncengine

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/segmentio/kafka-go"

	"know-ai/gateway-sync/internal/model"
)

type fakeBrokerTopic struct {
	mu      sync.Mutex
	msgs    []kafka.Message
	failErr error
}

func (t *fakeBrokerTopic) WriteMessages(ctx context.Context, msgs ...kafka.Message) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.failErr != nil {
		return t.failErr
	}
	for _, m := range msgs {
		m.Offset = int64(len(t.msgs))
		t.msgs = append(t.msgs, m)
	}
	return nil
}

func (t *fakeBrokerTopic) Close() error { return nil }

func (t *fakeBrokerTopic) snapshot() []kafka.Message {
	t.mu.Lock()
	defer t.mu.Unlock()
	out := make([]kafka.Message, len(t.msgs))
	copy(out, t.msgs)
	return out
}

type fakeBrokerReader struct {
	topic     *fakeBrokerTopic
	mu        sync.Mutex
	readIdx   int
	committed []int64
}

func (r *fakeBrokerReader) FetchMessage(ctx context.Context) (kafka.Message, error) {
	deadline, hasDeadline := ctx.Deadline()
	for {
		r.mu.Lock()
		r.topic.mu.Lock()
		if r.readIdx < len(r.topic.msgs) {
			msg := r.topic.msgs[r.readIdx]
			r.readIdx++
			r.topic.mu.Unlock()
			r.mu.Unlock()
			return msg, nil
		}
		r.topic.mu.Unlock()
		r.mu.Unlock()

		if err := ctx.Err(); err != nil {
			return kafka.Message{}, err
		}
		if hasDeadline && time.Now().After(deadline) {
			return kafka.Message{}, context.DeadlineExceeded
		}
		time.Sleep(2 * time.Millisecond)
	}
}

func (r *fakeBrokerReader) CommitMessages(ctx context.Context, msgs ...kafka.Message) error {
	r.mu.Lock()
	defer r.mu.Unlock()
	for _, m := range msgs {
		r.committed = append(r.committed, m.Offset)
	}
	return nil
}

func (r *fakeBrokerReader) Close() error { return nil }

func TestEventBusFactoryAndKafkaConfigValidation(t *testing.T) {
	// Default memory backend
	bus, err := NewEventBus("", KafkaConfig{}, 3)
	if err != nil {
		t.Fatalf("expected default memory bus, got err: %v", err)
	}
	name, info := BackendInfoOf(bus)
	if name != "memory" || info["backend"] != "memory" {
		t.Fatalf("unexpected memory backend info: name=%s info=%v", name, info)
	}

	// Unsupported backend returns clear error
	if _, err := NewEventBus("rabbitmq", KafkaConfig{}, 3); err == nil {
		t.Fatalf("expected error for unsupported backend")
	}

	// Kafka config validation edge cases
	cases := []struct {
		name string
		cfg  KafkaConfig
	}{
		{"empty brokers", KafkaConfig{SyncTopic: "a", DLQTopic: "b", GroupID: "g"}},
		{"empty sync topic", KafkaConfig{Brokers: []string{"127.0.0.1:9092"}, DLQTopic: "b", GroupID: "g"}},
		{"empty dlq topic", KafkaConfig{Brokers: []string{"127.0.0.1:9092"}, SyncTopic: "a", GroupID: "g"}},
		{"empty group", KafkaConfig{Brokers: []string{"127.0.0.1:9092"}, SyncTopic: "a", DLQTopic: "b"}},
		{"same sync and dlq", KafkaConfig{Brokers: []string{"127.0.0.1:9092"}, SyncTopic: "same", DLQTopic: "same", GroupID: "g"}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if err := tc.cfg.Validate(); err == nil {
				t.Fatalf("expected validation error for %s", tc.name)
			}
			if _, err := NewEventBus("kafka", tc.cfg, 3); err == nil {
				t.Fatalf("expected factory error for %s", tc.name)
			}
		})
	}

	// Valid Kafka config constructs a real KafkaEventBus
	validCfg := KafkaConfig{
		Brokers:    []string{"127.0.0.1:9092"},
		SyncTopic:  DefaultKafkaSyncTopic,
		DLQTopic:   DefaultKafkaDLQTopic,
		GroupID:    DefaultKafkaConsumerGroup,
		MaxRetries: 2,
	}
	kBus, err := NewEventBus("kafka", validCfg, 2)
	if err != nil {
		t.Fatalf("expected valid kafka bus, got err: %v", err)
	}
	kb, ok := kBus.(*KafkaEventBus)
	if !ok {
		t.Fatalf("expected *KafkaEventBus, got %T", kBus)
	}
	defer kb.Close()
	if kb.BackendName() != "kafka" {
		t.Fatalf("expected backend name kafka, got %s", kb.BackendName())
	}
}

func TestKafkaEventBusPublishConsumeDedupAndDLQ(t *testing.T) {
	ctx := context.Background()
	syncTopic := &fakeBrokerTopic{}
	dlqTopic := &fakeBrokerTopic{}
	reader := &fakeBrokerReader{topic: syncTopic}

	cfg := KafkaConfig{
		Brokers:      []string{"fake:9092"},
		SyncTopic:    DefaultKafkaSyncTopic,
		DLQTopic:     DefaultKafkaDLQTopic,
		GroupID:      "test-group",
		MaxRetries:   2,
		ReadTimeout:  2 * time.Second,
		WriteTimeout: 2 * time.Second,
	}
	bus := newKafkaEventBusWithTransport(cfg, syncTopic, dlqTopic, reader)
	defer bus.Close()

	ev := model.SyncEvent{
		Op:          model.OpUpsert,
		TenantID:    "acme",
		DocID:       "doc-42",
		ContentHash: "hash-v1",
	}

	// 1. First publish writes keyed by doc_id
	pub1, err := bus.Publish(ctx, ev)
	if err != nil || !pub1 {
		t.Fatalf("first publish failed: pub=%v err=%v", pub1, err)
	}
	msgs := syncTopic.snapshot()
	if len(msgs) != 1 || string(msgs[0].Key) != "doc-42" {
		t.Fatalf("expected 1 message keyed by doc-42, got %+v", msgs)
	}

	// 2. Duplicate publish is skipped without writing another Kafka message
	pub2, err := bus.Publish(ctx, ev)
	if err != nil || pub2 {
		t.Fatalf("expected duplicate publish skipped, got pub=%v err=%v", pub2, err)
	}
	if len(syncTopic.snapshot()) != 1 {
		t.Fatalf("expected still 1 message on broker after dedup")
	}

	// 3. Consume succeeds and commits offset
	var received []model.SyncEvent
	applied, failed, err := bus.Consume(ctx, func(ctx context.Context, e model.SyncEvent) error {
		received = append(received, e)
		return nil
	})
	if err != nil || applied != 1 || failed != 0 || len(received) != 1 {
		t.Fatalf("consume mismatch: applied=%d failed=%d err=%v received=%d", applied, failed, err, len(received))
	}
	if bus.Offset() != 1 || bus.Stats().DedupSkipped != 1 || bus.Stats().DLQSize != 0 {
		t.Fatalf("unexpected stats: %+v", bus.Stats())
	}

	// 4. Simulate broker redelivery of same idempotency key -> consumer-side dedup produces 0 duplicate handler calls
	redelivered, _ := json.Marshal(received[0])
	_ = syncTopic.WriteMessages(ctx, kafka.Message{Key: []byte("doc-42"), Value: redelivered})
	bus.cfg.DrainEmptyTimeout = 20 * time.Millisecond
	appliedDup, failedDup, err := bus.Consume(ctx, func(ctx context.Context, e model.SyncEvent) error {
		t.Errorf("handler must not run for consumer-deduped event: %+v", e)
		return nil
	})
	bus.cfg.DrainEmptyTimeout = 0
	if err != nil || appliedDup != 0 || failedDup != 0 {
		t.Fatalf("expected 0 writes on redelivery, got applied=%d failed=%d err=%v", appliedDup, failedDup, err)
	}
	if bus.Stats().DedupSkipped != 2 {
		t.Fatalf("expected dedup_skipped=2 after redelivery, got %d", bus.Stats().DedupSkipped)
	}

	// 5. Unrecoverable handler error routes payload to DLQ topic and increments DLQ metric
	badEv := model.SyncEvent{
		Op:          model.OpUpsert,
		TenantID:    "acme",
		DocID:       "doc-fail",
		ContentHash: "hash-fail",
	}
	if pub, err := bus.Publish(ctx, badEv); err != nil || !pub {
		t.Fatalf("publish badEv failed: pub=%v err=%v", pub, err)
	}
	attempts := 0
	appliedF, failedF, err := bus.Consume(ctx, func(ctx context.Context, e model.SyncEvent) error {
		attempts++
		return errors.New("permanent engine failure")
	})
	if err != nil || appliedF != 0 || failedF != 1 || attempts != 2 {
		t.Fatalf("expected 2 attempts and 1 DLQ failure, got applied=%d failed=%d attempts=%d err=%v", appliedF, failedF, attempts, err)
	}
	if bus.Stats().DLQSize != 1 || len(dlqTopic.snapshot()) != 1 {
		t.Fatalf("expected 1 DLQ message on dlq topic, stats=%+v dlqMsgs=%d", bus.Stats(), len(dlqTopic.snapshot()))
	}
	if string(dlqTopic.snapshot()[0].Key) != "doc-fail" {
		t.Fatalf("expected DLQ key doc-fail, got %q", string(dlqTopic.snapshot()[0].Key))
	}

	// 6. Because failed event released its dedup key, retrying same event succeeds
	if pub, err := bus.Publish(ctx, badEv); err != nil || !pub {
		t.Fatalf("expected retry publish after DLQ to succeed: pub=%v err=%v", pub, err)
	}
	appliedRetry, failedRetry, err := bus.Consume(ctx, func(ctx context.Context, e model.SyncEvent) error {
		return nil
	})
	if err != nil || appliedRetry != 1 || failedRetry != 0 {
		t.Fatalf("expected retry apply=1, got applied=%d failed=%d err=%v", appliedRetry, failedRetry, err)
	}
}

func TestKafkaEventBusWithReconcilerRace(t *testing.T) {
	ctx := context.Background()
	syncTopic := &fakeBrokerTopic{}
	dlqTopic := &fakeBrokerTopic{}
	reader := &fakeBrokerReader{topic: syncTopic}
	bus := newKafkaEventBusWithTransport(KafkaConfig{
		Brokers:      []string{"fake:9092"},
		SyncTopic:    DefaultKafkaSyncTopic,
		DLQTopic:     DefaultKafkaDLQTopic,
		GroupID:      "race-group",
		MaxRetries:   2,
		ReadTimeout:  2 * time.Second,
		WriteTimeout: 2 * time.Second,
	}, syncTopic, dlqTopic, reader)
	defer bus.Close()

	state := NewIndexState()
	applier := newFakeApplier()
	rec := NewReconciler(bus, state, applier)

	var wg sync.WaitGroup
	for i := 0; i < 12; i++ {
		wg.Add(1)
		go func(idx int) {
			defer wg.Done()
			env := makeEnv("acme", fmt.Sprintf("kdoc-%02d", idx), fmt.Sprintf("body-%d", idx), "v1.0")
			if _, _, err := rec.IngestUpsert(ctx, env); err != nil {
				t.Errorf("ingest kdoc-%02d failed: %v", idx, err)
			}
		}(i)
	}
	wg.Wait()

	docs := make([]model.DocumentEnvelope, 0, 12)
	for i := 0; i < 12; i++ {
		docs = append(docs, makeEnv("acme", fmt.Sprintf("kdoc-%02d", i), fmt.Sprintf("body-%d", i), "v1.0"))
	}
	rep, err := rec.Reconcile(ctx, "acme", docs)
	if err != nil {
		t.Fatalf("reconcile failed: %v", err)
	}
	if rep.EventsEmitted != 0 || rep.WritesApplied != 0 || rep.UnchangedCount != 12 {
		t.Fatalf("expected 0 duplicate writes on reconcile, got %+v", rep)
	}
}

type delayedAckBrokerWriter struct {
	topic        *fakeBrokerTopic
	onAfterWrite func(msg kafka.Message)
}

func (w *delayedAckBrokerWriter) WriteMessages(ctx context.Context, msgs ...kafka.Message) error {
	if err := w.topic.WriteMessages(ctx, msgs...); err != nil {
		return err
	}
	if w.onAfterWrite != nil {
		for _, m := range msgs {
			w.onAfterWrite(m)
		}
	}
	return nil
}

func (w *delayedAckBrokerWriter) Close() error { return nil }

func TestKafkaEventBusConsumeBeforePublishAckNoTimeout(t *testing.T) {
	ctx := context.Background()
	syncTopic := &fakeBrokerTopic{}
	dlqTopic := &fakeBrokerTopic{}
	reader := &fakeBrokerReader{topic: syncTopic}

	msg2Written := make(chan struct{}, 1)
	msg2Consumed := make(chan struct{}, 1)

	writer := &delayedAckBrokerWriter{
		topic: syncTopic,
		onAfterWrite: func(m kafka.Message) {
			if string(m.Key) == "doc-delayed" {
				// Message is already readable in Kafka, but producer ack is delayed until AFTER Consume finishes it.
				msg2Written <- struct{}{}
				<-msg2Consumed
			}
		},
	}

	bus := newKafkaEventBusWithTransport(KafkaConfig{
		Brokers:      []string{"fake:9092"},
		SyncTopic:    DefaultKafkaSyncTopic,
		DLQTopic:     DefaultKafkaDLQTopic,
		GroupID:      "consume-before-ack-group",
		MaxRetries:   2,
		ReadTimeout:  250 * time.Millisecond,
		WriteTimeout: 2 * time.Second,
	}, writer, dlqTopic, reader)
	defer bus.Close()

	// Publish first event normally (so Consume enters loop with pending=1)
	ev1 := model.SyncEvent{Op: model.OpUpsert, TenantID: "acme", DocID: "doc-first", ContentHash: "h1"}
	if pub, err := bus.Publish(ctx, ev1); err != nil || !pub {
		t.Fatalf("publish ev1 failed: pub=%v err=%v", pub, err)
	}

	// Start publishing second event whose write-ack is delayed AFTER broker append
	pub2Done := make(chan error, 1)
	go func() {
		ev2 := model.SyncEvent{Op: model.OpUpsert, TenantID: "acme", DocID: "doc-delayed", ContentHash: "h2"}
		pub, err := bus.Publish(ctx, ev2)
		if err != nil {
			pub2Done <- err
			return
		}
		if !pub {
			pub2Done <- errors.New("expected ev2 published=true")
			return
		}
		pub2Done <- nil
	}()

	<-msg2Written

	// Consume both messages (ev1 + ev2) BEFORE Publish(ev2) gets its ack!
	bus.cfg.DrainEmptyTimeout = 20 * time.Millisecond
	var handled []string
	applied, failed, err := bus.Consume(ctx, func(ctx context.Context, ev model.SyncEvent) error {
		handled = append(handled, ev.DocID)
		return nil
	})
	bus.cfg.DrainEmptyTimeout = 0
	if err != nil {
		t.Fatalf("first consume failed: %v", err)
	}
	if applied != 2 || failed != 0 || len(handled) != 2 {
		t.Fatalf("expected both ev1 and ev2 consumed, got applied=%d failed=%d handled=%v", applied, failed, handled)
	}

	// Now unblock Publish(ev2)'s write ack
	msg2Consumed <- struct{}{}
	if err := <-pub2Done; err != nil {
		t.Fatalf("publish ev2 failed: %v", err)
	}

	// Verify zero dangling pendingIDs / inFlightIDs / ackedIDs and next Consume does NOT timeout!
	bus.mu.Lock()
	pLen, fLen, aLen := len(bus.pendingIDs), len(bus.inFlightIDs), len(bus.ackedIDs)
	bus.mu.Unlock()
	if pLen != 0 || fLen != 0 || aLen != 0 {
		t.Fatalf("expected zero dangling tracking IDs, got pending=%d inFlight=%d acked=%d", pLen, fLen, aLen)
	}

	applied2, failed2, err2 := bus.Consume(ctx, func(ctx context.Context, ev model.SyncEvent) error {
		t.Errorf("unexpected extra event consumed: %+v", ev)
		return nil
	})
	if err2 != nil || applied2 != 0 || failed2 != 0 {
		t.Fatalf("expected clean immediate second Consume without timeout, got applied=%d failed=%d err=%v", applied2, failed2, err2)
	}
}

func TestKafkaEventBusPublishFailureRollbackAndRetry(t *testing.T) {
	ctx := context.Background()
	syncTopic := &fakeBrokerTopic{failErr: errors.New("broker write unavailable")}
	dlqTopic := &fakeBrokerTopic{}
	reader := &fakeBrokerReader{topic: syncTopic}
	bus := newKafkaEventBusWithTransport(KafkaConfig{
		Brokers:      []string{"fake:9092"},
		SyncTopic:    DefaultKafkaSyncTopic,
		DLQTopic:     DefaultKafkaDLQTopic,
		GroupID:      "rollback-group",
		MaxRetries:   2,
		ReadTimeout:  200 * time.Millisecond,
		WriteTimeout: 1 * time.Second,
	}, syncTopic, dlqTopic, reader)
	defer bus.Close()

	ev := model.SyncEvent{Op: model.OpUpsert, TenantID: "acme", DocID: "doc-retry", ContentHash: "h-retry"}
	pub, err := bus.Publish(ctx, ev)
	if err == nil || pub {
		t.Fatalf("expected publish error when broker fails, got pub=%v err=%v", pub, err)
	}

	// Verify rollback left zero leaked pending/inFlight/dedup state
	bus.mu.Lock()
	leakedPending := len(bus.pendingIDs)
	leakedInFlight := len(bus.inFlightIDs)
	leakedDedup := len(bus.dedupKeys)
	bus.mu.Unlock()
	if leakedPending != 0 || leakedInFlight != 0 || leakedDedup != 0 {
		t.Fatalf("rollback leaked state: pending=%d inFlight=%d dedup=%d", leakedPending, leakedInFlight, leakedDedup)
	}

	// Consume should return immediately (not hang on leaked pendingID)
	if a, f, err := bus.Consume(ctx, func(ctx context.Context, e model.SyncEvent) error { return nil }); err != nil || a != 0 || f != 0 {
		t.Fatalf("consume after failed publish should be immediate no-op, got a=%d f=%d err=%v", a, f, err)
	}

	// Recover broker and retry same event -> MUST publish and apply cleanly!
	syncTopic.mu.Lock()
	syncTopic.failErr = nil
	syncTopic.mu.Unlock()

	pub2, err := bus.Publish(ctx, ev)
	if err != nil || !pub2 {
		t.Fatalf("retry publish failed: pub=%v err=%v", pub2, err)
	}
	applied, failed, err := bus.Consume(ctx, func(ctx context.Context, e model.SyncEvent) error { return nil })
	if err != nil || applied != 1 || failed != 0 {
		t.Fatalf("retry consume failed: applied=%d failed=%d err=%v", applied, failed, err)
	}
}

func TestKafkaEventBusConcurrentPublishConsumeReplayRace(t *testing.T) {
	ctx := context.Background()
	syncTopic := &fakeBrokerTopic{}
	dlqTopic := &fakeBrokerTopic{}
	reader := &fakeBrokerReader{topic: syncTopic}

	writer := &delayedAckBrokerWriter{
		topic: syncTopic,
		onAfterWrite: func(m kafka.Message) {
			// Inject small post-append ack jitter to exercise concurrent consume-before-ack windows
			time.Sleep(3 * time.Millisecond)
		},
	}

	bus := newKafkaEventBusWithTransport(KafkaConfig{
		Brokers:      []string{"fake:9092"},
		SyncTopic:    DefaultKafkaSyncTopic,
		DLQTopic:     DefaultKafkaDLQTopic,
		GroupID:      "concurrent-replay-group",
		MaxRetries:   2,
		ReadTimeout:  1 * time.Second,
		WriteTimeout: 2 * time.Second,
	}, writer, dlqTopic, reader)
	defer bus.Close()

	state := NewIndexState()
	applier := newFakeApplier()
	rec := NewReconciler(bus, state, applier)

	var wg sync.WaitGroup
	for i := 0; i < 20; i++ {
		wg.Add(1)
		go func(idx int) {
			defer wg.Done()
			tenant := "tenant-a"
			if idx%2 == 1 {
				tenant = "tenant-b"
			}
			env := makeEnv(tenant, fmt.Sprintf("race-doc-%02d", idx), fmt.Sprintf("content-%d", idx), "v1.0")
			if _, _, err := rec.IngestUpsert(ctx, env); err != nil {
				t.Errorf("concurrent ingest %d failed: %v", idx, err)
			}
		}(i)
	}
	wg.Wait()

	// Replay consume must immediately drain with 0 pending & 0 timeouts
	if a, f, err := bus.Consume(ctx, func(ctx context.Context, ev model.SyncEvent) error { return nil }); err != nil || a != 0 || f != 0 {
		t.Fatalf("post-race consume should be clean no-op, got a=%d f=%d err=%v", a, f, err)
	}
	bus.mu.Lock()
	pLen, fLen, aLen := len(bus.pendingIDs), len(bus.inFlightIDs), len(bus.ackedIDs)
	bus.mu.Unlock()
	if pLen != 0 || fLen != 0 || aLen != 0 {
		t.Fatalf("expected clean state after concurrent replay, got pending=%d inFlight=%d acked=%d", pLen, fLen, aLen)
	}
	if state.Count() != 20 {
		t.Fatalf("expected 20 synced docs, got %d", state.Count())
	}
}

// TestKafkaEventBusLiveIntegration runs against a live Kafka broker when KNOWAI_LIVE_INFRA=1.
func TestKafkaEventBusLiveIntegration(t *testing.T) {
	if os.Getenv("KNOWAI_LIVE_INFRA") != "1" {
		t.Skip("set KNOWAI_LIVE_INFRA=1 to run live Kafka broker integration test")
	}

	brokers := strings.Split(getenvOr("KAFKA_BROKERS", DefaultKafkaBrokers), ",")
	suffix := fmt.Sprintf("%d", time.Now().UnixNano())
	cfg := KafkaConfig{
		Brokers:      brokers,
		SyncTopic:    "knowai.docs.sync.test." + suffix,
		DLQTopic:     "knowai.docs.dlq.test." + suffix,
		GroupID:      "knowai-live-test-" + suffix,
		MaxRetries:   2,
		ReadTimeout:  20 * time.Second,
		WriteTimeout: 10 * time.Second,
	}

	bus, err := NewKafkaEventBus(cfg)
	if err != nil {
		t.Fatalf("NewKafkaEventBus: %v", err)
	}
	defer bus.Close()

	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()

	if err := bus.EnsureTopics(ctx); err != nil {
		t.Fatalf("EnsureTopics: %v", err)
	}
	if err := bus.HealthCheck(ctx); err != nil {
		t.Fatalf("HealthCheck: %v", err)
	}

	ev := model.SyncEvent{
		Op:          model.OpUpsert,
		TenantID:    "live-test",
		DocID:       "live-doc-" + suffix,
		ContentHash: "hash-" + suffix,
	}
	pub, err := bus.Publish(ctx, ev)
	if err != nil || !pub {
		t.Fatalf("live publish failed: pub=%v err=%v", pub, err)
	}
	// Duplicate publish must be skipped
	pubDup, err := bus.Publish(ctx, ev)
	if err != nil || pubDup {
		t.Fatalf("live duplicate publish was not deduped: pub=%v err=%v", pubDup, err)
	}

	applied, failed, err := bus.Consume(ctx, func(ctx context.Context, got model.SyncEvent) error {
		return nil
	})
	if err != nil || applied < 1 || failed != 0 {
		t.Fatalf("live consume failed: applied=%d failed=%d err=%v", applied, failed, err)
	}
	if bus.Stats().DLQSize != 0 {
		t.Fatalf("expected 0 DLQ entries, got %d", bus.Stats().DLQSize)
	}
}
