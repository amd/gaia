# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""``GET /api/skills`` lists what the GAIA agent can load, never the dev-only skill."""

import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import gaia.skills
import gaia.skills.listing
from gaia.skills.errors import SkillError
from gaia.ui.routers import skills as skills_router

#: The desktop app's own peer, so the router's local-PC guard lets it through.
LOCAL_PEER = ("127.0.0.1", 50000)


def _app():
    app = FastAPI()
    app.include_router(skills_router.router)
    return app


@pytest.fixture
def client():
    return TestClient(_app(), client=LOCAL_PEER)


def _fake_agent_module(monkeypatch, skill_dirs):
    mod = types.ModuleType("gaia_reference.agent")
    mod.ENGINEERING_SKILL = "gaia-harness-engineering"
    mod.GaiaAgent = type("GaiaAgent", (), {"SKILL_DIRS": skill_dirs})
    monkeypatch.setitem(sys.modules, "gaia_reference.agent", mod)


def _skill(name, **kw):
    return SimpleNamespace(
        name=name,
        description=kw.get("description", ""),
        version=kw.get("version"),
        security_tier=kw.get("tier", "experimental"),
        tool_names=kw.get("tools", ()),
        root=kw.get("root"),
    )


def test_lists_with_the_agents_roots_and_excludes_engineering(client, monkeypatch):
    _fake_agent_module(monkeypatch, ["/bundled/a", "/bundled/b"])
    seen = {}

    class FakeManager:
        def __init__(self, **kwargs):
            seen.update(kwargs)
            self.discovery_errors = {"/bad/SKILL.md": "missing name"}

        def reload(self):
            return {
                "zeta": _skill("zeta", root="claude-import", tools=("t1",)),
                "alpha": _skill(
                    "alpha", description="A", version="1.0", tier="verified"
                ),
            }

    monkeypatch.setattr(gaia.skills, "SkillManager", FakeManager)
    project = Path("/work/repo")
    monkeypatch.setattr(gaia.skills.listing, "default_project_dir", lambda: project)
    from gaia_reference.agent import ENGINEERING_SKILL, GaiaAgent

    body = gaia.skills.listing.skills_listing_for_agent(GaiaAgent, (ENGINEERING_SKILL,))
    # The project root, as the agent maps it, so its .claude/skills list alike.
    assert seen == {
        "agent_skill_dirs": ["/bundled/a", "/bundled/b"],
        "excluded_names": ("gaia-harness-engineering",),
        "project_dir": project,
    }
    assert body["invalid"] == {"/bad/SKILL.md": "missing name"}
    assert body["skills"] == [
        {
            "name": "alpha",
            "description": "A",
            "version": "1.0",
            "tier": "verified",
            "tools": [],
            "path": "",
            "always_on": False,
            "source": None,
        },
        {
            "name": "zeta",
            "description": "",
            "version": None,
            "tier": "experimental",
            "tools": ["t1"],
            "path": "claude-import",
            "always_on": False,
            "source": "claude-import",
        },
    ]


def test_a_manifest_marks_always_on_skills_without_changing_discovery(
    client, monkeypatch, tmp_path
):
    """The manifest, not the skill name or description, determines the badge."""
    manifest = tmp_path / "gaia-agent.yaml"
    manifest.write_text("skills:\n  - gaia-voice\n", encoding="utf-8")
    _fake_agent_module(monkeypatch, [str(tmp_path)])
    from gaia_reference.agent import GaiaAgent

    GaiaAgent.SKILL_MANIFEST = str(manifest)

    class FakeManager:
        discovery_errors = {}

        def __init__(self, **_kwargs):
            pass

        def reload(self):
            return {
                "gaia-voice": _skill("gaia-voice"),
                "normal-skill": _skill("normal-skill"),
            }

    monkeypatch.setattr(gaia.skills, "SkillManager", FakeManager)
    listing = gaia.skills.listing.skills_listing_for_agent(GaiaAgent)
    by_name = {s["name"]: s for s in listing["skills"]}
    assert by_name["gaia-voice"]["always_on"] is True
    assert by_name["normal-skill"]["always_on"] is False


