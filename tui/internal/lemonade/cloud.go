// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Package lemonade configures cloud routing without passing credentials to agents.
package lemonade

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"strings"
	"time"
)

const FireworksURL = "https://api.fireworks.ai/inference/v1"

// AMD's LLM gateway authenticates on Azure API Management's subscription-key
// header; `Authorization: Bearer` gets 401 "missing subscription key" there.
const (
	AMDGatewayURL        = "https://llm-api.amd.com/Unified/v1"
	AMDGatewayAuthHeader = "Ocp-Apim-Subscription-Key"
)

// IsAMDGateway reports whether base is AMD's own gateway host.
func IsAMDGateway(base string) bool {
	u, err := url.Parse(strings.TrimSpace(base))
	if err != nil {
		return false
	}
	host, _ := url.Parse(AMDGatewayURL)
	return strings.EqualFold(u.Hostname(), host.Hostname())
}

// Recommendation is a Fireworks model worth steering users to, with the reason.
type Recommendation struct {
	ID   string
	Note string
	// Evidence is the measured result behind the note, one line, or empty
	// when the rank rests on the benchmark alone.
	Evidence string
}

// RecommendedModels is ranked by the agent task benchmark (December 2026); refresh it as models change.
//
// Every Evidence figure is transcribed from the GAIA-harness rows of the
// harness × model table published in amd/gaia#4335, over the `everyday` suite
// defined in eval/tasks/tasks.json: 14 tasks, mean of 3 runs, graded by a blind
// Opus 5 judge, cost metered from Fireworks' own billing. Regenerate with
//
//	gaia eval tasks run --suite everyday --model <id> --repeats 3
//
// and update EvidenceSource below in the same edit; TestEvidenceIsTranscribed
// fails when a figure here drifts from it.
var RecommendedModels = []Recommendation{
	{ID: "fireworks.hy4-flash", Note: "best quality, cheapest"},
	{ID: "fireworks.deepseek-v4p1-flash-1214", Note: "fastest"},
	{
		ID:       "fireworks.glm-5p3-flash",
		Note:     "fast and low-cost",
		Evidence: "14/14 tasks · quality 4.89/5 · $0.09 per 14-task run",
	},
}

// EvidenceSource is the published cell each Evidence figure was read from, keyed
// by model id: passed, quality, cost. Kept beside the strings so a drifting
// figure fails a test instead of shipping as an unsourced measurement.
var EvidenceSource = map[string]struct {
	Passed, Quality, Cost string
}{
	// from amd/gaia#4335, "What it measures today (14 everyday tasks, harness × model)",
	// row "GLM-5.3 Flash · glm-5p3-flash | GAIA | 3 | 14/14 | 4.89 | … | 7:04 | $0.09"
	"fireworks.glm-5p3-flash": {"14/14", "4.89", "$0.09"},
}

func TopRecommendation() Recommendation { return RecommendedModels[0] }

// rankKey reduces a cloud id to provider + trailing name segment, so that
// "fireworks.accounts/fireworks/models/glm-5p3-flash" and
// "fireworks.glm-5p3-flash" — both forms Lemonade reports — compare equal. The
// provider stays in the key so amd.<name> never matches a Fireworks entry.
func rankKey(id string) string {
	provider, name, found := strings.Cut(id, ".")
	if !found {
		return id
	}
	return provider + "." + name[strings.LastIndex(name, "/")+1:]
}

// SameCloudModel reports whether two cloud ids name the same model, in either
// form Lemonade reports and regardless of case.
func SameCloudModel(a, b string) bool {
	return strings.EqualFold(rankKey(a), rankKey(b))
}

// Evidence returns the measured line behind a recommended model, or "".
func Evidence(id string) string {
	key := rankKey(id)
	for _, r := range RecommendedModels {
		if rankKey(r.ID) == key {
			return r.Evidence
		}
	}
	return ""
}

// Rank returns a model's 1-based rank and note, or ok=false when it is not recommended.
func Rank(id string) (rank int, note string, ok bool) {
	key := rankKey(id)
	for i, r := range RecommendedModels {
		if rankKey(r.ID) == key {
			return i + 1, r.Note, true
		}
	}
	return 0, "", false
}

type Provider struct {
	Name       string `json:"name"`
	BaseURL    string `json:"base_url"`
	Header     string `json:"auth_header_name"`
	Prefix     string `json:"auth_header_prefix"`
	EnvKey     bool   `json:"env_var_set"`
	RuntimeKey bool   `json:"runtime_key_set"`
	// ModelsDiscovered is nil when this Lemonade does not report it.
	ModelsDiscovered *int `json:"models_discovered"`
}

