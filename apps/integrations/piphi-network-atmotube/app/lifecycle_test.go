package app

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/KelvinSan/piphi-network-atmotube/atmotube"
)

type unavailableStore struct{ StateStore }

func (unavailableStore) Save(persistedState) error {
	return errors.New("private-store-path: disk full")
}

// A directory sync can fail after rename made the new snapshot visible.
type lateFailureStore struct {
	StateStore
	rejectRollback bool
}

func (s lateFailureStore) Save(state persistedState) error {
	if s.rejectRollback && len(state.Configs) == 2 {
		return errors.New("private-store-path: rollback failed")
	}
	if err := s.StateStore.Save(state); err != nil {
		return err
	}
	if len(state.Configs) == 1 {
		return errors.New("directory sync failed")
	}
	return nil
}

func lifecyclePost(t *testing.T, router http.Handler, path, body string, want int) map[string]any {
	t.Helper()
	w := httptest.NewRecorder()
	router.ServeHTTP(w, authenticatedRequest(http.MethodPost, path, strings.NewReader(body)))
	if w.Code != want || strings.Contains(w.Body.String(), "private-store-path") {
		t.Fatalf("%s: expected %d, got %d %s", path, want, w.Code, w.Body)
	}
	var result map[string]any
	if err := json.Unmarshal(w.Body.Bytes(), &result); err != nil {
		t.Fatal(err)
	}
	return result
}

func TestDeconfigureDurableRetryAndSibling(t *testing.T) {
	opts := Options{StatePath: filepath.Join(t.TempDir(), "state.json"), ExpectedToken: "test-token"}
	restart := func() *App {
		a, err := NewWithSettings(&fakeBLEClient{reading: sampleReading()}, opts)
		if err != nil {
			t.Fatal(err)
		}
		return a
	}
	a := restart()
	r := a.Router()
	lifecyclePost(t, r, "/config", `{"id":"a","address":"11:22:33:AA:BB:CC"}`, 200)
	lifecyclePost(t, r, "/config", `{"id":"b","address":"11:22:33:AA:BB:DD"}`, 200)
	canceled := map[string]int{}
	for _, id := range []string{"a", "b"} {
		a.pollers[id] = func() { canceled[id]++ }
	}
	store := a.store
	a.store = unavailableStore{store}
	const body = `{"config_id":"a","config":{"id":"a","config_id":"a","container_id":"worker","integration_id":"piphi-network-atmotube-pro"}}`
	failure := lifecyclePost(t, r, "/deconfigure", body, 500)
	if failure["ok"] == true || failure["error"] == nil || len(canceled) != 0 ||
		len(a.registry.RecentEvents()) != 2 || len(a.registry.StateSnapshots()) != 2 ||
		len(a.status) != 2 || len(a.pollers) != 2 || len(a.registry.IDs()) != 2 || len(restart().registry.IDs()) != 2 {
		t.Fatal("failed save acknowledged removal or changed active or durable state")
	}
	a.store = lateFailureStore{StateStore: store}
	lifecyclePost(t, r, "/deconfigure", body, 500)
	if len(restart().registry.IDs()) != 2 || len(canceled) != 0 {
		t.Fatal("late save failure lost the prior configuration")
	}
	a.store = lateFailureStore{StateStore: store, rejectRollback: true}
	uncertain := lifecyclePost(t, r, "/deconfigure", body, 500)
	message, _ := uncertain["error"].(string)
	if uncertain["ok"] != false || uncertain["removed"] != nil || !strings.Contains(message, "rollback") ||
		len(a.registry.IDs()) != 2 || len(canceled) != 0 || len(restart().registry.IDs()) != 1 {
		t.Fatal("failed rollback must report uncertainty while retaining the active registrations")
	}
	a.store = store
	result := lifecyclePost(t, r, "/deconfigure", body, 200)
	if result["removed"] != true || result["config_id"] != "a" {
		t.Fatalf("retry: %v", result)
	}
	a.store = unavailableStore{store}
	if lifecyclePost(t, r, "/deconfigure", body, 200)["removed"] != false {
		t.Fatal("repeat removal must report absence")
	}
	if canceled["a"] != 1 || canceled["b"] != 0 || a.pollers["b"] == nil ||
		len(a.pollers) != 1 || len(a.status) != 1 || len(a.registry.StateSnapshots()) != 1 ||
		len(a.registry.RecentEvents()) != 3 {
		t.Fatal("expected exactly one removal with sibling still running")
	}
	for _, current := range []*App{a, restart()} {
		if ids := current.registry.IDs(); len(ids) != 1 || ids[0] != "b" {
			t.Fatalf("expected only sibling, got %v", ids)
		}
	}
}