class _FakeHandle:
    """What ``acquire_handle`` returns for a running Hub-binary flagship."""

    def __init__(self, api_version, payload=None, error=None):
        self.api_version = api_version
        self._payload = payload
        self._error = error

    def proxy(self):
        handle = self

        class _Proxy:
            def skills(self):
                if handle._error is not None:
                    raise handle._error
                return handle._payload

        return _Proxy()


def _no_agent_package(monkeypatch, handle=None, acquire_error=None):
    """The Hub-binary install: no ``gaiapy`` package beside the UI."""
    from gaia.ui.sidecar import daemon_client

    monkeypatch.setitem(sys.modules, "gaia_reference.agent", None)
    calls = []

    def acquire(agent_id):
        calls.append(agent_id)
        if acquire_error is not None:
            raise acquire_error
        return handle

    monkeypatch.setattr(daemon_client, "acquire_handle", acquire)
    return calls


def test_a_hub_binary_agent_lists_its_skills_through_the_daemon(client, monkeypatch):
    """The bundled skills live inside the binary; the page used to say the agent
    was not installed and to run ``gaia init``, which changed nothing."""
    payload = {
        "skills": [
            {
                "name": "web-research",
                "description": "Research",
                "version": "1.0",
                "tier": "verified",
                "tools": [],
                "path": "",
            }
        ],
        "invalid": {},
    }
    calls = _no_agent_package(monkeypatch, handle=_FakeHandle("2.17", payload))

    resp = client.get("/api/skills")

    assert resp.status_code == 200, resp.text
    assert resp.json() == payload
    assert calls == ["gaia"]


def test_gaiacpp_lists_its_own_skills_with_the_python_agent_installed(
    client, monkeypatch
):
    """A pip install has the Python agent beside gaiacpp; its skills aren't what runs."""
    from gaia.daemon.sidecars import fetch

    payload = {
        "skills": [
            {
                "name": "only-in-gaiacpp",
                "description": "",
                "version": None,
                "tier": "experimental",
                "tools": [],
                "path": "",
            }
        ],
        "invalid": {},
    }
    calls = _no_agent_package(monkeypatch, handle=_FakeHandle("2.35", payload))
    _fake_agent_module(monkeypatch, ["/bundled/python"])
    monkeypatch.setattr(fetch, "pinned_flagship", lambda: "gaiacpp")

    resp = client.get("/api/skills")

    assert resp.status_code == 200, resp.text
    assert [s["name"] for s in resp.json()["skills"]] == ["only-in-gaiacpp"]
    assert calls == ["gaia"]


def test_a_preference_for_a_gaiacpp_skill_does_not_ask_the_python_agent(monkeypatch):
    from gaia.daemon.sidecars import fetch

    payload = {"skills": [{"name": "only-in-gaiacpp"}], "invalid": {}}
    _no_agent_package(monkeypatch, handle=_FakeHandle("2.35", payload))
    _fake_agent_module(monkeypatch, ["/bundled/python"])
    monkeypatch.setattr(fetch, "pinned_flagship", lambda: "gaiacpp")

    assert skills_router._preference_schema("only-in-gaiacpp") is None


def test_an_agent_too_old_to_list_skills_says_to_update_it(client, monkeypatch):
    _no_agent_package(monkeypatch, handle=_FakeHandle("2.16", {"skills": []}))

    resp = client.get("/api/skills")

    assert resp.status_code == 503
    detail = resp.json()["detail"]
    assert "Update GAIA" in detail
    assert "2.17" not in detail and "contract" not in detail
    assert "gaia init" not in detail


def test_an_agent_that_cannot_start_is_reported_not_hidden(client, monkeypatch):
    from gaia.daemon.sidecars.errors import SidecarError

    _no_agent_package(
        monkeypatch, acquire_error=SidecarError("daemon not reachable at :59171")
    )

    resp = client.get("/api/skills")

    assert resp.status_code == 503
    assert "daemon not reachable at :59171" in resp.json()["detail"]


def test_an_agent_that_fails_to_list_is_a_502_with_its_reason(client, monkeypatch):
    from gaia.daemon.sidecars.errors import SidecarError

    _no_agent_package(
        monkeypatch,
        handle=_FakeHandle("2.17", error=SidecarError("skills root unreadable")),
    )

    resp = client.get("/api/skills")

    assert resp.status_code == 502
    assert "skills root unreadable" in resp.json()["detail"]


