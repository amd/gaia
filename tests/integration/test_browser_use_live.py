# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Live-Chromium tests for the browser-use driver.

Everything here drives a real browser against a local HTML file — no network,
so the suite is deterministic and safe in CI. What it proves is exactly what a
mock cannot: that the injected snapshot script runs in a real page, that refs
resolve back to real elements, and that Playwright's thread-affinity does not
bite when each caller arrives on a different thread.

Skipped when the ``[browser]`` extra is not installed.
"""

from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from gaia.agents.tools.browser_use_tools import BrowserUseToolsMixin
from gaia.browser import driver as browser_driver
from gaia.browser.errors import (
    BrowserError,
    ElementNotFound,
    LoginTimedOut,
    NavigationBlocked,
    NavigationFailed,
    StepDone,
    StepUnanswered,
)
from gaia.browser.snapshot import render

pytestmark = pytest.mark.skipif(
    not browser_driver.installed(), reason="playwright not installed ([browser] extra)"
)

PAGE = """<!doctype html><title>Fixture</title><body>
<label for="nm">Full name</label><input id="nm" type="text">
<select id="sz" aria-label="Size"><option>Small</option><option>Large</option></select>
<input type="password" id="pw" aria-label="Password" value="hunter2">
<input type="password" name="pw2" value="unlabelled-secret">
<input type="password" role="textbox" name="pw3" value="roled-secret">
<input type="checkbox" id="ck" checked aria-label="Subscribe">
<button id="bt" disabled>Nope</button>
<div style="display:none"><a href="#h1">DISPLAYNONE</a></div>
<div aria-hidden="true"><a href="#h2">ARIAHIDDEN</a></div>
<a id="go" href="#arrived">Go now</a>
</body>"""


@pytest.fixture(scope="module")
def page_url(tmp_path_factory):
    p = tmp_path_factory.mktemp("browser") / "fixture.html"
    p.write_text(PAGE, encoding="utf-8")
    return p.as_uri()


@pytest.fixture(scope="module")
def driver():
    d = browser_driver.PlaywrightDriver(headless=True)
    d.start()
    yield d
    d.close()


def _by_role(snap, role):
    return [e for e in snap["elements"] if e["role"] == role]


def test_snapshot_finds_the_visible_controls(driver, page_url):
    snap = driver.goto(page_url)
    assert snap["title"] == "Fixture"
    roles = {e["role"] for e in snap["elements"]}
    assert {"textbox", "select", "password", "checkbox", "button", "link"} <= roles


def test_hidden_and_aria_hidden_elements_are_left_out(driver, page_url):
    """aria-hidden is inherited, so an element inside a hidden container is out.

    Distinct sentinel names on purpose: "aria-hidden link" contains "hidden
    link", so a substring assertion could pass while the bug was live.
    """
    snap = driver.goto(page_url)
    names = " ".join(e["name"] for e in snap["elements"])
    assert "DISPLAYNONE" not in names
    assert "ARIAHIDDEN" not in names


def test_page_text_is_not_capped_at_the_element_name_length(driver, nav_url):
    """Page text and element names have separate caps.

    Regression: both went through one helper that sliced to MAX_NAME_CHARS, so
    a snapshot returned 120 characters of page text no matter how long the page
    was — 120 of 63,000 on a Wikipedia article. Every existing test passed,
    because they all read the title or a page shorter than the cap.
    """
    from gaia.browser.snapshot import MAX_NAME_CHARS

    body = "word " * 400  # ~2000 chars, far past the name cap
    snap = driver.goto(nav_url)
    driver._submit(
        lambda: driver._page.evaluate(
            "(t) => { document.body.insertAdjacentHTML('beforeend',"
            "'<p>' + t + '</p>'); }",
            body,
        )
    )
    snap = driver.snapshot()
    assert (
        len(snap["text"]) > MAX_NAME_CHARS * 2
    ), f"page text is {len(snap['text'])} chars — still capped at the name length"


def test_element_names_are_still_capped(driver, nav_url):
    """The name cap must survive the page-text fix."""
    from gaia.browser.snapshot import MAX_NAME_CHARS

    driver.goto(nav_url)
    driver._submit(
        lambda: driver._page.evaluate(
            "() => { const a = document.createElement('a');"
            " a.href = '#x'; a.textContent = 'n'.repeat(500);"
            " document.body.appendChild(a); }"
        )
    )
    snap = driver.snapshot()
    assert all(len(e["name"]) <= MAX_NAME_CHARS for e in snap["elements"])


def test_label_and_aria_label_become_the_name(driver, page_url):
    snap = driver.goto(page_url)
    assert _by_role(snap, "textbox")[0]["name"] == "Full name"
    assert _by_role(snap, "select")[0]["name"] == "Size"


def test_a_password_value_never_reaches_the_model(driver, page_url):
    """The one field whose contents must not enter the context window."""
    snap = driver.goto(page_url)
    assert "hunter2" not in render(snap)
    assert all("hunter2" not in str(e.get("value", "")) for e in snap["elements"])


@pytest.mark.parametrize("secret", ["unlabelled-secret", "roled-secret"])
def test_an_unlabelled_password_value_never_reaches_the_model(driver, page_url, secret):
    """With no label, the name falls back to attributes; `value` must not be one."""
    snap = driver.goto(page_url)
    assert secret not in render(snap)
    assert secret not in str(snap["elements"])


def test_disabled_and_checked_state_are_reported(driver, page_url):
    snap = driver.goto(page_url)
    assert _by_role(snap, "button")[0]["disabled"] is True
    assert _by_role(snap, "checkbox")[0]["checked"] is True


def test_clicking_a_ref_navigates(driver, page_url):
    snap = driver.goto(page_url)
    ref = next(e["ref"] for e in snap["elements"] if e["name"] == "Go now")
    after = driver.click(ref)
    assert after["url"].endswith("#arrived")


@pytest.mark.parametrize(
    "hint", ["password", "one-time-code", "current-password", "new-password"]
)
def test_credential_fields_require_human_input(driver, page_url, hint):
    driver.goto(page_url)
    driver._submit(
        lambda: driver._page.evaluate(
            """hint => {
                const field = document.getElementById('nm');
                if (hint === 'password') field.type = 'password';
                else field.autocomplete = hint;
            }""",
            hint,
        )
    )
    ref = next(
        el["ref"] for el in driver.snapshot()["elements"] if el["name"] == "Full name"
    )
    with pytest.raises(BrowserError, match="browser_login"):
        driver.type_text(ref, "must stay out")
    assert driver._submit(lambda: driver._page.input_value("#nm")) == ""


def test_native_browser_service_reads_and_closes_the_current_page(
    page_url, monkeypatch
):
    from gaia import browser_service

    # The fixture is a local file. Accept just this file in place of a public URL.
    def fixture_site(url):
        if url != page_url:
            raise ValueError("Unexpected navigation outside the test page")
        return "https://fixture.example"

    monkeypatch.setattr(browser_service, "_validate", fixture_site)
    host = browser_service.BrowserService()
    try:
        result = host.dispatch("browser_open", {"url": page_url})
        assert "Full name" in result["page"]
        assert "hunter2" not in str(result)
        site = result["site"]
        found = host.dispatch("browser_find", {"site": site, "text": "Full name"})
        assert "Full name" in found["matches"]
        assert "Full name" in host.dispatch("browser_snapshot", {"site": site})["page"]
    finally:
        host.close()
    with pytest.raises(ValueError, match="browser_open"):
        host.dispatch("browser_snapshot", {"site": site})


def test_typing_fills_the_field(driver, page_url):
    snap = driver.goto(page_url)
    ref = _by_role(snap, "textbox")[0]["ref"]
    after = driver.type_text(ref, "Ada Lovelace")
    assert _by_role(after, "textbox")[0]["value"] == "Ada Lovelace"


def test_typing_into_a_select_picks_that_option(driver, page_url):
    """``<select>`` is routed to select_option rather than fill."""
    snap = driver.goto(page_url)
    ref = _by_role(snap, "select")[0]["ref"]
    after = driver.type_text(ref, "Large")
    assert _by_role(after, "select")[0]["value"] == "Large"


def test_a_stale_ref_is_an_actionable_error(driver, page_url):
    driver.goto(page_url)
    with pytest.raises(ElementNotFound, match="browser_snapshot"):
        driver.click("g1e9999")


def test_refs_are_reissued_on_every_snapshot(driver, page_url):
    """Refs are snapshot-scoped; a previous page's stamps must not survive."""
    driver.goto(page_url)
    driver.goto("about:blank")
    with pytest.raises(ElementNotFound):
        driver.click("g1e1")


