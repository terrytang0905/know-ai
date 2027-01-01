package syncengine

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/segmentio/kafka-go"

	"know-ai/gateway-sync/internal/model"
)

const (
	DefaultKafkaBrokers       = "127.0.0.1:9092"
	DefaultKafkaSyncTopic     = "knowai.docs.sync"
	DefaultKafkaDLQTopic      = "knowai.docs.dlq"
	DefaultKafkaConsumerGroup = "knowai-gateway-sync"
)

// HealthChecker is optionally implemented by EventBus backends that talk to external brokers.
type HealthChecker interface {
	HealthCheck(ctx context.Context) error
}

// messageWriter abstracts kafka.Writer for deterministic unit testing.
type messageWriter interface {
	WriteMessages(ctx context.Context, msgs ...kafka.Message) error
	Close() error
}

// messageReader abstracts kafka.Reader for deterministic unit testing.
type messageReader interface {
	FetchMessage(ctx context.Context) (kafka.Message, error)
	CommitMessages(ctx context.Context, msgs ...kafka.Message) error
	Close() error
}

// Normalize applies defaults and trims whitespace on KafkaConfig.
func (c *KafkaConfig) Normalize() {
	cleaned := make([]string, 0, len(c.Brokers))
	for _, b := range c.Brokers {
		b = strings.TrimSpace(b)
		if b != "" {
			cleaned = append(cleaned, b)
		}
	}
	c.Brokers = cleaned
	c.SyncTopic = strings.TrimSpace(c.SyncTopic)
	c.DLQTopic = strings.TrimSpace(c.DLQTopic)
	c.GroupID = strings.TrimSpace(c.GroupID)
	if c.MaxRetries < 1 {
		c.MaxRetries = 3
	}
	if c.ReadTimeout <= 0 {
		c.ReadTimeout = 20 * time.Second
	}
	if c.WriteTimeout <= 0 {
		c.WriteTimeout = 10 * time.Second
	}
}

// Validate checks mandatory Kafka adapter parameters.
func (c *KafkaConfig) Validate() error {
	c.Normalize()
	if len(c.Brokers) == 0 {
		return errors.New("kafka config requires at least one broker in KAFKA_BROKERS")
	}
	if c.SyncTopic == "" {
		return errors.New("kafka config requires non-empty sync topic (KAFKA_TOPIC_SYNC)")
	}
	if c.DLQTopic == "" {
		return errors.New("kafka config requires non-empty dlq topic (KAFKA_TOPIC_DLQ)")
	}
	if c.GroupID == "" {
		return errors.New("kafka config requires non-empty consumer group (KAFKA_CONSUMER_GROUP)")
	}
	if c.SyncTopic == c.DLQTopic {
		return errors.New("kafka sync topic and dlq topic must be distinct")
	}
	return nil
}

// KafkaConfigFromEnv builds a KafkaConfig from environment variables with Phase 2A defaults.
func KafkaConfigFromEnv() KafkaConfig {
	rawBrokers := getenvOr("KAFKA_BROKERS", DefaultKafkaBrokers)
	brokers := strings.Split(rawBrokers, ",")
	maxRetries := 3
	if v := strings.TrimSpace(os.Getenv("KAFKA_MAX_RETRIES")); v != "" {
		if parsed, err := strconv.Atoi(v); err == nil && parsed > 0 {
			maxRetries = parsed
		}
	}
	cfg := KafkaConfig{
		Brokers:    brokers,
		SyncTopic:  getenvOr("KAFKA_TOPIC_SYNC", DefaultKafkaSyncTopic),
		DLQTopic:   getenvOr("KAFKA_TOPIC_DLQ", DefaultKafkaDLQTopic),
		GroupID:    getenvOr("KAFKA_CONSUMER_GROUP", DefaultKafkaConsumerGroup),
		MaxRetries: maxRetries,
	}
	cfg.Normalize()
	return cfg
}

