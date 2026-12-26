package daemon

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/amd/gaia/tui/internal/filelock"
)

// sidecarSecret stands in for the sidecar bearer the daemon returns from
// /ensure. A thin client must never end up holding it.
const sidecarSecret = "SIDECAR-BEARER-MUST-NOT-LEAK"

// fakeDaemon is an httptest server that answers the daemon's control plane,
// paired with an instance.json in an isolated GAIA_DAEMON_HOME.
type fakeDaemon struct {
	t   *testing.T
	srv *httptest.Server
	dir string

	mu           sync.Mutex
	token        string
	reportedPID  int
	service      string
	statusCode   int
	ensureStatus int
	ensureDetail string
	ensureKind   string
	ensureBody   []byte
	authSeen     []string
	paths        []string
}

func newFakeDaemon(t *testing.T) *fakeDaemon {
	t.Helper()

	dir := t.TempDir()
	t.Setenv(EnvHome, dir)

	f := &fakeDaemon{
		t:            t,
		dir:          dir,
		token:        "token-A",
		reportedPID:  os.Getpid(),
		service:      ServiceID,
		statusCode:   http.StatusOK,
		ensureStatus: http.StatusOK,
	}
	f.srv = httptest.NewServer(http.HandlerFunc(f.handle))
	t.Cleanup(f.srv.Close)

	if f.port() == ReservedPort {
		t.Fatalf("test server bound the reserved port %d", ReservedPort)
	}
	return f
}

func (f *fakeDaemon) port() int {
	u, err := url.Parse(f.srv.URL)
	if err != nil {
		f.t.Fatalf("parse server URL: %v", err)
	}
	p, err := strconv.Atoi(u.Port())
	if err != nil {
		f.t.Fatalf("parse server port: %v", err)
	}
	return p
}

func (f *fakeDaemon) handle(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	token := f.token
	f.authSeen = append(f.authSeen, r.Header.Get("Authorization"))
	f.paths = append(f.paths, r.Method+" "+r.URL.Path)
	f.mu.Unlock()

	if r.Header.Get("Authorization") != AuthScheme+" "+token {
		w.WriteHeader(http.StatusUnauthorized)
		_, _ = w.Write([]byte(`{"detail":"invalid or expired client token"}`))
		return
	}

	switch {
	case r.URL.Path == APIPrefix+"/status":
		f.mu.Lock()
		code, service, pid := f.statusCode, f.service, f.reportedPID
		f.mu.Unlock()
		if code != http.StatusOK {
			w.WriteHeader(code)
			return
		}
		writeJSON(w, map[string]any{"service": service, "pid": pid, "api_version": DAEMONAPIVersionForTest})

	case strings.HasSuffix(r.URL.Path, "/ensure"):
		body, err := io.ReadAll(r.Body)
		if err != nil {
			f.t.Fatalf("read ensure request body: %v", err)
		}
		f.mu.Lock()
		code, detail, kind := f.ensureStatus, f.ensureDetail, f.ensureKind
		f.ensureBody = append([]byte(nil), body...)
		f.mu.Unlock()
		if code != http.StatusOK {
			if kind != "" {
				w.Header().Set(ErrorKindHeader, kind)
			}
			w.WriteHeader(code)
			writeJSON(w, map[string]any{"detail": detail})
			return
		}
		// The real daemon's ensure response carries the sidecar bearer; the
		// client must discard it.
		writeJSON(w, map[string]any{"port": 51999, "token": sidecarSecret, "state": "running"})

	default:
		w.WriteHeader(http.StatusNotFound)
		writeJSON(w, map[string]any{"detail": "no route " + r.URL.Path})
	}
}

// DAEMONAPIVersionForTest is what the fake reports in its status body. The client
// reads the contract version from instance.json, not from the probe, so this is
// only cosmetic.
const DAEMONAPIVersionForTest = "1.1"

func writeJSON(w http.ResponseWriter, v any) {
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(v)
}

// writeInstance persists an instance.json into the fake's home directory.
func (f *fakeDaemon) writeInstance(mutate func(*Instance)) *Instance {
	f.t.Helper()

	f.mu.Lock()
	inst := &Instance{
		PID:        os.Getpid(),
		Port:       f.port(),
		Token:      f.token,
		Host:       DefaultHost,
		APIVersion: "1.1",
		Service:    ServiceID,
		StartedAt:  1.0,
	}
	f.mu.Unlock()

	if mutate != nil {
		mutate(inst)
	}
	raw, err := json.MarshalIndent(inst, "", "  ")
	if err != nil {
		f.t.Fatalf("marshal instance: %v", err)
	}
	if err := os.WriteFile(filepath.Join(f.dir, "instance.json"), raw, 0o600); err != nil {
		f.t.Fatalf("write instance.json: %v", err)
	}
	return inst
}

func (f *fakeDaemon) rotateToken(next string) {
	f.mu.Lock()
	f.token = next
	f.mu.Unlock()
	f.writeInstance(func(i *Instance) { i.Token = next })
}

func (f *fakeDaemon) sawPath(want string) bool {
	f.mu.Lock()
	defer f.mu.Unlock()
	for _, p := range f.paths {
		if p == want {
			return true
		}
	}
	return false
}

func (f *fakeDaemon) lastEnsureBody() []byte {
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]byte(nil), f.ensureBody...)
}

// testClient builds a Client with fast timeouts and no real launcher.
func testClient(t *testing.T, mutate func(*Options)) *Client {
	t.Helper()
	// Deferred restarts are remembered per process; start each test clean.
	deferredMu.Lock()
	deferredAt = map[string]time.Time{}
	deferredMu.Unlock()
	opts := Options{
		ProbeTimeout:  2 * time.Second,
		StartTimeout:  3 * time.Second,
		EnsureTimeout: 5 * time.Second,
		StartCommand: func(context.Context) (*exec.Cmd, error) {
			return nil, &StartError{Reason: "no launcher was configured for this test"}
		},
		Logf: func(format string, args ...any) { t.Logf(format, args...) },
	}
	if mutate != nil {
		mutate(&opts)
	}
	return New(opts)
}

// --- trust checks -----------------------------------------------------------