func TestCoreConfigEnvelope(t *testing.T) {
	a := NewWithOptions(&fakeBLEClient{reading: sampleReading()}, false)
	r := a.Router()
	const body = `{"config_id":"a","config":{"id":"a","config_id":"a","container_id":"worker","integration_id":"piphi-network-atmotube-pro","address":"11:22:33:AA:BB:CC","alias":"Room"}}`
	for _, path := range []string{"/config", "/deconfigure"} {
		w := httptest.NewRecorder()
		r.ServeHTTP(w, httptest.NewRequest(http.MethodPost, path, strings.NewReader(body)))
		if w.Code != http.StatusUnauthorized {
			t.Fatalf("%s accepted missing credentials: %d", path, w.Code)
		}
	}
	lifecyclePost(t, r, "/config", body, 200)
	if e, ok := a.registry.Get("a"); !ok || e.ContainerID != "worker" || e.Alias != "Room" || e.IntegrationID != integrationID {
		t.Fatal("nested config was not applied under Core ID")
	}
	for _, path := range []string{"/config", "/deconfigure"} {
		for _, invalid := range []string{
			`{}`, `{"config_id":" "}`, `{"config_id":null,"config":{"id":"a"}}`,
			`{"config_id":"a","config":{"id":""}}`,
			`{"config_id":"a","config":{"id":"b","config_id":"a"}}`,
			`{"config_id":"a","config":{"id":"a","config_id":"b"}}`,
			`{"config_id":"b","config_id":"a"}`,
			`{"config_id":"a","container_id":"other","config":{"container_id":"worker"}}`,
			`{"config_id":"a","integration_id":"other","config":{"integration_id":"piphi-network-atmotube-pro"}}`,
			`{"id":"b","config_id":"a","address":"11:22:33:AA:BB:DD"}`,
		} {
			lifecyclePost(t, r, path, invalid, 400)
		}
	}
	if len(a.registry.RecentEvents()) != 1 {
		t.Fatal("invalid requests changed config")
	}
	if lifecyclePost(t, r, "/deconfigure", `{"config_id":" a "}`, 200)["removed"] != true {
		t.Fatal("expected normalized ID to remove config")
	}
}

type pendingRead struct {
	fakeBLEClient
	started chan struct{}
	release chan struct{}
	calls   atomic.Int32
}

func (p *pendingRead) ReadSnapshot(string) (atmotube.Reading, error) {
	// The first three reads are outstanding when the replacement is applied.
	switch p.calls.Add(1) {
	case 1, 2, 3:
		p.started <- struct{}{}
	case 4:
		return sampleReading(), nil
	}
	<-p.release
	late := sampleReading()
	late.VOCPPB = 999
	return late, p.readErr
}

type telemetryProbe struct{ calls atomic.Int32 }

func (p *telemetryProbe) RoundTrip(*http.Request) (*http.Response, error) {
	p.calls.Add(1)
	return nil, errors.New("unexpected telemetry")
}

type delayedTelemetry struct {
	started chan struct{}
	release chan struct{}
	calls   atomic.Int32
}

func (d *delayedTelemetry) RoundTrip(*http.Request) (*http.Response, error) {
	if d.calls.Add(1) == 1 {
		close(d.started)
		<-d.release
	}
	return nil, errors.New("delayed delivery failure")
}

func TestDelayedTelemetryRegistrationFence(t *testing.T) {
	a := NewWithOptions(&fakeBLEClient{reading: sampleReading()}, false)
	d := &delayedTelemetry{started: make(chan struct{}), release: make(chan struct{})}
	release := sync.OnceFunc(func() { close(d.release) })
	defer release()
	a.runtime.ProcessState.BindCoreHTTPClient(&http.Client{Transport: d})
	r := a.Router()
	const config = `{"id":"a","container_id":"worker","address":"11:22:33:AA:BB:CC"}`
	lifecyclePost(t, r, "/config", config, 200)
	old, _ := a.registry.Get("a")
	a.queueTelemetry(old, sampleReading())
	select {
	case <-d.started:
	case <-time.After(2 * time.Second):
		t.Fatal("delivery never started")
	}
	lifecyclePost(t, r, "/deconfigure", `{"config_id":"a"}`, 200)
	lifecyclePost(t, r, "/config", config, 200)
	before := len(a.registry.RecentEvents())
	// Simulate a second task for the old registration reaching dispatch late.
	a.queueTelemetry(old, sampleReading())
	release()
	a.runtime.ProcessState.WaitPendingTasks()
	if d.calls.Load() != 1 || len(a.registry.RecentEvents()) != before {
		t.Fatalf("obsolete delivery: %d sends, %d extra events", d.calls.Load(), len(a.registry.RecentEvents())-before)
	}
	current, _ := a.registry.Get("a")
	a.queueTelemetry(current, sampleReading())
	a.runtime.ProcessState.WaitPendingTasks()
	events := a.registry.RecentEvents()
	if d.calls.Load() != 2 || len(events) != before+1 || events[before]["event_type"] != "atmotube.telemetry.error" {
		t.Fatal("current registration lost its delivery failure")
	}
}