def test_calls_from_many_threads_all_work(driver, page_url):
    """The reason the driver is thread-confined at all.

    Every agent tool body runs on a fresh daemon thread, so a driver that only
    worked from its creating thread would fail on the second tool call.
    """
    driver.goto(page_url)
    results, errors = [], []

    def _worker():
        try:
            results.append(len(driver.snapshot()["elements"]))
        except BaseException as e:  # noqa: BLE001 — reported below
            errors.append(e)

    threads = [threading.Thread(target=_worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    assert not errors, f"threaded snapshot failed: {errors}"
    assert len(results) == 6
    assert len(set(results)) == 1, "same page returned different element counts"


def test_the_browser_survives_being_reused(driver, page_url):
    """A persistent browser is the whole performance argument."""
    for _ in range(3):
        assert driver.goto(page_url)["title"] == "Fixture"


def test_storage_state_is_retrievable(driver, page_url):
    """browser_login persists whatever this returns, so it must be callable.

    Regression guard: the reader was briefly named for the same attribute the
    constructor sets, so the instance attribute shadowed the method.
    """
    driver.goto(page_url)
    state = driver.storage_state()
    assert isinstance(state, dict)
    assert "cookies" in state


def test_current_url_reports_the_open_page(driver, page_url):
    driver.goto(page_url)
    assert driver.current_url().startswith("file://")


# ------------------------------------------------------- login inference

# Served over real HTTP, not file:// — browsers refuse cookies on a file
# origin, so a file-served fixture cannot reproduce the false positive at all
# and the test would pass against the very bug it is meant to catch.
EMAIL_FIRST = """<!doctype html><title>Sign in</title><body>
<h1>Sign in</h1>
<input id="email" type="email" placeholder="Email">
<button id="next">Next</button>
<script>
  // What every real email-first page does: no password field until step two,
  // and cookies that keep arriving after the page has settled (analytics
  // beacons, a lazily-issued session id). The delayed one is the important
  // half — a cookie already present when the wait begins is in the baseline
  // and can never look "new", so an immediate-only fixture cannot reproduce
  // the false positive.
  document.cookie = "csrf=abc123; path=/";
  setTimeout(() => { document.cookie = "analytics=xyz789; path=/"; }, 1500);
  document.getElementById('next').onclick = () => {
    document.body.innerHTML =
      '<input id="pw" type="password" placeholder="Password">' +
      '<button id="go">Sign in</button>';
  };
</script>
</body>"""


@pytest.fixture(scope="module")
def http_login_url(tmp_path_factory):
    """Serve the email-first fixture on loopback so cookies actually apply."""
    import functools
    import http.server
    import socketserver
    import threading as _threading

    root = tmp_path_factory.mktemp("loginsrv")
    (root / "signin.html").write_text(EMAIL_FIRST, encoding="utf-8")

    handler = functools.partial(
        http.server.SimpleHTTPRequestHandler, directory=str(root)
    )
    srv = socketserver.TCPServer(("127.0.0.1", 0), handler)
    _threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}/signin.html"
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_cookie_really_is_set_on_the_fixture(driver, http_login_url):
    """Guards the guard.

    If the fixture stopped setting a cookie, the regression test below would
    pass against the old buggy heuristic too — which is exactly how the first
    version of it was worthless.
    """
    driver.goto(http_login_url)
    names = {c.get("name") for c in driver.cookies()}
    assert "csrf" in names


def test_step_one_of_an_email_first_flow_is_not_mistaken_for_success(
    driver, http_login_url
):
    """The regression this heuristic exists for.

    Google and Microsoft show no password field on step one and set cookies
    immediately. "No password visible + a new cookie" called that a completed
    sign-in about a second in, and saved a logged-out session.
    """
    with pytest.raises(LoginTimedOut):
        driver.wait_for_login(http_login_url, timeout_s=8, poll_s=0.5)


def test_nothing_is_concluded_inside_the_minimum_dwell(driver, page_url):
    """A page with no password field at all must still wait out the dwell."""
    t0 = time.monotonic()
    with pytest.raises(LoginTimedOut):
        driver.wait_for_login(page_url, timeout_s=2, poll_s=0.25)
    assert time.monotonic() - t0 >= 1.5


# --------------------------------------------------- navigation settling


NAV_FORM = """<!doctype html><title>Search</title><body>
<form action="/landed.html" method="get">
  <input id="q" name="q" type="text" aria-label="Query">
</form>
<a id="stay" href="#nowhere">Goes nowhere</a>
</body>"""

NAV_LANDED = """<!doctype html><title>Landed</title><body><h1>Landed</h1></body>"""


@pytest.fixture(scope="module")
def nav_url(tmp_path_factory):
    """A form that navigates on Enter, served over HTTP."""
    import functools
    import http.server
    import socketserver
    import threading as _threading

    root = tmp_path_factory.mktemp("navsrv")
    (root / "search.html").write_text(NAV_FORM, encoding="utf-8")
    (root / "landed.html").write_text(NAV_LANDED, encoding="utf-8")
    handler = functools.partial(
        http.server.SimpleHTTPRequestHandler, directory=str(root)
    )
    srv = socketserver.TCPServer(("127.0.0.1", 0), handler)
    _threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}/search.html"
    finally:
        srv.shutdown()
        srv.server_close()


