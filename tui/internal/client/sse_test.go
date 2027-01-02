package client

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/amd/gaia/tui/internal/daemon"
	"github.com/amd/gaia/tui/internal/event"
)

// sidecarBearer stands in for the sidecar token the daemon's /ensure response
// carries. The TUI must never present it on any request.
const sidecarBearer = "SIDECAR-BEARER-MUST-NOT-LEAK"

// fakeRelay is an httptest server standing in for the GAIA daemon: the status
// probe, the sidecar ensure, and the /v1/<agent>/query SSE relay.
type fakeRelay struct {
	t   *testing.T
	srv *httptest.Server
	dir string

	// stream writes the SSE body for one run. Set per test.
	stream func(w http.ResponseWriter, flush func(), body queryRequest)
	// queryStatus, when non-zero, is returned instead of a stream, with
	// queryBody when that is set.
	queryStatus int
	queryBody   string
	// queryDelay holds the /query response, headers included, this long.
	queryDelay time.Duration
	// statusExtra is appended to the /daemon/v1/status body, e.g. the relay
	// budget a daemon advertises: `,"agent_read_timeout_s":0.4`.
	statusExtra string
	// contractVersion is what GET /v1/<agent>/version reports. Empty means the
	// route 404s, like a sidecar predating it.
	contractVersion string
	// versionStatus, when non-zero, makes GET /v1/<agent>/version answer with
	// this HTTP status instead of contractVersion -- standing in for an
	// operational failure (401 stale token, 503 sidecar still binding) that is
	// NOT a version signal, unlike the 404 contractVersion == "" produces.
	versionStatus int
	// versionBody, when set, is the raw JSON GET /v1/<agent>/version returns,
	// overriding contractVersion/agentReleaseVersion — the two sidecars spell
	// the release version differently and a test needs to pin the exact wire
	// shape, not a reconstruction of it.
	versionBody string
	// agentReleaseVersion is the "version" field GET /v1/<agent>/version
	// reports (the shipped agent release, e.g. "0.2.0") -- distinct from
	// contractVersion, which is the wire contract. Empty omits the field.
	agentReleaseVersion string
	// memoryStatus, when non-zero, is the HTTP status GET /v1/<agent>/memory
	// returns instead of memoryBody.
	memoryStatus int
	// memoryBody is the raw JSON body GET /v1/<agent>/memory returns on
	// success (memoryStatus == 0, defaulting to 200).
	memoryBody string
	// skillsStatus and skillsBody are the same for GET /v1/<agent>/skills.
	skillsStatus int
	skillsBody   string
	// strictBody replicates the sidecar's pydantic `extra="forbid"`: an unknown
	// request field is a 422, not an ignored key. This is what makes a published
	// older sidecar reject a field a newer TUI invented.
	strictBody bool
	// onEnsure runs after a successful ensure — used to simulate a daemon
	// restart (and therefore a token rotation) mid-Send.
	onEnsure func()
	// lockSession, when true, makes /query behave like the real daemon's
	// per-session run_lock (query_routes.py): a second concurrent /query
	// while one is already "in flight" (sessionBusy) gets 409 with the same
	// detail text the real server sends. Released only by releaseSession —
	// never by the client dropping its connection — modelling that the
	// worker thread's own finally, not the client's read, is what frees the
	// lock (#2901).
	lockSession bool
	sessionBusy bool
	// onCancelPost runs synchronously when a POST .../cancel lands, after it
	// is recorded in f.cancelled. Standing in for the daemon setting
	// run.cancel_event — the signal a fake "worker" goroutine in f.stream can
	// wait on to know it has been asked to stop, without the client tearing
	// down its own read (#2901).
	onCancelPost func()
	// cancelDelay holds a POST .../cancel before it is recorded: a slow daemon.
	cancelDelay time.Duration
	// cancelStatus overrides the status POST .../cancel answers with; zero is 200.
	cancelStatus int
	// cancelDropped closes a POST .../cancel's connection without an answer:
	// a cancel that never reaches the agent.
	cancelDropped bool

	// followUpStatus overrides the status POST .../followup answers with.
	// Zero means 200. The interesting values are the two refusals the real
	// route sends (404 for a run that ended, 409 for an agent that will not
	// take one), because BOTH have to reach the user rather than be swallowed.
	followUpStatus int
	// onFollowUp runs after a follow-up is recorded and before it is answered:
	// a turn that settles while the confirmation is on its way.
	onFollowUp func()

	mu             sync.Mutex
	token          string
	queries        []queryRequest
	rawBodies      []string
	cancelled      []string
	confirmed      []confirmCall
	followUps      []followUpCall
	decisions      []decisionCall
	bypasses       []bypassCall
	workspaces     []workspaceRequest
	decisionStatus int
	bypassStatus   int
	// workspaceStatus overrides the status POST .../workspace answers with;
	// zero means 200, which reports workspaceCommandsAsk.
	workspaceStatus      int
	workspaceCommandsAsk string
	auths                []string
	versionHits          int
	// sidecarGone models a daemon that restarted: it has no sidecar, so every
	// relay route answers 503 until the agent is ensured again.
	sidecarGone bool
}

// confirmCall is one recorded POST .../query/{run_id}/confirm.
type confirmCall struct {
	runID    string
	approved bool
}

// followUpCall is one recorded POST .../query/{run_id}/followup.
type followUpCall struct {
	runID string
	text  string
}

// decisionCall is one recorded POST .../query/{run_id}/tool_decision — the LIVE
// permission seam, distinct from /confirm's resume model.
type decisionCall struct {
	runID     string
	decision  string
	confirmID string
}

// bypassCall is one recorded POST .../sessions/{session_id}/bypass.
type bypassCall struct {
	sessionID string
	enabled   bool
}

func newFakeRelay(t *testing.T) *fakeRelay {
	t.Helper()

	dir := t.TempDir()
	t.Setenv(daemon.EnvHome, dir)

	f := &fakeRelay{t: t, dir: dir, token: "token-A", contractVersion: "2.6"}
	f.srv = httptest.NewServer(http.HandlerFunc(f.handle))
	t.Cleanup(f.srv.Close)

	if f.port() == daemon.ReservedPort {
		t.Fatalf("test server bound the reserved port %d", daemon.ReservedPort)
	}
	f.writeInstance("token-A")
	return f
}

func (f *fakeRelay) port() int {
	u, err := url.Parse(f.srv.URL)
	if err != nil {
		f.t.Fatalf("parse server URL: %v", err)
	}
	p, err := strconv.Atoi(u.Port())
	if err != nil {
		f.t.Fatalf("parse port: %v", err)
	}
	return p
}

func (f *fakeRelay) writeInstance(token string) {
	f.t.Helper()
	payload := map[string]any{
		"pid": os.Getpid(), "port": f.port(), "token": token,
		"host": "127.0.0.1", "api_version": "1.1", "service": "gaia-daemon",
		"started_at": 1.0,
	}
	raw, err := json.Marshal(payload)
	if err != nil {
		f.t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(f.dir, "instance.json"), raw, 0o600); err != nil {
		f.t.Fatal(err)
	}
}

func (f *fakeRelay) rotateToken(next string) {
	f.mu.Lock()
	f.token = next
	f.mu.Unlock()
	f.writeInstance(next)
}