func TestAttachHappyPath(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(nil)

	inst, err := testClient(t, nil).Attach(context.Background())
	if err != nil {
		t.Fatalf("Attach: %v", err)
	}
	if inst.Port != f.port() || inst.Token != "token-A" {
		t.Errorf("unexpected instance: %+v", inst)
	}
}

func TestAttachMissingInstanceFile(t *testing.T) {
	newFakeDaemon(t) // sets GAIA_DAEMON_HOME, writes nothing

	_, err := testClient(t, nil).Attach(context.Background())
	var nr *NotRunningError
	if !asError(err, &nr) {
		t.Fatalf("expected *NotRunningError, got %#v (%v)", err, err)
	}
	if !strings.Contains(err.Error(), "gaia daemon start") {
		t.Errorf("error must name the remedy: %v", err)
	}
}

func TestAttachMalformedInstanceFile(t *testing.T) {
	f := newFakeDaemon(t)
	if err := os.WriteFile(filepath.Join(f.dir, "instance.json"), []byte("{not json"), 0o600); err != nil {
		t.Fatal(err)
	}

	_, err := testClient(t, nil).Attach(context.Background())
	var se *StaleError
	if !asError(err, &se) {
		t.Fatalf("expected *StaleError, got %#v (%v)", err, err)
	}
	if !strings.Contains(err.Error(), "gaia daemon restart") {
		t.Errorf("error must name the remedy: %v", err)
	}
}

func TestAttachDeadPID(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(nil)

	c := testClient(t, func(o *Options) {
		o.PIDAlive = func(int) bool { return false }
	})
	_, err := c.Attach(context.Background())
	var se *StaleError
	if !asError(err, &se) {
		t.Fatalf("expected *StaleError, got %#v (%v)", err, err)
	}
	if !strings.Contains(err.Error(), "not running") {
		t.Errorf("error must say the pid is dead: %v", err)
	}
	// The probe must not even be attempted once the pid is known dead.
	if f.sawPath("GET " + APIPrefix + "/status") {
		t.Error("a dead pid must short-circuit before probing")
	}
}

func TestAttachPIDMismatch(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(nil)
	f.mu.Lock()
	f.reportedPID = os.Getpid() + 100000 // a different process answers the port
	f.mu.Unlock()

	_, err := testClient(t, nil).Attach(context.Background())
	var se *StaleError
	if !asError(err, &se) {
		t.Fatalf("expected *StaleError, got %#v (%v)", err, err)
	}
	if !strings.Contains(err.Error(), "registry records pid") {
		t.Errorf("error must name the pid mismatch: %v", err)
	}
}

func TestAttachWrongService(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(nil)
	f.mu.Lock()
	f.service = "some-other-server"
	f.mu.Unlock()

	_, err := testClient(t, nil).Attach(context.Background())
	var se *StaleError
	if !asError(err, &se) {
		t.Fatalf("expected *StaleError, got %#v (%v)", err, err)
	}
	if !strings.Contains(err.Error(), "took the freed port") {
		t.Errorf("error must explain the recycled port: %v", err)
	}
}

func TestAttachStatusNon200(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(nil)
	f.mu.Lock()
	f.statusCode = http.StatusInternalServerError
	f.mu.Unlock()

	_, err := testClient(t, nil).Attach(context.Background())
	var se *StaleError
	if !asError(err, &se) {
		t.Fatalf("expected *StaleError, got %#v (%v)", err, err)
	}
}

func TestAttachMajorVersionMismatch(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(func(i *Instance) { i.APIVersion = "2.0" })

	_, err := testClient(t, nil).Attach(context.Background())
	var ve *VersionError
	if !asError(err, &ve) {
		t.Fatalf("expected *VersionError, got %#v (%v)", err, err)
	}
	if !strings.Contains(err.Error(), "gaia daemon restart") {
		t.Errorf("error must name the remedy: %v", err)
	}
}

func TestAttachUnparsableVersion(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(func(i *Instance) { i.APIVersion = "nightly" })

	_, err := testClient(t, nil).Attach(context.Background())
	var ve *VersionError
	if !asError(err, &ve) {
		t.Fatalf("expected *VersionError, got %#v (%v)", err, err)
	}
}

func TestEnsureAgentRejectsMinorBelowAgentsFloor(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(func(i *Instance) { i.APIVersion = "1.0" })

	// A pre-#2142 daemon passes the MAJOR gate, so plain Attach succeeds …
	if _, err := testClient(t, nil).Attach(context.Background()); err != nil {
		t.Fatalf("Attach on v1.0 should pass the MAJOR gate: %v", err)
	}
	// … but every agents route would 404, so EnsureAgent must refuse.
	_, err := testClient(t, nil).EnsureAgent(context.Background(), "gaia")
	var ve *VersionError
	if !asError(err, &ve) {
		t.Fatalf("expected *VersionError, got %#v (%v)", err, err)
	}
	if !strings.Contains(err.Error(), "v1.1") {
		t.Errorf("error must name the required floor: %v", err)
	}
	if f.sawPath("POST " + APIPrefix + "/agents/gaia/ensure") {
		t.Error("the ensure call must not be attempted below the agents floor")
	}
}

func TestAttachRejectsReservedPort(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(func(i *Instance) { i.Port = ReservedPort })

	_, err := testClient(t, nil).Attach(context.Background())
	var se *StaleError
	if !asError(err, &se) {
		t.Fatalf("expected *StaleError, got %#v (%v)", err, err)
	}
	if !strings.Contains(err.Error(), strconv.Itoa(ReservedPort)) {
		t.Errorf("error must name the reserved port: %v", err)
	}
}

func TestReadInstanceRejectsIncompleteRecords(t *testing.T) {
	f := newFakeDaemon(t)

	cases := []struct {
		name   string
		mutate func(*Instance)
		want   string
	}{
		{"no pid", func(i *Instance) { i.PID = 0 }, "no usable pid"},
		{"no token", func(i *Instance) { i.Token = "" }, "no client token"},
		{"no api_version", func(i *Instance) { i.APIVersion = "" }, "no api_version"},
		{"foreign service", func(i *Instance) { i.Service = "not-gaia" }, "written by service"},
		{"bad port", func(i *Instance) { i.Port = 70000 }, "invalid port"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			f.writeInstance(tc.mutate)
			_, err := ReadInstance()
			var se *StaleError
			if !asError(err, &se) {
				t.Fatalf("expected *StaleError, got %#v (%v)", err, err)
			}
			if !strings.Contains(err.Error(), tc.want) {
				t.Errorf("error %q must mention %q", err, tc.want)
			}
		})
	}
}