def test_the_proxy_asks_the_flagships_skills_route():
    """Pin the outgoing call, not just that one was made."""
    from gaia.ui.sidecar.proxy import SidecarProxy

    seen = {}

    class _Resp:
        status_code = 200

        def json(self):
            return {"skills": [], "invalid": {}}

    class _Session:
        headers: dict = {}

        def get(self, url, params=None, timeout=None, proxies=None):
            seen["url"] = url
            return _Resp()

    proxy = SidecarProxy(
        "http://127.0.0.1:51709", agent_id="gaia", session=_Session(), timeout=5
    )

    assert proxy.skills() == {"skills": [], "invalid": {}}
    assert seen["url"] == "http://127.0.0.1:51709/v1/gaia/skills"


def test_discovery_failure_reports_the_unreadable_root(monkeypatch):
    _fake_agent_module(monkeypatch, [])

    class BrokenManager:
        discovery_errors = {}

        def __init__(self, **_kwargs):
            pass

        def reload(self):
            raise SkillError("skills root unreadable")

    monkeypatch.setattr(gaia.skills, "SkillManager", BrokenManager)
    from gaia_reference.agent import GaiaAgent

    with pytest.raises(SkillError, match="skills root unreadable"):
        gaia.skills.listing.skills_listing_for_agent(GaiaAgent)


def test_real_discovery_hides_the_engineering_skill(client, mock_home, monkeypatch):
    """Against the real GaiaAgent roots: bundled skills listed, dev skill not."""
    monkeypatch.setenv("GAIA_CONFIG_DIR", str(mock_home / ".gaia"))
    monkeypatch.chdir(mock_home)
    module = pytest.importorskip("gaia_reference.agent")
    listing = gaia.skills.listing.skills_listing_for_agent(
        module.GaiaAgent, (module.ENGINEERING_SKILL,)
    )
    names = {s["name"] for s in listing["skills"]}
    assert names, "the flagship's bundled skills were not discovered"
    assert "gaia-harness-engineering" not in names


# --- Adding skills from a pasted link ----------------------------------------


def test_preview_returns_the_skills_and_warning(client, monkeypatch):
    from gaia.skills import link

    preview = link.LinkPreview(
        link="acme/skills",
        source="acme/skills",
        skills=[link.LinkSkill(name="deslop", description="d", path="skills/deslop")],
    )
    monkeypatch.setattr(link, "preview_link", lambda url: preview)

    body = client.post("/api/skills/link/preview", json={"url": "acme/skills"}).json()

    assert body["skills"][0]["name"] == "deslop"
    assert body["warning"] == link.SECURITY_WARNING


def test_a_bad_link_is_a_400_naming_why(client, monkeypatch):
    from gaia.skills import link

    def refuse(url):
        raise link.SkillLinkError("only https links are accepted")

    monkeypatch.setattr(link, "preview_link", refuse)
    r = client.post("/api/skills/link/preview", json={"url": "http://x"})
    assert r.status_code == 400
    assert "https" in r.json()["detail"]


@pytest.mark.parametrize("route", ["preview", "add"])
def test_a_link_with_nothing_behind_it_names_no_terminal_command(
    client, monkeypatch, route
):
    """The desktop app put no `gaia` on PATH, so a command is no remedy (#7973)."""
    from gaia.skills import link

    def missing(*args, **kwargs):
        raise link.SkillLinkNotFoundError(
            "Nothing found at https://github.com/acme/none.",
            "https://github.com/acme/none",
        )

    monkeypatch.setattr(link, "preview_link", missing)
    monkeypatch.setattr(link, "add_from_link", missing)
    body = {"url": "https://github.com/acme/none"}
    if route == "add":
        body.update(names=["a"], pin="sha256:" + "0" * 64)
    r = client.post(f"/api/skills/link/{route}", json=body)

    assert r.status_code == 400
    detail = r.json()["detail"]
    # Coded, so the app can say it in the user's language and name the link.
    assert detail["status"] == "link_not_found"
    assert detail["link"] == "https://github.com/acme/none"
    assert "hint" not in detail
    message = detail["message"]
    assert "gaia skill" not in message
    assert "skills folder inside .gaia" in message
    # The user is already in Settings > Abilities > Skills, and the list reloads on focus.
    assert "reopen" not in message


