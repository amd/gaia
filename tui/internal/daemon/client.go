package daemon

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"time"

	"github.com/amd/gaia/tui/internal/gaiainit"
)

// Timeouts mirror src/gaia/daemon/{instance,client}.py.
const (
	// A live daemon answers loopback in milliseconds; a longer wait only delays
	// reclaiming a dead one.
	defaultProbeTimeout = 1500 * time.Millisecond
	// Default for a general Do() call. Deliberately NOT the probe timeout: a
	// relay call does real work (e.g. GET /v1/<agent>/init checks Lemonade, the
	// model, and connectors) and 1.5s times it out. Callers with a known-slow or
	// streaming call still pass their own client.
	defaultRequestTimeout = 60 * time.Second
	// Daemon start: spawn + bind + import. Above client.py's _START_TIMEOUT (60s)
	// plus the launcher's own interpreter start, or this kills a start that works.
	defaultStartTimeout = 90 * time.Second
	// Ensure: a first-run ensure may lazily fetch the sidecar binary before answering.
	defaultEnsureTimeout = 900 * time.Second
	// Cap on captured launcher output quoted back in an error.
	maxLauncherOutput = 4096
)

// Options configures a Client. The zero value is valid and uses the defaults
// above with the real `gaia daemon start` launcher.
type Options struct {
	ProbeTimeout  time.Duration
	StartTimeout  time.Duration
	EnsureTimeout time.Duration

	// StartCommand builds the command that starts the daemon. Defaults to
	// `gaia daemon start`, which is preferred over invoking the module directly
	// because it validates the required extras and produces better errors.
	// The launcher MUST take the start lock (LockPath) itself: StartOrAttach
	// releases it before spawning, since `gaia daemon start` waits on it.
	// Overridden by tests.
	StartCommand func(ctx context.Context) (*exec.Cmd, error)

	// PIDAlive overrides the process-liveness check. Defaults to PIDAlive.
	PIDAlive func(pid int) bool

	// Logf receives progress and best-effort-failure notes. It MUST never be
	// given a raw token; pass Instance values (whose String redacts it).
	Logf func(format string, args ...any)

	// Noticef receives a user-facing note worth showing on screen, such as a
	// deferred daemon restart while work is still running. It fires at most
	// once per deferral window (see recentlyDeferred).
	Noticef func(format string, args ...any)
}

// Client is a thin client for one machine's GAIA daemon.
//
// It is safe for concurrent use: it holds no mutable instance state. Callers pass
// the *Instance they are working with, and Do hands back the (possibly
// refreshed) instance whose token authorized the call — the token rotates on
// every daemon restart, so it is never cached for the process lifetime.
type Client struct {
	opts Options
	// control is used ONLY for the status probe, whose timeout is deliberately
	// tiny — a live daemon answers loopback in milliseconds.
	control *http.Client
	// request is the default for Do(): everything that is not a probe, not an
	// ensure, and not a stream.
	request *http.Client
	// ensure is used for the possibly-very-slow ensure call.
	ensure *http.Client
}

// New builds a Client, filling unset options with their defaults.
func New(opts Options) *Client {
	if opts.ProbeTimeout <= 0 {
		opts.ProbeTimeout = defaultProbeTimeout
	}
	if opts.StartTimeout <= 0 {
		opts.StartTimeout = defaultStartTimeout
	}
	if opts.EnsureTimeout <= 0 {
		opts.EnsureTimeout = defaultEnsureTimeout
	}
	if opts.PIDAlive == nil {
		opts.PIDAlive = PIDAlive
	}
	if opts.StartCommand == nil {
		opts.StartCommand = defaultStartCommand
	}
	if opts.Logf == nil {
		opts.Logf = func(string, ...any) {}
	}
	if opts.Noticef == nil {
		opts.Noticef = func(string, ...any) {}
	}
	return &Client{
		opts:    opts,
		control: &http.Client{Timeout: opts.ProbeTimeout},
		request: &http.Client{Timeout: defaultRequestTimeout},
		ensure:  &http.Client{Timeout: opts.EnsureTimeout},
	}
}

// Attach returns the running daemon if one is live and contract-compatible.
//
// It returns *NotRunningError / *StaleError when there is nothing to attach to,
// and *VersionError when a live daemon speaks the wrong contract — a version
// skew is never fixed by starting another daemon, so callers must surface it.
func (c *Client) Attach(ctx context.Context) (*Instance, error) {
	inst, err := ReadInstance()
	if err != nil {
		return nil, err
	}
	if err := c.verify(ctx, inst); err != nil {
		return nil, err
	}
	if err := inst.CheckVersion(); err != nil {
		return nil, err
	}
	return inst, nil
}

// verify applies the two-check trust rule: the recorded pid must be alive AND a
// token-authed /daemon/v1/status probe must answer with our service id and the
// recorded pid. After a hard crash the file points at a dead pid or a freed port
// some unrelated process now owns — either check fails.
func (c *Client) verify(ctx context.Context, inst *Instance) error {
	path, _ := InstancePath()
	if !c.opts.PIDAlive(inst.PID) {
		return &StaleError{
			Kind:   StalePIDDead,
			Path:   path,
			Reason: fmt.Sprintf("its pid %d is not running", inst.PID),
		}
	}
	if kind, err := c.probe(ctx, inst); err != nil {
		return &StaleError{Kind: kind, Path: path, Reason: err.Error()}
	}
	return nil
}