func (f *fakeRelay) handle(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	token := f.token
	f.auths = append(f.auths, r.Header.Get("Authorization"))
	f.mu.Unlock()

	if r.Header.Get("Authorization") != "Bearer "+token {
		w.WriteHeader(http.StatusUnauthorized)
		_, _ = w.Write([]byte(`{"detail":"invalid or expired client token"}`))
		return
	}

	f.mu.Lock()
	gone := f.sidecarGone
	f.mu.Unlock()
	if gone && strings.HasPrefix(r.URL.Path, "/v1/") {
		w.WriteHeader(http.StatusServiceUnavailable)
		_, _ = w.Write([]byte(`{"detail":"no running sidecar for this agent. Start it first"}`))
		return
	}

	switch {
	case r.URL.Path == "/daemon/v1/status":
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprintf(w, `{"service":"gaia-daemon","pid":%d%s}`, os.Getpid(), f.statusExtra)

	case strings.HasSuffix(r.URL.Path, "/ensure"):
		w.Header().Set("Content-Type", "application/json")
		f.mu.Lock()
		f.sidecarGone = false
		f.mu.Unlock()
		fmt.Fprintf(w, `{"port":51999,"token":%q,"state":"running"}`, sidecarBearer)
		if f.onEnsure != nil {
			f.onEnsure()
		}

	case strings.HasSuffix(r.URL.Path, "/version"):
		f.mu.Lock()
		f.versionHits++
		f.mu.Unlock()
		if f.versionStatus != 0 {
			w.WriteHeader(f.versionStatus)
			_, _ = w.Write([]byte(`{"detail":"not available yet"}`))
			return
		}
		if f.versionBody != "" {
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write([]byte(f.versionBody))
			return
		}
		if f.contractVersion == "" {
			w.WriteHeader(http.StatusNotFound)
			_, _ = w.Write([]byte(`{"detail":"no route"}`))
			return
		}
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprintf(w, `{"apiVersion":%q,"version":%q,"agent":"notes"}`,
			f.contractVersion, f.agentReleaseVersion)

	case strings.HasSuffix(r.URL.Path, "/memory"):
		if r.Method != http.MethodGet {
			f.t.Errorf("memory request method = %q, want GET", r.Method)
		}
		if f.memoryStatus != 0 {
			w.WriteHeader(f.memoryStatus)
			_, _ = w.Write([]byte(`{"detail":"memory store unavailable"}`))
			return
		}
		w.Header().Set("Content-Type", "application/json")
		body := f.memoryBody
		if body == "" {
			body = `{"available":true,"stats":{"total_knowledge":0,"by_category":{},"by_context":{},"sensitive_count":0,"entity_count":0,"avg_confidence":0},"contexts":[],"shown":0,"total":0,"items":[]}`
		}
		_, _ = w.Write([]byte(body))

	case strings.HasSuffix(r.URL.Path, "/skills"):
		if r.Method != http.MethodGet {
			f.t.Errorf("skills request method = %q, want GET", r.Method)
		}
		if f.skillsStatus != 0 {
			w.WriteHeader(f.skillsStatus)
			_, _ = w.Write([]byte(`{"detail":"Not Found"}`))
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(f.skillsBody))

	case strings.HasSuffix(r.URL.Path, "/cancel"):
		parts := strings.Split(r.URL.Path, "/")
		if f.cancelDelay > 0 {
			time.Sleep(f.cancelDelay)
		}
		if f.cancelDropped {
			conn, _, err := w.(http.Hijacker).Hijack()
			if err != nil {
				f.t.Errorf("hijack the cancel: %v", err)
				return
			}
			_ = conn.Close()
			return
		}
		f.mu.Lock()
		f.cancelled = append(f.cancelled, parts[len(parts)-2])
		f.mu.Unlock()
		if f.cancelStatus != 0 {
			w.WriteHeader(f.cancelStatus)
			return
		}
		w.WriteHeader(http.StatusOK)
		if f.onCancelPost != nil {
			// Real /cancel returns before the worker thread notices anything
			// (query_routes.py: it only sets run.cancel_event and returns) —
			// so this fires after the response is already written, matching
			// that the ask-to-stop and its eventual effect are decoupled.
			f.onCancelPost()
		}

	case strings.HasSuffix(r.URL.Path, "/followup"):
		parts := strings.Split(r.URL.Path, "/")
		var body followUpRequest
		raw, _ := io.ReadAll(r.Body)
		if err := json.Unmarshal(raw, &body); err != nil {
			f.t.Errorf("followup body is not valid JSON: %v (%s)", err, raw)
		}
		f.mu.Lock()
		f.followUps = append(f.followUps, followUpCall{runID: parts[len(parts)-2], text: body.Text})
		status := f.followUpStatus
		f.mu.Unlock()
		if f.onFollowUp != nil {
			f.onFollowUp()
		}
		if status != 0 {
			w.WriteHeader(status)
			_, _ = w.Write([]byte(`{"detail":"no run in flight"}`))
			return
		}
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprintf(w, `{"run_id":%q,"delivered":true}`, parts[len(parts)-2])

	case strings.HasSuffix(r.URL.Path, "/tool_decision"):
		if r.Method != http.MethodPost {
			f.t.Errorf("tool_decision method = %q, want POST", r.Method)
		}
		var body struct {
			Decision  string `json:"decision"`
			ConfirmID string `json:"confirm_id"`
		}
		raw, _ := io.ReadAll(r.Body)
		if err := json.Unmarshal(raw, &body); err != nil {
			f.t.Errorf("tool_decision body: %v", err)
		}
		parts := strings.Split(r.URL.Path, "/")
		f.mu.Lock()
		f.decisions = append(f.decisions, decisionCall{
			runID: parts[len(parts)-2], decision: body.Decision, confirmID: body.ConfirmID,
		})
		status := f.decisionStatus
		f.mu.Unlock()
		if status != 0 {
			w.WriteHeader(status)
			_, _ = w.Write([]byte(`{"detail":"nothing pending"}`))
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"run_id":"r","decision":"allow","delivered":true}`))

	case strings.HasSuffix(r.URL.Path, "/bypass"):
		if r.Method != http.MethodPost {
			f.t.Errorf("bypass method = %q, want POST", r.Method)
		}
		var body struct {
			Enabled bool `json:"enabled"`
		}
		raw, _ := io.ReadAll(r.Body)
		if err := json.Unmarshal(raw, &body); err != nil {
			f.t.Errorf("bypass body: %v", err)
		}
		parts := strings.Split(r.URL.Path, "/")
		f.mu.Lock()
		f.bypasses = append(f.bypasses, bypassCall{
			sessionID: parts[len(parts)-2], enabled: body.Enabled,
		})
		status := f.bypassStatus
		f.mu.Unlock()
		if status != 0 {
			w.WriteHeader(status)
			_, _ = w.Write([]byte(`{"detail":"no such session"}`))
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"session_id":"s","enabled":true}`))

	case strings.HasSuffix(r.URL.Path, "/workspace"):
		if r.Method != http.MethodPost {
			f.t.Errorf("workspace method = %q, want POST", r.Method)
		}
		var body workspaceRequest
		raw, _ := io.ReadAll(r.Body)
		if err := json.Unmarshal(raw, &body); err != nil {
			f.t.Errorf("workspace body: %v", err)
		}
		f.mu.Lock()
		f.workspaces = append(f.workspaces, body)
		status := f.workspaceStatus
		ask := f.workspaceCommandsAsk
		f.mu.Unlock()
		if status != 0 {
			w.WriteHeader(status)
			_, _ = w.Write([]byte(`{"detail":"no such session"}`))
			return
		}
		w.Header().Set("Content-Type", "application/json")
		out, _ := json.Marshal(map[string]any{"enabled": body.Enabled, "commands_ask": ask})
		_, _ = w.Write(out)

	case strings.HasSuffix(r.URL.Path, "/confirm"):
		// No shipped sidecar has this route (the resume model is unimplemented
		// anywhere — spec §5, D1 unsigned); this fake exists purely so the
		// CLIENT's request construction and response handling are tested, the
		// same way TestSSEClientCancelPostsToCancelEndpoint tests /cancel.
		parts := strings.Split(r.URL.Path, "/")
		var body confirmRequest
		raw, _ := io.ReadAll(r.Body)
		if err := json.Unmarshal(raw, &body); err != nil {
			f.t.Errorf("confirm body is not valid JSON: %v (%s)", err, raw)
		}
		f.mu.Lock()
		f.confirmed = append(f.confirmed, confirmCall{runID: parts[len(parts)-2], approved: body.Approved})
		f.mu.Unlock()
		w.WriteHeader(http.StatusOK)

	case strings.HasSuffix(r.URL.Path, "/query"):
		var body queryRequest
		raw, _ := io.ReadAll(r.Body)
		if err := json.Unmarshal(raw, &body); err != nil {
			f.t.Errorf("query body is not valid JSON: %v (%s)", err, raw)
		}
		f.mu.Lock()
		f.queries = append(f.queries, body)
		f.rawBodies = append(f.rawBodies, string(raw))
		f.mu.Unlock()

		if f.strictBody {
			// The accepted field set is the one THIS peer's contract declares —
			// 2.6 knows can_answer_questions, 2.12 adds session_id, older
			// versions know neither. Modelling only the newest shape would
			// make the fake agree with the client by construction, which is
			// how the 422 shipped in the first place (#2496).
			dec := json.NewDecoder(strings.NewReader(string(raw)))
			dec.DisallowUnknownFields()
			var derr error
			switch {
			case contractAtLeast(f.contractVersion, 2, 35) || strings.Contains(f.versionBody, `"workspace_folders":true`):
				var strict struct {
					Query              string    `json:"query"`
					RunID              string    `json:"run_id"`
					Context            []Turn    `json:"context"`
					Model              string    `json:"model"`
					MaxSteps           int       `json:"max_steps"`
					CanAnswerQuestions *bool     `json:"can_answer_questions"`
					SessionID          string    `json:"session_id"`
					Surface            string    `json:"surface"`
					WorkingDirectory   string    `json:"working_directory"`
					AllowedPaths       []string  `json:"allowed_paths"`
					ReplyStyle         string    `json:"reply_style"`
					WorkspaceFolders   *[]string `json:"workspace_folders"`
					Turns              *[][]any  `json:"turns"`
					TurnsComplete      bool      `json:"turns_complete"`
				}
				derr = dec.Decode(&strict)
			case contractAtLeast(f.contractVersion, 2, 34) || strings.Contains(f.versionBody, `"turns_complete":true`):
				var strict struct {
					Query              string   `json:"query"`
					RunID              string   `json:"run_id"`
					Context            []Turn   `json:"context"`
					Model              string   `json:"model"`
					MaxSteps           int      `json:"max_steps"`
					CanAnswerQuestions *bool    `json:"can_answer_questions"`
					SessionID          string   `json:"session_id"`
					Surface            string   `json:"surface"`
					WorkingDirectory   string   `json:"working_directory"`
					AllowedPaths       []string `json:"allowed_paths"`
					Turns              *[][]any `json:"turns"`
					TurnsComplete      bool     `json:"turns_complete"`
				}
				derr = dec.Decode(&strict)
			case contractAtLeast(f.contractVersion, 2, 25):
				var strict struct {
					Query              string   `json:"query"`
					RunID              string   `json:"run_id"`
					Context            []Turn   `json:"context"`
					Model              string   `json:"model"`
					MaxSteps           int      `json:"max_steps"`
					CanAnswerQuestions *bool    `json:"can_answer_questions"`
					SessionID          string   `json:"session_id"`
					Surface            string   `json:"surface"`
					WorkingDirectory   string   `json:"working_directory"`
					AllowedPaths       []string `json:"allowed_paths"`
					Turns              *[][]any `json:"turns"`
				}
				derr = dec.Decode(&strict)
			case contractAtLeast(f.contractVersion, 2, 34):
				var strict struct {
					Query              string   `json:"query"`
					RunID              string   `json:"run_id"`
					Context            []Turn   `json:"context"`
					Model              string   `json:"model"`
					MaxSteps           int      `json:"max_steps"`
					CanAnswerQuestions *bool    `json:"can_answer_questions"`
					SessionID          string   `json:"session_id"`
					Surface            string   `json:"surface"`
					WorkingDirectory   string   `json:"working_directory"`
					AllowedPaths       []string `json:"allowed_paths"`
					ReplyStyle         string   `json:"reply_style"`
				}
				derr = dec.Decode(&strict)
			case contractAtLeast(f.contractVersion, 2, 24):
				var strict struct {
					Query              string   `json:"query"`
					RunID              string   `json:"run_id"`
					Context            []Turn   `json:"context"`
					Model              string   `json:"model"`
					MaxSteps           int      `json:"max_steps"`
					CanAnswerQuestions *bool    `json:"can_answer_questions"`
					SessionID          string   `json:"session_id"`
					Surface            string   `json:"surface"`
					WorkingDirectory   string   `json:"working_directory"`
					AllowedPaths       []string `json:"allowed_paths"`
				}
				derr = dec.Decode(&strict)
			case contractAtLeast(f.contractVersion, 2, 20):
				var strict struct {
					Query              string `json:"query"`
					RunID              string `json:"run_id"`
					Context            []Turn `json:"context"`
					Model              string `json:"model"`
					MaxSteps           int    `json:"max_steps"`
					CanAnswerQuestions *bool  `json:"can_answer_questions"`
					SessionID          string `json:"session_id"`
					Surface            string `json:"surface"`
				}
				derr = dec.Decode(&strict)
			case contractAtLeast(f.contractVersion, 2, 12):
				var strict struct {
					Query              string `json:"query"`
					RunID              string `json:"run_id"`
					Context            []Turn `json:"context"`
					Model              string `json:"model"`
					MaxSteps           int    `json:"max_steps"`
					CanAnswerQuestions *bool  `json:"can_answer_questions"`
					SessionID          string `json:"session_id"`
				}
				derr = dec.Decode(&strict)
			case contractAtLeast(f.contractVersion, 2, 6):
				var strict struct {
					Query              string `json:"query"`
					RunID              string `json:"run_id"`
					Context            []Turn `json:"context"`
					Model              string `json:"model"`
					MaxSteps           int    `json:"max_steps"`
					CanAnswerQuestions *bool  `json:"can_answer_questions"`
				}
				derr = dec.Decode(&strict)
			default:
				var strict struct {
					Query    string `json:"query"`
					RunID    string `json:"run_id"`
					Context  []Turn `json:"context"`
					Model    string `json:"model"`
					MaxSteps int    `json:"max_steps"`
				}
				derr = dec.Decode(&strict)
			}
			if derr != nil {
				w.WriteHeader(http.StatusUnprocessableEntity)
				fmt.Fprintf(w, `{"detail":[{"type":"extra_forbidden","msg":%q}]}`, derr.Error())
				return
			}
		}

		time.Sleep(f.queryDelay)
		if f.queryStatus != 0 {
			w.WriteHeader(f.queryStatus)
			body := f.queryBody
			if body == "" {
				body = `{"detail":"the notes sidecar is not running"}`
			}
			_, _ = w.Write([]byte(body))
			return
		}
		if f.lockSession {
			f.mu.Lock()
			busy := f.sessionBusy
			if !busy {
				f.sessionBusy = true
			}
			f.mu.Unlock()
			if busy {
				w.WriteHeader(http.StatusConflict)
				_, _ = w.Write([]byte(`{"detail":"A turn is already in progress for this session."}`))
				return
			}
		}
		if accept := r.Header.Get("Accept"); accept != "text/event-stream" {
			f.t.Errorf("Accept = %q, want text/event-stream", accept)
		}
		w.Header().Set("Content-Type", "text/event-stream")
		w.WriteHeader(http.StatusOK)
		flusher, ok := w.(http.Flusher)
		if !ok {
			f.t.Fatal("test server response writer is not a Flusher")
		}
		f.stream(w, flusher.Flush, body)

	default:
		w.WriteHeader(http.StatusNotFound)
		_, _ = w.Write([]byte(`{"detail":"no route"}`))
	}
}