def test_submitting_returns_the_page_it_navigated_to(driver, nav_url):
    """The snapshot must describe the NEW document, not the one left behind.

    Regression: Enter submitted correctly but the snapshot was taken before the
    navigation committed, so the tool reported the old URL and handed the model
    refs that were already gone. It looked to the agent like nothing happened.
    """
    snap = driver.goto(nav_url)
    ref = next(e["ref"] for e in snap["elements"] if e["role"] == "textbox")
    after = driver.type_text(ref, "hello", press_enter=True)
    assert after["title"] == "Landed", f"still on {after['url']}"
    assert "landed.html" in after["url"]
    assert "q=hello" in after["url"]


def test_an_action_that_navigates_nowhere_stays_fast(driver, nav_url):
    """The settle window is paid in full by non-navigating actions, so cap it."""
    driver.goto(nav_url)
    snap = driver.snapshot()
    ref = next(e["ref"] for e in snap["elements"] if e["name"] == "Goes nowhere")
    t0 = time.monotonic()
    driver.click(ref)
    assert time.monotonic() - t0 < 8.0


# ------------------------------------------------- navigation screening


@pytest.fixture(scope="module")
def internal_url():
    """Stands in for an internal service that ANSWERS.

    An unroutable address (169.254.x) is blocked by never connecting at all, so
    it cannot show whether the screening works — the test would pass with no
    screening in place. The dangerous case is a private host that responds: a
    metadata endpoint or an admin panel, whose body is what would become model
    context.
    """
    import functools
    import http.server
    import socketserver
    import tempfile
    import threading as _threading

    root = tempfile.mkdtemp()
    with open(f"{root}/index.html", "w", encoding="utf-8") as fh:
        fh.write("<h1>INTERNAL-SECRET-BODY</h1>")

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):  # noqa: D102 — quiet
            pass

    srv = socketserver.TCPServer(
        ("127.0.0.1", 0), functools.partial(Quiet, directory=root)
    )
    _threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.fixture(scope="module")
def ssrf_url(tmp_path_factory, internal_url):
    """A page that links to, and redirects to, a blocked internal address."""
    import functools
    import http.server
    import socketserver
    import threading as _threading

    root = tmp_path_factory.mktemp("ssrf")
    (root / "index.html").write_text(
        f'<a id="meta" href="{internal_url}/index.html">internal</a>',
        encoding="utf-8",
    )

    class Handler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 — stdlib naming
            if self.path.startswith("/redir"):
                self.send_response(302)
                self.send_header("Location", f"{internal_url}/index.html")
                self.end_headers()
                return
            super().do_GET()

        def log_message(self, *a):  # noqa: D102 — quiet
            pass

    handler = functools.partial(Handler, directory=str(root))
    srv = socketserver.TCPServer(("127.0.0.1", 0), handler)
    _threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.fixture(scope="module")
def guarded_driver(ssrf_url, internal_url):
    """A driver that allows the fixture host but refuses the internal one."""

    def allow(url):
        return url.startswith(ssrf_url)

    d = browser_driver.PlaywrightDriver(headless=True, allow_navigation=allow)
    d.start()
    yield d
    d.close()


def test_a_clicked_link_to_a_blocked_address_is_refused(guarded_driver, ssrf_url):
    """Screening browser_open's URL only covers the first hop.

    The agent clicking a link is a navigation the entry-point check never sees,
    and the page body would come back into the model's context either way.
    """
    snap = guarded_driver.goto(f"{ssrf_url}/index.html")
    ref = next(e["ref"] for e in snap["elements"] if e["name"] == "internal")
    try:
        after = guarded_driver.click(ref)
    except BrowserError:
        return  # refused outright is also a pass
    assert "INTERNAL-SECRET-BODY" not in (
        after.get("text") or ""
    ), "the internal page's body reached the model"


def test_a_redirect_to_a_blocked_address_never_returns_its_body(
    guarded_driver, ssrf_url
):
    """The server, not the agent, chooses where a 302 goes."""
    with pytest.raises(BrowserError) as excinfo:
        guarded_driver.goto(f"{ssrf_url}/redir")
    assert "INTERNAL-SECRET-BODY" not in str(excinfo.value)


@pytest.fixture
def own_guarded_driver(ssrf_url):
    """Like ``guarded_driver``, but not shared with the refusal tests.

    Refusing a navigation aborts it, which parks Chrome on
    ``chrome-error://chromewebdata/`` with the abort still settling. On the
    module-scoped driver the next ``goto`` races that and loses on a loaded
    runner: "Navigation to … is interrupted by another navigation".
    """

    def allow(url):
        return url.startswith(ssrf_url)

    d = browser_driver.PlaywrightDriver(headless=True, allow_navigation=allow)
    d.start()
    yield d
    d.close()


def test_an_allowed_navigation_still_works(own_guarded_driver, ssrf_url):
    """The guard must not block the ordinary case."""
    snap = own_guarded_driver.goto(f"{ssrf_url}/index.html")
    assert "index.html" in snap["url"]


# ------------------------------------------------------------- redirects


