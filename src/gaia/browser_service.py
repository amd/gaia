# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Playwright transport for a native chat without a desktop browser pane."""

from datetime import datetime
from urllib.parse import urlsplit

from gaia.agents.tools.browser_use_tools import browser_allows_private
from gaia.browser import session
from gaia.browser.driver import PlaywrightDriver
from gaia.browser.errors import StepDone, StepUnanswered
from gaia.browser.snapshot import render
from gaia.browser.untrusted import fence
from gaia.native_service import run_service, serve_requests
from gaia.web.client import WebClient


def _validate(url):
    parts = urlsplit(url)
    if parts.username is not None or parts.password is not None:
        raise ValueError("Use browser_login instead of a URL containing credentials")
    WebClient().validate_url(url, allow_private=browser_allows_private())
    # Credentials are stored per site, but a page operation must match
    # the exact origin, including the port of a local development server.
    origin = session.origin_of(url)
    default = 443 if parts.scheme == "https" else 80
    return origin if parts.port in (None, default) else f"{origin}:{parts.port}"


def _allowed(url):
    try:
        _validate(url)
    except ValueError:
        return False
    return True


def _sessions():
    # Do not return arbitrary metadata fields or decrypt anything for a listing.
    rows = []
    for row in session.listing():
        origin = row["origin"]
        if (
            not origin.startswith(("https://", "http://"))
            or session.origin_of(origin) != origin
        ):
            raise ValueError("Invalid saved browser origin")
        rows.append(
            {
                "origin": origin,
                "saved_at": datetime.fromisoformat(row["saved_at"]).isoformat(),
                "cookies": int(row["cookies"]),
            }
        )
    return {"sessions": rows}


def _step(driver, method, args):
    if method == "browser_back":
        return driver.back()
    if method == "browser_click":
        return driver.click(args["ref"])
    enter = args.get("press_enter", False)
    return driver.type_text(args["ref"], args["text"], press_enter=enter)


class BrowserService:
    """One chat's isolated browser. Each explicit open starts a fresh context."""

    def __init__(self):
        self.driver = None

    def close(self):
        if self.driver is not None:
            self.driver.close()
            self.driver = None

    def dispatch(self, method, args):
        if method == "browser_sessions":
            return _sessions()
        if method in ("browser_login", "browser_open"):
            url = args["url"]
            origin = _validate(url)
            self.close()
            if method == "browser_login":
                if not url.startswith("https://"):
                    raise ValueError("Sign in on an HTTPS site")
                # Never share a signed-in window or its login page with the model.
                window = PlaywrightDriver(headless=False, allow_navigation=_allowed)
                try:
                    window.start()
                    window.wait_for_login(url)
                    if _validate(window.current_url()) != origin:
                        raise ValueError(
                            "Sign-in ended on another site. No session was saved."
                        )
                    session.save(url, window.storage_state())
                    return {"saved": origin}
                finally:
                    window.close()
            state = None
            if args.get("use_saved_login") is True:
                if not url.startswith("https://"):
                    raise ValueError("Use saved sign-ins only on HTTPS sites")
                state = session.load(url)
                if not state:
                    raise ValueError(
                        "No saved sign-in for this site. Ask to use browser_login first."
                    )
            self.driver = PlaywrightDriver(
                headless=True, storage_state=state, allow_navigation=_allowed
            )
            self.driver.start()
            snap = self.driver.goto(url)
        else:
            driver = self.driver
            if not driver or not driver.started:
                raise ValueError("Open a page with browser_open first")
            site = _validate(driver.current_url())
            if site != args["site"]:
                raise ValueError("The active site changed. Reopen the requested page.")
            if method == "browser_snapshot":
                snap = driver.snapshot()
            elif method == "browser_find":
                result = driver.find(args["text"])
                return {
                    "site": site,
                    "matches": fence(
                        "web page", "Page matches", "\n".join(result["matches"])
                    ),
                }
            elif method in ("browser_back", "browser_click", "browser_type"):
                try:
                    snap = _step(driver, method, args)
                except StepUnanswered as e:
                    return {"site": site, "page": str(e), "uncertain": True}
                except StepDone as e:
                    return {"site": site, "page": str(e)}
                try:
                    return {"site": _validate(snap["url"]), "page": render(snap)}
                except ValueError as e:
                    # The page got the step, so where it ended up can't make this a failure.
                    done = StepDone(f"The page it led to can't be shown: {e}")
                    return {"site": site, "page": str(done)}
            else:
                raise ValueError("Unknown standalone browser operation")
        return {"site": _validate(snap["url"]), "page": render(snap)}


def serve(reader, writer):
    service = BrowserService()
    try:
        serve_requests(reader, writer, service.dispatch)
    finally:
        service.close()


if __name__ == "__main__":
    run_service(serve)