// --- token rotation ---------------------------------------------------------

func TestDoRetriesOnceAfterTokenRotation(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(nil)

	c := testClient(t, nil)
	inst, err := c.Attach(context.Background())
	if err != nil {
		t.Fatalf("Attach: %v", err)
	}

	// The daemon restarted: it now requires token-B and instance.json records
	// token-B, while the caller still holds the token-A instance in memory.
	f.rotateToken("token-B")

	resp, fresh, err := c.Do(context.Background(), inst, Request{
		Method: http.MethodGet,
		Path:   APIPrefix + "/status",
	})
	if err != nil {
		t.Fatalf("Do: %v", err)
	}
	defer resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		t.Fatalf("after the retry, status = %d, want 200", resp.StatusCode)
	}
	if fresh.Token != "token-B" {
		t.Errorf("returned instance still carries the old token")
	}
	f.mu.Lock()
	auths := append([]string(nil), f.authSeen...)
	f.mu.Unlock()
	if !containsAuth(auths, "token-A") || !containsAuth(auths, "token-B") {
		t.Errorf("expected one attempt per token, saw %d requests", len(auths))
	}
}

func TestDoFailsWhenTokenDidNotRotate(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(nil)

	c := testClient(t, nil)
	inst, err := c.Attach(context.Background())
	if err != nil {
		t.Fatalf("Attach: %v", err)
	}
	// The server rejects everything but instance.json still records token-A, so a
	// retry could only 401 again.
	f.mu.Lock()
	f.token = "token-Z"
	f.mu.Unlock()

	_, _, err = c.Do(context.Background(), inst, Request{
		Method: http.MethodGet,
		Path:   APIPrefix + "/status",
	})
	if err == nil {
		t.Fatal("expected an error for an unrotated 401")
	}
	if !strings.Contains(err.Error(), "same token") {
		t.Errorf("error must explain the unrotated token: %v", err)
	}
}

// --- ensure -----------------------------------------------------------------

func TestEnsureAgentNeverReturnsTheSidecarToken(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(nil)
	t.Setenv("GAIA_GAIA_AGENT_MODE", "")

	inst, err := testClient(t, nil).EnsureAgent(context.Background(), "gaia")
	if err != nil {
		t.Fatalf("EnsureAgent: %v", err)
	}
	if inst.Token != "token-A" {
		t.Errorf("client must keep presenting the DAEMON token, got %q", inst.Token)
	}
	if strings.Contains(inst.String(), sidecarSecret) {
		t.Error("the sidecar bearer leaked into the instance")
	}
	if !f.sawPath("POST " + APIPrefix + "/agents/gaia/ensure") {
		t.Error("ensure was never called")
	}
	var body map[string]string
	if err := json.Unmarshal(f.lastEnsureBody(), &body); err != nil {
		t.Fatalf("decode ensure request body: %v", err)
	}
	if _, ok := body["mode"]; ok {
		t.Fatalf("a caller with no mode preference must not request one, got %q", body["mode"])
	}
	if _, ok := body["dev_src_dir"]; ok {
		t.Fatal("a preference-free ensure request must not contain dev_src_dir")
	}
}

// A launch that expresses no preference must not ask for one. The daemon only
// conflicts on an EXPLICIT, differing mode, so sending "user" on everyone's
// behalf 409s against a sidecar someone already started in dev.
func TestEnsureAgentOmitsModeWithoutAPreference(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(nil)
	t.Setenv("GAIA_GAIA_AGENT_MODE", "")

	if _, err := testClient(t, nil).EnsureAgent(context.Background(), "gaia"); err != nil {
		t.Fatalf("EnsureAgent: %v", err)
	}

	if got := strings.TrimSpace(string(f.lastEnsureBody())); got != `{"program":"gaiacpp"}` {
		t.Fatalf("ensure request body = %s, want only the program", got)
	}
	if _, err := testClient(t, nil).EnsureAgent(context.Background(), "word-count"); err != nil {
		t.Fatalf("EnsureAgent: %v", err)
	}
	if got := strings.TrimSpace(string(f.lastEnsureBody())); got != "{}" {
		t.Fatalf("ensure request body for another agent = %s, want {}", got)
	}
}

// Only a launch may replace an old sidecar running another program.
func TestEnsureAgentExpectsTheNativeProgramAndLaunchAsksForIt(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(nil)
	t.Setenv("GAIA_GAIA_AGENT_MODE", "")

	if _, err := testClient(t, nil).LaunchAgent(context.Background(), "gaia"); err != nil {
		t.Fatalf("LaunchAgent: %v", err)
	}
	var body map[string]any
	if err := json.Unmarshal(f.lastEnsureBody(), &body); err != nil {
		t.Fatalf("decode ensure request body: %v", err)
	}
	if body["program"] != "gaiacpp" || body["replace_program"] != true {
		t.Fatalf("launch ensure body = %v, want program gaiacpp with replace_program", body)
	}
}

func TestAProgramConflictSaysWhatRunsAndHowToSwitch(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(nil)
	f.ensureStatus = http.StatusConflict
	f.ensureKind = KindProgramConflict
	f.ensureDetail = "The GAIA agent is running on gaiapy, not gaiacpp"

	_, err := testClient(t, nil).EnsureAgent(context.Background(), "gaia")
	var conflict *ProgramConflictError
	if !errors.As(err, &conflict) {
		t.Fatalf("EnsureAgent error = %v (%T), want *ProgramConflictError", err, err)
	}
	for _, want := range []string{"running on gaiapy", "gaiacpp", "Nothing was sent"} {
		if !strings.Contains(err.Error(), want) {
			t.Errorf("conflict error %q does not say %q", err.Error(), want)
		}
	}
}