// releaseSession frees a lockSession-held slot. Standing in for the daemon
// worker thread's own `finally: session.run_lock.release()`, which runs on
// its own schedule — never as a side effect of the client dropping its
// connection.
func (f *fakeRelay) releaseSession() {
	f.mu.Lock()
	f.sessionBusy = false
	f.mu.Unlock()
}

// versionProbes counts GET /v1/<agent>/version calls, so the probe can be
// asserted to happen once per client rather than once per turn.
func (f *fakeRelay) versionProbes() int {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.versionHits
}

func (f *fakeRelay) lastRawBody() string {
	f.mu.Lock()
	defer f.mu.Unlock()
	if len(f.rawBodies) == 0 {
		f.t.Fatal("no query body was received")
	}
	return f.rawBodies[len(f.rawBodies)-1]
}

func (f *fakeRelay) lastQuery() queryRequest {
	f.mu.Lock()
	defer f.mu.Unlock()
	if len(f.queries) == 0 {
		f.t.Fatal("no query was received")
	}
	return f.queries[len(f.queries)-1]
}

// client builds a relay-backed client for the `notes` agent, which is what
// most of this file's tests exercise. Memory tests must use clientFor with the
// flagship id instead — memory is gaia-only, so a relay client named `notes`
// is refused before any request is made.
func (f *fakeRelay) client(t *testing.T) *SSEClient {
	t.Helper()
	return f.clientFor(t, "notes")
}

