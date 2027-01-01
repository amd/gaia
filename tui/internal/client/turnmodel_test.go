package client

import (
	"context"
	"errors"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func finalStream(w http.ResponseWriter, flush func(), _ queryRequest) {
	frame(w, `{"type":"final","answer":"ok"}`)
	flush()
}

// On the daemon relay a model switch is the `model` the next turn carries; the
// sidecar moves the retained session onto it.
func TestSetTurnModelIsWhatTheNextTurnCarries(t *testing.T) {
	f := newFakeRelay(t)
	f.contractVersion = "2.15"
	f.stream = finalStream
	c := f.clientFor(t, "gaia")

	if err := c.CheckModelSwitch(context.Background()); err != nil {
		t.Fatalf("a 2.15 flagship refused a model switch: %v", err)
	}
	c.SetTurnModel("Qwen3-4B-GGUF")
	ch, err := c.Send(context.Background(), "hi")
	if err != nil {
		t.Fatal(err)
	}
	collect(t, ch)
	if got := f.lastQuery().Model; got != "Qwen3-4B-GGUF" {
		t.Fatalf("the turn was sent with model %q, want the switched one", got)
	}
}

// A switch the agent cannot make is a 409 that is not a busy session; the chat
// needs to tell the two apart to put the old model back.
func TestARefusedSwitchIsNotReportedAsABusySession(t *testing.T) {
	f := newFakeRelay(t)
	f.contractVersion = "2.15"
	f.queryStatus = http.StatusConflict
	// Verbatim shape of server.py's refusal.
	f.queryBody = `{"detail":"could not switch session s1 to 'Qwen3-4B-GGUF': model failed ` +
		`to load. The session is still running Gemma-4-E4B-it-GGUF."}`
	c := f.clientFor(t, "gaia")
	c.SetTurnModel("Qwen3-4B-GGUF")

	_, err := c.Send(context.Background(), "hi")
	var refused *ModelSwitchRefusedError
	if !errors.As(err, &refused) || refused.Model != "Qwen3-4B-GGUF" {
		t.Fatalf("Send = %v, want a ModelSwitchRefusedError for the turn's model", err)
	}
	if strings.Contains(err.Error(), "still finishing the previous turn") {
		t.Errorf("a refused switch was described as a busy session: %v", err)
	}
}

func TestAFlagshipBelowTheSwitchContractIsRefusedWithTheFix(t *testing.T) {
	f := newFakeRelay(t)
	f.contractVersion = "2.13"
	c := f.clientFor(t, "gaia")

	err := c.CheckModelSwitch(context.Background())
	if err == nil {
		t.Fatal("a 2.13 flagship, which keeps a session on its first model, was offered a switch")
	}
	for _, want := range []string{"2.13", "2.14", "gaia init"} {
		if !strings.Contains(err.Error(), want) {
			t.Errorf("the refusal does not name %q: %v", want, err)
		}
	}
}

// Every sidecar numbers its own contract: another sidecar at 2.15+ still has no model switch.
func TestOnlyTheFlagshipSwitchesModels(t *testing.T) {
	f := newFakeRelay(t)
	f.contractVersion = "2.15"
	if err := f.clientFor(t, "notes").CheckModelSwitch(context.Background()); err == nil {
		t.Fatal("another agent was offered a model switch")
	}
}

func TestAPeerWithNoVersionRouteIsNotOfferedTheSwitch(t *testing.T) {
	f := newFakeRelay(t)
	f.contractVersion = "" // no /version route: old enough to predate every contract
	if err := f.clientFor(t, "gaia").CheckModelSwitch(context.Background()); err == nil {
		t.Fatal("a peer with no /version route was offered a switch")
	}
}

func TestSamplingRelayReadsEachTurnAndChecksCapabilities(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	t.Setenv("GAIA_CONFIG_FILE", path)
	save := func(body string) {
		t.Helper()
		if err := os.WriteFile(path, []byte(body), 0600); err != nil {
			t.Fatal(err)
		}
	}
	save(`{"chat_sampling":{"user.Qwen":{"temperature":0,"top_p":0.9,"top_k":12,"min_p":0,"repeat_penalty":1.1,"reasoning_effort":"medium"}}}`)
	old := newFakeRelay(t)
	old.stream = finalStream
	older := old.clientFor(t, "gaia")
	older.SetTurnModel("qwen")
	if _, err := older.Send(context.Background(), "hi"); err == nil || !strings.Contains(err.Error(), "/sampling reset") {
		t.Fatalf("old peer: %v", err)
	}

	f := newFakeRelay(t)
	f.versionBody = `{"apiVersion":"2.28","capabilities":{"sampling":true,"reasoning_effort":true}}`
	f.stream = finalStream
	c := f.clientFor(t, "gaia")
	send := func(id string) queryRequest {
		t.Helper()
		c.SetTurnModel(id)
		ch, err := c.Send(context.Background(), "hi")
		if err != nil {
			t.Fatal(err)
		}
		collect(t, ch)
		return f.lastQuery()
	}
	if q := send("qwen"); q.Effort != "medium" || len(q.Sampling) != 5 || q.Sampling["temperature"] != 0.0 || q.Sampling["top_k"] != 12.0 {
		t.Fatalf("wrong relay body: %+v", q)
	}
	if q := send("other"); q.Effort != "" || q.Sampling != nil {
		t.Fatalf("leaked to second model: %+v", q)
	}
	save(`{"chat_sampling":{"qwen":{"enable_thinking":false}}}`)
	if q := send("qwen"); q.Effort != "" || q.Sampling["enable_thinking"] != false {
		t.Fatalf("switch dropped: %+v", q)
	}
	save(`{"thinking_levels":{"qwen":"high"}}`)
	if q := send("qwen"); q.Effort != "" || q.Sampling != nil {
		t.Fatalf("relay bypassed native validation of a legacy level: %+v", q)
	}
	save(`{}`)
	if q := send("qwen"); q.Effort != "" || q.Sampling != nil {
		t.Fatalf("reset dropped: %+v", q)
	}
}

func TestSamplingDoesNotGuessAnUnspecifiedRelayModel(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	t.Setenv("GAIA_CONFIG_FILE", path)
	if err := os.WriteFile(path, []byte(`{"default_model":"B","last_model":"A","chat_sampling":{"A":{"temperature":1},"B":{"temperature":0}}}`), 0600); err != nil {
		t.Fatal(err)
	}
	f := newFakeRelay(t)
	f.versionBody = `{"apiVersion":"2.28","capabilities":{"sampling":true,"reasoning_effort":true}}`
	f.stream = finalStream
	c := f.clientFor(t, "gaia")
	ch, err := c.Send(context.Background(), "hi")
	if err != nil {
		t.Fatal(err)
	}
	collect(t, ch)
	if q := f.lastQuery(); q.Model != "" || q.Sampling != nil || q.Effort != "" {
		t.Fatalf("guessed settings for unspecified model: %+v", q)
	}
}