// NewEventBus creates the configured EventBus backend ("memory" or "kafka").
func NewEventBus(backend string, kafkaCfg KafkaConfig, maxRetries int) (EventBus, error) {
	mode := strings.ToLower(strings.TrimSpace(backend))
	if mode == "" || mode == "memory" {
		return NewMemoryEventBus(maxRetries), nil
	}
	if mode == "kafka" {
		if maxRetries > 0 && kafkaCfg.MaxRetries <= 0 {
			kafkaCfg.MaxRetries = maxRetries
		}
		return NewKafkaEventBus(kafkaCfg)
	}
	return nil, fmt.Errorf("unsupported EVENT_BUS_BACKEND %q (expected \"memory\" or \"kafka\")", backend)
}

// NewEventBusFromEnv constructs an EventBus using EVENT_BUS_BACKEND (default "memory").
func NewEventBusFromEnv() (EventBus, string, error) {
	backend := strings.TrimSpace(os.Getenv("EVENT_BUS_BACKEND"))
	if backend == "" {
		backend = strings.TrimSpace(os.Getenv("SYNC_BUS_BACKEND"))
	}
	if backend == "" {
		backend = "memory"
	}
	mode := strings.ToLower(backend)
	kafkaCfg := KafkaConfigFromEnv()
	bus, err := NewEventBus(mode, kafkaCfg, 3)
	if err != nil {
		return nil, mode, err
	}
	return bus, mode, nil
}

// KafkaEventBus implements EventBus backed by Apache Kafka using segmentio/kafka-go.
// It publishes SyncEvent payloads keyed by doc_id, consumes with consumer-group offset commits,
// enforces producer- and consumer-side idempotent deduplication, and routes unrecoverable errors to DLQ.
type KafkaEventBus struct {
	cfg        KafkaConfig
	syncWriter messageWriter
	dlqWriter  messageWriter
	reader     messageReader

	consumeMu sync.Mutex

	mu               sync.Mutex
	seq              int64
	offset           int64
	published        int64
	applied          int64
	dedupSkip        int64
	dedupKeys        map[string]struct{}
	processedKeys    map[string]struct{}
	docKeys          map[string]map[string]struct{}
	docProcessedKeys map[string]map[string]struct{}
	inFlightIDs      map[string]struct{}
	pendingIDs       map[string]struct{}
	ackedIDs         map[string]struct{}
	dlq              []model.DLQRecord
}

// NewKafkaEventBus creates a production KafkaEventBus connected to the configured Kafka brokers.
func NewKafkaEventBus(cfg KafkaConfig) (*KafkaEventBus, error) {
	if err := cfg.Validate(); err != nil {
		return nil, err
	}

	syncWriter := &kafka.Writer{
		Addr:                   kafka.TCP(cfg.Brokers...),
		Topic:                  cfg.SyncTopic,
		Balancer:               &kafka.Hash{},
		AllowAutoTopicCreation: true,
		RequiredAcks:           kafka.RequireOne,
		BatchTimeout:           10 * time.Millisecond,
		WriteTimeout:           cfg.WriteTimeout,
	}
	dlqWriter := &kafka.Writer{
		Addr:                   kafka.TCP(cfg.Brokers...),
		Topic:                  cfg.DLQTopic,
		Balancer:               &kafka.Hash{},
		AllowAutoTopicCreation: true,
		RequiredAcks:           kafka.RequireOne,
		BatchTimeout:           10 * time.Millisecond,
		WriteTimeout:           cfg.WriteTimeout,
	}
	return newKafkaEventBusWithTransport(cfg, syncWriter, dlqWriter, nil), nil
}

func newKafkaEventBusWithTransport(
	cfg KafkaConfig,
	syncWriter messageWriter,
	dlqWriter messageWriter,
	reader messageReader,
) *KafkaEventBus {
	cfg.Normalize()
	return &KafkaEventBus{
		cfg:              cfg,
		syncWriter:       syncWriter,
		dlqWriter:        dlqWriter,
		reader:           reader,
		dedupKeys:        make(map[string]struct{}),
		processedKeys:    make(map[string]struct{}),
		docKeys:          make(map[string]map[string]struct{}),
		docProcessedKeys: make(map[string]map[string]struct{}),
		inFlightIDs:      make(map[string]struct{}),
		pendingIDs:       make(map[string]struct{}),
		ackedIDs:         make(map[string]struct{}),
	}
}

