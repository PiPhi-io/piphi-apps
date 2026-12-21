package app

import (
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/KelvinSan/piphi-network-atmotube/atmotube"
	runtimekit "github.com/PiPhi-io/piphi-runtime-kit-go"
)

type refreshPeer struct {
	fakeBLEClient
	read func(string) (atmotube.Reading, error)
}

func (p *refreshPeer) ReadSnapshot(address string) (atmotube.Reading, error) {
	return p.read(address)
}

type refreshMetrics struct {
	mu   sync.Mutex
	sent []runtimekit.TelemetryPayload
}

func (m *refreshMetrics) RoundTrip(req *http.Request) (*http.Response, error) {
	defer req.Body.Close()
	var payload runtimekit.TelemetryPayload
	if err := json.NewDecoder(req.Body).Decode(&payload); err != nil {
		return nil, err
	}
	m.mu.Lock()
	m.sent = append(m.sent, payload)
	m.mu.Unlock()
	return &http.Response{StatusCode: 204, Body: http.NoBody}, nil
}

func refreshFixture(t *testing.T) (*App, http.Handler, *refreshMetrics) {
	t.Helper()
	a := NewWithOptions(&fakeBLEClient{reading: sampleReading()}, false)
	m := &refreshMetrics{}
	a.runtime.ProcessState.BindCoreHTTPClient(&http.Client{Transport: m})
	r := a.Router()
	lifecyclePost(t, r, "/config", `{"id":"a","container_id":"worker","address":"11:22:33:AA:BB:CC"}`, 200)
	return a, r, m
}

const refreshCommand = `{"command":"refresh","args":{"config_id":"a"}}`

func TestRefreshHealth(t *testing.T) {
	for _, route := range []string{"command", "state"} {
		t.Run(route, func(t *testing.T) {
			a, r, metrics := refreshFixture(t)
			initial := a.status["a"].LastSuccess
			next := sampleReading()
			next.SampledAt, next.VOCPPB = "2026-04-06T20:00:01Z", 121
			attempts := 0
			a.ble = &refreshPeer{read: func(string) (atmotube.Reading, error) {
				attempts++
				if attempts <= 8 || attempts == 10 || attempts == 11 {
					return atmotube.Reading{}, errors.New("offline 11:22:33:AA:BB:CC")
				}
				return next, nil
			}}
			for i, wantAttempts := range []int{3, 6, 9, 12} {
				failed := i < 2
				if route == "command" {
					code := 200
					if failed {
						code = 502
					}
					lifecyclePost(t, r, "/command", refreshCommand, code)
				} else {
					w := httptest.NewRecorder()
					r.ServeHTTP(w, authenticatedRequest("GET", "/state?refresh=true&refresh_request_id=test", nil))
					var body struct {
						Refresh runtimekit.StateRefreshReceipt
					}
					wantStatus := "refreshed"
					if failed {
						wantStatus = "failed"
					}
					if w.Code != 200 || json.Unmarshal(w.Body.Bytes(), &body) != nil ||
						body.Refresh.Status != wantStatus || body.Refresh.Performed == failed {
						t.Fatalf("refresh %d: %d %s", i, w.Code, w.Body)
					}
				}
				a.runtime.ProcessState.WaitPendingTasks()
				status := a.status["a"]
				entry, _ := a.registry.Get("a")
				if entry.Metadata["stale"] != (i == 1) {
					t.Errorf("refresh %d: stale metadata %v", i, entry.Metadata)
				}
				want := sampleReading()
				if failed {
					if status.ConsecutiveFailures != i+1 || status.Stale != (i == 1) || status.LastSuccess != initial ||
						status.LastError == "" || strings.Contains(status.LastError, "11:22") {
						t.Errorf("after %d exhausted reads: %+v", i+1, status)
					}
				} else {
					want = next
					if status.ConsecutiveFailures != 0 || status.Stale || status.LastError != "" || !status.LastSuccess.After(initial) {
						t.Errorf("after success: %+v", status)
					}
				}
				if attempts != wantAttempts || entry.LatestState != want || a.registry.StateSnapshots()["a"].State != want ||
					len(metrics.sent) != max(0, i-1) {
					t.Fatalf("refresh %d: attempts=%d latest=%v sends=%d", i, attempts, entry.LatestState, len(metrics.sent))
				}
				if !failed {
					p := metrics.sent[i-2]
					if p.ConfigID != "a" || p.DeviceID != entry.DeviceID || p.ContainerID != "worker" || p.IntegrationID != integrationID ||
						p.Timestamp != next.SampledAt || p.Metrics["voc_ppb"] != float64(121) || len(p.Metrics) != 10 {
						t.Fatalf("telemetry: %+v", p)
					}
				}
			}
			counts := map[any]int{}
			for _, event := range a.registry.RecentEvents() {
				counts[event["event_type"]]++
			}
			if counts["atmotube.connection.stale"] != 1 || counts["atmotube.connection.recovered"] != 1 {
				t.Fatalf("transitions: %v", counts)
			}
		})
	}
}

