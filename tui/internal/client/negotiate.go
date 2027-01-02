package client

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"time"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/daemon"
)

// Contract-version negotiation for optional request fields.
//
// The two halves of a feature reach users on different clocks: a TUI change
// ships the moment the TUI builds, while a sidecar change only lands when a new
// agent binary is PUBLISHED and the user installs it. So a freshly built TUI
// routinely talks to an older sidecar than the source tree it was built from.
//
// Sidecar request models are strict (`extra="forbid"`), which is correct — an
// unknown field is a loud 422, not a silently ignored one. That makes sending a
// field the peer never agreed to a hard failure of EVERY request, not a
// degraded one. So the client asks first: `GET /v1/<agent>/version` reports the
// peer's contract version, and an optional field is only sent when the peer is
// new enough to accept it.
//
// Absent the capability the client does not claim it. That is negotiation, not
// a silent fallback: the capability genuinely is not there, and the honest thing
// is to say so — which `noticeForMissingCapability` does, once, where the user
// can read it.

// questionsContract is the contract version that introduced `needs_input` plus
// `POST /query/{run_id}/respond` (#2469). A peer below it 422s the
// `can_answer_questions` field, so it is omitted entirely.
const (
	questionsContractMajor = 2
	questionsContractMinor = 6
)

// sessionContract is the contract version that let /query resolve a
// conversation's agent by session_id instead of building a throwaway one per
// call (#2829, schema 2.12). A peer below it 422s the field, exactly like
// can_answer_questions below 2.6 -- so it is omitted entirely.
const (
	sessionContractMajor = 2
	sessionContractMinor = 12
)

// memoryContract is the contract version that introduced GET /v1/<agent>/memory
// (#3978, schema 2.13) on the agent named by memoryAgentID. A peer below it has
// no memory route at all.
//
// The floor is only meaningful for that one agent: every sidecar numbers its
// own contract, so the same number means different things across them. Pair it
// with memoryAgentID — never read it as a capability on its own.
const (
	memoryContractMajor = 2
	memoryContractMinor = 13
)

// toolDecisionContract is the contract version that introduced
// `POST /query/{run_id}/tool_decision` and `POST /sessions/{id}/bypass`
// (schema 2.14). A peer below it has no such route, and its plain 404 reads as
// "the run already finished" rather than "this agent is too old to be asked".
// Read it together with toolDecisionAgentID, never on its own.
const (
	toolDecisionContractMajor = 2
	toolDecisionContractMinor = 14
)

// toolDecisionAgentID is the only agent that serves those routes. Every sidecar
// numbers its own contract, so a version-only gate could offer them to another
// agent reporting 2.14 and then 404 — the same reason memoryAgentID exists.
const toolDecisionAgentID = "gaia"

// memoryAgentID is the only agent that serves a memory dump. The flagship owns
// the memory store; another sidecar can report a numerically HIGHER contract
// and have no such route, so a version-only gate would offer /memory there and
// then 404 — the advertised-then-refused shape #3978 exists to remove. Mirrors
// modelSwitchAgentID's reasoning in ui/chat/modelcmd.go: the feature lives
// agent-side, so it is gated by WHICH agent.
const memoryAgentID = "gaia"

// followUpContract is the contract version that introduced
// `POST /query/{run_id}/followup` — handing a RUNNING turn something the user
// typed after it started (#3620, schema 2.15). A peer below it 404s that path,
// so the UI keeps the message in its local queue and says so instead of
// reporting a delivery that never happened.
const (
	followUpContractMajor = 2
	followUpContractMinor = 15
)

// followUpAgentID is the only agent that serves the follow-up route. Another
// sidecar can report schema 2.15 without accepting mid-turn follow-ups.
const followUpAgentID = "gaia"