func (b *KafkaEventBus) getReader() messageReader {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.reader == nil {
		b.reader = kafka.NewReader(kafka.ReaderConfig{
			Brokers:           b.cfg.Brokers,
			Topic:             b.cfg.SyncTopic,
			GroupID:           b.cfg.GroupID,
			StartOffset:       kafka.FirstOffset,
			MinBytes:          1,
			MaxBytes:          10e6,
			MaxWait:           200 * time.Millisecond,
			CommitInterval:    0,
			HeartbeatInterval: 1 * time.Second,
			SessionTimeout:    10 * time.Second,
			RebalanceTimeout:  10 * time.Second,
		})
	}
	return b.reader
}

// EnsureTopics creates the sync and DLQ topics on the Kafka controller if they do not yet exist.
func (b *KafkaEventBus) EnsureTopics(ctx context.Context) error {
	dialer := &kafka.Dialer{Timeout: 5 * time.Second}
	conn, err := dialer.DialContext(ctx, "tcp", b.cfg.Brokers[0])
	if err != nil {
		return fmt.Errorf("dial kafka broker %s: %w", b.cfg.Brokers[0], err)
	}
	defer conn.Close()

	controller, err := conn.Controller()
	if err != nil {
		return fmt.Errorf("resolve kafka controller: %w", err)
	}
	ctrlAddr := net.JoinHostPort(controller.Host, strconv.Itoa(controller.Port))
	ctrlConn, err := dialer.DialContext(ctx, "tcp", ctrlAddr)
	if err != nil {
		// Fall back to configured broker address when advertised host differs (e.g. Docker port-forward)
		ctrlConn = conn
	} else {
		defer ctrlConn.Close()
	}

	err = ctrlConn.CreateTopics(
		kafka.TopicConfig{Topic: b.cfg.SyncTopic, NumPartitions: 1, ReplicationFactor: 1},
		kafka.TopicConfig{Topic: b.cfg.DLQTopic, NumPartitions: 1, ReplicationFactor: 1},
	)
	if err != nil && !errors.Is(err, kafka.TopicAlreadyExists) {
		return fmt.Errorf("create kafka topics: %w", err)
	}
	return nil
}

// HealthCheck verifies TCP/Kafka protocol reachability against the configured broker.
func (b *KafkaEventBus) HealthCheck(ctx context.Context) error {
	checkCtx, cancel := context.WithTimeout(ctx, 2*time.Second)
	defer cancel()
	dialer := &kafka.Dialer{Timeout: 2 * time.Second}
	conn, err := dialer.DialContext(checkCtx, "tcp", b.cfg.Brokers[0])
	if err != nil {
		return err
	}
	defer conn.Close()
	_, err = conn.Brokers()
	return err
}

