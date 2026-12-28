// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package root

import (
	"context"
	"fmt"
	"time"

	tea "github.com/charmbracelet/bubbletea"

	"github.com/amd/gaia/tui/internal/catalog"
	"github.com/amd/gaia/tui/internal/control"
	"github.com/amd/gaia/tui/internal/ui/chat"
	"github.com/amd/gaia/tui/internal/ui/preflight"
)

// What a /features change says about taking effect: one line per way the agent runs.
const (
	// featuresDivider is the line a relaunched transcript continues under.
	featuresDivider       = "Restarted the agent with your new features. It does not see the conversation above this line."
	featuresRestarting    = "Restarting the agent so your features take effect."
	featuresDaemonRestart = "The GAIA daemon runs this agent, so your features take effect once it restarts: " +
		"run `gaia daemon restart`, then start a new chat."
	featuresNotApplied = "Your features are saved, but this agent is still running with the earlier ones. " +
		"They take effect the next time you start GAIA."
)

// featureTwinTimeout bounds asking Lemonade for a text-only build from the update loop.
const featureTwinTimeout = 5 * time.Second

// featureChatModel is model as the saved features run it (preflight.FeatureChatModel).
// A var so tests need no server.
var featureChatModel = func(model string) string {
	ctx, cancel := context.WithTimeout(context.Background(), featureTwinTimeout)
	defer cancel()
	return preflight.FeatureChatModel(ctx, "", model)
}

// syncChatModel points the saved chat model at the build the saved features run.
var syncChatModel = func() error {
	ctx, cancel := context.WithTimeout(context.Background(), featureTwinTimeout)
	defer cancel()
	_, err := preflight.SyncChatModel(ctx)
	return err
}

// featuresNoticeDue reports whether the one-time notice is still to be shown, and
// the setup it describes. A var so tests can fail the check.
var featuresNoticeDue = preflight.FeaturesNoticeForLaunch

// markFeaturesNoticeSeen saves that the one-time notice was shown. A var so tests can fail it.
var markFeaturesNoticeSeen = func() error {
	_, err := preflight.MarkFeaturesNoticeSeen()
	return err
}

// recordHarnessLaunch saves the mode this launch runs. A var so tests can fail it.
var recordHarnessLaunch = func(setup catalog.HarnessSetup) error {
	_, err := preflight.RecordHarnessLaunch(setup)
	return err
}

// noteAutomaticFeatures records the mode this launch runs and tells the user,
// once, when GAIA now runs less than the Full an earlier launch ran. A record
// or notice that could not be saved lets the notice show again next start.
// A failure to check or to save is said in the transcript, not only logged, so
// the user knows why the notice is missing or came back.
func (m *FlagshipModel) noteAutomaticFeatures(agent catalog.Agent, c chat.ChatModel) chat.ChatModel {
	if agent.ID != catalog.FlagshipID || m.featuresNoticeShown {
		return c
	}
	model := m.launchModel(agent)
	if m.useClaude {
		model = m.claudeModel
	}
	setup, due, err := featuresNoticeDue(model, m.useClaude)
	if err != nil {
		control.Logf("features: cannot tell whether the features notice is due: %v", err)
		return c.WithNotice(fmt.Sprintf("GAIA couldn't check your Features setting: %v. Open /features to see what's on.", err))
	}
	if err := recordHarnessLaunch(setup); err != nil {
		control.Logf("features: could not save %s, so the features notice may show again next time: %v",
			catalog.HarnessLastModeKey, err)
		// Said in the transcript too (#9639), and whether or not the notice is
		// due: the launch record is what a later drop is told against, so a
		// user whose disk is full should know it was not kept.
		c = c.WithNotice(fmt.Sprintf(
			"GAIA couldn't save which Features mode this start ran, so a later change may not be announced: %v. Check that ~/.gaia/config.json is writable.", err))
	}
	if !due {
		return c
	}
	m.featuresNoticeShown = true
	if err := markFeaturesNoticeSeen(); err != nil {
		control.Logf("features: could not save %s, so the features notice will show again next time: %v",
			catalog.FeaturesNoticeSeenKey, err)
		return c.WithFeaturesNotice(setup).WithNotice(fmt.Sprintf(
			"GAIA couldn't save that you've seen this, so it will show again next start: %v. Check that ~/.gaia/config.json is writable.", err))
	}
	return c.WithFeaturesNotice(setup)
}

// featuresRelaunch is what a cancelled relaunch puts back: the models the
// running agent is on.
type featuresRelaunch struct {
	provider, last, launch string
}

// relaunchForFeatures restarts the running agent after /features saved a
// change, through the same gate and launch an /agent switch uses; both agents
// read their features only when they start.
func (m FlagshipModel) relaunchForFeatures() (tea.Model, tea.Cmd) {
	if m.chat == nil {
		return m, nil
	}
	if m.agent.Transport == catalog.TransportDaemon {
		m.chat.AppendStatus(featuresDaemonRestart)
		return m, nil
	}
	m.chat.AppendStatus(featuresRestarting)
	provider, last := m.last.get()
	m.featuresRelaunch = &featuresRelaunch{provider: provider, last: last, launch: m.model}
	m.followImageReading()
	transcript := append([]chat.Message(nil), m.chat.Messages()...)
	m.pendingTranscript = append(transcript, chat.Message{Role: chat.RoleStatus, Content: featuresDivider})
	return m.beginPreflight(m.agent)
}

// abandonFeaturesRelaunch puts back the models the running agent is on, after
// a relaunch that did not happen.
func (m *FlagshipModel) abandonFeaturesRelaunch() {
	back := m.featuresRelaunch
	m.featuresRelaunch = nil
	if m.last != nil {
		m.last.set(back.provider, back.last)
	}
	m.model = back.launch
}

// followImageReading moves the launch's model and the remembered one between a
// model and its text-only twin, as the saved features run them.
func (m *FlagshipModel) followImageReading() {
	if m.useClaude {
		return
	}
	if m.model != "" {
		m.model = featureChatModel(m.model)
	}
	if provider, model := m.last.get(); model != "" {
		if now := featureChatModel(model); now != model {
			m.last.set(provider, now)
		}
	}
}

// settleChatModel runs once the gate has passed, so Lemonade answers: a
// text-only twin it could not be asked for at startup is set up now.
func (m *FlagshipModel) settleChatModel(agent catalog.Agent) {
	if agent.ID != catalog.FlagshipID || m.useClaude {
		return
	}
	if err := syncChatModel(); err != nil {
		control.Logf("features: the saved chat model was not matched to the saved features: %v", err)
	}
	m.followImageReading()
}