// surfaceContract is the contract version from which the flagship's `/query`
// takes `surface` (schema 2.20). Without it the agent words provider errors for
// a headless caller instead of pointing at the TUI's own settings. Gaia only:
// every other sidecar numbers its own contract and has no such field.
const (
	surfaceContractMajor = 2
	surfaceContractMinor = 20
)

// surfaceAgentID is the only agent whose `/query` takes `surface`.
const surfaceAgentID = "gaia"

// workingDirectoryContract is the contract version from which the flagship's
// `/query` takes `working_directory` (schema 2.24). Without it the
// daemon-spawned sidecar resolves relative paths and the project map against
// the daemon's folder. Gaia only, like surface.
const (
	workingDirectoryContractMajor = 2
	workingDirectoryContractMinor = 24
)

// replyStyleContract is the contract version from which the flagship's
// `/query` takes `reply_style` (schema 2.36): "voice" asks for a spoken
// <spoken> summary first and a status sentence before each tool call. Gaia
// only, like surface.
const (
	replyStyleContractMajor = 2
	replyStyleContractMinor = 36
)

// turnsContract is the contract version from which the flagship's `/query` takes
// `turns` and its `final` returns `model_messages` (schema 2.25). Gaia only,
// like surface.
const (
	turnsContractMajor = 2
	turnsContractMinor = 25
)

// completeTurnsContract is the contract version from which the flagship's
// `/query` takes `turns_complete` (schema 2.34). Gaia only, like surface.
const (
	completeTurnsContractMajor = 2
	completeTurnsContractMinor = 34
)

// workspaceContract is the contract version that introduced the flagship's
// workspace mode: `POST /sessions/{id}/workspace` and `/query`'s
// `workspace_folders` (schema 2.35). Gaia only, like surface.
const (
	workspaceContractMajor = 2
	workspaceContractMinor = 35
)

// versionProbeTimeout bounds the negotiation round-trip. Short: it is a local
// daemon relay, and the probe must never be the reason a turn feels slow. On
// failure the client assumes the peer is old, which is the answer that keeps
// working.
const versionProbeTimeout = 8 * time.Second

// peerContract is what the client learned about the sidecar it is talking to.
type peerContract struct {
	// version is the peer's reported apiVersion, or "" when unknown.
	version string
	// agentVersion is the peer's reported agent release version (server.py's
	// "version" field, e.g. "0.2.0"), or "" when unknown -- distinct from
	// apiVersion, which is the wire contract, not the shipped release.
	agentVersion string
	// canAnswerQuestions is true only when the peer is provably >= 2.6.
	canAnswerQuestions bool
	// supportsSession is true only when the peer is provably >= 2.12.
	supportsSession bool
	// supportsFollowUp is true only when the peer is provably >= 2.15.
	supportsFollowUp bool
	// supportsToolDecision is true only when the peer is the gaia agent at
	// >= 2.14, and so has the routes that answer a permission prompt and toggle bypass.
	supportsToolDecision bool
	// supportsSurface is true only when the peer is the gaia agent at >= 2.20.
	supportsSurface bool
	// supportsWorkingDirectory is true only when the peer is the gaia agent at >= 2.24.
	supportsWorkingDirectory bool
	// supportsReplyStyle is true only when the peer is the gaia agent at >= 2.36.
	supportsReplyStyle bool
	// supportsTurns is true only when the peer is the gaia agent at >= 2.25.
	supportsTurns bool
	// gaiacpp advertises turns_complete separately from its contract version.
	supportsCompleteTurns bool
	// gaiacpp advertises workspace support separately from its contract version.
	supportsSampling     bool
	supportsEffort       bool
	supportsWorkspace    bool
	workspaceCommandsAsk string
	// answered is true only when the /version probe actually heard from the
	// peer: a parsed 200 body, or a 404 (no such route -- which is itself a
	// definitive "old enough to predate every contract this file tracks").
	// False for a transport error, timeout, 401, 5xx, or an unreadable/
	// unparseable body -- those are "we never got an answer", not "the peer
	// answered and is old", and callers that need the distinction (Supports,
	// FetchMemory) must not collapse the two (#3978 A1).
	answered bool
}