func TestRefreshRestoredMetadata(t *testing.T) {
	path := filepath.Join(t.TempDir(), "state.json")
	const persisted = `{"schema_version":1,"configs":[{"id":"a","container_id":"worker","address":"11:22:33:AA:BB:CC","poll_interval_seconds":30}]}`
	if err := os.WriteFile(path, []byte(persisted), 0600); err != nil {
		t.Fatal(err)
	}
	peer := &fakeBLEClient{readErr: errors.New("offline")}
	a, err := NewWithSettings(peer, Options{StatePath: path, ExpectedToken: "test-token"})
	if err != nil {
		t.Fatal(err)
	}
	m := &refreshMetrics{}
	a.runtime.ProcessState.BindCoreHTTPClient(&http.Client{Transport: m})
	r := a.Router()
	original, _ := a.registry.Get("a")
	lifecyclePost(t, r, "/command", refreshCommand, 502)
	failed, _ := a.registry.Get("a")
	if failed.Metadata["stale"] != true || !a.status["a"].Stale || a.status["a"].ConsecutiveFailures != 1 {
		t.Fatalf("failed restored read: %v %+v", failed.Metadata, a.status["a"])
	}
	peer.readErr, peer.reading = nil, sampleReading()
	for range 2 {
		lifecyclePost(t, r, "/command", refreshCommand, 200)
	}
	a.runtime.ProcessState.WaitPendingTasks()
	current, _ := a.registry.Get("a")
	events := a.registry.RecentEvents()
	if original.Metadata["stale"] != true || current.Metadata["stale"] != false || current.Metadata["restored"] != true ||
		a.status["a"].Stale || a.status["a"].ConsecutiveFailures != 0 || len(m.sent) != 2 ||
		len(events) != 3 || events[0]["event_type"] != "atmotube.connection.recovered" {
		t.Fatalf("restored metadata %v status %+v events %v", current.Metadata, a.status["a"], events)
	}
}

func TestRefreshSupersededStateReceipt(t *testing.T) {
	a, r, metrics := refreshFixture(t)
	started, resume := make(chan struct{}), make(chan struct{})
	release := sync.OnceFunc(func() { close(resume) })
	defer release()
	var first sync.Once
	a.ble = &refreshPeer{read: func(string) (atmotube.Reading, error) {
		old := false
		first.Do(func() { old = true; close(started) })
		if old {
			<-resume
			late := sampleReading()
			late.VOCPPB = 999
			return late, nil
		}
		return atmotube.Reading{}, errors.New("offline")
	}}
	w := httptest.NewRecorder()
	done := make(chan struct{})
	go func() {
		r.ServeHTTP(w, authenticatedRequest("GET", "/state?refresh=true&refresh_request_id=old", nil))
		close(done)
	}()
	<-started
	lifecyclePost(t, r, "/command", refreshCommand, 502)
	status := a.status["a"]
	release()
	<-done
	a.runtime.ProcessState.WaitPendingTasks()
	var body struct {
		Refresh runtimekit.StateRefreshReceipt
	}
	entry, _ := a.registry.Get("a")
	if w.Code != 200 || json.Unmarshal(w.Body.Bytes(), &body) != nil || body.Refresh.Performed ||
		body.Refresh.Status != "failed" || body.Refresh.Error == "" || status.ConsecutiveFailures != 1 ||
		a.status["a"] != status || entry.LatestState != sampleReading() || a.registry.StateSnapshots()["a"].State != sampleReading() ||
		len(metrics.sent) != 0 || len(a.registry.RecentEvents()) != 1 {
		t.Fatalf("superseded receipt %+v, health %+v, sends %d", body.Refresh, a.status["a"], len(metrics.sent))
	}
}