type statusBody struct {
	Service string `json:"service"`
	PID     int    `json:"pid"`
	// Raw, to tell absent (an older daemon) from null (no limit) from a number.
	AgentReadTimeoutS  json.RawMessage `json:"agent_read_timeout_s"`
	AgentReadTimeoutEr string          `json:"agent_read_timeout_error"`
}

func (b statusBody) relayBudget() RelayBudget {
	switch {
	case b.AgentReadTimeoutEr != "":
		return RelayBudget{Known: true, Err: b.AgentReadTimeoutEr}
	case len(b.AgentReadTimeoutS) == 0:
		return RelayBudget{}
	case string(b.AgentReadTimeoutS) == "null":
		return RelayBudget{Known: true}
	}
	var secs float64
	if err := json.Unmarshal(b.AgentReadTimeoutS, &secs); err != nil || secs <= 0 {
		return RelayBudget{Known: true, Err: fmt.Sprintf("the daemon reported an unreadable relay budget %s", b.AgentReadTimeoutS)}
	}
	return RelayBudget{Known: true, Seconds: secs}
}

// probe checks the recorded port with the recorded token. It returns a nil error
// only if the server answers 200 with our service id and the pid from the
// registry. The returned StaleKind says whether a failure looks like OUR daemon
// misbehaving or an unrelated process holding a recycled port.
func (c *Client) probe(ctx context.Context, inst *Instance) (StaleKind, error) {
	ctx, cancel := context.WithTimeout(ctx, c.opts.ProbeTimeout)
	defer cancel()

	req, err := c.newRequest(ctx, inst, http.MethodGet, APIPrefix+"/status", nil, nil)
	if err != nil {
		return StaleUnresponsive, err
	}
	resp, err := c.control.Do(req)
	if err != nil {
		// Refused / timed out: nothing is serving, so this is our own daemon
		// wedged or dying rather than a foreign process.
		return StaleUnresponsive, fmt.Errorf("port %d did not answer a status probe (%v)", inst.Port, err)
	}
	defer drainAndClose(resp)

	if resp.StatusCode != http.StatusOK {
		// 401 and 5xx are shapes OUR daemon produces; any other 4xx is most
		// likely a foreign HTTP server that does not know this route.
		kind := StaleForeign
		if resp.StatusCode == http.StatusUnauthorized || resp.StatusCode >= 500 {
			kind = StaleUnresponsive
		}
		return kind, fmt.Errorf("port %d answered the status probe with HTTP %d", inst.Port, resp.StatusCode)
	}
	var body statusBody
	if err := json.NewDecoder(io.LimitReader(resp.Body, 1<<16)).Decode(&body); err != nil {
		return StaleForeign, fmt.Errorf("port %d answered the status probe with an unreadable body (%v)", inst.Port, err)
	}
	if body.Service != ServiceID {
		return StaleForeign, fmt.Errorf("port %d is served by %q, not %q — an unrelated process took the freed port",
			inst.Port, body.Service, ServiceID)
	}
	if body.PID != inst.PID {
		return StaleForeign, fmt.Errorf("port %d is served by pid %d but the registry records pid %d",
			inst.Port, body.PID, inst.PID)
	}
	inst.RelayBudget = body.relayBudget()
	return StaleCorrupt, nil
}

// StartOrAttach returns the running daemon, starting one only if needed.
// Single-instance is guaranteed by the exclusive start lock, which the launcher
// takes itself — so it is released before the launcher runs.
func (c *Client) StartOrAttach(ctx context.Context) (*Instance, error) {
	inst, err := c.Attach(ctx)
	if err == nil {
		if why := ReplacedInstall(inst); why != "" {
			if recentlyDeferred(inst) {
				return inst, nil
			}
			return c.restartOutdated(ctx, inst, why)
		}
		return inst, nil
	}
	// A contract skew is the user's to resolve — starting a second daemon cannot
	// help, and attaching anyway would 404 or misbehave silently.
	if isVersionError(err) {
		return nil, err
	}
	c.opts.Logf("daemon: no attachable instance (%v); starting one", err)

	inst, err = c.checkUnderLock(ctx)
	if inst != nil || err != nil {
		return inst, err
	}
	return c.spawnAndWait(ctx)
}

// deferredRecheck is how long the TUI keeps using a busy out-of-date daemon
// before it asks the GAIA CLI again, so a chat doesn't start a Python process
// for every request while the restart waits.
const deferredRecheck = time.Minute

var (
	deferredMu sync.Mutex
	deferredAt = map[string]time.Time{}
)

func deferredKey(inst *Instance) string {
	return fmt.Sprintf("%d@%v", inst.PID, inst.StartedAt)
}

func recentlyDeferred(inst *Instance) bool {
	deferredMu.Lock()
	defer deferredMu.Unlock()
	at, ok := deferredAt[deferredKey(inst)]
	return ok && time.Since(at) < deferredRecheck
}