// versionLabel names the peer's contract for an error a user reads.
func (p peerContract) versionLabel() string {
	if p.version == "" {
		return "an unknown version"
	}
	return p.version
}

// negotiate resolves the peer's contract once per client and caches it,
// whether or not the probe actually got an answer (peerContract.answered) --
// this is the single round-trip guaranteed per client, matching
// TestSSEProbeCapabilitiesSharesTheCacheWithNegotiate: a persistently
// unreachable relay must not turn into a fresh 8s probe on every Send().
//
// Cached for the life of this client, which is one agent launch: reinstalling
// the agent means relaunching it, and that builds a fresh client that re-probes.
func (s *SSEClient) negotiate(ctx context.Context, inst *daemon.Instance) peerContract {
	s.mu.Lock()
	if s.peerProbed {
		peer := s.peer
		s.mu.Unlock()
		return peer
	}
	s.mu.Unlock()

	peer := s.probeContract(ctx, inst)

	s.mu.Lock()
	s.peer = peer
	s.peerProbed = true
	s.mu.Unlock()
	return peer
}

func (s *SSEClient) probeContract(ctx context.Context, inst *daemon.Instance) peerContract {
	probeCtx, cancel := context.WithTimeout(ctx, versionProbeTimeout)
	defer cancel()

	resp, refreshed, err := s.daemon.Do(probeCtx, inst, daemon.Request{
		Method:     http.MethodGet,
		Path:       fmt.Sprintf("/v1/%s/version", url.PathEscape(s.agentID)),
		HTTPClient: s.cancelHTTP,
		Op:         fmt.Sprintf("read the '%s' agent's contract version", s.agentID),
	})
	if err != nil {
		// Not fatal for the query itself, which is about to run and will report
		// its own failure; assuming "old" there keeps it valid. But this is NOT
		// an answer from the peer -- a relay hiccup says nothing about the
		// peer's actual version, so answered stays false (#3978 A1).
		s.opts.Logf("sse: could not read the '%s' contract version (%v) — "+
			"assuming it predates optional request fields", s.agentID, err)
		return peerContract{}
	}
	defer resp.Body.Close()

	// The daemon rotates its client token on restart and hands back the instance
	// whose token authorized this call; dropping it would send the query that
	// follows to a stale port with a stale token.
	if refreshed != nil {
		s.mu.Lock()
		s.inst = refreshed
		s.mu.Unlock()
	}

	if resp.StatusCode == http.StatusNotFound {
		// No /version route at all is itself a definitive answer, not a
		// failure: a peer old enough to lack this route predates every
		// contract this file tracks.
		s.opts.Logf("sse: '%s' has no /version route (404) — treating it as a "+
			"peer old enough to predate every contract this file tracks", s.agentID)
		return peerContract{answered: true}
	}
	if resp.StatusCode != http.StatusOK {
		// An operational failure (401 stale token, 503 sidecar still binding,
		// ...), not a version signal -- the peer may be perfectly current and
		// merely unreachable right now, so this is unanswered, not old.
		s.opts.Logf("sse: '%s' /version answered HTTP %d — not a version signal, "+
			"treating the probe as unanswered", s.agentID, resp.StatusCode)
		return peerContract{}
	}

	body, err := io.ReadAll(io.LimitReader(resp.Body, 8<<10))
	if err != nil {
		s.opts.Logf("sse: could not read the '%s' /version body (%v)", s.agentID, err)
		return peerContract{}
	}
	// Both spellings: the flagship's /v1/gaia/version calls it "version",
	// while the top-level /version calls it "agentVersion". Decoding one leaves
	// the release version permanently empty for the other.
	var payload struct {
		APIVersion   string `json:"apiVersion"`
		Version      string `json:"version"`
		Capabilities struct {
			Sampling    bool   `json:"sampling"`
			Effort      bool   `json:"reasoning_effort"`
			Workspace   bool   `json:"workspace_folders"`
			CommandsAsk string `json:"workspace_commands_ask"`
			AllTurns    bool   `json:"turns_complete"`
		} `json:"capabilities"`
		AgentVersion string `json:"agentVersion"`
	}
	if err := json.Unmarshal(body, &payload); err != nil || payload.APIVersion == "" {
		s.opts.Logf("sse: '%s' /version returned no readable apiVersion", s.agentID)
		return peerContract{}
	}

	supports := contractAtLeast(payload.APIVersion, questionsContractMajor, questionsContractMinor)
	supportsSession := contractAtLeast(payload.APIVersion, sessionContractMajor, sessionContractMinor)
	supportsFollowUp := s.agentID == followUpAgentID &&
		contractAtLeast(payload.APIVersion, followUpContractMajor, followUpContractMinor)
	supportsDecision := s.agentID == toolDecisionAgentID &&
		contractAtLeast(payload.APIVersion, toolDecisionContractMajor, toolDecisionContractMinor)
	supportsSurface := s.agentID == surfaceAgentID &&
		contractAtLeast(payload.APIVersion, surfaceContractMajor, surfaceContractMinor)
	supportsWorkingDirectory := s.agentID == surfaceAgentID &&
		contractAtLeast(payload.APIVersion, workingDirectoryContractMajor, workingDirectoryContractMinor)
	supportsReplyStyle := s.agentID == surfaceAgentID &&
		contractAtLeast(payload.APIVersion, replyStyleContractMajor, replyStyleContractMinor)
	supportsTurns := s.agentID == surfaceAgentID &&
		contractAtLeast(payload.APIVersion, turnsContractMajor, turnsContractMinor)
	supportsCompleteTurns := supportsTurns &&
		(payload.Capabilities.AllTurns || contractAtLeast(payload.APIVersion, completeTurnsContractMajor, completeTurnsContractMinor))
	supportsWorkspace := s.agentID == surfaceAgentID &&
		(payload.Capabilities.Workspace || contractAtLeast(payload.APIVersion, workspaceContractMajor, workspaceContractMinor))
	s.opts.Logf("sse: '%s' speaks contract %s (mid-run questions: %t, session: %t, mid-run follow-ups: %t, tool decisions: %t, surface: %t, start folder: %t, turns: %t, complete turns: %t, workspace: %t, reply style: %t)",
		s.agentID, payload.APIVersion, supports, supportsSession, supportsFollowUp, supportsDecision,
		supportsSurface, supportsWorkingDirectory, supportsTurns, supportsCompleteTurns, supportsWorkspace, supportsReplyStyle)
	agentVersion := payload.Version
	if agentVersion == "" {
		agentVersion = payload.AgentVersion
	}
	return peerContract{
		version:                  payload.APIVersion,
		agentVersion:             agentVersion,
		canAnswerQuestions:       supports,
		supportsSession:          supportsSession,
		supportsFollowUp:         supportsFollowUp,
		supportsToolDecision:     supportsDecision,
		supportsSurface:          supportsSurface,
		answered:                 true,
		supportsWorkingDirectory: supportsWorkingDirectory,
		supportsReplyStyle:       supportsReplyStyle,
		supportsTurns:            supportsTurns,
		supportsCompleteTurns:    supportsCompleteTurns,
		supportsWorkspace:        supportsWorkspace,
		supportsSampling:         payload.Capabilities.Sampling,
		supportsEffort:           payload.Capabilities.Effort,
		workspaceCommandsAsk:     payload.Capabilities.CommandsAsk,
	}
}

