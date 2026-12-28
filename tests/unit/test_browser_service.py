# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

from unittest.mock import Mock

import pytest

from gaia import browser_service as service
from gaia.browser.errors import InteractionFailed, StepDone, StepUnanswered
from gaia.daemon.sidecars.native_launch import helper_env


@pytest.fixture
def browser(monkeypatch):
    window = Mock()
    window.current_url.return_value = "https://example.org/home"
    window.goto.return_value = {"url": "https://example.org/home", "text": "Agenda"}
    window.storage_state.return_value = {"cookies": [{"value": "private-cookie"}]}
    factory = Mock(return_value=window)
    monkeypatch.setattr(service, "PlaywrightDriver", factory)
    monkeypatch.setattr(service.WebClient, "_validate_host_ip", Mock())
    return service.BrowserService(), window, factory


def test_login_closes_the_window_and_returns_only_the_site(browser, monkeypatch):
    host, window, factory = browser
    save = Mock()
    monkeypatch.setattr(service.session, "save", save)
    url = "https://example.org/login"
    assert host.dispatch("browser_login", {"url": url}) == {
        "saved": "https://example.org"
    }
    assert not factory.call_args.kwargs["headless"]
    window.wait_for_login.assert_called_once_with(url)
    save.assert_called_once_with(url, window.storage_state.return_value)
    window.close.assert_called_once()
    with pytest.raises(ValueError, match="browser_open"):
        host.dispatch("browser_snapshot", {"site": "https://example.org"})


def test_login_never_saves_an_unrelated_site(browser, monkeypatch):
    host, window, _ = browser
    save = Mock()
    monkeypatch.setattr(service.session, "save", save)
    window.current_url.return_value = "https://other.example/login"
    with pytest.raises(ValueError, match="another site"):
        host.dispatch("browser_login", {"url": "https://example.org"})
    save.assert_not_called()
    window.close.assert_called_once()


def test_saved_login_requires_an_explicit_request_and_operations_check_site(
    browser, monkeypatch
):
    host, window, factory = browser
    load = Mock(return_value=window.storage_state.return_value)
    monkeypatch.setattr(service.session, "load", load)
    url = "https://example.org/home"
    host.dispatch("browser_open", {"url": url})
    load.assert_not_called()
    assert factory.call_args.kwargs["storage_state"] is None
    result = host.dispatch("browser_open", {"url": url, "use_saved_login": True})
    assert "private-cookie" not in str(result)
    assert result["site"] == "https://example.org"
    assert factory.call_args.kwargs["storage_state"] == load.return_value
    load.assert_called_once_with(url)
    with pytest.raises(ValueError, match="changed"):
        host.dispatch("browser_click", {"site": "https://other.example", "ref": "e1"})
    window.click.assert_not_called()
    window.find.return_value = {"matches": ["Agenda"]}
    found = host.dispatch("browser_find", {"site": result["site"], "text": "Agenda"})
    assert "Agenda" in found["matches"]
    load.return_value = None
    with pytest.raises(ValueError, match="No saved"):
        host.dispatch("browser_open", {"url": url, "use_saved_login": True})


@pytest.mark.parametrize(
    "url",
    ["http://127.0.0.1/page", "file:///tmp/log", "https://user:pass@example.org/"],
)
def test_blocked_urls_never_launch_and_are_also_blocked_on_redirect(monkeypatch, url):
    monkeypatch.delenv("GAIA_BROWSER_ALLOW_PRIVATE", raising=False)
    launch = Mock()
    monkeypatch.setattr(service, "PlaywrightDriver", launch)
    with pytest.raises(ValueError):
        service.BrowserService().dispatch("browser_open", {"url": url})
    assert not service._allowed(url)
    launch.assert_not_called()


def test_local_browser_opt_in_applies_to_open_and_redirect_only_within_policy(
    monkeypatch,
):
    monkeypatch.setenv("GAIA_BROWSER_ALLOW_PRIVATE", "1")
    assert service._validate("http://127.0.0.1:9876/page") == "http://127.0.0.1:9876"
    assert service._allowed("http://127.0.0.1:9876/next")
    assert not service._allowed("http://169.254.169.254/")
    assert not service._allowed("file:///tmp/log")
    assert not service._allowed("http://user:secret@127.0.0.1:9876/")
    monkeypatch.delenv("GAIA_BROWSER_ALLOW_PRIVATE")
    assert not service._allowed("http://127.0.0.1:9876/page")


def test_action_cannot_follow_a_redirect_to_another_port(browser):
    host, window, _ = browser
    opened = host.dispatch("browser_open", {"url": "https://example.org/home"})
    window.current_url.return_value = "https://example.org:8443/home"
    with pytest.raises(ValueError, match="site changed"):
        host.dispatch("browser_click", {"site": opened["site"], "ref": "e1"})
    window.click.assert_not_called()


@pytest.mark.parametrize(
    "method,action,extra",
    [("browser_click", "click", {}), ("browser_type", "type_text", {"text": "Ada"})],
)
def test_standalone_step_reports_only_a_lost_reply_as_uncertain(
    browser, method, action, extra
):
    host, window, _ = browser
    site = host.dispatch("browser_open", {"url": "https://example.org/home"})["site"]
    args = {"site": site, "ref": "e1", **extra}
    lost = StepUnanswered("Reply lost.")
    done = StepDone("The page closed afterwards.")
    step = getattr(window, action)
    step.side_effect = [
        InteractionFailed("e1", action, "disabled"),
        lost,
        done,
        window.goto.return_value,
    ]

    with pytest.raises(InteractionFailed, match="disabled"):
        host.dispatch(method, args)
    assert host.dispatch(method, args) == {
        "site": site,
        "page": str(lost),
        "uncertain": True,
    }
    assert host.dispatch(method, args) == {"site": site, "page": str(done)}
    assert not host.dispatch(method, args).get("uncertain")
    assert step.call_count == 4


def test_browser_service_is_advertised_only_with_playwright(monkeypatch):
    import sys

    from gaia import frozen
    from gaia.browser import driver

    monkeypatch.setattr(frozen, "is_frozen", lambda: False)
    monkeypatch.setattr(driver, "installed", lambda: True)
    assert helper_env()["GAIA_BROWSER_PYTHON"] == sys.executable
    monkeypatch.setattr(driver, "installed", lambda: False)
    assert "GAIA_BROWSER_PYTHON" not in helper_env()