// KeyFindsNoModels is true when a key is held but discovered nothing, which is
// how Lemonade reports a key the provider rejected: it stores keys unchecked.
func (p Provider) KeyFindsNoModels() bool {
	return (p.EnvKey || p.RuntimeKey) && p.ModelsDiscovered != nil && *p.ModelsDiscovered == 0
}

type Model struct {
	ID            string   `json:"id"`
	ContextLength int      `json:"context_length"`
	Recipe        string   `json:"recipe"`
	Provider      string   `json:"cloud_provider"`
	Downloaded    bool     `json:"downloaded"`
	Labels        []string `json:"labels"`
	// MaxContextWindow is the model's own window. For a cloud model it is the
	// provider's, while ContextLength is the 4096 Lemonade "loaded" it at.
	MaxContextWindow int `json:"max_context_window"`
	// Size is the download size in GB as Lemonade's catalog reports it.
	Size float64 `json:"size"`
}

func (m Model) Cloud() bool { return m.Recipe == "cloud" || m.Provider != "" || IsCloudID(m.ID) }

// Window is the context window to show: the provider's for a cloud model, the
// configured one for a local model.
func (m Model) Window() int {
	if m.Cloud() {
		return m.MaxContextWindow
	}
	return m.ContextLength
}

// IsCloudID is true for hybrid too: nothing named hybrid is downloaded or
// loaded here. Whether hybrid sends turns off this PC depends on its models;
// ask HybridCloudModels.
func IsCloudID(id string) bool {
	return strings.HasPrefix(id, "fireworks.") || strings.HasPrefix(id, "amd.") || IsHybridID(id)
}

// IsProviderCloudID reports an id a cloud provider serves, which hybrid is not:
// gaia.llm.lemonade_client.cloud_model_provider, the rule automatic features use.
func IsProviderCloudID(id string) bool { return IsCloudID(id) && !IsHybridID(id) }

// ChatProviders are the places chat can run, in the order they are offered:
// this PC first, then the cloud providers Lemonade routes to.
var ChatProviders = []string{"local", "fireworks", "amd"}

// IsCloudProvider reports whether chat on provider leaves this PC.
func IsCloudProvider(provider string) bool { return provider != "" && IsCloudID(provider+".") }
func Label(provider string) string {
	switch provider {
	case "local":
		return "Local"
	case "fireworks":
		return "Fireworks AI"
	case "amd":
		return "AMD LLM Gateway"
	case HybridProvider:
		return "Hybrid routing"
	}
	return provider
}

// errProviderNotInstalled is Lemonade's 404 for a provider that was never
// registered. Configure shows the panel remedy; Clear treats it as already
// cleared so GAIA can still drop its own saved copy.
var errProviderNotInstalled = errors.New(
	"Cloud setup is unavailable: Lemonade has no cloud provider registered " +
		"for this provider yet. Connect it again from this panel, then try again",
)

// ErrUnreachable is returned when nothing answered at the Lemonade address, so
// a caller that knows Lemonade is not set up yet can say that instead.
var ErrUnreachable = errors.New("Lemonade did not respond. Start it, check its address, and retry")

type Client struct {
	BaseURL string
	HTTP    *http.Client
}

// errorEnvelope is Lemonade's error body shape.
type errorEnvelope struct {
	Error lemonadeError `json:"error"`
}

// lemonadeError is {"message","type"}, or a bare string as /install sends.
type lemonadeError struct {
	Message string `json:"message"`
	Type    string `json:"type"`
}

func (e *lemonadeError) UnmarshalJSON(b []byte) error {
	var s string
	if json.Unmarshal(b, &s) == nil {
		e.Message = s
		return nil
	}
	type plain lemonadeError
	return json.Unmarshal(b, (*plain)(e))
}