// Publish serializes ev and writes it to the Kafka sync topic keyed by doc_id.
func (b *KafkaEventBus) Publish(ctx context.Context, ev model.SyncEvent) (bool, error) {
	if err := ctx.Err(); err != nil {
		return false, err
	}
	if ev.DocID == "" || ev.TenantID == "" {
		return false, errors.New("sync event requires tenant_id and doc_id")
	}
	if ev.Op != model.OpUpsert && ev.Op != model.OpDelete && ev.Op != model.OpReindex {
		return false, fmt.Errorf("unsupported sync op: %q", ev.Op)
	}

	if ev.IdempotencyKey == "" {
		ev.IdempotencyKey = model.MakeIdempotencyKey(ev.TenantID, ev.DocID, ev.ContentHash, ev.Op)
	}

	docBucket := ev.TenantID + "|" + ev.DocID

	b.mu.Lock()
	if ev.Op != model.OpReindex {
		if _, exists := b.dedupKeys[ev.IdempotencyKey]; exists {
			b.dedupSkip++
			b.mu.Unlock()
			return false, nil
		}
		b.dedupKeys[ev.IdempotencyKey] = struct{}{}
		if b.docKeys[docBucket] == nil {
			b.docKeys[docBucket] = make(map[string]struct{})
		}
		b.docKeys[docBucket][ev.IdempotencyKey] = struct{}{}
	}

	b.seq++
	if ev.EventID == "" {
		ev.EventID = fmt.Sprintf("kafka-evt-%d-%06d", time.Now().UTC().UnixNano(), b.seq)
	}
	if ev.OccurredAt.IsZero() {
		ev.OccurredAt = time.Now().UTC()
	}
	// Track event as in-flight before WriteMessages so any consumer that reads & settles
	// the message before WriteMessages returns can record an early ack instead of leaving
	// a dangling pendingIDs entry.
	b.inFlightIDs[ev.EventID] = struct{}{}
	delete(b.ackedIDs, ev.EventID)
	b.mu.Unlock()

	raw, err := json.Marshal(ev)
	if err != nil {
		b.rollbackPublish(docBucket, ev.IdempotencyKey, ev.EventID, ev.Op != model.OpReindex)
		return false, fmt.Errorf("marshal sync event: %w", err)
	}

	msg := kafka.Message{
		Key:   []byte(ev.DocID),
		Value: raw,
		Time:  ev.OccurredAt,
		Headers: []kafka.Header{
			{Key: "tenant_id", Value: []byte(ev.TenantID)},
			{Key: "op", Value: []byte(ev.Op)},
			{Key: "idempotency_key", Value: []byte(ev.IdempotencyKey)},
		},
	}

	var writeErr error
	for attempt := 0; attempt < 3; attempt++ {
		writeCtx, cancel := context.WithTimeout(ctx, b.cfg.WriteTimeout)
		writeErr = b.syncWriter.WriteMessages(writeCtx, msg)
		cancel()
		if writeErr == nil {
			break
		}
		if ctx.Err() != nil {
			break
		}
		// Retry briefly on transient topic creation / leader election metadata lag
		if errors.Is(writeErr, kafka.UnknownTopicOrPartition) || errors.Is(writeErr, kafka.LeaderNotAvailable) || errors.Is(writeErr, kafka.NotLeaderForPartition) {
			time.Sleep(time.Duration(attempt+1) * 250 * time.Millisecond)
			continue
		}
		break
	}
	if writeErr != nil {
		b.rollbackPublish(docBucket, ev.IdempotencyKey, ev.EventID, ev.Op != model.OpReindex)
		return false, fmt.Errorf("kafka publish to %s: %w", b.cfg.SyncTopic, writeErr)
	}

	b.mu.Lock()
	delete(b.inFlightIDs, ev.EventID)
	b.published++
	if _, alreadyAcked := b.ackedIDs[ev.EventID]; alreadyAcked {
		delete(b.ackedIDs, ev.EventID)
		delete(b.pendingIDs, ev.EventID)
	} else {
		b.pendingIDs[ev.EventID] = struct{}{}
	}
	b.mu.Unlock()
	return true, nil
}

func (b *KafkaEventBus) rollbackPublish(docBucket, key, eventID string, clearDedup bool) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if clearDedup && key != "" {
		delete(b.dedupKeys, key)
		if m := b.docKeys[docBucket]; m != nil {
			delete(m, key)
		}
	}
	if eventID != "" {
		delete(b.inFlightIDs, eventID)
		delete(b.pendingIDs, eventID)
		delete(b.ackedIDs, eventID)
	}
}

func (b *KafkaEventBus) ackEventLocked(eventID string) {
	if eventID == "" {
		return
	}
	delete(b.pendingIDs, eventID)
	if _, inFlight := b.inFlightIDs[eventID]; inFlight {
		b.ackedIDs[eventID] = struct{}{}
	}
}

// ClearDedupForDoc clears producer and consumer deduplication entries for (tenantID, docID).
func (b *KafkaEventBus) ClearDedupForDoc(tenantID, docID string) {
	b.mu.Lock()
	defer b.mu.Unlock()
	bucket := tenantID + "|" + docID
	for k := range b.docKeys[bucket] {
		delete(b.dedupKeys, k)
	}
	delete(b.docKeys, bucket)

	for k := range b.docProcessedKeys[bucket] {
		delete(b.processedKeys, k)
	}
	delete(b.docProcessedKeys, bucket)
}