// The other half of the contract: an explicit preference is still sent, so a
// user who asked for a mode still gets the daemon's loud conflict.
func TestEnsureAgentSendsAnExplicitUserMode(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(nil)
	t.Setenv("GAIA_GAIA_AGENT_MODE", "user")

	if _, err := testClient(t, nil).EnsureAgent(context.Background(), "gaia"); err != nil {
		t.Fatalf("EnsureAgent: %v", err)
	}

	var body map[string]string
	if err := json.Unmarshal(f.lastEnsureBody(), &body); err != nil {
		t.Fatalf("decode ensure request body: %v", err)
	}
	if body["mode"] != "user" {
		t.Fatalf("ensure request mode = %q, want user", body["mode"])
	}
	if _, ok := body["dev_src_dir"]; ok {
		t.Fatal("user-mode ensure request must not contain dev_src_dir")
	}
}

func TestCallerModeReportsWhetherThePreferenceIsExplicit(t *testing.T) {
	t.Setenv("GAIA_GAIA_AGENT_MODE", "")
	if mode, explicit := CallerMode("gaia"); explicit {
		t.Fatalf("an unset variable is no preference, got %q explicit=%v", mode, explicit)
	}
	t.Setenv("GAIA_GAIA_AGENT_MODE", "dev")
	if mode, explicit := CallerMode("gaia"); !explicit || mode != "dev" {
		t.Fatalf("CallerMode = %q, %v; want dev, true", mode, explicit)
	}
	// An agent with no mode variable at all can never express a preference.
	if mode, explicit := CallerMode("word-count"); explicit {
		t.Fatalf("an agent with no mode switch must report no preference, got %q", mode)
	}
}

func TestEnsureAgentSendsCallerDevCheckout(t *testing.T) {
	t.Setenv("GAIA_GAIA_AGENT_MODE", "dev")
	f := newFakeDaemon(t)
	f.writeInstance(nil)

	if _, err := testClient(t, nil).EnsureAgent(context.Background(), "gaia"); err != nil {
		t.Fatalf("EnsureAgent: %v", err)
	}

	var body map[string]string
	if err := json.Unmarshal(f.lastEnsureBody(), &body); err != nil {
		t.Fatalf("decode ensure request body: %v", err)
	}
	if body["mode"] != "dev" {
		t.Fatalf("ensure request mode = %q, want dev", body["mode"])
	}
	root, err := exec.Command("git", "rev-parse", "--show-toplevel").Output()
	if err != nil {
		t.Fatalf("resolve test checkout root: %v", err)
	}
	want := filepath.Join(
		filepath.Clean(filepath.FromSlash(strings.TrimSpace(string(root)))),
		"hub", "agents", "gaia", "python",
	)
	if body["dev_src_dir"] != want {
		t.Fatalf("ensure request dev_src_dir = %q, want %q", body["dev_src_dir"], want)
	}
}

// chooseHarness stands in for the saved flagship_agent and runs the test from
// a folder outside any git checkout.
func chooseHarness(t *testing.T, harness string) {
	t.Helper()
	prev := SavedFlagshipHarness
	SavedFlagshipHarness = func() (string, error) { return harness, nil }
	t.Cleanup(func() { SavedFlagshipHarness = prev })
	outside := t.TempDir()
	t.Setenv("GIT_CEILING_DIRECTORIES", filepath.Dir(outside))
	t.Chdir(outside)
}

func TestEnsureAgentDevModeNeedsNoCheckoutForGaiacpp(t *testing.T) {
	t.Setenv("GAIA_GAIA_AGENT_MODE", "dev")
	f := newFakeDaemon(t)
	f.writeInstance(nil)
	chooseHarness(t, "gaiacpp")

	if _, err := testClient(t, nil).EnsureAgent(context.Background(), "gaia"); err != nil {
		t.Fatalf("EnsureAgent: %v", err)
	}
	var body map[string]string
	if err := json.Unmarshal(f.lastEnsureBody(), &body); err != nil {
		t.Fatalf("decode ensure request body: %v", err)
	}
	if body["mode"] != "dev" {
		t.Fatalf("ensure request mode = %q, want dev", body["mode"])
	}
	if _, ok := body["dev_src_dir"]; ok {
		t.Fatal("a gaiacpp ensure request must not carry dev_src_dir")
	}
}

func TestEnsureAgentDevModeStillNeedsACheckoutForCustomAgents(t *testing.T) {
	t.Setenv("GAIA_GAIA_AGENT_MODE", "dev")
	f := newFakeDaemon(t)
	f.writeInstance(nil)
	chooseHarness(t, "custom")

	_, err := testClient(t, nil).EnsureAgent(context.Background(), "gaia")
	if err == nil || !strings.Contains(err.Error(), "git checkout root") {
		t.Fatalf("EnsureAgent outside a checkout = %v, want the checkout-root error", err)
	}
}

func TestEnsureAgentSurfacesAnUnreadableHarnessChoice(t *testing.T) {
	t.Setenv("GAIA_GAIA_AGENT_MODE", "dev")
	f := newFakeDaemon(t)
	f.writeInstance(nil)
	prev := SavedFlagshipHarness
	SavedFlagshipHarness = func() (string, error) { return "", fmt.Errorf("config.json is malformed") }
	t.Cleanup(func() { SavedFlagshipHarness = prev })

	_, err := testClient(t, nil).EnsureAgent(context.Background(), "gaia")
	if err == nil || !strings.Contains(err.Error(), "config.json is malformed") {
		t.Fatalf("EnsureAgent = %v, want the config error", err)
	}
}

func TestEnsureAgentUserModeNeverReadsTheHarnessChoice(t *testing.T) {
	t.Setenv("GAIA_GAIA_AGENT_MODE", "user")
	f := newFakeDaemon(t)
	f.writeInstance(nil)
	prev := SavedFlagshipHarness
	SavedFlagshipHarness = func() (string, error) { return "", fmt.Errorf("config.json is malformed") }
	t.Cleanup(func() { SavedFlagshipHarness = prev })

	if _, err := testClient(t, nil).EnsureAgent(context.Background(), "gaia"); err != nil {
		t.Fatalf("EnsureAgent in user mode = %v, want no error: only dev mode reads the choice", err)
	}
}