def test_a_missing_tree_link_names_its_branch_hint(client, monkeypatch):
    from gaia.skills import link

    pasted = "https://github.com/acme/skills/tree/feature/x/skills"

    def missing(*args, **kwargs):
        raise link.SkillLinkNotFoundError(
            f"Nothing found at {pasted}. If the branch name contains a '/', try the repository link.",
            pasted,
            hint="slashed_branch",
        )

    monkeypatch.setattr(link, "preview_link", missing)
    detail = client.post("/api/skills/link/preview", json={"url": pasted}).json()[
        "detail"
    ]
    assert detail["status"] == "link_not_found"
    assert detail["link"] == pasted
    assert detail["hint"] == "slashed_branch"


def test_a_missing_link_message_matches_the_apps_english_text(client, monkeypatch):
    """The app translates the message only while it equals en.ts word for word."""
    import re

    from gaia.skills import link

    pasted = "https://github.com/acme/none"

    def missing(*args, **kwargs):
        raise link.SkillLinkNotFoundError(
            f"Nothing found at {pasted}. {link._PRIVATE_REPO}", pasted
        )

    monkeypatch.setattr(link, "preview_link", missing)
    message = client.post("/api/skills/link/preview", json={"url": pasted}).json()[
        "detail"
    ]["message"]

    en = (
        Path(__file__).resolve().parents[4]
        / "src/gaia/apps/webui/src/i18n/locales/en.ts"
    ).read_text(encoding="utf-8")
    found = re.search(r"'settings\.skills\.link\.notFound': \"(.*)\",", en)
    assert found, "settings.skills.link.notFound is missing from en.ts"
    assert message == found.group(1).replace("{link}", pasted)


def test_add_passes_the_chosen_names_and_code_opt_in(client, monkeypatch):
    from gaia.skills import link

    seen = {}

    added = {
        "name": "deslop",
        "updated": False,
        "path": "/skills/deslop",
        "verdict": "pass",
        "has_code": True,
        "code_trusted": True,
        "findings": [],
    }

    def fake_add(url, names, *, allow_code, force, pin):
        seen.update(url=url, names=names, allow_code=allow_code, force=force, pin=pin)
        return link.LinkAddResult(added=[added], failed={"x": "why"})

    monkeypatch.setattr(link, "add_from_link", fake_add)
    body = client.post(
        "/api/skills/link/add",
        json={
            "url": "acme/skills",
            "names": ["deslop"],
            "allow_code": True,
            "pin": "commit:" + "a" * 40,
        },
    ).json()

    assert seen == {
        "url": "acme/skills",
        "names": ["deslop"],
        "allow_code": True,
        "force": False,
        "pin": "commit:" + "a" * 40,
    }
    assert body == {"added": [added], "failed": {"x": "why"}}


def test_featured_libraries_include_pstack(client):
    body = client.get("/api/skills/featured").json()
    assert [lib["id"] for lib in body["libraries"]] == ["pstack"]


def test_preview_carries_each_skills_permissions(client, monkeypatch):
    from gaia.skills import link

    grant = {"grant": "network:read", "text": "Read pages and data from any website"}
    preview = link.LinkPreview(
        link="acme/skills",
        source="acme/skills",
        skills=[
            link.LinkSkill(
                name="fetch", description="d", path="s/fetch", permissions=[grant]
            )
        ],
    )
    monkeypatch.setattr(link, "preview_link", lambda url: preview)

    body = client.post("/api/skills/link/preview", json={"url": "acme/skills"}).json()

    assert body["skills"][0]["permissions"] == [grant]


@pytest.mark.parametrize("extra", [{}, {"pin": None}], ids=["pin-missing", "pin-null"])
def test_add_without_the_previews_pin_is_refused(client, monkeypatch, extra):
    from gaia.skills import link

    monkeypatch.setattr(
        link, "add_from_link", lambda *a, **k: pytest.fail("added without a pin")
    )
    r = client.post(
        "/api/skills/link/add", json={"url": "acme/skills", "names": ["x"], **extra}
    )
    assert r.status_code == 422