// Consume reads committed-group messages from Kafka until all pending published events
// (and any optional DrainEmptyTimeout window) are processed, committing offsets and routing
// unrecoverable failures to the Kafka DLQ topic.
func (b *KafkaEventBus) Consume(ctx context.Context, handler EventHandler) (int, int, error) {
	if handler == nil {
		return 0, 0, errors.New("event handler is required")
	}

	b.consumeMu.Lock()
	defer b.consumeMu.Unlock()

	reader := b.getReader()
	applied := 0
	failed := 0

	for {
		if err := ctx.Err(); err != nil {
			return applied, failed, err
		}

		b.mu.Lock()
		pending := len(b.pendingIDs)
		b.mu.Unlock()

		if pending == 0 && b.cfg.DrainEmptyTimeout <= 0 {
			break
		}

		timeout := b.cfg.ReadTimeout
		if pending == 0 {
			timeout = b.cfg.DrainEmptyTimeout
		}

		fetchCtx, cancel := context.WithTimeout(ctx, timeout)
		msg, err := reader.FetchMessage(fetchCtx)
		cancel()
		if err != nil {
			if ctx.Err() != nil {
				return applied, failed, ctx.Err()
			}
			if errors.Is(err, context.DeadlineExceeded) && pending == 0 {
				break
			}
			return applied, failed, fmt.Errorf("kafka consume from %s: %w", b.cfg.SyncTopic, err)
		}

		var ev model.SyncEvent
		if unmarshalErr := json.Unmarshal(msg.Value, &ev); unmarshalErr != nil {
			dlqErr := b.publishDLQ(ctx, model.DLQRecord{
				Event:    model.SyncEvent{DocID: string(msg.Key)},
				Reason:   "unmarshal sync event: " + unmarshalErr.Error(),
				FailedAt: time.Now().UTC(),
			}, string(msg.Key))
			_ = reader.CommitMessages(ctx, msg)
			b.mu.Lock()
			b.offset = msg.Offset + 1
			b.mu.Unlock()
			failed++
			if dlqErr != nil {
				return applied, failed, dlqErr
			}
			continue
		}

		if ev.IdempotencyKey == "" && ev.TenantID != "" && ev.DocID != "" {
			ev.IdempotencyKey = model.MakeIdempotencyKey(ev.TenantID, ev.DocID, ev.ContentHash, ev.Op)
		}

		// Consumer-side idempotency guard against Kafka redelivery or rebalance duplicates
		b.mu.Lock()
		alreadyProcessed := false
		if ev.Op != model.OpReindex && ev.IdempotencyKey != "" {
			_, alreadyProcessed = b.processedKeys[ev.IdempotencyKey]
		}
		b.mu.Unlock()

		if alreadyProcessed {
			if err := reader.CommitMessages(ctx, msg); err != nil {
				return applied, failed, fmt.Errorf("commit duplicate kafka message: %w", err)
			}
			b.mu.Lock()
			b.ackEventLocked(ev.EventID)
			b.dedupSkip++
			b.offset = msg.Offset + 1
			b.mu.Unlock()
			continue
		}

		var lastErr error
		for attempt := 1; attempt <= b.cfg.MaxRetries; attempt++ {
			ev.Attempt = attempt
			if err := handler(ctx, ev); err == nil {
				lastErr = nil
				break
			} else {
				lastErr = err
			}
		}

		if lastErr == nil {
			if err := reader.CommitMessages(ctx, msg); err != nil {
				return applied, failed, fmt.Errorf("commit kafka offset: %w", err)
			}
			bucket := ev.TenantID + "|" + ev.DocID
			b.mu.Lock()
			b.ackEventLocked(ev.EventID)
			if ev.Op != model.OpReindex && ev.IdempotencyKey != "" {
				b.processedKeys[ev.IdempotencyKey] = struct{}{}
				if b.docProcessedKeys[bucket] == nil {
					b.docProcessedKeys[bucket] = make(map[string]struct{})
				}
				b.docProcessedKeys[bucket][ev.IdempotencyKey] = struct{}{}
			}
			b.applied++
			b.offset = msg.Offset + 1
			b.mu.Unlock()
			applied++
			continue
		}

		// Unrecoverable handler error -> publish to Kafka DLQ, release dedup keys, commit offset
		dlqRec := model.DLQRecord{
			Event:    ev,
			Reason:   lastErr.Error(),
			FailedAt: time.Now().UTC(),
		}
		dlqErr := b.publishDLQ(ctx, dlqRec, ev.DocID)
		_ = reader.CommitMessages(ctx, msg)

		bucket := ev.TenantID + "|" + ev.DocID
		b.mu.Lock()
		b.ackEventLocked(ev.EventID)
		delete(b.dedupKeys, ev.IdempotencyKey)
		if m := b.docKeys[bucket]; m != nil {
			delete(m, ev.IdempotencyKey)
		}
		delete(b.processedKeys, ev.IdempotencyKey)
		b.offset = msg.Offset + 1
		b.mu.Unlock()
		failed++

		if dlqErr != nil {
			return applied, failed, dlqErr
		}
	}

	return applied, failed, nil
}