class _Site:
    """A local site that records every request and connection it gets."""

    def __init__(self, host: str, respond):
        import http.server

        self.requests: list = []
        self.connections = 0
        site = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _answer(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                site.requests.append(
                    {
                        "method": self.command,
                        "path": self.path,
                        "body": body.decode(),
                        "cookie": self.headers.get("Cookie") or "",
                        "authorization": self.headers.get("Authorization") or "",
                    }
                )
                status, headers, page = respond(self.path)
                page = page.encode()
                self.send_response(status)
                for name, value in {
                    "Content-Type": "text/html",
                    **dict(headers),
                }.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)

            do_GET = do_POST = _answer

            def log_message(self, *a):  # noqa: D102 — quiet
                pass

        class Server(http.server.ThreadingHTTPServer):
            def get_request(self):
                got = super().get_request()
                site.connections += 1
                return got

        self._server = Server(("127.0.0.1", 0), Handler)
        self.url = f"http://{host}:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def got(self, path: str) -> dict:
        """The one request for ``path``."""
        hits = [r for r in self.requests if r["path"] == path]
        assert len(hits) == 1, self.requests
        return hits[0]

    def close(self):
        self._server.shutdown()
        self._server.server_close()


CACHEABLE = ("Cache-Control", "max-age=600")


@pytest.fixture
def redirecting():
    """``(driver, home, other, refused)``; ``home`` and ``other`` differ by host, so not in cookies."""
    sites: dict = {}

    def home(path):
        other, refused = sites["other"].url, sites["refused"].url
        if path.startswith("/ahead/") or path.startswith("/rules-"):
            return _speculative_page(path.removeprefix("/ahead"), refused)
        if path.startswith("/fetches-"):
            url = "/to-refused" if path.endswith("redirected") else f"{refused}/page"
            script = (
                f'fetch("{url}", {{mode: "no-cors"}})'
                ".then(() => window.fetched = true)"
            )
            return 200, [], f'<a href="{url}">go</a><script>{script}</script>'
        if path.startswith("/count"):
            n = int(path[len("/count") :])
            if n:
                return 302, [("Location", f"/count{n - 1}")], ""
            return 200, [], "<title>Counted</title>"
        routes = {
            "/login": (302, [("Location", f"{other}/welcome")]),
            "/login-here": (302, [("Location", "/account/home")]),
            "/login-303": (303, [("Location", "/account/home")]),
            "/keep": (307, [("Location", f"{other}/received")]),
            "/keep-refused": (307, [("Location", f"{refused}/received")]),
            "/relative/start": (302, [("Location", "../account/home")]),
            "/sso": (302, [("Location", "/sso2"), ("Set-Cookie", "step=1; Path=/")]),
            "/sso2": (302, [("Location", f"{other}/welcome")]),
            "/to-refused": (302, [("Location", f"{refused}/page"), CACHEABLE]),
            "/via-other": (302, [("Location", f"{other}/to-refused")]),
        }
        if path in routes:
            return (*routes[path], "")
        pages = {
            "/form": "".join(
                f'<form method="post" action="{action}">'
                '<input type="hidden" name="user" value="ada">'
                f"<button>{action}</button></form>"
                for action in (
                    "/login",
                    "/login-here",
                    "/login-303",
                    "/keep",
                    "/keep-refused",
                )
            ),
            "/account/home": '<title>Home</title><a href="next">next</a>',
            "/account/next": "<title>Next</title>",
            "/frames": '<title>Frames</title><iframe src="/login"></iframe>'
            '<iframe src="/to-refused"></iframe>',
            "/popups": '<a target="_blank" href="/login">good</a>'
            '<a target="_blank" href="/to-refused">bad</a>',
        }
        return 200, [], pages.get(path, "<title>Page</title>")

    def other(path):
        if path == "/to-refused":
            return 302, [("Location", f"{sites['refused'].url}/page")], ""
        return (
            200,
            [("Set-Cookie", "session=other; Path=/")],
            '<title>Welcome</title><p>other site</p><a href="inside">inside</a>',
        )

    sites["home"] = _Site("127.0.0.1", home)
    sites["other"] = _Site("localhost", other)
    sites["refused"] = _Site(
        "127.0.0.1", lambda path: (200, [CACHEABLE], "REFUSED-BODY")
    )

    def allow(url):
        return not url.startswith(sites["refused"].url)

    d = browser_driver.PlaywrightDriver(headless=True, allow_navigation=allow)
    d.start()
    try:
        yield d, sites["home"], sites["other"], sites["refused"]
    finally:
        d.close()
        for site in sites.values():
            site.close()


def _click_named(driver, snap, name):
    ref = next(e["ref"] for e in snap["elements"] if e["name"] == name)
    return driver.click(ref)


def _origin(driver):
    return driver._submit(lambda: driver._page.evaluate("window.origin"))


def test_a_post_redirected_to_another_site_arrives_as_a_plain_get(redirecting):
    driver, home, other, _ = redirecting
    driver.goto(f"{home.url}/sso2")  # sets the other site's cookie
    other.requests.clear()
    driver._submit(
        lambda: driver._context.add_cookies(
            [{"name": "home", "value": "1", "url": home.url}]
        )
    )
    after = _click_named(driver, driver.goto(f"{home.url}/form"), "/login")
    sent = home.got("/login")
    assert (sent["method"], sent["body"]) == ("POST", "user=ada")
    assert "home=1" in sent["cookie"]
    arrived = other.got("/welcome")
    assert (arrived["method"], arrived["body"]) == ("GET", "")
    assert arrived["cookie"] == "session=other"
    assert after["url"] == f"{other.url}/welcome"
    assert _origin(driver) == other.url


def test_a_link_on_the_page_a_redirect_led_to_stays_on_its_site(redirecting):
    driver, home, other, _ = redirecting
    snap = driver.goto(f"{home.url}/login")
    assert snap["url"] == f"{other.url}/welcome"
    assert _click_named(driver, snap, "inside")["url"] == f"{other.url}/inside"


@pytest.mark.parametrize("action", ["/login-here", "/login-303"])
def test_a_post_redirected_on_the_same_site_becomes_a_get(redirecting, action):
    driver, home, _, _ = redirecting
    after = _click_named(driver, driver.goto(f"{home.url}/form"), action)
    arrived = home.got("/account/home")
    assert (arrived["method"], arrived["body"]) == ("GET", "")
    assert after["url"] == f"{home.url}/account/home"
    assert _click_named(driver, after, "next")["title"] == "Next"


def test_a_relative_redirect_resolves_against_the_page_that_sent_it(redirecting):
    driver, home, _, _ = redirecting
    snap = driver.goto(f"{home.url}/relative/start")
    assert snap["url"] == f"{home.url}/account/home"