@pytest.mark.parametrize("pin", ["", "HEAD", "commit:short"])
def test_add_with_a_malformed_pin_is_a_400_and_downloads_nothing(
    client, monkeypatch, pin
):
    from gaia.skills import link

    monkeypatch.setattr(
        link, "_download", lambda *a: pytest.fail("downloaded for an unpinned add")
    )
    r = client.post("/api/skills/link/add", json={"url": "acme/skills", "pin": pin})
    assert r.status_code == 400
    assert "Preview the link first" in r.json()["detail"]


def test_add_is_a_409_when_the_link_changed_since_the_preview(client, monkeypatch):
    from gaia.skills import link

    def changed(*a, **k):
        raise link.SkillLinkChangedError("acme/skills changed since you previewed it")

    monkeypatch.setattr(link, "add_from_link", changed)
    r = client.post(
        "/api/skills/link/add",
        json={"url": "acme/skills", "pin": "sha256:" + "0" * 64},
    )
    assert r.status_code == 409
    assert "changed since you previewed" in r.json()["detail"]


# -- Code-bearing skills and removal stay on this PC -------------------------

_FORWARDED = [
    {"X-Forwarded-For": "203.0.113.7"},
    {"X-Forwarded-Host": "abc.ngrok-free.app"},
    {"X-Forwarded-Proto": "https"},
    {"X-Forwarded-For": "127.0.0.1"},
]
_PIN = "commit:" + "a" * 40


def _no_install(monkeypatch):
    from gaia.skills import install, link

    def boom(*_a, **_k):
        raise AssertionError("a refused request reached the installer")

    monkeypatch.setattr(link, "add_from_link", boom)
    monkeypatch.setattr(install, "remove_skill", boom)


@pytest.mark.parametrize("forwarded", _FORWARDED)
def test_adding_skills_with_code_over_mobile_access_is_refused(monkeypatch, forwarded):
    _no_install(monkeypatch)
    r = TestClient(_app(), client=LOCAL_PEER, headers=forwarded).post(
        "/api/skills/link/add",
        json={"url": "acme/skills", "allow_code": True, "pin": _PIN},
    )
    assert r.status_code == 403
    assert "PC running GAIA" in r.json()["detail"]


@pytest.mark.parametrize(
    "allow_code", [True, 1, "true", "yes"], ids=["true", "one", "str", "yes"]
)
def test_a_truthy_code_opt_in_from_another_computer_is_refused(monkeypatch, allow_code):
    _no_install(monkeypatch)
    r = TestClient(_app(), client=("192.168.1.20", 50000)).post(
        "/api/skills/link/add",
        json={"url": "acme/skills", "allow_code": allow_code, "pin": _PIN},
    )
    assert r.status_code == 403


def test_adding_instruction_only_skills_over_mobile_access_still_works(monkeypatch):
    from gaia.skills import link

    monkeypatch.setattr(
        link,
        "add_from_link",
        lambda *a, **k: link.LinkAddResult(
            added=[
                {
                    "name": "x",
                    "updated": False,
                    "path": "/skills/x",
                    "verdict": "pass",
                    "has_code": False,
                    "code_trusted": False,
                    "findings": [],
                }
            ],
            failed={},
        ),
    )
    r = TestClient(
        _app(), client=LOCAL_PEER, headers={"X-Forwarded-For": "203.0.113.7"}
    ).post("/api/skills/link/add", json={"url": "acme/skills", "pin": _PIN})
    assert r.status_code == 200


@pytest.mark.parametrize("forwarded", _FORWARDED)
def test_removing_a_skill_over_mobile_access_is_refused(monkeypatch, forwarded):
    _no_install(monkeypatch)
    r = TestClient(_app(), client=LOCAL_PEER, headers=forwarded).delete(
        "/api/skills/deslop"
    )
    assert r.status_code == 403


def test_removing_a_skill_from_this_pc_works(client, monkeypatch):
    from gaia.skills import install

    monkeypatch.setattr(
        install, "remove_skill", lambda name: SimpleNamespace(name=name)
    )
    assert client.delete("/api/skills/deslop").json() == {"removed": "deslop"}