func markDeferred(inst *Instance) {
	deferredMu.Lock()
	defer deferredMu.Unlock()
	deferredAt[deferredKey(inst)] = time.Now()
}

// deferredNoticeLine lifts the CLI's deferred-restart sentence out of its
// captured output, so the TUI can show it instead of only logging it (#6002).
func deferredNoticeLine(out string) string {
	for _, line := range strings.Split(out, "\n") {
		if strings.HasPrefix(line, "GAIA's background service is out of date") {
			return strings.TrimSpace(line)
		}
	}
	return ""
}

// restartOutdated replaces a daemon an update left on the previous release.
// The GAIA CLI's start stops it and starts the installed one under the start
// lock, or keeps it while it is busy; the TUI attaches to whichever runs.
func (c *Client) restartOutdated(ctx context.Context, inst *Instance, why string) (*Instance, error) {
	c.opts.Logf("daemon: %s is out of date (%s); restarting it", inst, why)
	runCtx, cancel := context.WithTimeout(ctx, c.opts.StartTimeout)
	defer cancel()
	cmd, err := c.opts.StartCommand(runCtx)
	if err != nil {
		return nil, err
	}
	if cmd == nil {
		return nil, &StartError{Reason: "the configured daemon start command returned no command to run"}
	}
	var out bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &out
	if err := cmd.Run(); err != nil {
		return nil, &StartError{Reason: fmt.Sprintf(
			"the running daemon (pid %d) is out of date (%s), and `%s` could not replace it (%v): %s. "+
				"Run `gaia daemon restart`",
			inst.PID, why, strings.Join(cmd.Args, " "), err, strings.TrimSpace(out.String()))}
	}
	fresh, err := c.Attach(ctx)
	if err != nil {
		return nil, err
	}
	if again := ReplacedInstall(fresh); again != "" {
		if fresh.PID == inst.PID && fresh.StartedAt == inst.StartedAt {
			// The CLI keeps a busy daemon running until its work is done.
			c.opts.Logf("daemon: %s is out of date (%s) but busy; using it for now: %s",
				fresh, again, strings.TrimSpace(out.String()))
			if line := deferredNoticeLine(out.String()); line != "" {
				c.opts.Noticef("%s", line)
			}
			markDeferred(fresh)
			return fresh, nil
		}
		return nil, &StartError{Reason: fmt.Sprintf(
			"the daemon is still out of date after a restart (%s). Run `gaia daemon restart`", again)}
	}
	return fresh, nil
}

// checkUnderLock re-checks the registry under the start lock. It returns the
// instance to attach to, an error to surface, or (nil, nil) when a start is due.
func (c *Client) checkUnderLock(ctx context.Context) (*Instance, error) {
	if _, derr := ensureHostDir(); derr != nil {
		return nil, derr
	}
	lockPath, err := LockPath()
	if err != nil {
		return nil, err
	}
	lock, err := acquireLock(lockPath, c.opts.StartTimeout)
	if err != nil {
		return nil, err
	}
	defer lock.release()

	// Re-check under the lock: a concurrent caller may have just started it.
	inst, err := c.Attach(ctx)
	if err == nil {
		return inst, nil
	}
	if isVersionError(err) {
		return nil, err
	}

	// A recorded pid that is alive AND whose port looks like our own wedged
	// daemon must not be silently replaced. The TUI deliberately does NOT kill it
	// (unlike the Python client, which can verify the cmdline via psutil first):
	// killing a possibly-recycled pid from a UI is worse than telling the user
	// exactly what to run.
	//
	// A FOREIGN answer on that port is different: the probe already proved the
	// record is garbage (recycled pid, port taken by something else), so blocking
	// on it would leave the TUI permanently unable to start a daemon.
	var stale *StaleError
	if errors.As(err, &stale) && stale.Kind == StaleUnresponsive {
		if rec, rerr := ReadInstance(); rerr == nil && c.opts.PIDAlive(rec.PID) {
			return nil, &StartError{Reason: fmt.Sprintf(
				"the recorded daemon pid %d is running but does not answer a status probe on port %d. "+
					"Run `gaia daemon restart` to reclaim it", rec.PID, rec.Port)}
		}
	}
	return nil, nil
}

// installGaiaHint is the one place the install commands are written, so the
// "never installed" and "installed-but-gone" messages cannot drift apart.
const installGaiaHint = "Reinstall GAIA from https://amd-gaia.ai/#install, which puts `gaia` " +
	"beside gaia-cli, or run `curl -fsSL https://amd-gaia.ai/install.sh | sh` " +
	"(on Windows: `irm https://amd-gaia.ai/install.ps1 | iex`), then retry"

// defaultStartCommand is what New uses when Options.StartCommand is unset.
var defaultStartCommand = gaiaDaemonStart

// StubDefaultStartForTest replaces the default launcher and returns the
// restore, so tests in other packages that build a Client with no
// StartCommand never spawn a real daemon.
func StubDefaultStartForTest(fn func(context.Context) (*exec.Cmd, error)) (restore func()) {
	orig := defaultStartCommand
	defaultStartCommand = fn
	return func() { defaultStartCommand = orig }
}