def test_a_307_keeps_the_method_and_body(redirecting):
    driver, home, other, _ = redirecting
    after = _click_named(driver, driver.goto(f"{home.url}/form"), "/keep")
    arrived = other.got("/received")
    assert (arrived["method"], arrived["body"]) == ("POST", "user=ada")
    assert after["url"] == f"{other.url}/received"


def test_a_307_to_a_refused_address_sends_it_nothing(redirecting):
    driver, home, _, refused = redirecting
    _click_named(driver, driver.goto(f"{home.url}/form"), "/keep-refused")
    assert home.got("/keep-refused")["body"] == "user=ada"
    assert refused.connections == 0


def test_a_cookie_set_on_a_redirect_is_kept_for_its_own_site(redirecting):
    driver, home, other, _ = redirecting
    snap = driver.goto(f"{home.url}/sso")
    assert snap["url"] == f"{other.url}/welcome"
    assert home.got("/sso2")["cookie"] == "step=1"
    assert other.got("/welcome")["cookie"] == ""
    assert {c["name"]: c["domain"] for c in driver.cookies()} == {
        "step": "127.0.0.1",
        "session": "localhost",
    }


def test_sign_in_headers_do_not_follow_a_redirect_to_another_site(redirecting):
    driver, home, other, _ = redirecting
    with_login = home.url.replace("http://", "http://ada:pw@")
    driver.goto(f"{with_login}/login")
    assert other.got("/welcome")["authorization"] == ""


@pytest.mark.parametrize("path", ["/to-refused", "/via-other"])
def test_a_refused_redirect_target_receives_no_request(redirecting, path):
    driver, home, _, refused = redirecting
    with pytest.raises(NavigationBlocked, match=refused.url):
        driver.goto(f"{home.url}{path}")
    assert refused.connections == 0


def test_frames_follow_redirects_and_are_screened(redirecting):
    driver, home, other, refused = redirecting
    snap = driver.goto(f"{home.url}/frames")
    assert snap["title"] == "Frames"
    frames = driver._submit(lambda: [f.url for f in driver._page.frames])
    assert f"{other.url}/welcome" in frames
    assert home.got("/to-refused")
    assert refused.connections == 0


def test_popups_follow_redirects_and_are_screened(redirecting):
    driver, home, other, refused = redirecting
    after = _click_named(driver, driver.goto(f"{home.url}/popups"), "good")
    assert after["url"] == f"{other.url}/welcome"
    _click_named(driver, driver.back(), "bad")
    assert home.got("/to-refused")
    assert refused.connections == 0


SPECULATIVE = [
    f"{kind}-{target}"
    for kind in ("prefetch", "prerender", "header", "link-prerender")
    for target in ("direct", "redirected")
]


def _speculative_page(path, refused):
    """The page at ``path``, which asks for ``refused`` to be loaded ahead of a click."""
    import json

    kind, _, target = path.strip("/").rpartition("-")
    url = f"{refused}/page" if target == "direct" else "/to-refused"
    action = "prerender" if kind == "prerender" else "prefetch"
    rules = json.dumps(
        {action: [{"source": "list", "urls": [url], "eagerness": "immediate"}]}
    )
    if kind == "rules":
        return 200, [("Content-Type", "application/speculationrules+json")], rules
    headers, head = [], ""
    if kind == "header":
        headers = [("Speculation-Rules", f'"/rules-{target}"')]
    elif kind in ("prefetch", "prerender"):
        head = f'<script type="speculationrules">{rules}</script>'
    else:
        assert kind == "link-prerender"
        head = f'<link rel="prerender" href="{url}">'
    return 200, headers, f'{head}<title>Ahead</title><a href="{url}">go</a>'


@pytest.mark.parametrize("name", SPECULATIVE)
def test_a_page_cannot_have_a_refused_address_loaded_ahead(redirecting, name):
    driver, home, _other, refused = redirecting
    snap = driver.goto(f"{home.url}/ahead/{name}")
    assert snap["title"] == "Ahead"
    driver._submit(lambda: driver._page.wait_for_timeout(1000))
    assert refused.connections == 0
    _click_named(driver, snap, "go")
    assert refused.connections == 0


@pytest.mark.parametrize("target", ["direct", "redirected"])
def test_a_click_is_screened_when_the_answer_is_already_cached(redirecting, target):
    driver, home, _other, refused = redirecting

    def cached_page():
        # Browsers may ignore a prefetch hint. Wait for the page's own fetch
        # on both visits so the control click cannot race it.
        snap = driver.goto(f"{home.url}/fetches-{target}")
        driver._submit(lambda: driver._page.wait_for_function("window.fetched"))
        return snap

    snap = cached_page()
    assert [r["path"] for r in refused.requests] == ["/page"]

    driver._last_blocked = None
    after = _click_named(driver, snap, "go")

    assert driver._last_blocked == f"{refused.url}/page"
    assert "REFUSED-BODY" not in after["text"]

    # Unscreened, the same click shows the page without asking for it again.
    driver._allow_navigation = lambda url: True
    snap = cached_page()
    assert "REFUSED-BODY" in _click_named(driver, snap, "go")["text"]
    assert len(refused.requests) == 1


def test_turning_off_loading_ahead_keeps_playwrights_own_switches():
    from playwright.sync_api import sync_playwright

    def feature_lists(browser):
        arguments = browser.new_browser_cdp_session().send(
            "Browser.getBrowserCommandLine"
        )["arguments"]
        # Chromium keeps the last value of a repeated switch.
        lists = dict(a.split("=", 1) for a in arguments if "able-features=" in a)
        return {switch: set(names.split(",")) for switch, names in lists.items()}

    driver = browser_driver.PlaywrightDriver(allow_navigation=lambda url: True)
    with sync_playwright() as pw:
        launch = pw.chromium.launch
        pw.chromium.launch = lambda headless, args=(): launch(
            headless=True, args=[*args, "--enable-automation"]
        )
        default = feature_lists(pw.chromium.launch(headless=True))
        ours = feature_lists(driver._launch(pw))
    assert default["--disable-features"]
    for switch, features in browser_driver.NO_SPECULATIVE_LOADS.items():
        assert ours[switch] == default[switch] | {features}


def test_playwrights_switches_are_read_once(monkeypatch):
    from playwright.sync_api import sync_playwright

    monkeypatch.setattr(browser_driver, "_playwright_switches", None)
    driver = browser_driver.PlaywrightDriver(
        headless=True, allow_navigation=lambda url: True
    )
    launches = []
    with sync_playwright() as pw:
        launch = pw.chromium.launch
        pw.chromium.launch = lambda **kw: launches.append(kw) or launch(**kw)
        driver._launch(pw).close()
        driver._launch(pw).close()
    assert len(launches) == 3
    assert launches[1] == launches[2]


