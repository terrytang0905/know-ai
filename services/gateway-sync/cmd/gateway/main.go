package main

import (
	"context"
	"fmt"
	"log"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"syscall"
	"time"

	"know-ai/gateway-sync/internal/gateway"
	syncengine "know-ai/gateway-sync/internal/sync"
)

func main() {
	addr := getenv("GATEWAY_ADDR", "127.0.0.1:8080")
	engineURL := getenv("ENGINE_BASE_URL", "http://127.0.0.1:8001")
	timeoutMs, err := strconv.Atoi(getenv("ENGINE_TIMEOUT_MS", "5000"))
	if err != nil || timeoutMs <= 0 {
		timeoutMs = 5000
	}

	engineClient := gateway.NewHTTPEngineClient(engineURL, time.Duration(timeoutMs)*time.Millisecond)
	bus := syncengine.NewMemoryEventBus(3)
	state := syncengine.NewIndexState()
	handler := gateway.NewServer(engineClient, bus, state)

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
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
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