func (b *KafkaEventBus) publishDLQ(ctx context.Context, rec model.DLQRecord, key string) error {
	raw, err := json.Marshal(rec)
	if err != nil {
		return fmt.Errorf("marshal dlq record: %w", err)
	}
	writeCtx, cancel := context.WithTimeout(ctx, b.cfg.WriteTimeout)
	defer cancel()

	var writeErr error
	for attempt := 0; attempt < 3; attempt++ {
		writeErr = b.dlqWriter.WriteMessages(writeCtx, kafka.Message{
			Key:   []byte(key),
			Value: raw,
			Time:  rec.FailedAt,
			Headers: []kafka.Header{
				{Key: "dlq_reason", Value: []byte(rec.Reason)},
				{Key: "tenant_id", Value: []byte(rec.Event.TenantID)},
			},
		})
		if writeErr == nil {
			break
		}
		if errors.Is(writeErr, kafka.UnknownTopicOrPartition) || errors.Is(writeErr, kafka.LeaderNotAvailable) {
			time.Sleep(time.Duration(attempt+1) * 200 * time.Millisecond)
			continue
		}
		break
	}

	b.mu.Lock()
	b.dlq = append(b.dlq, rec)
	b.mu.Unlock()

	if writeErr != nil {
		return fmt.Errorf("kafka publish to dlq %s: %w", b.cfg.DLQTopic, writeErr)
	}
	return nil
}

func (b *KafkaEventBus) Offset() int64 {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.offset
}

func (b *KafkaEventBus) DLQ() []model.DLQRecord {
	b.mu.Lock()
	defer b.mu.Unlock()
	out := make([]model.DLQRecord, len(b.dlq))
	copy(out, b.dlq)
	return out
}

func (b *KafkaEventBus) Stats() BusStats {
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

func (b *KafkaEventBus) BackendName() string {
	return "kafka"
}

func (b *KafkaEventBus) BackendInfo() map[string]any {
	brokers := make([]string, len(b.cfg.Brokers))
	copy(brokers, b.cfg.Brokers)
	return map[string]any{
		"backend":        "kafka",
		"status":         "ok",
		"brokers":        brokers,
		"sync_topic":     b.cfg.SyncTopic,
		"dlq_topic":      b.cfg.DLQTopic,
		"consumer_group": b.cfg.GroupID,
		"max_retries":    b.cfg.MaxRetries,
	}
}

// Close releases underlying Kafka writer and reader connections.
func (b *KafkaEventBus) Close() error {
	var errs []error
	b.mu.Lock()
	reader := b.reader
	b.mu.Unlock()
	if reader != nil {
		if err := reader.Close(); err != nil {
			errs = append(errs, err)
		}
	}
	if b.syncWriter != nil {
		if err := b.syncWriter.Close(); err != nil {
			errs = append(errs, err)
		}
	}
	if b.dlqWriter != nil {
		if err := b.dlqWriter.Close(); err != nil {
			errs = append(errs, err)
		}
	}
	return errors.Join(errs...)
}

func getenvOr(key, fallback string) string {
	if v := strings.TrimSpace(os.Getenv(key)); v != "" {
		return v
	}
	return fallback
}