def test_redirects_are_followed_up_to_the_limit(redirecting):
    driver, home, _, _ = redirecting
    limit = browser_driver.MAX_REDIRECT_HOPS
    assert driver.goto(f"{home.url}/count{limit}")["title"] == "Counted"
    home.requests.clear()
    with pytest.raises(NavigationFailed, match=f"more than {limit} redirects"):
        driver.goto(f"{home.url}/count{limit + 5}")
    assert len(home.requests) == limit + 1


def test_saved_page_storage_survives_with_screening_on(redirecting):
    """Reading and restoring localStorage loads each origin inside Playwright."""
    driver, home, _, _ = redirecting
    driver.goto(f"{home.url}/form")
    driver._submit(lambda: driver._page.evaluate("localStorage.setItem('k', 'v')"))
    state = driver.storage_state()
    assert state["origins"][0]["localStorage"] == [{"name": "k", "value": "v"}]
    again = browser_driver.PlaywrightDriver(
        headless=True, storage_state=state, allow_navigation=lambda url: True
    )
    again.start()
    try:
        again.goto(f"{home.url}/form")
        read = again._submit(lambda: again._page.evaluate("localStorage.getItem('k')"))
    finally:
        again.close()
    assert read == "v"


# ------------------------------------------------------- popups & disabled


POPUP_OPENER = """<!doctype html><title>Report Index</title><body>
<a id="open" href="popup_target.html" target="_blank">Open the Q4 report</a>
<button id="off" disabled>Locked</button>
</body>"""
POPUP_TARGET = """<!doctype html><title>Q4 Report</title><body>
<h1>Q4 Report</h1><p>The audited figure is POPUP-VALUE-8817.</p></body>"""


@pytest.fixture(scope="module")
def popup_url(tmp_path_factory):
    import functools
    import http.server
    import socketserver
    import threading as _threading

    root = tmp_path_factory.mktemp("popup")
    (root / "index.html").write_text(POPUP_OPENER, encoding="utf-8")
    (root / "popup_target.html").write_text(POPUP_TARGET, encoding="utf-8")

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):  # noqa: D102 — quiet
            pass

    srv = socketserver.TCPServer(
        ("127.0.0.1", 0), functools.partial(Quiet, directory=str(root))
    )
    _threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}/index.html"
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_target_blank_click_follows_the_popup(driver, popup_url):
    """The driver must describe the tab that opened, not the opener.

    Two bugs lived here. The context "page" event fires after the click has
    already returned, so the swap has to be synchronous — and the first
    synchronous attempt still failed, because `time.sleep` on the worker thread
    starves Playwright's own event loop and the popup page object is never
    created at all. It looked exactly like the click did nothing.
    """
    snap = driver.goto(popup_url)
    ref = next(e["ref"] for e in snap["elements"] if "Q4" in e["name"])
    after = driver.click(ref)
    assert after["title"] == "Q4 Report", f"still describing {after['title']!r}"
    assert "POPUP-VALUE-8817" in (after.get("text") or "")


def test_clicking_a_disabled_control_fails_fast(driver, popup_url):
    """A disabled control never becomes actionable.

    Playwright would wait out the full 30s timeout before saying so; a live
    agent run burned exactly that to learn the button was greyed out.
    """
    import time as _t

    snap = driver.goto(popup_url)
    ref = next(e["ref"] for e in snap["elements"] if e.get("disabled"))
    t0 = _t.monotonic()
    with pytest.raises(BrowserError, match="disabled"):
        driver.click(ref)
    assert _t.monotonic() - t0 < 8.0, "took the full actionability timeout"


def test_a_stale_popup_is_not_adopted_by_a_later_click(driver, popup_url, nav_url):
    """Adopt only a tab THIS action opened.

    Taking "the last page in the context" meant a popup left open by an earlier
    action was handed to every later click. A live run clicked "Delete account
    permanently" and got back a report page opened two tests earlier — the tool
    reported success against a page it had never navigated to.
    """
    snap = driver.goto(popup_url)
    ref = next(e["ref"] for e in snap["elements"] if "Q4" in e["name"])
    assert driver.click(ref)["title"] == "Q4 Report"  # popup left open

    snap = driver.goto(nav_url)
    ref = next(e["ref"] for e in snap["elements"] if e["name"] == "Goes nowhere")
    after = driver.click(ref)
    assert after["title"] != "Q4 Report", "a stale popup was adopted"
    assert "search.html" in after["url"]


# ---------------------------------------------------- a closed window


class _Agent(BrowserUseToolsMixin):
    """Bare host for the tools' driver handling."""


def _agent_with(driver):
    agent = _Agent()
    agent._browser_driver = driver
    return agent


@pytest.mark.parametrize("close", ["window", "browser"])
def test_a_browser_the_user_closed_is_replaced(page_url, close):
    gone = browser_driver.PlaywrightDriver(headless=True)
    gone.start()
    agent = _agent_with(gone)
    agent._authenticated_origins().add("https://example.com")
    try:
        assert gone.started and agent._ensure_driver() is gone
        gone._submit(
            lambda: (gone._page if close == "window" else gone._browser).close()
        )
        assert not gone.started
        fresh = agent._ensure_driver()
        assert fresh is not gone
        assert fresh.snapshot()["url"] == "about:blank"
        assert not agent._authenticated_origins()
    finally:
        agent.cleanup_browser_use()


def test_a_popup_that_closes_between_calls_leaves_the_browser_usable(page_url):
    """A sign-in popup closes itself once done; nothing is reading events then."""
    d = browser_driver.PlaywrightDriver(headless=True)
    d.start()
    try:
        snap = d.goto(page_url)
        before = next(e["ref"] for e in snap["elements"] if e["name"] == "Go now")

        def open_popup():
            with d._page.expect_popup() as popup:
                d._page.evaluate(
                    "() => { const w = window.open('about:blank');"
                    " setTimeout(() => w.close(), 1000); }"
                )
            d._page = popup.value

        d._submit(open_popup)
        time.sleep(2)
        assert d.started
        with pytest.raises(ElementNotFound):
            d.click(before)
        assert d.snapshot()["title"] == "Fixture"
    finally:
        d.close()


# ------------------------------------------------ hard real-world shapes