func TestRefreshRequiresAuthorization(t *testing.T) {
	a, r, m := refreshFixture(t)
	before := a.status["a"]
	for _, req := range []*http.Request{
		httptest.NewRequest("POST", "/command", strings.NewReader(refreshCommand)),
		httptest.NewRequest("GET", "/state?refresh=true&refresh_request_id=unauthorized", nil),
	} {
		w := httptest.NewRecorder()
		r.ServeHTTP(w, req)
		a.runtime.ProcessState.WaitPendingTasks()
		if w.Code != 401 || a.status["a"] != before || len(m.sent) != 0 {
			t.Fatalf("%s: status %d, health %+v, sends %d", req.URL, w.Code, a.status["a"], len(m.sent))
		}
	}
}

func TestRefreshIndependentSensors(t *testing.T) {
	a, r, metrics := refreshFixture(t)
	lifecyclePost(t, r, "/config", `{"id":"b","container_id":"worker","address":"11:22:33:AA:BB:DD"}`, 200)
	b, _ := a.registry.Get("b")
	started, resume := make(chan struct{}), make(chan struct{})
	release := sync.OnceFunc(func() { close(resume) })
	defer release()
	a.ble = &refreshPeer{read: func(address string) (atmotube.Reading, error) {
		if address != b.Address.Reveal() {
			close(started)
			<-resume
		}
		return sampleReading(), nil
	}}
	w := httptest.NewRecorder()
	done := make(chan struct{})
	go func() {
		r.ServeHTTP(w, authenticatedRequest("POST", "/command", strings.NewReader(refreshCommand)))
		close(done)
	}()
	<-started
	sibling := make(chan struct{})
	go func() {
		a.pollOnce(b)
		a.runtime.ProcessState.WaitPendingTasks()
		close(sibling)
	}()
	select {
	case <-sibling:
		if len(metrics.sent) != 1 || metrics.sent[0].ConfigID != "b" {
			t.Fatalf("sibling telemetry: %v", metrics.sent)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("sibling blocked by pending BLE read")
	}
	release()
	<-done
	a.runtime.ProcessState.WaitPendingTasks()
	if w.Code != 200 || len(metrics.sent) != 2 || metrics.sent[1].ConfigID != "a" {
		t.Fatalf("independent read superseded: %d %v", w.Code, metrics.sent)
	}
}

func TestRefreshLateResult(t *testing.T) {
	for _, scenario := range []string{"old success", "old failure", "new failure"} {
		t.Run(scenario, func(t *testing.T) {
			a, r, metrics := refreshFixture(t)
			entry, _ := a.registry.Get("a")
			started, resume := make(chan struct{}), make(chan struct{})
			release := sync.OnceFunc(func() { close(resume) })
			defer release()
			var first sync.Once
			a.ble = &refreshPeer{read: func(string) (atmotube.Reading, error) {
				old := false
				first.Do(func() { old = true; close(started) })
				if old {
					<-resume
				}
				select {
				case <-resume:
					if scenario == "old failure" {
						return atmotube.Reading{}, errors.New("late")
					}
					return sampleReading(), nil
				default:
					if scenario == "new failure" {
						return atmotube.Reading{}, errors.New("failed")
					}
					newer := sampleReading()
					newer.VOCPPB++
					return newer, nil
				}
			}}
			done := make(chan struct{})
			go func() {
				a.pollOnce(entry)
				close(done)
			}()
			<-started
			code := 200
			if scenario == "new failure" {
				code = 502
			}
			lifecyclePost(t, r, "/command", refreshCommand, code)
			a.runtime.ProcessState.WaitPendingTasks()
			before, status, sends := a.registry.StateSnapshots()["a"], a.status["a"], len(metrics.sent)
			release()
			select {
			case <-done:
			case <-time.After(2 * time.Second):
				t.Fatal("poll stalled")
			}
			a.runtime.ProcessState.WaitPendingTasks()
			current, _ := a.registry.Get("a")
			if current.LatestState != before.State || a.registry.StateSnapshots()["a"] != before || a.status["a"] != status || len(metrics.sent) != sends {
				t.Fatalf("late poll changed state, health or telemetry: %+v sends=%d", a.status["a"], len(metrics.sent))
			}
		})
	}
}