func New(base string) *Client {
	return &Client{ResolveBaseURL(base), &http.Client{Timeout: 45 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}}
}
func validateURL(raw string, loopback bool) error {
	u, err := url.Parse(raw)
	if err != nil || u.Hostname() == "" || u.User != nil || u.RawQuery != "" || u.Fragment != "" {
		return fmt.Errorf("Enter a base URL without credentials, query parameters, or fragments")
	}
	ip := net.ParseIP(u.Hostname())
	local := u.Hostname() == "localhost" || (ip != nil && ip.IsLoopback())
	if (u.Scheme != "https" && !(loopback && u.Scheme == "http" && local)) || (loopback && !local) {
		return fmt.Errorf("Use HTTPS for gateways; provider setup requires a loopback Lemonade server")
	}
	return nil
}
func (c *Client) request(ctx context.Context, method, path string, data any, result any) error {
	// Configuration changes are local administrative operations. Never send a
	// pasted key to an arbitrary remote Lemonade address or follow a redirect.
	base := c.current()
	if err := validateURL(base, true); err != nil {
		return err
	}
	if err := refuseRequestWithBody(method, path, data); err != nil {
		return err
	}
	var body io.Reader
	if data != nil {
		b, err := json.Marshal(data)
		if err != nil {
			return fmt.Errorf("Could not encode provider settings")
		}
		body = bytes.NewReader(b)
	}
	req, err := http.NewRequestWithContext(ctx, method, base+path, body)
	if err != nil {
		return fmt.Errorf("Invalid Lemonade address")
	}
	req.Header.Set("Content-Type", "application/json")
	key, err := APIKeyFor(ctx, base)
	if err != nil {
		return err
	}
	if key != "" {
		req.Header.Set("Authorization", "Bearer "+key)
	}
	resp, err := c.HTTP.Do(req)
	if err != nil {
		// Keep the transport's own words: a refused connection, a bad
		// address and a timeout are different problems to chase.
		return fmt.Errorf("%w: %v", ErrUnreachable, err)
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		var env errorEnvelope
		_ = json.NewDecoder(io.LimitReader(resp.Body, 4<<20)).Decode(&env)
		switch resp.StatusCode {
		case 401, 403:
			return fmt.Errorf("Authentication was rejected. Check the Lemonade or provider credential and retry")
		case 404:
			// A 404 from /install means the endpoint is missing, so the server
			// is older than the cloud API. On the auth routes, Lemonade uses a
			// 404 for a provider that was never registered, which is a setup
			// problem, not a version problem.
			if path != "/install" && strings.Contains(env.Error.Message, "is not installed") {
				return errProviderNotInstalled
			}
			if path == "/install" || env.Error.Type == "" || env.Error.Type == "not_found" {
				return fmt.Errorf("Cloud setup is unavailable: this Lemonade is older than %s, "+
					"the oldest version GAIA supports. %s", MinExternalVersion, UpgradeHint)
			}
			if env.Error.Message != "" {
				return fmt.Errorf("Lemonade rejected the operation (HTTP 404): %s", env.Error.Message)
			}
			return fmt.Errorf("Lemonade rejected the operation (HTTP 404). Check provider settings and retry")
		case 409:
			return fmt.Errorf("Lemonade has an environment key for this provider. It takes precedence; the pasted key was not saved. Leave the key blank to use it")
		default:
			if env.Error.Message != "" {
				return fmt.Errorf("Lemonade rejected the operation (HTTP %d): %s", resp.StatusCode, env.Error.Message)
			}
			return fmt.Errorf("Lemonade rejected the operation (HTTP %d). Check provider settings and retry", resp.StatusCode)
		}
	}
	if result != nil && json.NewDecoder(io.LimitReader(resp.Body, 4<<20)).Decode(result) != nil {
		return fmt.Errorf("Lemonade returned an invalid response")
	}
	return nil
}
func (c *Client) Providers(ctx context.Context) ([]Provider, error) {
	var reply struct {
		Cloud struct {
			Providers []Provider `json:"providers"`
		} `json:"cloud"`
	}
	err := c.request(ctx, "GET", "/system-info", nil, &reply)
	return reply.Cloud.Providers, err
}
func (c *Client) Models(ctx context.Context, provider string) ([]Model, error) {
	var reply struct {
		Data []struct {
			Model
			Downloaded *bool  `json:"downloaded"`
			Owner      string `json:"owned_by"`
			Meta       struct {
				Context int `json:"n_ctx"`
			} `json:"meta"`
		} `json:"data"`
	}
	if err := c.request(ctx, "GET", "/models?show_all=true", nil, &reply); err != nil {
		return nil, err
	}
	var out []Model
	for _, entry := range reply.Data {
		m := entry.Model
		if entry.Downloaded != nil {
			m.Downloaded = *entry.Downloaded
		} else if entry.Owner == "llamacpp" && entry.Meta.Context > 0 {
			// A standalone llama.cpp server describes its loaded model instead
			// of reporting Lemonade's download state. Explicit false still wins.
			m.Downloaded = true
			if m.ContextLength == 0 {
				m.ContextLength = entry.Meta.Context
			}
		}
		labeledChat, other := false, false
		for _, label := range m.Labels {
			switch label {
			case "embeddings", "image", "reranker", "audio", "tts", "stt":
				other = true
			case "chat":
				labeledChat = true
			}
		}
		// `chat` wins, as in isChatModel: FLM omni models are labeled `chat` and `audio`.
		if (other && !labeledChat) || m.ID == "" {
			continue
		}
		if provider == "local" {
			if !m.Cloud() && m.Downloaded {
				out = append(out, m)
			}
		} else if m.Cloud() && strings.HasPrefix(m.ID, provider+".") {
			out = append(out, m)
		}
	}
	return out, nil
}