func (f *fakeRelay) clientFor(t *testing.T, agentID string) *SSEClient {
	t.Helper()
	// consume() fires cancelRun in a detached goroutine that outlives the turn,
	// and it logs on a best-effort cancel failure. Routing that straight to
	// t.Logf races the test's teardown once the goroutine survives the test
	// (-race catches it). Gate logging on the test still being live: the mutex
	// makes an in-flight log and the cleanup barrier mutually exclusive, so no
	// t.Logf call overlaps teardown.
	var logMu sync.Mutex
	live := true
	t.Cleanup(func() {
		logMu.Lock()
		live = false
		logMu.Unlock()
	})
	safeLogf := func(format string, args ...any) {
		logMu.Lock()
		defer logMu.Unlock()
		if live {
			t.Logf(format, args...)
		}
	}
	dc := daemon.New(daemon.Options{
		ProbeTimeout:  2 * time.Second,
		EnsureTimeout: 5 * time.Second,
		StartCommand: func(context.Context) (*exec.Cmd, error) {
			return nil, fmt.Errorf("the test daemon must already be attachable")
		},
		Logf: safeLogf,
	})
	return NewSSEClient(agentID, dc, SSEOptions{
		ReadTimeout: 5 * time.Second,
		Logf:        safeLogf,
	})
}

// frame writes one canonical SSE event.
func frame(w io.Writer, payload string) {
	fmt.Fprintf(w, "data: %s\n\n", payload)
}

// collect drains a turn's channel.
func collect(t *testing.T, ch <-chan interface{}) []interface{} {
	t.Helper()
	var got []interface{}
	timeout := time.After(15 * time.Second)
	for {
		select {
		case evt, ok := <-ch:
			if !ok {
				return got
			}
			got = append(got, evt)
		case <-timeout:
			t.Fatalf("timed out draining the event channel after %d events", len(got))
		}
	}
}

func typeNames(events []interface{}) []string {
	names := make([]string, 0, len(events))
	for _, e := range events {
		names = append(names, fmt.Sprintf("%T", e))
	}
	return names
}

// --- happy path -------------------------------------------------------------

func TestSSEClientFullRun(t *testing.T) {
	f := newFakeRelay(t)
	f.stream = func(w http.ResponseWriter, flush func(), _ queryRequest) {
		frame(w, `{"type":"status","message":"Scanning inbox"}`)
		frame(w, `{"type":"tool_call","tool":"list_inbox","args":{"max":50}}`)
		frame(w, `{"type":"tool_result","tool":"list_inbox","render":"table","data":{"urgent":[]}}`)
		frame(w, `{"type":"token","delta":"You have "}`)
		frame(w, `{"type":"token","delta":"3 urgent emails."}`)
		frame(w, `{"type":"final","answer":"You have 3 urgent emails.","usage":{"steps":2,"tools_used":1}}`)
		flush()
	}

	c := f.client(t)
	defer c.Close()

	ch, err := c.Send(context.Background(), "triage my inbox")
	if err != nil {
		t.Fatalf("Send: %v", err)
	}
	got := collect(t, ch)

	want := []string{
		"event.CanonicalStatusEvent",
		"event.CanonicalToolCallEvent",
		"event.CanonicalToolResultEvent",
		"event.CanonicalTokenEvent",
		"event.CanonicalTokenEvent",
		"event.CanonicalFinalEvent",
	}
	if names := typeNames(got); !equalStrings(names, want) {
		t.Fatalf("event sequence = %v, want %v", names, want)
	}

	tr := got[2].(event.CanonicalToolResultEvent)
	if tr.Render != "table" {
		t.Errorf("render hint lost: %+v", tr)
	}
	if !strings.Contains(string(tr.Data), "urgent") {
		t.Errorf("render data lost: %s", tr.Data)
	}

	fin := got[5].(event.CanonicalFinalEvent)
	if fin.Answer != "You have 3 urgent emails." {
		t.Errorf("answer = %q", fin.Answer)
	}
	if u := event.CanonicalUsageOf(fin); u.Steps != 2 || u.ToolsUsed != 1 {
		t.Errorf("usage = %+v", u)
	}

	// The request must carry a v4 run_id and an (empty) context array.
	q := f.lastQuery()
	if len(q.RunID) != 36 {
		t.Errorf("run_id %q is not a uuid4", q.RunID)
	}
	if q.RunID[14] != '4' {
		t.Errorf("run_id %q is not version 4", q.RunID)
	}
	if len(q.Context) != 0 {
		t.Errorf("first turn must push an empty context, got %+v", q.Context)
	}
	if q.Query != "triage my inbox" {
		t.Errorf("query = %q", q.Query)
	}

	// `context` is a REQUIRED array: an empty transcript must serialize as [],
	// never null, or the sidecar rejects the body.
	f.mu.Lock()
	rawBody := f.rawBodies[len(f.rawBodies)-1]
	f.mu.Unlock()
	if !strings.Contains(rawBody, `"context":[]`) {
		t.Errorf("first turn body must carry an empty context array, got %s", rawBody)
	}
}

// The host owns the transcript and pushes it back on every turn.
func TestSSEClientPushesHostOwnedTranscript(t *testing.T) {
	f := newFakeRelay(t)
	f.stream = func(w http.ResponseWriter, flush func(), body queryRequest) {
		frame(w, fmt.Sprintf(`{"type":"final","answer":"reply to %s"}`, body.Query))
		flush()
	}

	c := f.client(t)
	defer c.Close()

	for _, q := range []string{"first", "second"} {
		ch, err := c.Send(context.Background(), q)
		if err != nil {
			t.Fatalf("Send(%q): %v", q, err)
		}
		collect(t, ch)
	}

	q := f.lastQuery()
	if len(q.Context) != 2 {
		t.Fatalf("second turn context = %+v, want 2 entries", q.Context)
	}
	if q.Context[0].Role != "user" || q.Context[0].Content != "first" {
		t.Errorf("context[0] = %+v", q.Context[0])
	}
	if q.Context[1].Role != "assistant" || !strings.Contains(q.Context[1].Content, "first") {
		t.Errorf("context[1] = %+v", q.Context[1])
	}

	if got := c.transcriptSnapshot(); len(got) != 4 {
		t.Errorf("transcript = %+v, want 4 entries after two turns", got)
	}
	c.ResetTranscript()
	if got := c.transcriptSnapshot(); len(got) != 0 {
		t.Errorf("ResetTranscript left %+v", got)
	}
}

