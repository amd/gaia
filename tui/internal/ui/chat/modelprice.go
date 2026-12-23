// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package chat

import (
	_ "embed"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"github.com/amd/gaia/tui/internal/gaiahome"
)

// Turning measured tokens into money.
//
// Two rules decide what may appear here. A rate is either the provider's own
// published number or the user's own; nothing is ever estimated, interpolated
// from a neighbouring model, or carried over from a family member. And a model
// with no rate shows tokens and no dollars — an absent figure sends the reader
// to look it up, where a guessed one just quietly prices their month wrong.
//
// Staleness is handled by disclosure rather than by refusing to have an
// opinion: every dollar figure is rendered with the date its rate was read.
//
// A user file overrides the built-ins for any model, read fresh each time:
//
//	~/.gaia/model-prices.json
//	{
//	  "fireworks.glm-5p3": {
//	    "input_per_mtok": 1.40, "output_per_mtok": 4.40, "cached_per_mtok": 0.26
//	  }
//	}
//
// Matching there is exact, then longest-prefix, so one entry can cover a family.
// A built-in rate matches exactly: a new model never takes its family's price.

//go:embed model_prices.json
var builtinPricesJSON []byte

// builtinPrices are Fireworks' published serverless rates, generated from
// src/gaia/llm/pricing.py by util/gen_tui_prices.py.
//
// The date is rendered next to every dollar figure, and a model that is not in
// the table shows tokens only: a wrong number is worse than an absent one.
var builtinPrices, pricesAsOf, pricesSource = mustLoadBuiltinPrices()

func mustLoadBuiltinPrices() (models map[string]modelPrice, asOf, source string) {
	var doc struct {
		AsOf   string                `json:"as_of"`
		Source string                `json:"source"`
		Models map[string]modelPrice `json:"models"`
	}
	if err := json.Unmarshal(builtinPricesJSON, &doc); err != nil {
		panic("chat: embedded model_prices.json is unreadable: " + err.Error())
	}
	if doc.AsOf == "" || doc.Source == "" || len(doc.Models) == 0 {
		panic("chat: embedded model_prices.json names no date, source or models")
	}
	return doc.Models, doc.AsOf, doc.Source
}

// modelPrice is a rate card in dollars per million tokens.
type modelPrice struct {
	InputPerMTok  float64 `json:"input_per_mtok"`
	OutputPerMTok float64 `json:"output_per_mtok"`
	// CachedPerMTok is charged for the cached part of the prompt. Zero means
	// cached input is free, which is a real offer some providers make — absent
	// means "same as input", so the two cases are written differently.
	CachedPerMTok *float64 `json:"cached_per_mtok,omitempty"`
	Currency      string   `json:"currency,omitempty"`

	// fromUser marks a rate that came from the user's own file rather than the
	// built-in table, so the view can say which it quoted.
	fromUser bool
}

// source names where this rate came from, for the line under the cost.
func (p modelPrice) source() string {
	if p.fromUser {
		return "your model-prices.json"
	}
	return "published rates as of " + pricesAsOf
}

// totalUSD is the bill as a number, for callers that render it themselves.
func (p modelPrice) totalUSD(in, cached, out int) float64 {
	uncachedUSD, cachedUSD, outUSD := p.split(in, cached, out)
	return uncachedUSD + cachedUSD + outUSD
}

// split is one bill broken into the three things that are charged for.
// Written once: the clamp and the cached-rate rule are billing policy, and a
// second copy is a second place for them to drift.
func (p modelPrice) split(in, cached, out int) (uncachedUSD, cachedUSD, outUSD float64) {
	uncached := in - cached
	if uncached < 0 {
		uncached = 0
	}
	cachedRate := p.InputPerMTok
	if p.CachedPerMTok != nil {
		cachedRate = *p.CachedPerMTok
	}
	return perMTok(uncached, p.InputPerMTok),
		perMTok(cached, cachedRate),
		perMTok(out, p.OutputPerMTok)
}

// format renders the cost of one token bill.
func (p modelPrice) format(in, cached, out int) string {
	cur := p.Currency
	if cur == "" {
		cur = "USD"
	}
	uncachedUSD, cachedUSD, outUSD := p.split(in, cached, out)
	parts := []string{fmt.Sprintf("$%.4f %s", p.totalUSD(in, cached, out), cur)}
	if cached > 0 {
		parts = append(parts, fmt.Sprintf("(input $%.4f + cached $%.4f + output $%.4f)",
			uncachedUSD, cachedUSD, outUSD))
	}
	return strings.Join(parts, "  ")
}