func TestEnsureAgentSurfacesDaemonRefusal(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(nil)
	f.mu.Lock()
	f.ensureStatus = http.StatusServiceUnavailable
	f.ensureDetail = "agent 'gaia' is not installed; run `gaia hub install gaia`"
	f.mu.Unlock()

	_, err := testClient(t, nil).EnsureAgent(context.Background(), "gaia")
	if err == nil {
		t.Fatal("expected an error when the daemon refuses to ensure")
	}
	if !strings.Contains(err.Error(), "gaia hub install gaia") {
		t.Errorf("the daemon's actionable detail must be surfaced verbatim: %v", err)
	}
}

func TestInstanceStringRedactsToken(t *testing.T) {
	inst := &Instance{PID: 42, Port: 5000, Token: "super-secret", Host: DefaultHost, APIVersion: "1.1", Service: ServiceID}
	got := fmt.Sprintf("%v / %s", inst, inst)
	if strings.Contains(got, "super-secret") {
		t.Fatalf("token leaked through String(): %s", got)
	}
	if !strings.Contains(got, "<redacted>") {
		t.Errorf("expected a redaction marker, got %s", got)
	}
}

// --- start-or-attach --------------------------------------------------------

// TestHelperProcess doubles as a fake `gaia daemon start`: it writes the
// instance.json handed to it via the environment, then exits.
func TestHelperProcess(t *testing.T) {
	if os.Getenv("GAIA_TUI_TEST_LAUNCHER") != "1" {
		return
	}
	defer os.Exit(0)

	// Like the real `gaia daemon start`, take the start lock without waiting on
	// the caller: a caller still holding it would deadlock a real launcher.
	if os.Getenv("GAIA_TUI_TEST_TAKE_LOCK") == "1" {
		path, err := LockPath()
		if err != nil {
			fmt.Fprintf(os.Stderr, "helper: %v\n", err)
			os.Exit(2)
		}
		f, err := os.OpenFile(path, os.O_RDWR|os.O_CREATE, 0o600)
		if err != nil {
			fmt.Fprintf(os.Stderr, "helper: %v\n", err)
			os.Exit(2)
		}
		if ok, err := filelock.TryLock(f); err != nil || !ok {
			fmt.Fprintf(os.Stderr, "helper: start lock is held by the caller (%v)\n", err)
			os.Exit(1)
		}
	}
	if payload := os.Getenv("GAIA_TUI_TEST_INSTANCE"); payload != "" {
		path := filepath.Join(os.Getenv(EnvHome), "instance.json")
		if err := os.WriteFile(path, []byte(payload), 0o600); err != nil {
			fmt.Fprintf(os.Stderr, "helper: %v\n", err)
			os.Exit(2)
		}
	}
	if output := os.Getenv("GAIA_TUI_TEST_OUTPUT"); output != "" {
		fmt.Fprintln(os.Stderr, output)
	}
	if code := os.Getenv("GAIA_TUI_TEST_EXIT"); code != "" {
		fmt.Fprintln(os.Stderr, "helper: simulated launcher failure")
		n, _ := strconv.Atoi(code)
		os.Exit(n)
	}
}

func launcher(t *testing.T, dir, payload, exitCode string) func(context.Context) (*exec.Cmd, error) {
	t.Helper()
	return func(ctx context.Context) (*exec.Cmd, error) {
		cmd := exec.CommandContext(ctx, os.Args[0], "-test.run=^TestHelperProcess$")
		cmd.Env = append(os.Environ(),
			"GAIA_TUI_TEST_LAUNCHER=1",
			"GAIA_TUI_TEST_INSTANCE="+payload,
			"GAIA_TUI_TEST_EXIT="+exitCode,
			EnvHome+"="+dir,
		)
		return cmd, nil
	}
}

func TestStartOrAttachSpawnsWhenNothingIsRegistered(t *testing.T) {
	f := newFakeDaemon(t)

	// The launcher registers an instance pointing at the fake server.
	inst := &Instance{
		PID: os.Getpid(), Port: f.port(), Token: "token-A",
		Host: DefaultHost, APIVersion: "1.1", Service: ServiceID,
	}
	payload, err := json.Marshal(inst)
	if err != nil {
		t.Fatal(err)
	}

	c := testClient(t, func(o *Options) {
		o.StartCommand = launcher(t, f.dir, string(payload), "")
	})
	got, err := c.StartOrAttach(context.Background())
	if err != nil {
		t.Fatalf("StartOrAttach: %v", err)
	}
	if got.Port != f.port() {
		t.Errorf("attached to port %d, want %d", got.Port, f.port())
	}
}

func TestStartOrAttachReleasesTheStartLockBeforeSpawning(t *testing.T) {
	f := newFakeDaemon(t)
	inst := &Instance{
		PID: os.Getpid(), Port: f.port(), Token: "token-A",
		Host: DefaultHost, APIVersion: "1.1", Service: ServiceID,
	}
	payload, err := json.Marshal(inst)
	if err != nil {
		t.Fatal(err)
	}

	c := testClient(t, func(o *Options) {
		start := launcher(t, f.dir, string(payload), "")
		o.StartCommand = func(ctx context.Context) (*exec.Cmd, error) {
			cmd, err := start(ctx)
			if err == nil {
				cmd.Env = append(cmd.Env, "GAIA_TUI_TEST_TAKE_LOCK=1")
			}
			return cmd, err
		}
	})
	if _, err := c.StartOrAttach(context.Background()); err != nil {
		t.Fatalf("a launcher that takes the start lock itself must be able to start the daemon: %v", err)
	}
}

func TestStartOrAttachSurfacesLauncherFailure(t *testing.T) {
	f := newFakeDaemon(t)

	c := testClient(t, func(o *Options) {
		o.StartCommand = launcher(t, f.dir, "", "3")
	})
	_, err := c.StartOrAttach(context.Background())
	var se *StartError
	if !asError(err, &se) {
		t.Fatalf("expected *StartError, got %#v (%v)", err, err)
	}
	if !strings.Contains(err.Error(), "simulated launcher failure") {
		t.Errorf("the launcher's own output must be quoted back: %v", err)
	}
}