// gaiaDaemonStart builds the default launcher command.
func gaiaDaemonStart(ctx context.Context) (*exec.Cmd, error) {
	bin, err := gaiainit.ResolveCLI()
	if err != nil {
		ev := findInstalledButUnresolvable()
		return nil, &StartError{Reason: unresolvableGaiaReason(ev), NoCLI: !ev.runnable}
	}
	return exec.CommandContext(ctx, bin, "daemon", "start"), nil
}

// installEvidence is what the filesystem says about a past GAIA install after
// `gaia` failed to resolve on PATH.
type installEvidence struct {
	// description names what was found, or "" when nothing was.
	description string
	// runnable is true only when an actual `gaia` executable was found on disk.
	// Leftover config proves GAIA *ran* here once, never that it still can.
	runnable bool
}

// unresolvableGaiaReason explains an unresolvable `gaia` in terms of what was
// actually found. The distinction matters: only executable evidence justifies a
// PATH-only remedy. Weak evidence must still offer reinstall instructions, or a
// user whose install really is gone is sent to fix a PATH that is already fine.
func unresolvableGaiaReason(ev installEvidence) string {
	switch {
	case ev.description == "":
		return "the `gaia` CLI is not on PATH or in ~/.gaia/bin, so the daemon cannot be launched. " +
			installGaiaHint
	case ev.runnable:
		return fmt.Sprintf(
			"GAIA appears to be installed (%s), but the `gaia` CLI is not resolvable "+
				"on this process's PATH, so the daemon cannot be launched. "+
				"Add its directory to PATH, or launch this TUI from a shell where "+
				"`gaia --version` already works, then retry.", ev.description)
	default:
		return fmt.Sprintf(
			"GAIA ran on this machine before (%s), but no `gaia` executable can be "+
				"found now, so the daemon cannot be launched. That file outlives "+
				"`pip uninstall` and every `gaia uninstall` short of `--purge`, so it "+
				"does not prove GAIA is still installed. If `gaia --version` works in "+
				"another shell, add that directory to PATH and retry. Otherwise, "+
				"reinstall: %s", ev.description, installGaiaHint)
	}
}

// findInstalledButUnresolvable looks for filesystem evidence that GAIA is
// already installed even though `gaia` didn't resolve on PATH, so the error
// above can tell an existing user the truth about their machine. It never runs
// Python or trusts PATH again — only direct, deterministic file checks:
//
//   - $VIRTUAL_ENV/bin/gaia (or Scripts\gaia.exe on Windows): a real executable,
//     so the venv's script dir merely isn't on this process's PATH — runnable.
//   - ~/.gaia/config.json: `gaia config` and `gaia init` both write here
//     (see docs/reference/cli.mdx), so a `gaia` binary ran successfully on this
//     machine before. It says nothing about now — the file survives an
//     uninstall — so it is NOT runnable evidence.
//
// Returns zero-valued evidence if neither check found anything (i.e. GAIA
// genuinely looks uninstalled).
func findInstalledButUnresolvable() installEvidence {
	if venv := os.Getenv("VIRTUAL_ENV"); venv != "" {
		name := "gaia"
		if runtime.GOOS == "windows" {
			name = "gaia.exe"
		}
		dir := "bin"
		if runtime.GOOS == "windows" {
			dir = "Scripts"
		}
		candidate := filepath.Join(venv, dir, name)
		if _, err := os.Stat(candidate); err == nil {
			return installEvidence{
				description: fmt.Sprintf("found %s in the active virtualenv", candidate),
				runnable:    true,
			}
		}
	}
	if home, err := os.UserHomeDir(); err == nil {
		configPath := filepath.Join(home, ".gaia", "config.json")
		if _, err := os.Stat(configPath); err == nil {
			return installEvidence{
				description: fmt.Sprintf("found %s from a previous `gaia init`/`gaia config`", configPath),
			}
		}
	}
	return installEvidence{}
}