// LoopbackChatModel checks an already configured compatible provider. Lemonade
// lists llama.cpp endpoints under the cloud recipe even when both servers are
// local. A dotted model name alone says nothing about where it runs.
func (c *Client) LoopbackChatModel(ctx context.Context, id string) (bool, error) {
	provider, name, ok := strings.Cut(id, ".")
	// A remote Lemonade endpoint cannot qualify as a local model. This is
	// a classification result, independent of errors fetching the catalog.
	localEndpoint := validateURL(c.BaseURL, true) == nil
	if !ok || name == "" || provider == "" || IsCloudID(id) || !localEndpoint {
		return false, nil
	}
	models, err := c.Models(ctx, provider)
	if err != nil {
		return false, err
	}
	for _, m := range models {
		if m.ID != id || m.Provider != provider {
			continue
		}
		providers, err := c.Providers(ctx)
		if err != nil {
			return false, err
		}
		for _, p := range providers {
			if p.Name == provider {
				return validateURL(p.BaseURL, true) == nil, nil
			}
		}
		break
	}
	return false, nil
}

func (c *Client) Configure(ctx context.Context, p Provider, key string) error {
	if p.Name != "fireworks" && p.Name != "amd" {
		return fmt.Errorf("Unknown provider")
	}
	if p.Name == "fireworks" && p.BaseURL != FireworksURL {
		return fmt.Errorf("Fireworks must use its official API endpoint")
	}
	if p.Name == "amd" && IsAMDGateway(p.BaseURL) && (p.Header != AMDGatewayAuthHeader || p.Prefix != "") {
		return fmt.Errorf("AMD's gateway authenticates with the %s header and no prefix", AMDGatewayAuthHeader)
	}
	if err := validateURL(p.BaseURL, false); err != nil {
		return err
	}
	if strings.TrimSpace(p.Header) == "" || strings.ContainsAny(p.Header+p.Prefix, "\r\n") {
		return fmt.Errorf("Enter a valid authentication header and prefix")
	}
	if ExternalModeActive() {
		return c.useRegistered(ctx, p, key)
	}
	target := c
	if key != "" {
		// Registration and key must land on the same server, and only one a key may reach.
		base, err := CredentialBaseURL(ctx, c.BaseURL)
		if err != nil {
			return err
		}
		target = &Client{BaseURL: base, HTTP: c.HTTP}
	}
	data := map[string]any{"backend": "cloud", "provider": p.Name, "base_url": p.BaseURL, "auth_header_name": p.Header, "auth_header_prefix": p.Prefix, "wire_format": "openai"}
	if err := target.request(ctx, "POST", "/install", data, nil); err != nil {
		return err
	}
	if key != "" {
		return target.request(ctx, "POST", "/cloud/auth", map[string]string{"provider": p.Name, "api_key": key}, nil)
	}
	return nil
}

// useRegistered is Configure on the user's own server: GAIA registers nothing
// there and hands it no key, so it succeeds only when the provider is already
// registered with these settings and the user pasted no key.
func (c *Client) useRegistered(ctx context.Context, p Provider, key string) error {
	what := "register " + Label(p.Name) + " there"
	if key != "" {
		return RefuseSetupChange("hand it your " + Label(p.Name) + " key")
	}
	providers, err := c.Providers(ctx)
	if err != nil {
		return err
	}
	for _, have := range providers {
		if have.Name != p.Name {
			continue
		}
		// Header and prefix count only when the server reports them.
		same := strings.EqualFold(strings.TrimRight(have.BaseURL, "/"), strings.TrimRight(p.BaseURL, "/")) &&
			(have.Header == "" || (strings.EqualFold(have.Header, p.Header) && have.Prefix == p.Prefix))
		if same {
			return nil
		}
		what = "change its " + Label(p.Name) + " settings"
	}
	return RefuseSetupChange(what)
}

func (c *Client) Clear(ctx context.Context, provider string) error {
	if provider != "fireworks" && provider != "amd" {
		return fmt.Errorf("Unknown provider")
	}
	// The user's own server keeps its key; the caller still forgets GAIA's copy.
	if ExternalModeActive() {
		return nil
	}
	err := c.request(ctx, "DELETE", "/cloud/auth/"+provider, nil, nil)
	if errors.Is(err, errProviderNotInstalled) {
		// Lemonade has nothing to clear; GAIA's saved copy still must go.
		return nil
	}
	return err
}