func TestStartOrAttachRefusesToKillALiveButUnresponsiveDaemon(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(nil)
	f.mu.Lock()
	f.statusCode = http.StatusInternalServerError
	f.mu.Unlock()

	c := testClient(t, func(o *Options) {
		o.StartCommand = func(context.Context) (*exec.Cmd, error) {
			t.Error("a live-but-unresponsive daemon must not be replaced silently")
			return nil, &StartError{Reason: "unreachable"}
		}
	})
	_, err := c.StartOrAttach(context.Background())
	if err == nil {
		t.Fatal("expected an error")
	}
	if !strings.Contains(err.Error(), "gaia daemon restart") {
		t.Errorf("error must tell the user how to reclaim it: %v", err)
	}
}

func TestStartOrAttachPropagatesVersionSkewWithoutSpawning(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(func(i *Instance) { i.APIVersion = "9.0" })

	c := testClient(t, func(o *Options) {
		o.StartCommand = func(context.Context) (*exec.Cmd, error) {
			t.Error("a version skew must not trigger a second daemon")
			return nil, &StartError{Reason: "unreachable"}
		}
	})
	_, err := c.StartOrAttach(context.Background())
	var ve *VersionError
	if !asError(err, &ve) {
		t.Fatalf("expected *VersionError, got %#v (%v)", err, err)
	}
}

// --- primitives -------------------------------------------------------------

func TestPIDAlive(t *testing.T) {
	if !PIDAlive(os.Getpid()) {
		t.Error("the test process must read as alive")
	}
	if PIDAlive(0) || PIDAlive(-1) {
		t.Error("non-positive pids must read as dead")
	}

	// A reaped child is the canonical dead pid.
	cmd := exec.Command(os.Args[0], "-test.run=^TestHelperProcess$")
	cmd.Env = append(os.Environ(), "GAIA_TUI_TEST_LAUNCHER=1")
	if err := cmd.Run(); err != nil {
		t.Fatalf("run helper: %v", err)
	}
	if PIDAlive(cmd.Process.Pid) {
		t.Errorf("reaped pid %d must read as dead", cmd.Process.Pid)
	}
}

func TestStartLockIsExclusive(t *testing.T) {
	path := filepath.Join(t.TempDir(), "instance.lock")

	first, err := acquireLock(path, time.Second)
	if err != nil {
		t.Fatalf("first acquireLock: %v", err)
	}

	if _, err := acquireLock(path, 300*time.Millisecond); err == nil {
		t.Fatal("a second holder must not get the lock while the first holds it")
	} else if !strings.Contains(err.Error(), "start lock") {
		t.Errorf("error must name the lock: %v", err)
	}

	first.release()

	second, err := acquireLock(path, time.Second)
	if err != nil {
		t.Fatalf("acquireLock after release: %v", err)
	}
	second.release()
}

func TestParseAPIVersion(t *testing.T) {
	cases := []struct {
		in           string
		major, minor int
		wantErr      bool
	}{
		{"1.1", 1, 1, false},
		{"1.0", 1, 0, false},
		{"1", 1, 0, false},
		{"2.14", 2, 14, false},
		{"1.x", 1, 0, false},
		{"", 0, 0, true},
		{"beta", 0, 0, true},
	}
	for _, tc := range cases {
		major, minor, err := parseAPIVersion(tc.in)
		if tc.wantErr {
			if err == nil {
				t.Errorf("parseAPIVersion(%q): expected an error", tc.in)
			}
			continue
		}
		if err != nil {
			t.Errorf("parseAPIVersion(%q): %v", tc.in, err)
			continue
		}
		if major != tc.major || minor != tc.minor {
			t.Errorf("parseAPIVersion(%q) = %d.%d, want %d.%d", tc.in, major, minor, tc.major, tc.minor)
		}
	}
}

// --- helpers ----------------------------------------------------------------

// asError is errors.As with the generic plumbing inlined so each test reads as
// one line.
func asError[T error](err error, target *T) bool {
	for err != nil {
		if t, ok := err.(T); ok {
			*target = t
			return true
		}
		u, ok := err.(interface{ Unwrap() error })
		if !ok {
			return false
		}
		err = u.Unwrap()
	}
	return false
}

func containsAuth(seen []string, token string) bool {
	for _, s := range seen {
		if s == AuthScheme+" "+token {
			return true
		}
	}
	return false
}

// A recycled pid whose port is answered by an UNRELATED service means the record
// is garbage — the probe already proved it. Blocking on it (as an earlier version
// did, keying only off pid liveness) left the TUI permanently unable to start a
// daemon until the user intervened.
func TestStartOrAttachReclaimsARecycledPortFromAForeignService(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(nil)
	f.mu.Lock()
	f.service = "some-unrelated-server" // the freed port was taken by something else
	f.mu.Unlock()

	// The launcher registers a fresh, healthy instance.
	fresh := &Instance{
		PID: os.Getpid(), Port: f.port(), Token: "token-A",
		Host: DefaultHost, APIVersion: "1.1", Service: ServiceID,
	}
	payload, err := json.Marshal(fresh)
	if err != nil {
		t.Fatal(err)
	}

	spawned := false
	c := testClient(t, func(o *Options) {
		// The recorded pid IS alive (it is this test process).
		o.StartCommand = func(ctx context.Context) (*exec.Cmd, error) {
			spawned = true
			f.mu.Lock()
			f.service = ServiceID // the new daemon answers properly
			f.mu.Unlock()
			return launcher(t, f.dir, string(payload), "")(ctx)
		}
	})

	if _, err := c.StartOrAttach(context.Background()); err != nil {
		t.Fatalf("StartOrAttach must reclaim a garbage record, got: %v", err)
	}
	if !spawned {
		t.Error("a foreign service on the recorded port must not block starting a daemon")
	}
}

