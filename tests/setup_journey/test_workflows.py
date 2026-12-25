# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What the setup journey's workflows must keep true, plus its small checker."""

import importlib.util
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO / ".github" / "workflows"
OS_MATRIX = {"windows-latest", "macos-latest", "ubuntu-24.04"}
WALK = "Walk first-run setup, and every screen on a slow model server"
DRAFT_GATE = "contains(github.event.pull_request.labels.*.name, 'ready_for_ci')"


def _load(name: str):
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def _checker():
    path = REPO / "installer" / "headless" / "check_real_setup.py"
    spec = importlib.util.spec_from_file_location("check_real_setup", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestPrJourney:
    wf = _load("test_setup_journey.yml")
    job = wf["jobs"]["journey"]

    def test_runs_on_prs_and_dispatch_and_covers_its_own_paths(self):
        triggers = self.wf[True]
        assert set(triggers) == {"pull_request", "workflow_dispatch"}
        paths = triggers["pull_request"]["paths"]
        for path in (
            ".github/workflows/test_setup_journey.yml",
            "installer/headless/**",
            "src/gaia/installer/**",
            "src/gaia/llm/lemonade_embedded.py",
            "src/gaia/llm/gpu_memory.py",
            "src/gaia/ui/setup*",
            "src/gaia/ui/routers/providers.py",
            "src/gaia/ui/routers/system.py",
            "src/gaia/apps/webui/**",
            "tests/setup_journey/**",
        ):
            assert path in paths

    def test_three_oses_none_cancelling_the_others_behind_the_draft_gate(self):
        assert set(self.job["strategy"]["matrix"]["os"]) == OS_MATRIX
        assert self.job["strategy"]["fail-fast"] is False
        assert DRAFT_GATE in self.job["if"]
        # Read-only; actions: read is for fetching main's gaiacpp build.
        assert self.wf["permissions"] == {"contents": "read", "actions": "read"}

    def test_the_gaiacpp_journeys_get_a_real_gaiacpp(self):
        names = [s.get("name", "") for s in self.job["steps"]]
        fetch = self.job["steps"][names.index("Fetch main's gaiacpp")]
        assert names.index("Fetch main's gaiacpp") < names.index(WALK)
        assert "util/fetch_ci_gaiacpp.py" in fetch["run"]
        assert "GAIA_E2E_GAIACPP=" in fetch["run"]
        journeys = (
            REPO / "src" / "gaia" / "apps" / "webui" / "e2e" / "setup.journey.ts"
        ).read_text(encoding="utf-8")
        assert "Customize picks gaiacpp" in journeys
        # On CI a missing gaiacpp fails those journeys; it never skips them.
        assert "test.skip(!GAIACPP && !process.env.CI" in journeys

    def test_the_slow_server_journeys_run_and_cover_every_settings_page(self):
        e2e = REPO / "src" / "gaia" / "apps" / "webui" / "e2e"
        config = (e2e / "playwright.config.ts").read_text(encoding="utf-8")
        assert "['setup.journey.ts', 'server.journey.ts']" in config
        journeys = (e2e / "server.journey.ts").read_text(encoding="utf-8")
        # The app's own list, so a new page can't be left out.
        assert "of SETTINGS_GROUPS" in journeys
        for server in ("slowFake(SLOW_SECONDS)", "slowFake(HUNG_SECONDS)", "stopFake"):
            assert server in journeys

    def test_nothing_hides_a_failure(self):
        assert "continue-on-error" not in (
            WORKFLOWS / "test_setup_journey.yml"
        ).read_text(encoding="utf-8")

    def test_the_assistant_is_mirrored_once_not_fetched_live_by_every_test(self):
        # ~20 live 150 MB downloads per OS left tests stuck on "Downloading".
        names = [s.get("name", "") for s in self.job["steps"]]
        mirror = names.index("Mirror the GAIA assistant from the hub")
        walk = names.index(WALK)
        assert mirror < walk
        assert "hub_mirror.py" in self.job["steps"][mirror]["run"]
        assert "GAIA_E2E_HUB_MIRROR" in self.job["steps"][walk]["env"]

    def test_uploads_screenshots_even_when_a_journey_fails(self):
        uploads = [
            s for s in self.job["steps"] if "upload-artifact" in str(s.get("uses"))
        ]
        names = [s["with"]["name"] for s in uploads]
        assert any("screens" in n and "matrix.os" in n for n in names)
        assert all(s["if"] == "always()" for s in uploads)


class TestNightlyDownload:
    wf = _load("test_setup_real_download.yml")
    job = wf["jobs"]["download"]

    def test_scheduled_on_three_oses_with_no_cache(self):
        assert "schedule" in self.wf[True] and "workflow_dispatch" in self.wf[True]
        assert set(self.job["strategy"]["matrix"]["os"]) == OS_MATRIX
        text = (WORKFLOWS / "test_setup_real_download.yml").read_text(encoding="utf-8")
        assert "actions/cache" not in text and "cache: " not in text

    def test_never_passes_chat_model_to_a_real_init(self):
        # `gaia init` exits 2 on --chat-model without --check.
        runs = [s.get("run", "") for s in self.job["steps"]]
        init = next(r for r in runs if "gaia.cli init" in r)
        assert "--chat-model" not in init and "--yes" in init
        assert any("config set default_model" in r for r in runs)


class TestInstallerSetupPhase:
    wf = _load("test_installers_headless.yml")

    def _rows(self, job):
        return self.wf["jobs"][job]["strategy"]["matrix"]["include"]

    def test_only_desktop_rows_opt_in_and_never_the_upgrade(self):
        rows = self._rows("windows") + self._rows("posix")
        chosen = {r["row"] for r in rows if r.get("setup")}
        assert chosen == {
            "win-setup-ui",
            "win-setup-both",
            "win-agent-ui-exe",
            "mac-arm64-agent-ui-dmg",
            "ubuntu22-agent-ui-deb",
            "ubuntu24-agent-ui-deb",
            "ubuntu22-appimage",
            "ubuntu24-appimage",
        }

    def test_only_a_pushed_tag_runs_it(self):
        for job in ("windows", "posix"):
            guard = self.wf["jobs"][job]["env"]["SETUP_PHASE"]
            assert "github.event_name == 'push'" in guard
            assert "github.ref_type == 'tag'" in guard
            assert "matrix.setup == true" in guard

    def test_no_row_lists_it_so_prs_never_run_it(self):
        for row in self._rows("windows") + self._rows("posix"):
            assert "setup" not in row["phases"].split()

    def test_the_older_release_handling_stays(self):
        for script in ("posix-journey.sh", "windows-journey.ps1"):
            text = (REPO / "installer" / "headless" / script).read_text(
                encoding="utf-8"
            )
            assert "GAIA_SKIP_GAIA_INIT" in text and "setup" in text


class TestJourneyScriptChecks:
    """The hardware journeys' own assertions, which no PR lane can execute."""

    def _script(self, name: str) -> str:
        return (REPO / "installer" / "headless" / name).read_text(encoding="utf-8")

    def test_the_windows_flm_check_matches_the_refusal_sentence(self):
        text = self._script("windows-journey.ps1")
        # Both fragments, on one line: a bare FastFlowLM progress line is not a refusal.
        assert "FastFlowLM.*isn't ready|isn't ready.*FastFlowLM" in text
        assert "-Pattern 'FastFlowLM' -Quiet" not in text
        assert "-not $pulls -and -not $refusedFastFlow" in text
        # A hang is still a failure: bounded exits 124 and neither refusal matches.
        assert "$journey bounded --seconds 300" in text

    def test_the_fedora_init_keeps_the_one_shot_request_log(self):
        text = self._script("posix-journey.sh")
        assert 'rm -f "${LOGS}/fake-requests.jsonl"' not in text
        assert "init-fake-requests.jsonl" in text
        # The init checks read this run's slice; the one-shot's lines stay in place.
        assert text.count('"${requests}"') >= 3
        assert 'tail -n "+$((before + 1))" "${LOGS}/fake-requests.jsonl"' in text

    def test_the_install_sh_branch_has_no_stale_comment(self):
        text = self._script("posix-journey.sh")
        assert "The extra checks need the same PATH" not in text


class TestChecker:
    GOOD_PLAN = {
        "chat_model": {"id": "Small", "downloaded": True},
        "lemonade": {"reachable": True},
    }

    def test_a_finished_setup_has_no_problems(self):
        assert not _checker().problems_with_setup(
            {"ready": True}, self.GOOD_PLAN, "Small"
        )

    @pytest.mark.parametrize(
        ("check", "plan", "says"),
        [
            ({"ready": False, "stage": "load", "reasons": ["no"]}, GOOD_PLAN, "load"),
            ({"ready": True}, {**GOOD_PLAN, "chat_model": {"id": "Big"}}, "Big"),
            ({"ready": True}, {**GOOD_PLAN, "lemonade": {"reachable": False}}, "reach"),
        ],
    )
    def test_says_what_is_wrong(self, check, plan, says):
        problems = _checker().problems_with_setup(check, plan, "Small")
        assert problems and says in " ".join(problems)

    def test_a_used_home_is_not_cold(self, tmp_path):
        cache = tmp_path / "hub"
        assert _checker().problems_with_cold_start(tmp_path, cache) == []
        (cache / "models--a--b").mkdir(parents=True)
        (tmp_path / ".gaia").mkdir()
        assert len(_checker().problems_with_cold_start(tmp_path, cache)) == 2