// spawnAndWait launches the daemon and polls until a live instance registers.
//
// Unlike the Python client, the pid of the process we launch is NOT matched
// against instance.json: `gaia daemon start` is a launcher that itself spawns the
// detached daemon, so the registered pid belongs to its grandchild. Trust comes
// from the two-check verify plus the version gate instead.
func (c *Client) spawnAndWait(ctx context.Context) (*Instance, error) {
	startCtx, cancel := context.WithTimeout(ctx, c.opts.StartTimeout)
	defer cancel()

	cmd, err := c.opts.StartCommand(startCtx)
	if err != nil {
		return nil, err
	}
	if cmd == nil {
		return nil, &StartError{
			Reason: "the configured daemon start command returned no command to run",
		}
	}
	var out bytes.Buffer
	if cmd.Stdout == nil {
		cmd.Stdout = &out
	}
	if cmd.Stderr == nil {
		cmd.Stderr = &out
	}
	if err := cmd.Start(); err != nil {
		return nil, &StartError{Reason: fmt.Sprintf("failed to launch `%s`: %v", strings.Join(cmd.Args, " "), err)}
	}

	launcherDone := make(chan error, 1)
	go func() { launcherDone <- cmd.Wait() }()

	ticker := time.NewTicker(100 * time.Millisecond)
	defer ticker.Stop()
	cmdLine := strings.Join(cmd.Args, " ")
	var launcherExit error
	launcherExited := false

	for {
		inst, aerr := c.Attach(ctx)
		if aerr == nil {
			c.opts.Logf("daemon: started %s", inst)
			return inst, nil
		}
		if isVersionError(aerr) {
			return nil, aerr
		}

		// The launcher exits as soon as the daemon has registered, so a clean
		// exit gets one more Attach above before we call it a failure. Reading
		// `out` is only safe once Wait has returned.
		if launcherExited {
			reason := "exited cleanly but no live daemon registered"
			if launcherExit != nil {
				reason = fmt.Sprintf("exited with %v before a daemon registered", launcherExit)
			}
			return nil, &StartError{Reason: fmt.Sprintf("`%s` %s. Last attach error: %v.%s",
				cmdLine, reason, aerr, quoteOutput(out.String()))}
		}

		select {
		case launcherExit = <-launcherDone:
			launcherExited = true
		case <-ticker.C:
		case <-startCtx.Done():
			if cmd.Process != nil {
				_ = cmd.Process.Kill()
			}
			<-launcherDone
			return nil, &StartError{Reason: fmt.Sprintf(
				"no daemon became healthy within %s — `%s` may be stuck binding a port or importing.%s",
				c.opts.StartTimeout, cmdLine, quoteOutput(out.String()))}
		}
	}
}

// isVersionError reports whether err is (or wraps) a contract-version failure.
func isVersionError(err error) bool {
	var verr *VersionError
	return errors.As(err, &verr)
}

func quoteOutput(s string) string {
	s = strings.TrimSpace(s)
	if s == "" {
		return ""
	}
	if len(s) > maxLauncherOutput {
		s = s[:maxLauncherOutput] + "…"
	}
	return " Launcher output:\n" + s
}

// Request is one authenticated call against the daemon.
type Request struct {
	Method string
	// Path is daemon-root-relative, e.g. "/daemon/v1/agents/gaia/ensure" or
	// "/v1/gaia/query".
	Path string
	// Body is the raw request body, nil for none. It is retained so the call can
	// be replayed after a token refresh.
	Body []byte
	// Header carries extra request headers; Authorization is always set by Do.
	Header http.Header
	// HTTPClient overrides the client used for this call. Required for a
	// streaming call, and for anything that can outlast defaultRequestTimeout.
	HTTPClient *http.Client
	// Op names the operation for error messages, e.g. "stream the 'gaia' query".
	Op string
	// RunScoped marks a call about state held by a running sidecar (a run or a
	// session). A restarted daemon starts fresh sidecars, so such a call is not
	// carried over to it; it fails with DaemonRestartedError instead.
	RunScoped bool
}

// Do sends an authenticated request to the daemon.
//
// The client token rotates on every daemon restart, so a 401 is not a fatal
// auth failure: instance.json is re-read, the fresh instance re-verified, and
// the request replayed exactly once. The instance whose token authorized the
// response is returned so the caller can reuse it (e.g. to cancel a run).
//
// A daemon restart can also move it to a new port. When the connection cannot
// be made, instance.json is re-read once and, if it names a different live
// daemon, the request goes there: a failed dial never reached any server, so
// nothing can run twice. A relayed call first ensures its agent there, since
// sidecars do not survive a restart; a RunScoped call is not sent at all.
//
// The caller owns resp.Body and must close it.
func (c *Client) Do(ctx context.Context, inst *Instance, r Request) (*http.Response, *Instance, error) {
	resp, err := c.send(ctx, inst, r)
	if err != nil {
		if !isDialFailure(err) {
			return nil, inst, err
		}
		moved, rerr := c.rediscover(ctx, inst)
		if rerr != nil {
			return nil, inst, fmt.Errorf("%w (instance.json was rewritten, but the daemon it names is not usable either: %w)", err, rerr)
		}
		if moved == nil {
			return nil, inst, err
		}
		c.opts.Logf("daemon: could not reach %s (%v); instance.json now names %s",
			inst.BaseURL(), dialCause(err), moved.BaseURL())
		if moved, err = c.afterRestart(ctx, moved, r); err != nil {
			return nil, moved, err
		}
		c.opts.Logf("daemon: retrying %s %s on %s", r.Method, r.Path, moved.BaseURL())
		inst = moved
		if resp, err = c.send(ctx, inst, r); err != nil {
			return nil, inst, err
		}
	}
	if resp.StatusCode != http.StatusUnauthorized {
		return resp, inst, nil
	}
	drainAndClose(resp)

	fresh, err := c.refresh(ctx, inst, r.Path)
	if err != nil {
		return nil, inst, err
	}
	// The token rotates only when the daemon restarts, here on the same port.
	if fresh, err = c.afterRestart(ctx, fresh, r); err != nil {
		return nil, fresh, err
	}
	c.opts.Logf("daemon: client token rotated; retrying %s %s", r.Method, r.Path)

	resp, err = c.send(ctx, fresh, r)
	if err != nil {
		return nil, fresh, err
	}
	if resp.StatusCode == http.StatusUnauthorized {
		drainAndClose(resp)
		return nil, fresh, &RequestError{
			Op: c.opDescription(r),
			Detail: "the daemon rejected the refreshed client token (HTTP 401). " +
				"Run `gaia daemon restart` to mint a new one",
		}
	}
	return resp, fresh, nil
}