// The mirror case: our OWN pid alive and the port refusing/erroring is a wedged
// daemon, which must NOT be silently replaced.
func TestStaleKindClassification(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(nil)

	cases := []struct {
		name   string
		setup  func()
		want   StaleKind
		reason string
	}{
		{"foreign service", func() { f.mu.Lock(); f.service = "other"; f.mu.Unlock() }, StaleForeign, "took the freed port"},
		{"pid mismatch", func() {
			f.mu.Lock()
			f.service = ServiceID
			f.reportedPID = os.Getpid() + 100000
			f.mu.Unlock()
		}, StaleForeign, "registry records pid"},
		{"our daemon 5xx", func() {
			f.mu.Lock()
			f.reportedPID = os.Getpid()
			f.statusCode = http.StatusInternalServerError
			f.mu.Unlock()
		}, StaleUnresponsive, "HTTP 500"},
		{"foreign 404", func() { f.mu.Lock(); f.statusCode = http.StatusNotFound; f.mu.Unlock() }, StaleForeign, "HTTP 404"},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			tc.setup()
			_, err := testClient(t, nil).Attach(context.Background())
			var se *StaleError
			if !asError(err, &se) {
				t.Fatalf("expected *StaleError, got %#v (%v)", err, err)
			}
			if se.Kind != tc.want {
				t.Errorf("Kind = %d, want %d (%v)", se.Kind, tc.want, err)
			}
			if !strings.Contains(err.Error(), tc.reason) {
				t.Errorf("error %q must mention %q", err, tc.reason)
			}
		})
	}
}

func TestStartOrAttachRejectsANilStartCommand(t *testing.T) {
	newFakeDaemon(t) // no instance.json written

	c := testClient(t, func(o *Options) {
		o.StartCommand = func(context.Context) (*exec.Cmd, error) { return nil, nil }
	})
	_, err := c.StartOrAttach(context.Background())
	var se *StartError
	if !asError(err, &se) {
		t.Fatalf("expected *StartError rather than a panic, got %#v (%v)", err, err)
	}
}

// A 401 on a RELAYED path is the sidecar refusing its bearer, which a daemon
// restart does not fix — the remedy must not point at the daemon.
func TestRelayed401BlamesTheSidecarNotTheDaemon(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(nil)

	c := testClient(t, nil)
	inst, err := c.Attach(context.Background())
	if err != nil {
		t.Fatalf("Attach: %v", err)
	}
	f.mu.Lock()
	f.token = "server-only-token" // every request now 401s, file unchanged
	f.mu.Unlock()

	_, _, err = c.Do(context.Background(), inst, Request{
		Method: http.MethodPost, Path: "/v1/gaia/query",
	})
	if err == nil {
		t.Fatal("expected an error")
	}
	if !strings.Contains(err.Error(), "sidecar") {
		t.Errorf("a relayed 401 must blame the sidecar: %v", err)
	}
	if strings.Contains(err.Error(), "gaia daemon restart") {
		t.Errorf("a relayed 401 must not send the user to restart the daemon: %v", err)
	}

	// The daemon-plane equivalent keeps the daemon remedy.
	_, _, err = c.Do(context.Background(), inst, Request{
		Method: http.MethodGet, Path: APIPrefix + "/status",
	})
	if err == nil || !strings.Contains(err.Error(), "gaia daemon restart") {
		t.Errorf("a daemon-plane 401 must keep the daemon remedy: %v", err)
	}
}

// If the daemon still rejects the refreshed token, that must surface as a loud
// error rather than an endless retry loop.
func TestDoFailsWhenTheRefreshedTokenIsAlsoRejected(t *testing.T) {
	f := newFakeDaemon(t)
	f.writeInstance(nil)

	c := testClient(t, nil)
	inst, err := c.Attach(context.Background())
	if err != nil {
		t.Fatalf("Attach: %v", err)
	}

	// instance.json rotates to token-B (so the retry is attempted) but the server
	// requires a third token neither side has.
	f.writeInstance(func(i *Instance) { i.Token = "token-B" })
	f.mu.Lock()
	f.token = "token-C"
	f.mu.Unlock()

	_, _, err = c.Do(context.Background(), inst, Request{
		Method: http.MethodGet,
		Path:   APIPrefix + "/status",
	})
	if err == nil {
		t.Fatal("expected an error when the refreshed token is also rejected")
	}
	// The refreshed instance cannot pass the liveness probe either, so the failure
	// must name the stale registry rather than loop.
	if !strings.Contains(err.Error(), "cannot be trusted") && !strings.Contains(err.Error(), "401") {
		t.Errorf("error should explain the auth failure: %v", err)
	}
}

// TestGaiaDaemonStartMissingCLIRemediation guards the first error a newcomer
// hits. Someone who downloaded only this binary has no clone, so a remediation
// that leads with `pip install -e .` points at a workflow they cannot perform.
func TestGaiaDaemonStartMissingCLIRemediation(t *testing.T) {
	t.Setenv("PATH", t.TempDir())
	// Isolate from any real install evidence on the box running this test
	// (a dev machine's own ~/.gaia or active venv), so the "genuinely
	// uninstalled" branch is the one exercised here.
	t.Setenv("HOME", t.TempDir())
	t.Setenv("USERPROFILE", t.TempDir())
	t.Setenv("VIRTUAL_ENV", "")

	_, err := gaiaDaemonStart(context.Background())
	if err == nil {
		t.Fatal("expected an error with `gaia` absent from PATH")
	}
	msg := err.Error()

	for _, want := range []string{
		"https://amd-gaia.ai/install.sh",
		"https://amd-gaia.ai/install.ps1",
		"https://amd-gaia.ai/#install",
	} {
		if !strings.Contains(msg, want) {
			t.Errorf("remediation is missing %q:\n%s", want, msg)
		}
	}

	// The contributor path may stay as a trailing note, but it must not be the
	// headline a newcomer reads first.
	repoPath := strings.Index(msg, "pip install -e .")
	installer := strings.Index(msg, "https://amd-gaia.ai/install.sh")
	if repoPath >= 0 && repoPath < installer {
		t.Errorf("the repo-only remediation leads the message:\n%s", msg)
	}
}

