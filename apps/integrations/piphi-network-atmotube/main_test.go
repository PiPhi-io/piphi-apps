package main

import (
	"net"
	"net/http"
	"os"
	"path/filepath"
	"testing"

	"github.com/KelvinSan/piphi-network-atmotube/app"
)

func TestManagedHealth(t *testing.T) {
	application, err := app.NewWithSettings(NewFakeClient(nil), app.Options{
		StatePath: filepath.Join(t.TempDir(), "state.json"),
	})
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("PIPHI_RUNTIME_MODE", "managed")
	t.Setenv("PIPHI_RUNTIME_NETWORK_MODE", "host")
	reservation, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	address := reservation.Addr().String()
	_, port, err := net.SplitHostPort(address)
	reservation.Close()
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("PORT", port)
	got, err := runtimeAddress()
	if err != nil || got != address {
		t.Fatalf("expected %s, got %s (%v)", address, got, err)
	}
	listener, err := net.Listen("tcp", got)
	if err != nil {
		t.Fatal(err)
	}
	server := &http.Server{Handler: application.Router()}
	defer server.Close()
	go server.Serve(listener)
	if err := checkHealth(port); err != nil {
		t.Fatal(err)
	}
}

func TestBridgeAndManual(t *testing.T) {
	t.Setenv("PORT", "34015")
	t.Setenv("PIPHI_RUNTIME_MODE", "managed")
	t.Setenv("PIPHI_RUNTIME_NETWORK_MODE", "bridge")
	if address, err := runtimeAddress(); err != nil || address != ":34015" {
		t.Fatalf("bridge: %q, %v", address, err)
	}
	t.Setenv("PIPHI_RUNTIME_MODE", "manual")
	t.Setenv("PIPHI_RUNTIME_NETWORK_MODE", "host")
	if address, err := runtimeAddress(); err != nil || address != ":34015" {
		t.Fatalf("manual: %q, %v", address, err)
	}
	for _, bad := range []string{"0", "65536", "abc"} {
		t.Setenv("PORT", bad)
		if _, err := runtimeAddress(); err == nil {
			t.Fatalf("accepted invalid PORT %q", bad)
		}
	}
}

func TestFailedRestoreFailsHealthCheck(t *testing.T) {
	path := filepath.Join(t.TempDir(), "state.json")
	if err := os.WriteFile(path, []byte("corrupt-state"), 0o600); err != nil {
		t.Fatal(err)
	}
	application, err := app.NewWithSettings(NewFakeClient(nil), app.Options{StatePath: path})
	if err == nil || application == nil {
		t.Fatal("expected degraded application after failed restore")
	}
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	server := &http.Server{Handler: application.Router()}
	defer server.Close()
	go server.Serve(listener)
	_, port, err := net.SplitHostPort(listener.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	if err := checkHealth(port); err == nil || err.Error() != "health returned 503 Service Unavailable" {
		t.Fatalf("failed restore must fail the container health check with HTTP 503: %v", err)
	}
	if data, err := os.ReadFile(path); err != nil || string(data) != "corrupt-state" {
		t.Fatal("failed restore must preserve the original state")
	}
}