// AgentVersion returns the peer's reported agent release version (e.g.
// "0.2.0"), or "" when no probe has completed yet. Never blocks or triggers a
// probe itself -- callers that need a fresher answer call ProbeCapabilities
// first; this only reads whatever negotiate has already cached.
func (s *SSEClient) AgentVersion() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.peer.agentVersion
}

// contractAtLeast reports whether a "MAJOR.MINOR" version is >= the floor.
// An unparseable version is NOT at least anything — the safe answer for
// deciding whether to send a field the peer may reject.
func contractAtLeast(version string, major, minor int) bool {
	parts := strings.Split(strings.TrimSpace(version), ".")
	haveMajor, err := strconv.Atoi(strings.TrimSpace(parts[0]))
	if err != nil {
		return false
	}
	haveMinor := 0
	if len(parts) > 1 {
		if m, cerr := strconv.Atoi(strings.TrimSpace(parts[1])); cerr == nil {
			haveMinor = m
		}
	}
	if haveMajor != major {
		return haveMajor > major
	}
	return haveMinor >= minor
}

// noticeForMissingCapability is what the user is told when they are sitting at
// an interactive session whose agent is too old to be asked anything.
//
// Without it the agent falls back to reporting what went wrong instead of
// asking, and the user deserves to know why the question never came rather than
// concluding the feature is broken.
func noticeForMissingCapability(agentID, version string) string {
	have := "an older contract"
	if version != "" {
		have = "contract " + version
	}
	return fmt.Sprintf(
		"the installed '%s' agent speaks %s, so it cannot ask questions mid-task — "+
			"that needs %d.%d or newer. "+
			"Update it with `%s`.",
		agentID, have, questionsContractMajor, questionsContractMinor, catalog.InstallCommand)
}