// TestGaiaDaemonStartInstalledButUnresolvable guards the other half of #2539:
// someone whose GAIA is installed but merely off PATH (a venv whose bin dir
// this process didn't inherit) must not be told to reinstall — the curl/pip
// remediation is actively wrong advice there.
//
// The two subtests pull in opposite directions on purpose, which is the point
// of #3853: only a real executable on disk earns the PATH-only message.
func TestGaiaDaemonStartInstalledButUnresolvable(t *testing.T) {
	t.Run("active venv missing from PATH", func(t *testing.T) {
		t.Setenv("PATH", t.TempDir())
		home := t.TempDir()
		t.Setenv("HOME", home)
		t.Setenv("USERPROFILE", home)

		venv := t.TempDir()
		binDir := filepath.Join(venv, "bin")
		if runtime.GOOS == "windows" {
			binDir = filepath.Join(venv, "Scripts")
		}
		if err := os.MkdirAll(binDir, 0o755); err != nil {
			t.Fatal(err)
		}
		name := "gaia"
		if runtime.GOOS == "windows" {
			name = "gaia.exe"
		}
		if err := os.WriteFile(filepath.Join(binDir, name), []byte("#!/bin/sh\n"), 0o755); err != nil {
			t.Fatal(err)
		}
		t.Setenv("VIRTUAL_ENV", venv)

		_, err := gaiaDaemonStart(context.Background())
		if err == nil {
			t.Fatal("expected an error with `gaia` absent from PATH")
		}
		msg := err.Error()
		if strings.Contains(msg, "curl -fsSL") {
			t.Errorf("someone with an installed venv should not be told to reinstall:\n%s", msg)
		}
		if !strings.Contains(msg, "installed") || !strings.Contains(msg, venv) {
			t.Errorf("message should name the venv it found as evidence:\n%s", msg)
		}
	})

	// config.json outlives `pip uninstall` and every `gaia uninstall` short of
	// `--purge`, so on its own it does NOT prove a runnable install. Treating it
	// as proof stranded the user who really did need to reinstall with nothing
	// but a PATH tip (#3853).
	t.Run("leftover ~/.gaia/config.json still offers reinstall", func(t *testing.T) {
		t.Setenv("PATH", t.TempDir())
		t.Setenv("VIRTUAL_ENV", "")
		home := t.TempDir()
		t.Setenv("HOME", home)
		t.Setenv("USERPROFILE", home)
		t.Setenv("GAIA_HOME", "")
		t.Setenv("GAIA_CONFIG_DIR", "")

		gaiaDir := filepath.Join(home, ".gaia")
		if err := os.MkdirAll(gaiaDir, 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(gaiaDir, "config.json"), []byte("{}"), 0o644); err != nil {
			t.Fatal(err)
		}

		if ev := findInstalledButUnresolvable(); ev.runnable {
			t.Errorf("leftover config proves nothing is runnable, got %#v", ev)
		}

		_, err := gaiaDaemonStart(context.Background())
		if err == nil {
			t.Fatal("expected an error with `gaia` absent from PATH")
		}
		msg := err.Error()
		if !strings.Contains(msg, "config.json") {
			t.Errorf("message should name the config file it found as evidence:\n%s", msg)
		}
		// A way back to a working install, and the PATH tip for the user whose
		// binary is merely in another shell. Both, because we cannot tell which.
		for _, want := range []string{"curl -fsSL", "https://amd-gaia.ai/#install", "PATH"} {
			if !strings.Contains(msg, want) {
				t.Errorf("message must offer a way forward containing %q:\n%s", want, msg)
			}
		}
		if strings.Contains(msg, "GAIA appears to be installed") {
			t.Errorf("weak evidence must not be stated as a working install:\n%s", msg)
		}
	})
}

// TestVersionErrorNamesBothVersions pins the two halves of a skew message.
// Naming only what was found ("speaks host API v1") leaves the user unable to
// tell whether their core is too old or too new.
func TestVersionErrorNamesBothVersions(t *testing.T) {
	for _, tc := range []struct {
		name    string
		version string
	}{
		{"below the agents floor", "1.0"},
		{"minor omitted entirely", "1"},
		{"major skew", "2.0"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			inst := &Instance{APIVersion: tc.version}
			err := inst.CheckAgentsFloor()
			if err == nil {
				t.Fatalf("v%s must not pass the agents floor", tc.version)
			}
			var ve *VersionError
			if !asError(err, &ve) {
				t.Fatalf("expected *VersionError, got %#v", err)
			}

			if ve.Have != tc.version {
				t.Errorf("Have = %q, want %q", ve.Have, tc.version)
			}
			if ve.Want != RequiredAPIVersion() {
				t.Errorf("Want = %q, want %q", ve.Want, RequiredAPIVersion())
			}

			msg := err.Error()
			for _, want := range []string{"v" + tc.version, "v" + RequiredAPIVersion()} {
				if !strings.Contains(msg, want) {
					t.Errorf("message does not name %q:\n%s", want, msg)
				}
			}

			// The version is a property of the installed core, so a restart
			// relaunches the same one. Telling the user to restart loops forever.
			if !strings.Contains(msg, "https://amd-gaia.ai/#install") {
				t.Errorf("message does not name the upgrade that clears this:\n%s", msg)
			}
			if !strings.Contains(msg, "brings the same one back") {
				t.Errorf("message does not say a restart cannot clear this:\n%s", msg)
			}
		})
	}
}

// RequiredAPIVersion is what the message promises the user; if it drifts from
// the constants the floor check uses, the message sends them to a wrong version.
func TestRequiredAPIVersionMatchesTheFloorItChecks(t *testing.T) {
	major, minor, err := parseAPIVersion(RequiredAPIVersion())
	if err != nil {
		t.Fatalf("RequiredAPIVersion() is unparseable: %v", err)
	}
	if major != RequiredAPIMajor || minor != RequiredAgentsMinor {
		t.Errorf("RequiredAPIVersion() = %q, but the floor is %d.%d",
			RequiredAPIVersion(), RequiredAPIMajor, RequiredAgentsMinor)
	}
	if err := (&Instance{APIVersion: RequiredAPIVersion()}).CheckAgentsFloor(); err != nil {
		t.Errorf("the version the message tells users to install must pass: %v", err)
	}
}

func TestLeftoverConfigIsLookedForInTheGaiaHome(t *testing.T) {
	home := t.TempDir()
	t.Setenv("VIRTUAL_ENV", "")
	t.Setenv("GAIA_HOME", home)
	config := filepath.Join(home, "config.json")
	if err := os.WriteFile(config, []byte("{}"), 0o644); err != nil {
		t.Fatal(err)
	}
	if ev := findInstalledButUnresolvable(); !strings.Contains(ev.description, config) {
		t.Errorf("evidence = %q, want it to name %s", ev.description, config)
	}
}
