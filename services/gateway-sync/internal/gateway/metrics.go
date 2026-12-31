package gateway

import (
	"math"
	"sort"
	"sync"

	"know-ai/gateway-sync/internal/model"
	syncengine "know-ai/gateway-sync/internal/sync"
)

const maxLatencySamples = 4096

// MetricsTracker tracks thread-safe query counters and rolling P50/P95 latencies.
type MetricsTracker struct {
	mu               sync.Mutex
	totalQueries     int64
	errorQueries     int64
	abstainedQueries int64
	samples          []float64
	nextIdx          int
	full             bool
}

func NewMetricsTracker() *MetricsTracker {
	return &MetricsTracker{
		samples: make([]float64, 0, 256),
	}
}

func (m *MetricsTracker) RecordQuery(latencyMs float64, abstained bool, isErr bool) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.totalQueries++
	if isErr {
		m.errorQueries++
	}
	if abstained {
		m.abstainedQueries++
	}
	if len(m.samples) < maxLatencySamples {
		m.samples = append(m.samples, latencyMs)
	} else {
		m.samples[m.nextIdx] = latencyMs
		m.nextIdx = (m.nextIdx + 1) % maxLatencySamples
		m.full = true
	}
}

func (m *MetricsTracker) Snapshot(bus syncengine.EventBus) model.MetricsSnapshot {
	m.mu.Lock()
	copied := make([]float64, len(m.samples))
	copy(copied, m.samples)
	snap := model.MetricsSnapshot{
		TotalQueries:     m.totalQueries,
		ErrorQueries:     m.errorQueries,
		AbstainedQueries: m.abstainedQueries,
	}
	m.mu.Unlock()

	snap.P50LatencyMs = round3(nearestRankPercentile(copied, 50))
	snap.P95LatencyMs = round3(nearestRankPercentile(copied, 95))

	if bus != nil {
		bs := bus.Stats()
		snap.SyncEventsPublished = bs.Published
		snap.SyncEventsApplied = bs.Applied
		snap.SyncDedupSkipped = bs.DedupSkipped
		snap.ConsumerOffset = bs.ConsumerOffset
		snap.DLQSize = bs.DLQSize
		backendName, backendInfo := syncengine.BackendInfoOf(bus)
		snap.EventBusBackend = backendName
		snap.Backends = map[string]any{
			"event_bus": backendInfo,
		}
	} else {
		snap.EventBusBackend = "memory"
	}
	return snap
}

func nearestRankPercentile(values []float64, p float64) float64 {
	if len(values) == 0 {
		return 0
	}
	sort.Float64s(values)
	idx := int(math.Ceil((p/100.0)*float64(len(values)))) - 1
	if idx < 0 {
		idx = 0
	}
	if idx >= len(values) {
		idx = len(values) - 1
	}
	return values[idx]
}

func round3(v float64) float64 {
	return math.Round(v*1000) / 1000
}