// refresh re-reads instance.json after a 401 and re-verifies it. An unchanged
// token means the 401 was not a rotation, so retrying would just 401 again —
// that surfaces as a loud error instead.
func (c *Client) refresh(ctx context.Context, old *Instance, path string) (*Instance, error) {
	fresh, err := ReadInstance()
	if err != nil {
		return nil, err
	}
	if fresh.Token == old.Token {
		// A 401 on a RELAYED path may be the sidecar refusing its own bearer,
		// which a daemon restart does not fix — pointing the user at
		// `gaia daemon restart` would send them down the wrong path.
		if !strings.HasPrefix(path, APIPrefix) {
			return nil, &RequestError{
				Op: fmt.Sprintf("authenticate the relayed call to %s", path),
				Detail: "the daemon client token is current, so the 401 came from the agent sidecar " +
					"rather than the daemon. Restart the sidecar with " +
					"`gaia daemon stop-agent <id>` and retry",
			}
		}
		return nil, &RequestError{
			Op: "authenticate against the daemon",
			Detail: "it rejected the client token (HTTP 401) but instance.json still records the same token. " +
				"Run `gaia daemon restart` to mint a new one",
		}
	}
	if err := c.verify(ctx, fresh); err != nil {
		return nil, err
	}
	if err := fresh.CheckVersion(); err != nil {
		return nil, err
	}
	return fresh, nil
}

// RefreshToken re-reads instance.json after the daemon refused old's token on a
// connection Do cannot make for the caller (a WebSocket upgrade). It returns
// the fresh, verified instance, or an error when the token did not rotate.
func (c *Client) RefreshToken(ctx context.Context, old *Instance) (*Instance, error) {
	return c.refresh(ctx, old, APIPrefix)
}

// afterRestart prepares a call for a daemon that replaced the one it was meant
// for. That daemon starts with no sidecars, so a RunScoped call has nothing to
// go to, and a relayed call needs its agent ensured there first.
func (c *Client) afterRestart(ctx context.Context, fresh *Instance, r Request) (*Instance, error) {
	if r.RunScoped {
		return fresh, &DaemonRestartedError{Op: c.opDescription(r)}
	}
	agentID := relayedAgent(r.Path)
	if agentID == "" {
		return fresh, nil
	}
	ensured, err := c.ensureOn(ctx, fresh, agentID, false)
	if err != nil {
		return fresh, err
	}
	return ensured, nil
}

// isDialFailure reports a request that never connected, so no server saw it.
func isDialFailure(err error) bool {
	var op *net.OpError
	return errors.As(err, &op) && op.Op == "dial"
}

// dialCause is the dial's own failure (refused, timed out, unreachable) for the log.
func dialCause(err error) error {
	var op *net.OpError
	if errors.As(err, &op) && op.Err != nil {
		return op.Err
	}
	return err
}

// relayedAgent is the agent id a /v1/<agent>/... relay path addresses, or "".
func relayedAgent(path string) string {
	rest, ok := strings.CutPrefix(path, "/v1/")
	if !ok {
		return ""
	}
	agentID, _, _ := strings.Cut(rest, "/")
	return agentID
}

// rediscover returns the daemon instance.json now records in place of old: nil
// when it names no other daemon, an error when it names one that is unusable.
func (c *Client) rediscover(ctx context.Context, old *Instance) (*Instance, error) {
	fresh, err := ReadInstance()
	if err != nil {
		c.opts.Logf("daemon: no replacement for %s in instance.json: %v", old.BaseURL(), err)
		return nil, nil
	}
	if fresh.BaseURL() == old.BaseURL() && fresh.Token == old.Token {
		return nil, nil
	}
	if err := c.verify(ctx, fresh); err != nil {
		return nil, err
	}
	if err := fresh.CheckVersion(); err != nil {
		return nil, err
	}
	return fresh, nil
}

func (c *Client) send(ctx context.Context, inst *Instance, r Request) (*http.Response, error) {
	req, err := c.newRequest(ctx, inst, r.Method, r.Path, r.Body, r.Header)
	if err != nil {
		return nil, err
	}
	httpClient := r.HTTPClient
	if httpClient == nil {
		httpClient = c.request
	}
	resp, err := httpClient.Do(req)
	if err != nil {
		return nil, &RequestError{Op: c.opDescription(r), Detail: err.Error(), Err: err}
	}
	return resp, nil
}

func (c *Client) opDescription(r Request) string {
	if r.Op != "" {
		return r.Op
	}
	return fmt.Sprintf("call %s %s on the daemon", r.Method, r.Path)
}