// costHelp explains where rates come from and how to set your own.
//
// Reachable as "/cost help" because the readout points there — a readout that
// names a command which does not exist sends the question to the agent as a
// chat message, which is worse than saying nothing.
func costHelp(model string) string {
	var b strings.Builder
	b.WriteString("Where cost figures come from\n\n")
	b.WriteString("  Token counts are measured — every figure is summed from what the\n")
	b.WriteString("  backend reported for each turn. Nothing is estimated.\n\n")
	// Every built-in rate is Fireworks', so citing that page to anyone else
	// sends them to a price table that does not cover their model.
	if model == "" || strings.HasPrefix(model, "fireworks.") {
		fmt.Fprintf(&b, "  Rates are the provider's published serverless prices, read on %s:\n", pricesAsOf)
		fmt.Fprintf(&b, "  %s\n\n", pricesSource)
		b.WriteString("  A model with no published rate here shows tokens and no dollars,\n")
		b.WriteString("  rather than a guess.\n\n")
	} else {
		b.WriteString("  GAIA carries no published rates for this model, so it shows tokens\n")
		b.WriteString("  and no dollars rather than a guess — until you set a rate below.\n\n")
	}
	b.WriteString("To set your own rate — a negotiated price, a tier not listed, or a\n")
	b.WriteString("correction after the provider moves its prices:\n\n")
	fmt.Fprintf(&b, "  %s\n", priceFilePath())
	b.WriteString("  {\n")
	if model != "" {
		fmt.Fprintf(&b, "    %q: {\n", model)
	} else {
		b.WriteString("    \"fireworks.glm-5p3\": {\n")
	}
	b.WriteString("      \"input_per_mtok\": 1.40,\n")
	b.WriteString("      \"output_per_mtok\": 4.40,\n")
	b.WriteString("      \"cached_per_mtok\": 0.26\n")
	b.WriteString("    }\n  }\n\n")
	b.WriteString("  Dollars per million tokens. Your file wins over the published rates.\n")
	b.WriteString("  Keys match exactly first, then by longest prefix, so one entry can\n")
	b.WriteString("  cover a family. Omitting cached_per_mtok bills cached input at the\n")
	b.WriteString("  full input rate; setting it to 0 means cached input is free — those\n")
	b.WriteString("  are different offers, so they are written differently.\n\n")
	b.WriteString("  GAIA_MODEL_PRICES overrides the path above.\n")
	return b.String()
}

func perMTok(tokens int, ratePerMTok float64) float64 {
	return float64(tokens) / 1_000_000 * ratePerMTok
}

// priceFilePath is where the rate card lives.
func priceFilePath() string {
	if p := strings.TrimSpace(os.Getenv("GAIA_MODEL_PRICES")); p != "" {
		return p
	}
	if home := strings.TrimSpace(os.Getenv("GAIA_HOME")); home != "" {
		return filepath.Join(gaiahome.ExpandPath(home), "model-prices.json")
	}
	h, err := os.UserHomeDir()
	if err != nil {
		return ""
	}
	return filepath.Join(h, ".gaia", "model-prices.json")
}

// lookupPrice returns the rate card for a model, or nil when none is known.
//
// The user's file wins over the built-in table: a negotiated rate, a tier this
// table does not model, or a correction after the provider moves its prices all
// have to be expressible without waiting for a release. Falling back to the
// built-ins means the common case needs no configuration at all.
//
// Read on every call rather than cached: editing the file is how a user
// corrects a rate, and a readout that keeps quoting the old one until restart
// is the same staleness problem by another route.
func lookupPrice(model string) *modelPrice {
	table, _ := userPriceTable()
	if p := lookupIn(table, model); p != nil {
		p.fromUser = true
		return p
	}
	if p, ok := builtinPrices[model]; ok {
		return &p
	}
	return nil
}

// userPriceTable is ~/.gaia/model-prices.json.
//
// The error is non-nil only when a file is there and could not be used. No
// file at all is the ordinary case and not a problem — see priceFileProblem
// for why the difference has to reach the user.
func userPriceTable() (map[string]modelPrice, error) {
	path := priceFilePath()
	if path == "" {
		return nil, nil
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		if os.IsNotExist(err) {
			return nil, nil
		}
		return nil, fmt.Errorf("reading %s: %w", path, err)
	}
	var table map[string]modelPrice
	if err := json.Unmarshal(raw, &table); err != nil {
		return nil, fmt.Errorf("parsing %s: %w", path, err)
	}
	return table, nil
}

// priceFileProblem is the reason the user's rate card was ignored, or nil.
//
// A typo in that file used to present as "no price configured" — so the user
// went and edited a file that was already being discarded, with nothing
// anywhere to tell them why. A rate the user set and a rate that failed to
// load are different states and the readout has to say which.
func priceFileProblem() error {
	_, err := userPriceTable()
	return err
}

// lookupIn resolves a model against one table: exact match, then longest prefix.
func lookupIn(table map[string]modelPrice, model string) *modelPrice {
	if len(table) == 0 {
		return nil
	}
	if p, ok := table[model]; ok {
		return &p
	}
	// Longest prefix, so "fireworks." can price a whole family without listing
	// every router under it.
	best, bestLen := (*modelPrice)(nil), -1
	for key, p := range table {
		if strings.HasPrefix(model, key) && len(key) > bestLen {
			entry := p
			best, bestLen = &entry, len(key)
		}
	}
	return best
}