// A `final` with an empty answer after streamed tokens keeps the streamed text.
func TestSSEClientTranscriptFallsBackToStreamedTokens(t *testing.T) {
	f := newFakeRelay(t)
	f.stream = func(w http.ResponseWriter, flush func(), _ queryRequest) {
		frame(w, `{"type":"token","delta":"streamed "}`)
		frame(w, `{"type":"token","delta":"answer"}`)
		frame(w, `{"type":"final","answer":""}`)
		flush()
	}

	c := f.client(t)
	defer c.Close()

	ch, err := c.Send(context.Background(), "hello")
	if err != nil {
		t.Fatalf("Send: %v", err)
	}
	collect(t, ch)

	tr := c.transcriptSnapshot()
	if len(tr) != 2 || tr[1].Content != "streamed answer" {
		t.Fatalf("transcript = %+v", tr)
	}
}

// --- terminal-event contract -------------------------------------------------

// A connection cut mid-answer (the daemon was killed) reads as GAIA stopping,
// not as a raw socket error; the socket error stays in RawDetail for the log.
func TestSSEClientConnectionCutMidStreamSaysGaiaStopped(t *testing.T) {
	f := newFakeRelay(t)
	f.stream = func(w http.ResponseWriter, flush func(), _ queryRequest) {
		frame(w, `{"type":"token","delta":"half an ans"}`)
		flush()
		conn, _, err := w.(http.Hijacker).Hijack()
		if err != nil {
			t.Errorf("hijack the stream: %v", err)
			return
		}
		// Unterminated chunked body: the client's read fails, as on a reset.
		_ = conn.Close()
	}

	c := f.client(t)
	defer c.Close()

	ch, err := c.Send(context.Background(), "triage")
	if err != nil {
		t.Fatalf("Send: %v", err)
	}
	got := collect(t, ch)
	if len(got) == 0 {
		t.Fatal("expected events")
	}
	last, ok := got[len(got)-1].(event.CanonicalErrorEvent)
	if !ok {
		t.Fatalf("last event = %T, want a CanonicalErrorEvent (%v)", got[len(got)-1], typeNames(got))
	}
	if last.Detail != event.AgentStoppedDetail {
		t.Errorf("detail = %q, want the plain stopped message", last.Detail)
	}
	if !strings.Contains(last.RawDetail, "failed mid-run") {
		t.Errorf("RawDetail must keep the socket error for the log: %q", last.RawDetail)
	}
	if last.Source != "tui" {
		t.Errorf("synthesized errors must be attributed to the tui, got %q", last.Source)
	}
}

// Cut before any answer text (mid tool call): nothing is "kept above".
func TestSSEClientConnectionCutBeforeAnyTextSaysSoBeforeAnswering(t *testing.T) {
	f := newFakeRelay(t)
	f.stream = func(w http.ResponseWriter, flush func(), _ queryRequest) {
		frame(w, `{"type":"status","message":"working"}`)
		flush()
		conn, _, err := w.(http.Hijacker).Hijack()
		if err != nil {
			t.Errorf("hijack the stream: %v", err)
			return
		}
		_ = conn.Close()
	}

	c := f.client(t)
	defer c.Close()

	ch, err := c.Send(context.Background(), "triage")
	if err != nil {
		t.Fatalf("Send: %v", err)
	}
	got := collect(t, ch)
	if len(got) == 0 {
		t.Fatal("expected events")
	}
	last, ok := got[len(got)-1].(event.CanonicalErrorEvent)
	if !ok {
		t.Fatalf("last event = %T, want a CanonicalErrorEvent (%v)", got[len(got)-1], typeNames(got))
	}
	if last.Detail != event.AgentStoppedBeforeAnswerDetail {
		t.Errorf("detail = %q, want the stopped-before-answering message", last.Detail)
	}
}

// The daemon's "agent crashed" frame keeps "kept above" only when text came first.
func TestSSEClientDaemonCrashFrameMatchesWhatWasStreamed(t *testing.T) {
	crash := `{"type":"error","source":"daemon_relay","detail":"agent 'gaia' stream ended unexpectedly"}`
	for _, tc := range []struct {
		name   string
		frames []string
		want   string
	}{
		{"before any text", []string{`{"type":"status","message":"working"}`, crash}, event.AgentStoppedBeforeAnswerDetail},
		{"after some text", []string{`{"type":"token","delta":"half"}`, crash}, event.AgentStoppedDetail},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := newFakeRelay(t)
			f.stream = func(w http.ResponseWriter, flush func(), _ queryRequest) {
				for _, fr := range tc.frames {
					frame(w, fr)
				}
				flush()
			}
			c := f.client(t)
			defer c.Close()
			ch, err := c.Send(context.Background(), "triage")
			if err != nil {
				t.Fatalf("Send: %v", err)
			}
			got := collect(t, ch)
			last, ok := got[len(got)-1].(event.CanonicalErrorEvent)
			if !ok {
				t.Fatalf("last event = %T, want a CanonicalErrorEvent (%v)", got[len(got)-1], typeNames(got))
			}
			if last.Detail != tc.want {
				t.Errorf("detail = %q, want %q", last.Detail, tc.want)
			}
		})
	}
}

// A stream that ends without final/error is a FAILURE, not an empty success.
func TestSSEClientStreamWithoutTerminalEventIsAnError(t *testing.T) {
	f := newFakeRelay(t)
	f.stream = func(w http.ResponseWriter, flush func(), _ queryRequest) {
		frame(w, `{"type":"status","message":"working"}`)
		frame(w, `{"type":"token","delta":"half an ans"}`)
		flush()
		// …and the sidecar dies: the stream just ends.
	}

	c := f.client(t)
	defer c.Close()

	ch, err := c.Send(context.Background(), "triage")
	if err != nil {
		t.Fatalf("Send: %v", err)
	}
	got := collect(t, ch)

	if len(got) == 0 {
		t.Fatal("expected events")
	}
	last, ok := got[len(got)-1].(event.CanonicalErrorEvent)
	if !ok {
		t.Fatalf("last event = %T, want a synthesized CanonicalErrorEvent (%v)", got[len(got)-1], typeNames(got))
	}
	if !strings.Contains(last.Detail, "without a terminal") {
		t.Errorf("detail must explain the missing terminal event: %q", last.Detail)
	}
	if !strings.Contains(last.Detail, "gaia daemon status") {
		t.Errorf("detail must be actionable: %q", last.Detail)
	}
	if last.Source != "tui" {
		t.Errorf("synthesized errors must be attributed to the tui, got %q", last.Source)
	}
	// A failed turn must not poison the next one's context.
	if tr := c.transcriptSnapshot(); len(tr) != 0 {
		t.Errorf("a turn without `final` must not be appended to the transcript: %+v", tr)
	}
}