func (c *Client) newRequest(
	ctx context.Context,
	inst *Instance,
	method, path string,
	body []byte,
	header http.Header,
) (*http.Request, error) {
	var rdr io.Reader
	if body != nil {
		rdr = bytes.NewReader(body)
	}
	req, err := http.NewRequestWithContext(ctx, method, inst.BaseURL()+path, rdr)
	if err != nil {
		return nil, &RequestError{
			Op:     fmt.Sprintf("build a %s request for %s", method, path),
			Detail: err.Error(),
		}
	}
	for k, vs := range header {
		for _, v := range vs {
			req.Header.Add(k, v)
		}
	}
	req.Header.Set("Authorization", AuthScheme+" "+inst.Token)
	return req, nil
}

// EnsureAgent starts-or-attaches the daemon and ensures agentID's sidecar is
// running, returning the daemon instance a thin client drives it through.
//
// The ensure response body is deliberately NOT read: it carries the sidecar's
// bearer token, which a thin client must never learn or hold. The TUI presents
// only the daemon client token and the daemon swaps it server-side.
//
// Blocking — daemon start, sidecar spawn, and a possible first-run binary fetch
// all happen here. Call it off the UI event loop.
//
// For the GAIA agent it also says the session talks to the Python agent, so a
// sidecar running gaiacpp is a *ProgramConflictError, never quietly attached.
func (c *Client) EnsureAgent(ctx context.Context, agentID string) (*Instance, error) {
	return c.ensureAgent(ctx, agentID, false)
}

// LaunchAgent is EnsureAgent for a session's launch: a GAIA agent running on
// gaiacpp is restarted on the Python agent, which this session talks to.
func (c *Client) LaunchAgent(ctx context.Context, agentID string) (*Instance, error) {
	return c.ensureAgent(ctx, agentID, true)
}

func (c *Client) ensureAgent(ctx context.Context, agentID string, replace bool) (*Instance, error) {
	if agentID == "" {
		return nil, &RequestError{Op: "ensure an agent sidecar", Detail: "no agent id was given"}
	}
	inst, err := c.StartOrAttach(ctx)
	if err != nil {
		return nil, err
	}
	return c.ensureOn(ctx, inst, agentID, replace)
}

// ensureOn asks the daemon at inst to start-or-attach agentID's sidecar.
func (c *Client) ensureOn(ctx context.Context, inst *Instance, agentID string, replace bool) (*Instance, error) {
	if err := inst.CheckAgentsFloor(); err != nil {
		return nil, err
	}
	body, err := ensureRequestBody(agentID, replace)
	if err != nil {
		return nil, &RequestError{
			Op:     fmt.Sprintf("resolve the caller settings for the '%s' sidecar", agentID),
			Detail: err.Error(),
		}
	}
	resp, inst, err := c.Do(ctx, inst, Request{
		Method:     http.MethodPost,
		Path:       APIPrefix + "/agents/" + agentID + "/ensure",
		Body:       body,
		Header:     http.Header{"Content-Type": []string{"application/json"}},
		HTTPClient: c.ensure,
		Op:         fmt.Sprintf("ensure the '%s' sidecar via the daemon", agentID),
	})
	if err != nil {
		return nil, err
	}
	defer drainAndClose(resp)

	if resp.StatusCode == http.StatusConflict {
		switch resp.Header.Get(ErrorKindHeader) {
		case KindProgramConflict:
			return nil, &ProgramConflictError{Detail: ErrorDetail(resp)}
		case KindProgramBusy:
			return nil, &ProgramBusyError{Detail: busyDetail(resp)}
		}
	}
	if resp.StatusCode != http.StatusOK {
		return nil, &RequestError{
			Op:     fmt.Sprintf("ensure the '%s' sidecar via the daemon", agentID),
			Detail: ErrorDetail(resp),
		}
	}
	return inst, nil
}

// ModeEnvVar names the sidecar mode variable for the built-in agents, "" for an
// agent that has no mode switch. Only registered built-in agents have one.
func ModeEnvVar(agentID string) string {
	switch agentID {
	case "gaia":
		return "GAIA_GAIA_AGENT_MODE"
	}
	return ""
}

// CallerMode mirrors the built-in sidecar mode environment variables used by
// the Python callers, and reports whether the caller expressed a preference at
// all. An unset variable is NO preference: the daemon attaches to whatever is
// running and only conflicts on an explicit, differing mode.
func CallerMode(agentID string) (string, bool) {
	envVar := ModeEnvVar(agentID)
	if envVar == "" {
		return "", false
	}
	if mode := strings.TrimSpace(os.Getenv(envVar)); mode != "" {
		return mode, true
	}
	return "", false
}

