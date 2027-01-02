package main

import (
	"context"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"

	"know-ai/gateway-sync/internal/gateway"
	"know-ai/gateway-sync/internal/model"
	syncengine "know-ai/gateway-sync/internal/sync"
)

func runHealthcheck(addr string) int {
	targetURL := os.Getenv("GATEWAY_HEALTHCHECK_URL")
	if targetURL == "" {
		port := "8080"
		if _, p, err := net.SplitHostPort(addr); err == nil && p != "" {
			port = p
		} else if strings.HasPrefix(addr, ":") && len(addr) > 1 {
			port = addr[1:]
		}
		targetURL = fmt.Sprintf("http://127.0.0.1:%s/readyz", port)
	}
	client := &http.Client{Timeout: 3 * time.Second}
	resp, err := client.Get(targetURL)
	if err != nil {
		fmt.Fprintf(os.Stderr, "healthcheck failed: %v\n", err)
		return 1
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		fmt.Fprintf(os.Stderr, "healthcheck returned HTTP %d\n", resp.StatusCode)
		return 1
	}
	return 0
}

func main() {
	healthcheck := flag.Bool("healthcheck", false, "probe local /readyz endpoint and exit 0 if ready")
	flag.Parse()

	addr := getenv("GATEWAY_ADDR", "127.0.0.1:8080")
	if *healthcheck {
		os.Exit(runHealthcheck(addr))
	}

	engineURL := getenv("ENGINE_BASE_URL", "http://127.0.0.1:8001")
	timeoutMs, err := strconv.Atoi(getenv("ENGINE_TIMEOUT_MS", "22000"))
	if err != nil || timeoutMs <= 0 {
		timeoutMs = 22000
	}

	authCfg, err := gateway.LoadAuthConfigFromEnv()
	if err != nil {
		log.Fatalf("load auth config: %v", err)
	}

	engineClient := gateway.NewHTTPEngineClient(engineURL, time.Duration(timeoutMs)*time.Millisecond)
	engineClient.SetInternalToken(os.Getenv("INTERNAL_AUTH_TOKEN"))
	bus, backendMode, err := syncengine.NewEventBusFromEnv()
	if err != nil {
		log.Fatalf("initialize event bus (%s): %v", backendMode, err)
	}
	if closer, ok := bus.(io.Closer); ok {
		defer func() {
			_ = closer.Close()
		}()
	}
	if kb, ok := bus.(*syncengine.KafkaEventBus); ok {
		initCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		if err := kb.EnsureTopics(initCtx); err != nil {
			log.Printf("kafka topic ensure warning (will rely on broker auto-create): %v", err)
		}
		cancel()
	}

	state := syncengine.NewIndexState()
	hydCtx, hydCancel := context.WithTimeout(context.Background(), 15*time.Second)
	seeded, hydErr := syncengine.HydrateIndexState(
		hydCtx,
		state,
		func(ctx context.Context) ([]model.IndexedDocumentSummary, error) {
			return engineClient.ListDocuments(ctx, "")
		},
		6,
		500*time.Millisecond,
	)
	hydCancel()
	if hydErr != nil {
		log.Printf("startup IndexState hydration warning (will start empty): %v", hydErr)
	} else {
		log.Printf("startup IndexState hydration seeded %d persisted documents", seeded)
	}

	handler := gateway.NewServerWithAuth(engineClient, bus, state, authCfg)
	handler.SetAllowedOrigins(gateway.ParseAllowedOrigins(os.Getenv("CORS_ALLOWED_ORIGINS")))
	if connStateFile := strings.TrimSpace(os.Getenv("CONNECTOR_STATE_FILE")); connStateFile != "" {
		if err := handler.ConfigureConnectorStore(connStateFile); err != nil {
			log.Fatalf("initialize connector state store (%s): %v", connStateFile, err)
		}
		log.Printf("connector state persistence enabled: %s", connStateFile)
	}
	schedCtx, schedCancel := context.WithCancel(context.Background())
	defer schedCancel()
	if !strings.EqualFold(strings.TrimSpace(os.Getenv("CONNECTOR_SCHEDULER_ENABLED")), "false") {
		handler.ConnectorManager().StartScheduler(schedCtx, 5*time.Second)
	}
	defer handler.ConnectorManager().StopScheduler()

	ln, err := net.Listen("tcp", addr)
	if err != nil {
		log.Fatalf("listen %s: %v", addr, err)
	}

	httpServer := &http.Server{
		Handler:           handler,
		ReadHeaderTimeout: 5 * time.Second,
	}

	fmt.Printf("KNOW_AI_GATEWAY_READY http://%s\n", ln.Addr().String())

	errCh := make(chan error, 1)
	go func() {
		if err := httpServer.Serve(ln); err != nil && err != http.ErrServerClosed {
			errCh <- err
		}
	}()

	sigCh := make(chan os.Signal, 1)
	signal.Notify(sigCh, syscall.SIGINT, syscall.SIGTERM)

	select {
	case sig := <-sigCh:
		log.Printf("received signal %s, shutting down", sig)
		schedCancel()
		handler.ConnectorManager().StopScheduler()
		ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
		defer cancel()
		_ = httpServer.Shutdown(ctx)
	case serveErr := <-errCh:
		log.Fatalf("gateway server error: %v", serveErr)
	}
}

func getenv(key, fallback string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return fallback
}