HARD_PAGES = {
    "iframe.html": (
        "<!doctype html><title>Portal</title><body><h1>Support portal</h1>"
        '<iframe src="inner.html" width=400 height=200></iframe></body>'
    ),
    "inner.html": (
        "<!doctype html><title>inner</title><body>"
        "<label for=t>Ticket ID</label><input id=t>"
        "<button onclick=\"out.textContent='IFRAME-OK '+t.value\">Submit ticket</button>"
        "<p id=out></p></body>"
    ),
    "shadow.html": (
        "<!doctype html><title>Panel</title><body><h1>Device panel</h1><div id=h></div>"
        '<script>h.attachShadow({mode:"open"}).innerHTML='
        '"<p>Serial: SHADOW-9021</p><button id=b>Reboot device</button>"'
        "</script></body>"
    ),
    "shadow_blocks.html": (
        "<!doctype html><title>Panel</title><body><div id=h></div>"
        '<script>h.attachShadow({mode:"open"}).innerHTML='
        '"<style>p{color:red}</style><p>Serial</p><p>v<b>2</b>.1</p>'
        '<p hidden>HIDDEN-1</p>"</script></body>'
    ),
    "dupe.html": (
        "<!doctype html><title>Accounts</title><body>"
        "<div>Account A balance $10<button>Select</button></div>"
        "<div>Account B balance $20<button>Select</button></div></body>"
    ),
    "overlay.html": (
        "<!doctype html><title>Settings</title><body>"
        "<button id=real>Save settings</button>"
        '<div style="position:fixed;inset:0;background:rgba(0,0,0,.4);z-index:50">'
        "<span>Cookie wall</span></div></body>"
    ),
    "hop.html": (
        "<!doctype html><title>Redirecting</title><body><p>Redirecting…</p>"
        '<script>setTimeout(()=>location="final.html",700)</script></body>'
    ),
    "final.html": (
        "<!doctype html><title>Arrived</title><body><h1>Arrived</h1>"
        "<p>Code: CHAIN-5560</p></body>"
    ),
    "dialog.html": (
        "<!doctype html><title>Archive</title><body>"
        "<button onclick=\"out.textContent=confirm('Archive?')?'ARCHIVED':'KEPT'\">"
        "Archive record</button><p id=out></p></body>"
    ),
}


@pytest.fixture(scope="module")
def hard_url(tmp_path_factory):
    import functools
    import http.server
    import socketserver
    import threading as _threading

    root = tmp_path_factory.mktemp("hard")
    for name, body in HARD_PAGES.items():
        (root / name).write_text(body, encoding="utf-8")

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):  # noqa: D102 — quiet
            pass

    srv = socketserver.TCPServer(
        ("127.0.0.1", 0), functools.partial(Quiet, directory=str(root))
    )
    _threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()


def test_controls_inside_an_iframe_are_reachable(driver, hard_url):
    """Support portals and payment fields live in iframes.

    A document-level query cannot see into one, so such a page came back with
    zero elements and the agent reported there was nothing on it.
    """
    snap = driver.goto(f"{hard_url}/iframe.html")
    box = [e for e in snap["elements"] if e["role"] == "textbox"]
    assert box, "iframe contents are invisible"
    after = driver.type_text(box[0]["ref"], "TKT-1")
    btn = next(e for e in after["elements"] if "Submit" in e["name"])
    assert "IFRAME-OK TKT-1" in (driver.click(btn["ref"]).get("text") or "")


def test_controls_inside_a_shadow_root_are_reachable(driver, hard_url):
    """A web component's controls live in its shadow tree."""
    snap = driver.goto(f"{hard_url}/shadow.html")
    assert any("Reboot" in e["name"] for e in snap["elements"])


def test_text_inside_a_shadow_root_is_readable(driver, hard_url):
    """Listing the controls is not enough if the content beside them is lost.

    Shadow roots do not contribute to body.innerText, so a live run found the
    Reboot button and then reported there was no serial number on the page —
    it was printed directly beside that button.
    """
    snap = driver.goto(f"{hard_url}/shadow.html")
    assert "SHADOW-9021" in (snap.get("text") or "")
    assert driver.find("SHADOW-9021")["matches"], "find cannot see shadow text"


def test_shadow_root_text_keeps_its_blocks_apart(driver, hard_url):
    """``textContent`` ran "Serial" into "v2.1" and read the stylesheet out."""
    snap = driver.goto(f"{hard_url}/shadow_blocks.html")
    assert snap["text"] == "Serial v2.1"
    assert driver.find("v2.1")["matches"] == ["Serial v2.1"]


def test_repeated_labels_carry_enough_context_to_tell_apart(driver, hard_url):
    """Two buttons both labelled "Select" are otherwise indistinguishable."""
    snap = driver.goto(f"{hard_url}/dupe.html")
    sel = [e for e in snap["elements"] if e["name"] == "Select"]
    assert len(sel) == 2
    contexts = [e.get("context", "") for e in sel]
    assert any("Account A" in c for c in contexts)
    assert any("Account B" in c for c in contexts)


def test_a_covered_control_says_what_is_covering_it(driver, hard_url):
    """Playwright reports a covered control as a bare actionability timeout.

    A cookie wall is the most common reason a click will not land; naming it
    turns a dead end into an obvious next step.
    """
    snap = driver.goto(f"{hard_url}/overlay.html")
    ref = next(e["ref"] for e in snap["elements"] if "Save" in e["name"])
    with pytest.raises(BrowserError, match="covered by"):
        driver.click(ref)


def test_a_script_driven_redirect_is_waited_out(driver, hard_url):
    """Returning the interstitial hands the model a page that says nothing."""
    snap = driver.goto(f"{hard_url}/hop.html")
    assert snap["title"] == "Arrived", f"stopped on {snap['title']!r}"
    assert "CHAIN-5560" in (snap.get("text") or "")


def test_a_native_dialog_is_reported_not_silently_declined(driver, hard_url):
    """Playwright auto-dismisses confirm(), so the branch quietly does not run.

    A live probe clicked "Archive record" and the page reported KEPT with no
    indication why. Dismissing stays the default — accepting would take the
    irreversible choice for the user — but it has to be visible.
    """
    snap = driver.goto(f"{hard_url}/dialog.html")
    ref = next(e["ref"] for e in snap["elements"] if "Archive" in e["name"])
    after = driver.click(ref)
    assert after.get("dialog"), "the dialog was dismissed with no trace"
    assert "Archive?" in after["dialog"]
    assert "declined" in render(after)


# --------------------------------------- a step is never reported undone