// callerDevSrcDir resolves the same per-agent source layout as the daemon,
// anchored to the checkout containing the caller's current working directory.
// The TUI binary's location is not a reliable checkout anchor, especially for
// installed binaries and Windows development checkouts.
func callerDevSrcDir(agentID string) (string, error) {
	cwd, err := os.Getwd()
	if err != nil {
		return "", fmt.Errorf("could not determine the current working directory: %w", err)
	}
	cmd := exec.Command("git", "rev-parse", "--show-toplevel")
	cmd.Dir = cwd
	raw, err := cmd.Output()
	if err != nil {
		return "", fmt.Errorf(
			"could not determine the git checkout root from %s: %w; run from inside a git work tree",
			cwd, err,
		)
	}
	root := strings.TrimSpace(string(raw))
	if root == "" {
		return "", fmt.Errorf("git returned an empty checkout root; run from inside a git work tree")
	}
	if runtime.GOOS == "windows" && len(root) >= 3 && root[0] == '/' &&
		((root[1] >= 'a' && root[1] <= 'z') || (root[1] >= 'A' && root[1] <= 'Z')) &&
		root[2] == '/' {
		// Git for Windows may emit /c/path when invoked from a Unix-like shell.
		root = string(root[1]) + ":" + root[2:]
	}
	root = filepath.Clean(filepath.FromSlash(root))
	return filepath.Join(root, "hub", "agents", agentID, "python"), nil
}

// SavedFlagshipHarness returns the flagship_agent that runs: the saved one,
// else the default. The CLI sets it: this package can't read config.json without an
// import cycle. Left nil, dev mode always resolves a checkout.
var SavedFlagshipHarness func() (string, error)

// DevModeApplies mirrors the daemon's dev_mode_applies: gaiacpp starts the same
// way in either mode, so dev mode resolves no checkout for it.
func DevModeApplies(agentID string) (bool, error) {
	if agentID != "gaia" || SavedFlagshipHarness == nil {
		return true, nil
	}
	harness, err := SavedFlagshipHarness()
	if err != nil {
		return false, err
	}
	return harness != "gaiacpp", nil
}

// PythonProgram is the GAIA agent program a daemon sidecar session talks to;
// the terminal UI runs gaiacpp only as its own child.
const PythonProgram = "gaiapy"

func ensureRequestBody(agentID string, replace bool) ([]byte, error) {
	body := map[string]any{}
	if agentID == "gaia" {
		body["program"] = PythonProgram
		if replace {
			body["replace_program"] = true
		}
	}
	mode, explicit := CallerMode(agentID)
	if !explicit {
		// No key at all — the daemon reads a present "mode" as a REQUEST and
		// 409s a sidecar already running in the other one.
		return json.Marshal(body)
	}
	body["mode"] = mode
	if mode != "dev" {
		return json.Marshal(body)
	}
	applies, err := DevModeApplies(agentID)
	if err != nil {
		return nil, err
	}
	if applies {
		devSrcDir, err := callerDevSrcDir(agentID)
		if err != nil {
			return nil, err
		}
		body["dev_src_dir"] = devSrcDir
	}
	return json.Marshal(body)
}

// Logf emits a diagnostic through the client's configured logger. Exported so
// callers that own an agent-contract call (e.g. the SSE transport's cancel) log
// through the same channel. Never pass a raw token.
func (c *Client) Logf(format string, args ...any) {
	c.opts.Logf(format, args...)
}

// busyDetail is the daemon's own sentence for a busy agent, without the status code.
func busyDetail(resp *http.Response) string {
	return strings.TrimPrefix(ErrorDetail(resp), fmt.Sprintf("HTTP %d: ", resp.StatusCode))
}

// ErrorDetail extracts the actionable `detail` from a daemon error response,
// falling back to the bare status line when the body carries none.
func ErrorDetail(resp *http.Response) string {
	raw, err := io.ReadAll(io.LimitReader(resp.Body, 1<<16))
	if err != nil || len(raw) == 0 {
		return fmt.Sprintf("HTTP %d", resp.StatusCode)
	}
	var body struct {
		Detail json.RawMessage `json:"detail"`
	}
	if err := json.Unmarshal(raw, &body); err == nil && len(body.Detail) > 0 {
		var s string
		if err := json.Unmarshal(body.Detail, &s); err == nil && s != "" {
			return fmt.Sprintf("HTTP %d: %s", resp.StatusCode, s)
		}
		return fmt.Sprintf("HTTP %d: %s", resp.StatusCode, string(body.Detail))
	}
	return fmt.Sprintf("HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(raw)))
}

// StreamHTTPClient builds an HTTP client for a long-lived SSE response: connect
// fast (a dead daemon should fail quickly), then hold the stream open — a single
// upstream chunk can span a whole agent-loop step, so read pacing is enforced by
// the caller's own idle watchdog rather than a client-wide timeout.
//
// headerTimeout bounds the wait for the response STATUS LINE only, which no
// client-wide timeout can express without also capping the stream. Without it a
// daemon that completes the handshake and never answers hangs the caller
// forever — the reference implementation gets this for free because requests'
// read timeout also covers the header wait.
func StreamHTTPClient(connectTimeout, headerTimeout time.Duration) *http.Client {
	return &http.Client{
		Transport: &http.Transport{
			DialContext:           (&net.Dialer{Timeout: connectTimeout}).DialContext,
			TLSHandshakeTimeout:   connectTimeout,
			ResponseHeaderTimeout: headerTimeout,
			// Loopback only, one stream at a time — no pooling benefit, and a
			// pooled connection would outlive the run.
			DisableKeepAlives: true,
		},
	}
}

func drainAndClose(resp *http.Response) {
	if resp == nil || resp.Body == nil {
		return
	}
	_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 1<<16))
	resp.Body.Close()
}