func TestSSEClientTerminalErrorEvent(t *testing.T) {
	f := newFakeRelay(t)
	f.stream = func(w http.ResponseWriter, flush func(), _ queryRequest) {
		frame(w, `{"type":"status","message":"loading model"}`)
		frame(w, `{"type":"error","detail":"Lemonade Server is not reachable at http://localhost:8000 — run `+"`gaia init`"+`","status":503}`)
		flush()
	}

	c := f.client(t)
	defer c.Close()

	ch, err := c.Send(context.Background(), "triage")
	if err != nil {
		t.Fatalf("Send: %v", err)
	}
	got := collect(t, ch)

	last, ok := got[len(got)-1].(event.CanonicalErrorEvent)
	if !ok {
		t.Fatalf("last event = %T, want CanonicalErrorEvent", got[len(got)-1])
	}
	if !strings.Contains(last.Detail, "gaia init") {
		t.Errorf("the wire detail must be surfaced verbatim: %q", last.Detail)
	}
	if last.Status != 503 {
		t.Errorf("status = %d, want 503", last.Status)
	}
	if last.Source != "" {
		t.Errorf("a wire error must not be attributed to the tui, got %q", last.Source)
	}
	if tr := c.transcriptSnapshot(); len(tr) != 0 {
		t.Errorf("an errored turn must not be appended to the transcript: %+v", tr)
	}
}

// --- framing ----------------------------------------------------------------

func TestSSEClientSkipsUnparseableFramesAndHeartbeats(t *testing.T) {
	f := newFakeRelay(t)
	f.stream = func(w http.ResponseWriter, flush func(), _ queryRequest) {
		fmt.Fprint(w, ": keep-alive\n\n")
		frame(w, `{"type":"status","message":"one"}`)
		frame(w, `{"type":"token", TRUNCATED`)       // not valid JSON
		fmt.Fprint(w, ": another heartbeat\n")       // comment, no blank line
		frame(w, `{"type":"brand_new_event","x":1}`) // unknown canonical type
		frame(w, `{"type":"status","message":"two"}`)
		frame(w, `{"type":"final","answer":"survived"}`)
		flush()
	}

	c := f.client(t)
	defer c.Close()

	ch, err := c.Send(context.Background(), "triage")
	if err != nil {
		t.Fatalf("Send: %v", err)
	}
	got := collect(t, ch)

	want := []string{
		"event.CanonicalStatusEvent",
		"event.CanonicalMalformedEvent",
		"event.CanonicalUnsupportedEvent",
		"event.CanonicalStatusEvent",
		"event.CanonicalFinalEvent",
	}
	if names := typeNames(got); !equalStrings(names, want) {
		t.Fatalf("event sequence = %v, want %v (heartbeats must be dropped, bad frames surfaced)", names, want)
	}
	if fin := got[4].(event.CanonicalFinalEvent); fin.Answer != "survived" {
		t.Errorf("the run must survive a bad frame, got %+v", fin)
	}
}

// A final frame with no trailing blank line must still be delivered.
func TestSSEClientFlushesTrailingFrameWithoutBlankLine(t *testing.T) {
	f := newFakeRelay(t)
	f.stream = func(w http.ResponseWriter, flush func(), _ queryRequest) {
		frame(w, `{"type":"status","message":"working"}`)
		fmt.Fprint(w, `data: {"type":"final","answer":"no trailing newline"}`)
		flush()
	}

	c := f.client(t)
	defer c.Close()

	ch, err := c.Send(context.Background(), "triage")
	if err != nil {
		t.Fatalf("Send: %v", err)
	}
	got := collect(t, ch)

	fin, ok := got[len(got)-1].(event.CanonicalFinalEvent)
	if !ok {
		t.Fatalf("last event = %T, want CanonicalFinalEvent (%v)", got[len(got)-1], typeNames(got))
	}
	if fin.Answer != "no trailing newline" {
		t.Errorf("answer = %q", fin.Answer)
	}
}

// Multi-line `data:` fields join with a newline, per the SSE spec.
func TestSSEClientJoinsMultiLineDataFields(t *testing.T) {
	f := newFakeRelay(t)
	f.stream = func(w http.ResponseWriter, flush func(), _ queryRequest) {
		fmt.Fprint(w, "data: {\"type\":\"final\",\ndata: \"answer\":\"split payload\"}\n\n")
		flush()
	}

	c := f.client(t)
	defer c.Close()

	ch, err := c.Send(context.Background(), "triage")
	if err != nil {
		t.Fatalf("Send: %v", err)
	}
	got := collect(t, ch)

	fin, ok := got[0].(event.CanonicalFinalEvent)
	if !ok {
		t.Fatalf("event = %T, want CanonicalFinalEvent", got[0])
	}
	if fin.Answer != "split payload" {
		t.Errorf("answer = %q", fin.Answer)
	}
}

// --- auth -------------------------------------------------------------------

// The token rotates on every daemon restart: a 401 mid-Send must re-read
// instance.json and retry exactly once.
func TestSSEClientRetriesOnceAfterTokenRotation(t *testing.T) {
	f := newFakeRelay(t)
	// The daemon restarts right after the ensure — the query then presents a
	// token the new daemon does not know.
	f.onEnsure = func() { f.rotateToken("token-B") }
	f.stream = func(w http.ResponseWriter, flush func(), _ queryRequest) {
		frame(w, `{"type":"final","answer":"after rotation"}`)
		flush()
	}

	c := f.client(t)
	defer c.Close()

	ch, err := c.Send(context.Background(), "triage")
	if err != nil {
		t.Fatalf("Send: %v", err)
	}
	got := collect(t, ch)

	fin, ok := got[len(got)-1].(event.CanonicalFinalEvent)
	if !ok {
		t.Fatalf("last event = %T, want CanonicalFinalEvent (%v)", got[len(got)-1], typeNames(got))
	}
	if fin.Answer != "after rotation" {
		t.Errorf("answer = %q", fin.Answer)
	}

	f.mu.Lock()
	auths := append([]string(nil), f.auths...)
	f.mu.Unlock()
	var sawA, sawB bool
	for _, a := range auths {
		switch a {
		case "Bearer token-A":
			sawA = true
		case "Bearer token-B":
			sawB = true
		case "Bearer " + sidecarBearer:
			t.Fatal("the sidecar bearer was presented to the daemon")
		}
	}
	if !sawA || !sawB {
		t.Errorf("expected attempts with both tokens, saw %v", auths)
	}
}

func TestSSEClientNeverPresentsTheSidecarBearer(t *testing.T) {
	f := newFakeRelay(t)
	f.stream = func(w http.ResponseWriter, flush func(), _ queryRequest) {
		frame(w, `{"type":"final","answer":"ok"}`)
		flush()
	}

	c := f.client(t)
	defer c.Close()

	ch, err := c.Send(context.Background(), "triage")
	if err != nil {
		t.Fatalf("Send: %v", err)
	}
	collect(t, ch)

	f.mu.Lock()
	defer f.mu.Unlock()
	for _, a := range f.auths {
		if strings.Contains(a, sidecarBearer) {
			t.Fatalf("the sidecar bearer leaked onto the wire: %q", a)
		}
	}
}

// --- refusals ---------------------------------------------------------------

func TestSSEClientSurfacesRelayRefusal(t *testing.T) {
	f := newFakeRelay(t)
	f.queryStatus = http.StatusServiceUnavailable
	f.stream = func(http.ResponseWriter, func(), queryRequest) {}

	c := f.client(t)
	defer c.Close()

	_, err := c.Send(context.Background(), "triage")
	if err == nil {
		t.Fatal("expected an error when the relay refuses the query")
	}
	if !strings.Contains(err.Error(), "not running") {
		t.Errorf("the relay's detail must be surfaced: %v", err)
	}
	if !strings.Contains(err.Error(), "gaia daemon status") {
		t.Errorf("the error must be actionable: %v", err)
	}
}