class _Shop:
    """A page whose controls each do one harmful-to-repeat thing; the server counts them."""

    def __init__(self):
        self.orders = 0
        shop = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 — http.server's name
                if self.path.startswith("/order"):
                    shop.orders += 1
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(
                    SHOP.encode() if self.path[:2] in ("/", "/?") else b"ok"
                )

            def log_message(self, *_args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}/"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self):
        self._server.shutdown()
        self._server.server_close()


SHOP = """<!doctype html><title>Shop</title><body><script>
const order = () => { const x = new XMLHttpRequest(); x.open("GET", "/order", false); x.send(); };
const stall = (ms) => { const end = Date.now() + ms; while (Date.now() < end); };
const freeze = new URLSearchParams(location.search).get("freeze");
if (freeze) addEventListener(freeze, () => stall(2500), { capture: true, once: true });
</script>
<button onclick="order()">Order</button>
<button onclick="order(); location.href = 'http://10.0.0.1/secret'">Leave</button>
<button onclick="order(); stall(6000)">Stall</button>
<input aria-label="Name" onkeydown="if (event.key === 'Enter') order()">
<input aria-label="Code" oninput="order()">
<select aria-label="Size" onchange="order()"><option>Small<option>Large</select>
<input aria-label="Locked" disabled>
<input aria-label="Fixed" value="x" readonly>
<input aria-label="Count" type="number" oninput="order()">
</body>"""


@pytest.fixture
def shop():
    s = _Shop()
    yield s
    s.close()


@pytest.fixture
def shopper(shop):
    d = browser_driver.PlaywrightDriver(
        headless=True, allow_navigation=lambda url: url.startswith(shop.url)
    )
    d.start()
    yield d
    d.close()


def _ref(snap, name):
    return next(e["ref"] for e in snap["elements"] if e["name"] == name)


def _closes_next(shopper):
    shopper._settle_after_action = lambda *_: shopper._page.close()


def test_a_page_that_closed_after_the_click_was_still_clicked(shop, shopper):
    ref = _ref(shopper.goto(shop.url), "Order")
    _closes_next(shopper)
    with pytest.raises(StepDone, match="don't do it again"):
        shopper.click(ref)
    assert shop.orders == 1


def test_a_page_that_closed_after_enter_was_still_submitted(shop, shopper):
    ref = _ref(shopper.goto(shop.url), "Name")
    _closes_next(shopper)
    with pytest.raises(StepDone, match="pressed Enter"):
        shopper.type_text(ref, "Ada", press_enter=True)
    assert shop.orders == 1


def test_a_page_that_breaks_after_the_click_was_still_clicked(shop, shopper):
    ref = _ref(shopper.goto(shop.url), "Leave")
    shopper._snapshot = lambda: (_ for _ in ()).throw(RuntimeError("Target crashed"))
    with pytest.raises(StepDone, match="Target crashed"):
        shopper.click(ref)
    assert shop.orders == 1


def test_a_page_too_busy_to_answer_may_have_been_clicked(shop, shopper):
    ref = _ref(shopper.goto(shop.url), "Stall")
    shopper._op_timeout_s = 2.0
    with pytest.raises(StepUnanswered, match="may have been done"):
        shopper.click(ref)
    shopper._op_timeout_s = 45.0
    time.sleep(6)
    assert shop.orders == 1


def test_a_covered_button_was_not_clicked(shop, shopper):
    ref = _ref(shopper.goto(shop.url), "Stall")
    shopper._nav_timeout_ms = 1000
    shopper._submit(
        lambda: shopper._page.evaluate(
            """() => { const d = document.createElement('div');
            d.style = 'position:fixed;inset:0;z-index:9'; document.body.append(d); }"""
        )
    )
    with pytest.raises(BrowserError, match="covered") as failed:
        shopper.click(ref)
    assert not isinstance(failed.value, StepDone)
    assert shop.orders == 0


@pytest.mark.parametrize("limit", ["the step's", "GAIA's"])
@pytest.mark.parametrize(
    "event,name,text,orders",
    [
        ("mousedown", "Order", None, 1),
        ("mouseup", "Order", None, 1),
        ("click", "Order", None, 1),
        ("input", "Code", "SAVE10", 1),
        ("change", "Size", "Large", 1),
        ("input", "Name", "Ada", 0),
        ("keydown", "Name", "Ada", 1),
        ("keyup", "Name", "Ada", 1),
    ],
)
def test_what_is_said_of_a_step_is_what_a_frozen_page_got(
    shop, shopper, event, name, text, orders, limit
):
    ref = _ref(shopper.goto(f"{shop.url}?freeze={event}"), name)
    if limit == "GAIA's":
        shopper._op_timeout_s = 1.0
    else:
        shopper._nav_timeout_ms = 1000
    said = None
    try:
        if text is None:
            shopper.click(ref)
        else:
            shopper.type_text(ref, text, press_enter=name == "Name")
    except StepDone as e:
        said = e
    time.sleep(3)
    if said is None:
        orders = 1
    elif not orders:
        assert said.missing or isinstance(said, StepUnanswered)
    assert shop.orders == orders


@pytest.mark.parametrize(
    "name,text",
    [
        ("Locked", "Ada"),
        ("Fixed", "Ada"),
        ("Count", "two"),
        ("Order", "Ada"),
        ("Size", "Huge"),
    ],
)
def test_an_edit_the_field_refuses_is_a_plain_failure(shop, shopper, name, text):
    ref = _ref(shopper.goto(shop.url), name)
    shopper._nav_timeout_ms = 1000
    with pytest.raises(BrowserError) as failed:
        shopper.type_text(ref, text, press_enter=True)
    assert not isinstance(failed.value, StepDone)
    assert shop.orders == 0


def test_choices_show_what_is_chosen_and_a_long_list_is_cut(driver):
    from gaia.browser.snapshot import render

    page = (
        "<select aria-label='Drink'><option>Espresso<option selected>Latte"
        + "<option>Tea" * 300
        + "</select><div role='option' aria-selected='true'>Oat milk</div>"
        "<div role='option' aria-selected='false'>No milk</div>"
        "<div role='radio' aria-checked='true'>Large</div>"
    )
    driver.goto("about:blank")
    driver._submit(lambda: driver._page.set_content(page))
    said = render(driver.snapshot())
    assert "(value: Latte) (options: Espresso, Latte" in said
    assert "and 294 more)" in said
    assert '"Oat milk" (selected)' in said
    assert '"No milk" (selected)' not in said
    assert '"Large" (checked)' in said
