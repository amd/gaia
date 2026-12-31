// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package client

import (
	"context"
	"net/http"
	"net/url"
	"strconv"
)

// SkillSource is where a skill comes from: a link, or a zip or folder on this PC.
type SkillSource struct {
	Link string
	Path string
}

// SkillPreview is what a source holds. Pin goes back on add, so what lands is
// what was shown.
type SkillPreview struct {
	Source  string              `json:"source"`
	Pin     string              `json:"pin"`
	Warning string              `json:"warning"`
	Skills  []SkillPreviewEntry `json:"skills"`
}

// SkillPreviewEntry is one skill in a preview.
type SkillPreviewEntry struct {
	Name        string `json:"name"`
	Description string `json:"description"`
	Version     string `json:"version"`
	HasCode     bool   `json:"has_code"`
	Permissions []struct {
		Grant string `json:"grant"`
		Text  string `json:"text"`
	} `json:"permissions"`
	PermissionsUnreadable bool     `json:"permissions_unreadable"`
	Verdict               string   `json:"verdict"`
	Findings              []string `json:"findings"`
	Installed             bool     `json:"installed"`
	InstalledVersion      string   `json:"installed_version"`
	InstalledFrom         string   `json:"installed_from"`
	Update                bool     `json:"update"`
	Error                 string   `json:"error"`
	// Safety and CheckID are set for a package on this PC: what its safety check
	// says so far, and what to follow while the review runs.
	Safety  *SkillSafety `json:"safety"`
	CheckID string       `json:"check_id"`
	// Untested names what GAIA hasn't tested about this kind of package.
	Untested []string `json:"untested"`
}

// SkillAddResult is what an add did; Failed maps a skill to why it was not added.
type SkillAddResult struct {
	Added []struct {
		Name    string `json:"name"`
		Updated bool   `json:"updated"`
	} `json:"added"`
	Failed map[string]string `json:"failed"`
}

// SkillAdder is implemented by a transport whose daemon adds skills, whichever
// agent program runs.
type SkillAdder interface {
	PreviewSkills(ctx context.Context, src SkillSource) (SkillPreview, error)
	AddSkills(ctx context.Context, src SkillSource, preview SkillPreview, allowCode, replace bool) (SkillAddResult, error)
}

// PreviewSkills lists and audits what src holds. It writes nothing.
func (s skillsDaemon) PreviewSkills(ctx context.Context, src SkillSource) (SkillPreview, error) {
	var out SkillPreview
	if src.Path != "" {
		return out, s.postSkills(ctx, "package/preview", url.Values{"path": {src.Path}}, nil, &out)
	}
	return out, s.postSkills(ctx, "link/preview", nil, map[string]any{"url": src.Link}, &out)
}

// AddSkills adds everything preview showed. replace also replaces a skill of the
// same name that came from somewhere else.
func (s skillsDaemon) AddSkills(
	ctx context.Context, src SkillSource, preview SkillPreview, allowCode, replace bool,
) (SkillAddResult, error) {
	var out SkillAddResult
	if src.Path == "" {
		return out, s.postSkills(ctx, "link/add", nil, map[string]any{
			"url": src.Link, "pin": preview.Pin, "allow_code": allowCode, "force": replace,
		}, &out)
	}
	form := url.Values{
		"path": {src.Path}, "pin": {preview.Pin}, "allow_code": {strconv.FormatBool(allowCode)},
	}
	if replace {
		for _, sk := range preview.Skills {
			form.Add("replace", sk.Name)
		}
	}
	return out, s.postSkills(ctx, "package/add", form, nil, &out)
}

func (s skillsDaemon) postSkills(ctx context.Context, route string, form url.Values, body any, out any) error {
	if form == nil {
		return s.skills(ctx, http.MethodPost, route, body, out)
	}
	return s.skillsRaw(ctx, http.MethodPost, route, []byte(form.Encode()), "application/x-www-form-urlencoded", out)
}