// Send() must give a 409 (session still busy) its own actionable message
// naming the busy resource, not the generic "check gaia daemon status" copy
// meant for an unreachable relay (#2901 AC#2). Respond and Confirm already
// have this branch (TestSSEClient{Respond,Confirm}Surfaces409...); Send() did
// not.
func TestSendSurfacesActionableConflictOnBusySession(t *testing.T) {
	f := newFakeRelay(t)
	f.lockSession = true
	f.sessionBusy = true // pretend a prior turn is already holding the lock
	f.stream = func(http.ResponseWriter, func(), queryRequest) {}

	c := f.client(t)
	defer c.Close()

	_, err := c.Send(context.Background(), "second query")
	if err == nil {
		t.Fatal("expected an error when the session's run_lock is still held")
	}
	if !strings.Contains(err.Error(), "session") {
		t.Errorf("the message must name the busy resource (the session), not a bare 409: %v", err)
	}
	if strings.Contains(err.Error(), "gaia daemon status") {
		t.Errorf("a 409 must not fall back to the generic relay-refused message: %v", err)
	}
}

// A client-initiated disconnect (Close(), the read-idle watchdog — anything
// that aborts THIS client's own read via ctx, not client.AgentCanceler.Cancel)
// tears down the local read without the daemon's session lock being released:
// that lock is released by the sidecar's worker thread's own finally, on its
// own schedule, not by the client dropping the connection.
//
// This is NOT the Esc/resend path any more (see
// TestCancelThenResendNeverRacesServerLock below for that fix — #2901
// AC#1) — ChatModel.requestCancel no longer aborts the local read on cancel.
// It is the residual case a client-side fix cannot fully close (a forced
// disconnect while the server is still busy), and for THAT case Send() must
// still surface an actionable error rather than a bare 409 or a silent
// success (#2901 AC#2). This test holds the fake's session lock open (via
// lockSession + a stream that blocks on `release`) past the point where the
// first Send's channel has already closed, to prove that scenario is real.
func TestSendAfterCancelStillRacingServerLockSurfacesActionableError(t *testing.T) {
	f := newFakeRelay(t)
	f.lockSession = true

	started := make(chan struct{})
	release := make(chan struct{})
	f.stream = func(w http.ResponseWriter, flush func(), _ queryRequest) {
		flush() // push the response headers now -- nothing is written until this
		close(started)
		<-release // the server keeps "working" (and the lock held) after the client disconnects
	}

	c := f.client(t)
	defer c.Close()
	defer close(release)

	ctx1, cancel1 := context.WithCancel(context.Background())
	ch1, err := c.Send(ctx1, "first query")
	if err != nil {
		t.Fatalf("first Send: %v", err)
	}
	<-started // the run is genuinely mid-step server-side

	// Esc: cancel the caller's context. This is what ChatModel.requestCancel
	// does — it aborts THIS client's read, nothing more.
	cancel1()
	for range ch1 {
		// Drain until consume() tears down and closes the channel — the same
		// settlement signal the reconciled TUI now waits on before allowing
		// Enter again.
	}

	// Immediately resend on the same client/session. The fake's lock is still
	// held (release has not fired), reproducing the daemon not yet having
	// gotten to session.run_lock.release() in its own worker thread.
	_, err = c.Send(context.Background(), "second query")
	if err == nil {
		t.Fatal("expected the still-busy session to surface an error, not silently succeed")
	}
	if !strings.Contains(err.Error(), "session") {
		t.Errorf("no bare 409 may reach the caller — the message must name the busy session: %v", err)
	}
	if strings.Contains(err.Error(), "gaia daemon status") {
		t.Errorf("a 409 must not fall back to the generic relay-refused message: %v", err)
	}
}

// TestCancelThenResendNeverRacesServerLock is the real fix for #2901 AC#1:
// client.AgentCanceler.Cancel() asks the server to stop the active run
// WITHOUT aborting this client's own read (unlike the ctx-cancel path the
// test above covers). The fake "worker" goroutine below only releases the
// session lock once it has actually been asked to stop and has finished,
// THEN writes the real terminal event that closes the channel — reproducing
// the ordering query_routes.py's _run_agent guarantees in production
// (handler.signal_done(), then session.run_lock.release(), same thread, no
// I/O between them, so by the time a generator polling on a coarser interval
// sees the sentinel and closes the stream, the lock is already free).
//
// A prior version of this fix gated the resend on doneMsg (the run's channel
// closing) but reached that "done" by aborting the local read via ctx.Cancel
// — which is exactly what TestSendAfterCancelStillRacingServerLockSurfacesActionableError
// above proves races the lock. Live evidence against the real daemon found a
// 409 on 5 of 5 cancel-then-resend attempts under that version. This test
// drains to the run's REAL close (driven by the fake worker's own
// completion, never by this client tearing down its own read) and asserts
// the resend that follows sees no error at all — not even one with an
// actionable message.
func TestCancelThenResendNeverRacesServerLock(t *testing.T) {
	f := newFakeRelay(t)
	f.lockSession = true

	started := make(chan struct{})
	cancelRequested := make(chan struct{})
	var closeCancelRequestedOnce sync.Once
	// Guarded: Close()'s own best-effort cleanup POSTs /cancel for the SECOND
	// run too (consume()'s abnormal-exit path, unrelated to this test), which
	// would otherwise double-close this channel.
	f.onCancelPost = func() { closeCancelRequestedOnce.Do(func() { close(cancelRequested) }) }
	f.stream = func(w http.ResponseWriter, flush func(), _ queryRequest) {
		flush() // push the response headers now -- nothing is written until this
		close(started)
		<-cancelRequested // the fake "worker" keeps the step running until asked to stop
		// Mirrors _run_agent's finally: release the lock, THEN let the stream
		// observe completion -- same goroutine, no I/O between the two.
		f.releaseSession()
		frame(w, `{"type":"final","answer":"stopped"}`)
		flush()
	}

	c := f.client(t)
	defer c.Close()

	ch1, err := c.Send(context.Background(), "first query")
	if err != nil {
		t.Fatalf("first Send: %v", err)
	}
	<-started // the run is genuinely mid-step server-side

	// Esc, under the fix: ask the server to stop; do NOT touch the local read.
	if err := c.Cancel(context.Background()); err != nil {
		t.Fatalf("Cancel: %v", err)
	}

	// Drain to the run's REAL close.
	collect(t, ch1)

	// The resend gets its own trivial stream — reusing the first run's
	// closures would double-close `started`/`cancelRequested` the moment the
	// fake relay routes the second /query through the same f.stream.
	f.stream = func(w http.ResponseWriter, flush func(), _ queryRequest) {
		frame(w, `{"type":"final","answer":"ok"}`)
		flush()
	}

	// Resend immediately. ch1's close is a true settlement signal (it only
	// happens after releaseSession, above), so the lock must already be free.
	ch2, err := c.Send(context.Background(), "second query")
	if err != nil {
		t.Errorf("resend after a genuinely settled cancel must succeed with no 409, got: %v", err)
	}
	if ch2 != nil {
		collect(t, ch2) // drain so Close() has nothing left active to best-effort cancel
	}
}

func TestSSEClientFailsLoudlyWithNoDaemon(t *testing.T) {
	dir := t.TempDir()
	t.Setenv(daemon.EnvHome, dir)

	dc := daemon.New(daemon.Options{
		ProbeTimeout: time.Second,
		StartCommand: func(context.Context) (*exec.Cmd, error) {
			return nil, fmt.Errorf("no launcher in this test")
		},
	})
	c := NewSSEClient("notes", dc, SSEOptions{})
	defer c.Close()

	_, err := c.Send(context.Background(), "triage")
	if err == nil {
		t.Fatal("expected a loud error when no daemon is registered")
	}
	if !strings.Contains(err.Error(), "no launcher in this test") {
		t.Errorf("the start failure must be surfaced: %v", err)
	}
}