// noticeForMissingFollowUp is what the user is told when the installed sidecar
// predates mid-run follow-ups (#3620). Same shape as its siblings: name what is
// missing, name the floor, name the fix — and the sentence has to end with what
// happens INSTEAD, because the message the user just typed is still in hand.
func noticeForMissingFollowUp(agentID, version string) string {
	have := "an older contract"
	if version != "" {
		have = "contract " + version
	}
	return fmt.Sprintf(
		"the installed '%s' agent speaks %s, so it cannot take a message mid-turn — "+
			"that needs %d.%d or newer. Update it with `%s`. "+
			"Your message is queued and will be sent when this turn ends.",
		agentID, have, followUpContractMajor, followUpContractMinor, catalog.InstallCommand)
}

// noticeForMissingMemory is what the user is told when the installed sidecar
// predates GET /v1/<agent>/memory (#3978, schema 2.13). Mirrors
// noticeForMissingFollowUp's shape: name what's missing, name the floor, name
// the fix -- never a silent degrade to an empty-looking memory view.
func noticeForMissingMemory(agentID, version string) string {
	have := "an older contract"
	if version != "" {
		have = "contract " + version
	}
	// Deliberately does NOT promise that updating fixes it: setup fetches the
	// PUBLISHED build, which may still predate the floor.
	return fmt.Sprintf(
		"the installed '%s' agent speaks %s, so it cannot serve its memory dump "+
			"over this connection -- that needs %d.%d or newer. Check for a newer "+
			"build with `%s`; if that is already the latest, this agent gets the "+
			"memory view when the next one publishes.",
		agentID, have, memoryContractMajor, memoryContractMinor, catalog.InstallCommand)
}

// noticeForMissingReplyStyle is why voice mode refuses to start: the agent
// can't be asked for a spoken reply, and voice mode without one would read
// the whole on-screen answer aloud.
func noticeForMissingReplyStyle(agentID, version string) string {
	have := "an older contract"
	if version != "" {
		have = "contract " + version
	}
	return fmt.Sprintf(
		"Voice mode needs a newer GAIA agent: the installed '%s' agent speaks %s, and "+
			"spoken replies need %d.%d or newer. GAIA updates its agent with the next release.",
		agentID, have, replyStyleContractMajor, replyStyleContractMinor)
}
