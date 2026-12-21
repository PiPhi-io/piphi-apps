package app

import (
	"path/filepath"
	"testing"

	"github.com/KelvinSan/piphi-network-atmotube/atmotube"
)

func TestProductionRejectsLegacySimulation(t *testing.T) {
	t.Setenv("PIPHI_ATMOTUBE_STATE_PATH", filepath.Join(t.TempDir(), "state.json"))
	for _, value := range []string{"1", " true ", "TrUe", " 1 ", "yes", "unexpected"} {
		t.Setenv("PIPHI_ATMOTUBE_SIMULATION", value)
		if application, err := New(); application != nil || err == nil {
			t.Errorf("simulation %q must prevent startup", value)
		}
	}
}

func TestProductionUsesRealClient(t *testing.T) {
	// Empty state prevents polling; constructing the client does not enable BLE.
	t.Setenv("PIPHI_ATMOTUBE_STATE_PATH", filepath.Join(t.TempDir(), "state.json"))
	for _, value := range []string{"", "0", "false"} {
		t.Setenv("PIPHI_ATMOTUBE_SIMULATION", value)
		application, err := New()
		if err != nil {
			t.Fatal(err)
		}
		if _, ok := application.ble.(*atmotube.Client); !ok || !application.enablePolling {
			t.Fatalf("expected polling with a real client, got %T", application.ble)
		}
	}
}