// --- cancellation -----------------------------------------------------------

// Cancelling the turn must POST the run's cancel endpoint so the sidecar stops
// between tool steps.
func TestSSEClientCancelPostsToCancelEndpoint(t *testing.T) {
	f := newFakeRelay(t)
	started := make(chan struct{})
	release := make(chan struct{})
	f.stream = func(w http.ResponseWriter, flush func(), _ queryRequest) {
		frame(w, `{"type":"status","message":"thinking"}`)
		flush()
		close(started)
		<-release // hold the stream open with no terminal event
	}

	c := f.client(t)
	defer c.Close()

	ctx, cancel := context.WithCancel(context.Background())
	ch, err := c.Send(ctx, "triage")
	if err != nil {
		t.Fatalf("Send: %v", err)
	}
	if _, ok := <-ch; !ok {
		t.Fatal("expected the status event before cancelling")
	}
	<-started
	cancel()
	for range ch { // drain
	}
	close(release)

	deadline := time.Now().Add(5 * time.Second)
	for {
		f.mu.Lock()
		n := len(f.cancelled)
		runIDs := append([]string(nil), f.cancelled...)
		f.mu.Unlock()
		if n > 0 {
			if runIDs[0] != f.lastQuery().RunID {
				t.Errorf("cancelled run_id %q, want %q", runIDs[0], f.lastQuery().RunID)
			}
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("no cancel was posted within 5s of cancelling the turn")
		}
		time.Sleep(20 * time.Millisecond)
	}

	if tr := c.transcriptSnapshot(); len(tr) != 0 {
		t.Errorf("a cancelled turn must not be appended to the transcript: %+v", tr)
	}
}

// Confirm posts to the deterministic .../query/{run_id}/confirm path (spec §5)
// with {"approved": bool} — built from the client's own knowledge, never a
// server-supplied confirm_url string, exactly like Respond and cancelRun build
// their own paths. No shipped sidecar has this route; this test is about the
// CLIENT half of the resume model being correct and ready, not about it being
// exercised against a real peer today.
func TestSSEClientConfirmPostsApprovedFlag(t *testing.T) {
	f := newFakeRelay(t)
	started := make(chan struct{})
	release := make(chan struct{})
	f.stream = func(w http.ResponseWriter, flush func(), _ queryRequest) {
		frame(w, `{"type":"status","message":"thinking"}`)
		flush()
		close(started)
		<-release
	}

	c := f.client(t)
	defer c.Close()

	ctx := context.Background()
	ch, err := c.Send(ctx, "send it")
	if err != nil {
		t.Fatalf("Send: %v", err)
	}
	if _, ok := <-ch; !ok {
		t.Fatal("expected the status event before confirming")
	}
	<-started

	runID := f.lastQuery().RunID
	if err := c.Confirm(context.Background(), runID, true); err != nil {
		t.Fatalf("Confirm: %v", err)
	}

	f.mu.Lock()
	got := append([]confirmCall(nil), f.confirmed...)
	f.mu.Unlock()
	if len(got) != 1 || got[0].runID != runID || !got[0].approved {
		t.Errorf("confirmed = %+v, want one call for run %q approved=true", got, runID)
	}

	close(release)
	for range ch {
	}
}

// A decision for a run that is no longer the active one (a new turn started,
// or this one already ended) must be refused locally — never sent as if it
// still meant something.
func TestSSEClientConfirmRefusesAStaleRun(t *testing.T) {
	f := newFakeRelay(t)
	started := make(chan struct{})
	release := make(chan struct{})
	f.stream = func(w http.ResponseWriter, flush func(), _ queryRequest) {
		frame(w, `{"type":"status","message":"thinking"}`)
		flush()
		close(started)
		<-release
	}

	c := f.client(t)
	defer c.Close()

	ch, err := c.Send(context.Background(), "send it")
	if err != nil {
		t.Fatalf("Send: %v", err)
	}
	if _, ok := <-ch; !ok {
		t.Fatal("expected the status event")
	}
	<-started

	if err := c.Confirm(context.Background(), "some-other-run-id", true); err == nil {
		t.Error("a confirmation for a non-active run was silently accepted")
	}
	f.mu.Lock()
	n := len(f.confirmed)
	f.mu.Unlock()
	if n != 0 {
		t.Error("a stale confirmation must never reach the wire")
	}

	close(release)
	for range ch {
	}
}

// Confirm before any run has ever been sent must refuse locally too — the
// zero-value client has nothing to confirm.
func TestSSEClientConfirmWithNoActiveRunIsRefused(t *testing.T) {
	f := newFakeRelay(t)
	c := f.client(t)
	defer c.Close()

	if err := c.Confirm(context.Background(), "run-1", true); err == nil {
		t.Error("Confirm with no active run was silently accepted")
	}
}

// The read-idle watchdog must abandon a silent stream with an actionable error.
func TestSSEClientReadIdleTimeout(t *testing.T) {
	f := newFakeRelay(t)
	release := make(chan struct{})
	t.Cleanup(func() { close(release) })
	f.stream = func(w http.ResponseWriter, flush func(), _ queryRequest) {
		frame(w, `{"type":"status","message":"loading model"}`)
		flush()
		<-release
	}

	dc := daemon.New(daemon.Options{
		ProbeTimeout: 2 * time.Second,
		StartCommand: func(context.Context) (*exec.Cmd, error) {
			return nil, fmt.Errorf("unused")
		},
	})
	c := NewSSEClient("notes", dc, SSEOptions{ReadTimeout: 300 * time.Millisecond})
	defer c.Close()

	ch, err := c.Send(context.Background(), "triage")
	if err != nil {
		t.Fatalf("Send: %v", err)
	}
	got := collect(t, ch)

	last, ok := got[len(got)-1].(event.CanonicalErrorEvent)
	if !ok {
		t.Fatalf("last event = %T, want CanonicalErrorEvent (%v)", got[len(got)-1], typeNames(got))
	}
	if !strings.Contains(last.Detail, "sent nothing for") {
		t.Errorf("detail must explain the idle timeout: %q", last.Detail)
	}
}

func TestSSEClientRefusesSendAfterClose(t *testing.T) {
	f := newFakeRelay(t)
	f.stream = func(http.ResponseWriter, func(), queryRequest) {}

	c := f.client(t)
	if err := c.Close(); err != nil {
		t.Fatalf("Close: %v", err)
	}
	if _, err := c.Send(context.Background(), "triage"); err == nil {
		t.Fatal("expected an error sending on a closed client")
	}
}

func equalStrings(a, b []string) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

// #5739: an agent that died between turns is a 502 "did not answer" from the
// daemon. The user is told to send again (which respawns it), not to POST to
// the daemon's API.
func TestSSEClientNamesADeadAgentPlainly(t *testing.T) {
	f := newFakeRelay(t)
	f.queryStatus = http.StatusBadGateway
	f.queryBody = `{"detail":"sidecar for agent 'gaia' at http://127.0.0.1:1 did not answer (ReadError: ). It may have died after registration — re-ensure it (POST /daemon/v1/agents/gaia/ensure) and retry."}`
	f.stream = func(http.ResponseWriter, func(), queryRequest) {}

	c := f.client(t)
	defer c.Close()

	_, err := c.Send(context.Background(), "triage")
	if err == nil {
		t.Fatal("expected an error for a dead agent")
	}
	if err.Error() != event.AgentStoppedBeforeAnswerDetail {
		t.Errorf("err = %q, want the plain message", err)
	}
	if strings.Contains(err.Error(), "/daemon/v1") {
		t.Errorf("the daemon's API route must not reach the user: %v", err)
	}
}