func TestDeconfigureWhileReadsPending(t *testing.T) {
	t.Run("removed", func(t *testing.T) { checkPendingReads(t, false, nil) })
	t.Run("replaced_late_success", func(t *testing.T) { checkPendingReads(t, true, nil) })
	t.Run("replaced_late_failure", func(t *testing.T) { checkPendingReads(t, true, errors.New("old read failed")) })
}

func checkPendingReads(t *testing.T, replace bool, readErr error) {
	a := NewWithOptions(&fakeBLEClient{reading: sampleReading()}, false)
	probe := &telemetryProbe{}
	a.runtime.ProcessState.BindCoreHTTPClient(&http.Client{Transport: probe})
	r := a.Router()
	const config = `{"id":"a","container_id":"worker","address":"11:22:33:AA:BB:CC"}`
	lifecyclePost(t, r, "/config", config, 200)
	entry, _ := a.registry.Get("a")
	ble := &pendingRead{started: make(chan struct{}, 3), release: make(chan struct{})}
	ble.readErr = readErr
	a.ble = ble
	release := sync.OnceFunc(func() { close(ble.release) })
	defer release()
	done := make(chan struct{}, 3)
	go func() {
		a.pollOnce(entry)
		done <- struct{}{}
	}()
	go func() {
		if err := a.refreshAllState(context.Background()); err != nil {
			t.Error(err)
		}
		done <- struct{}{}
	}()
	w := httptest.NewRecorder()
	go func() {
		r.ServeHTTP(w, authenticatedRequest(http.MethodPost, "/command", strings.NewReader(`{"command":"refresh","args":{"config_id":"a"}}`)))
		done <- struct{}{}
	}()
	wait := func(ch <-chan struct{}) {
		t.Helper()
		for range 3 {
			select {
			case <-ch:
			case <-time.After(2 * time.Second):
				t.Fatal("read stalled")
			}
		}
	}
	wait(ble.started)
	lifecyclePost(t, r, "/deconfigure", `{"config_id":"a"}`, 200)
	if replace {
		lifecyclePost(t, r, "/config", config, 200)
	}
	before := a.status["a"]
	events := len(a.registry.RecentEvents())
	release()
	wait(done)
	a.runtime.ProcessState.WaitPendingTasks()
	if w.Code != http.StatusConflict || probe.calls.Load() != 0 || len(a.registry.RecentEvents()) != events {
		t.Errorf("stale command status %d, telemetry attempts %d, new events %d", w.Code, probe.calls.Load(), len(a.registry.RecentEvents())-events)
	}
	if replace {
		current, ok := a.registry.Get("a")
		if !ok || current.LatestState != sampleReading() || a.registry.StateSnapshots()["a"].State != sampleReading() || a.status["a"] != before {
			t.Fatal("late result modified replacement state or status")
		}
	} else if len(a.registry.IDs()) != 0 || len(a.registry.StateSnapshots()) != 0 || len(a.status) != 0 {
		t.Fatal("late reading survived deconfiguration")
	}
}

func TestCoreSyncRejectsAmbiguousSnapshot(t *testing.T) {
	a := NewWithOptions(&fakeBLEClient{reading: sampleReading()}, false)
	r := a.Router()
	lifecyclePost(t, r, "/config", `{"config_id":"a","address":"11:22:33:AA:BB:CC"}`, 200)
	for _, body := range []string{
		`{}`, `{"configs":null}`,
		`{"configs":[{"id":"a","config_id":"b","address":"11:22:33:AA:BB:DD"}]}`,
		`{"configs":[{"config_id":"","address":"11:22:33:AA:BB:DD"}]}`,
	} {
		lifecyclePost(t, r, "/configs/sync", body, 400)
	}
	if _, ok := a.registry.Get("a"); !ok {
		t.Fatal("invalid snapshot replaced active config")
	}
	lifecyclePost(t, r, "/config/sync", `{"configs":[{"config_id":"b","config":{"id":"b","address":"11:22:33:AA:BB:DD"}}]}`, 200)
	if _, ok := a.registry.Get("b"); !ok {
		t.Fatal("snapshot ignored nested config")
	}
}
