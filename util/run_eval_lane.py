# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Run an eval_flagship.yml lane on this machine, set up the way CI sets it up.

    python util/run_eval_lane.py --harness-binary <gaiacpp> --lane gaia-signal
    python util/run_eval_lane.py --harness-binary <gaiacpp> --category gaia_memory --category gaia_honesty
    python util/run_eval_lane.py --harness-binary <gaiacpp> --category gaia_skills_tasks --scenario task_rss_digest

A hand-rolled local run drifts from CI in ways that change scores or do harm:
the backend started from the checkout instead of the staged fixtures, the real
``gh`` on PATH while tool calls are auto-approved (writes aimed at real GitHub),
the judge's credentials inherited by the agent under test, and agent state left
in the real ``~/.gaia`` by an earlier run. This
script takes the lane environment from ``util/eval_lane_matrix.py`` and repeats
the workflow's setup step for step, including a fresh GAIA home per category
(``util/eval_gaia_home.py``) under ``--out``, deleted when the category ends
clean. A category with any result other than PASS keeps its home (chat
history, agent steps, memory) under ``--out/kept-homes/<category>``.

Unlike CI, nothing is staged in the real home: the fixtures go to
``--out/eval-root`` and the fixture server binds a free port, and the runner
rewrites the scenarios' ``~/gaia-eval`` and ``127.0.0.1:8765`` to them
(``gaia.eval.fixture_env``). Two runs with different ``--out`` folders (and
``--port``) therefore stage and serve side by side; their evals still take
turns on the machine-wide eval lock.

Categories run one at a time, each against its own backend (CLAUDE.md: one eval
per Lemonade). Logs and scorecard paths land in ``--out``.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_gaia_home import (  # noqa: E402
    env_for,
    write_config_keys,
    write_default_model,
)
from eval_lane_matrix import REPO_ROOT, lane_env  # noqa: E402


def _load_agent_corpus():
    # By path: importing the gaia package here would load its agents and .env.
    path = REPO_ROOT / "src" / "gaia" / "eval" / "agent_corpus.py"
    spec = importlib.util.spec_from_file_location("gaia_eval_agent_corpus", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


agent_corpus = _load_agent_corpus()
agent_corpus_dir = agent_corpus.corpus_dir


def _load_provider_fault():
    # By path, like the corpus loader: the proxy module is stdlib-only, and
    # loading it directly keeps this script free of a gaia package import.
    path = REPO_ROOT / "src" / "gaia" / "eval" / "provider_fault.py"
    spec = importlib.util.spec_from_file_location("gaia_eval_provider_fault", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


LANES_FILE = REPO_ROOT / "eval" / "ci_lanes.json"
BASELINE_META = (
    REPO_ROOT / "tests" / "fixtures" / "eval_baselines" / "gaia-flagship" / "meta.json"
)


def baseline_eval_model() -> str:
    """The Claude model CI drives and judges with: the one the baseline used."""
    model = json.loads(BASELINE_META.read_text(encoding="utf-8")).get("eval_model")
    if not model:
        raise SystemExit(
            f"{BASELINE_META} has no eval_model, so the CI judge is unknown. "
            "Restore it, or pass --judge-model."
        )
    return model


JUDGE_CREDENTIALS = (
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN_BACKUP",
    "CLAUDE_CODE_OAUTH_TOKEN_SECONDARY",
    "ANTHROPIC_API_KEY",
)
SERVE_FIXTURES = REPO_ROOT / "tests" / "fixtures" / "gaia" / "serve_fixtures.py"
#: Staging builds git fixtures and signs a hub; minutes on a slow box, never this long.
STAGE_TIMEOUT_S = 1800
MCP_STUB = "tests/fixtures/gaia/mcp_stub/stage_mcp_stub.py"
#: Modules whose origin proves which checkout the backend and eval run.
ANCHOR_MODULES = ("gaia", "gaiapy")
#: The gaia CLI of the interpreter checked above, not whichever ``gaia`` is on PATH.
GAIA_CLI = (sys.executable, "-m", "gaia.cli")
_ORIGINS_SCRIPT = """
import importlib, json, sys
out = {}
for name in sys.argv[1:]:
    try:
        out[name] = importlib.import_module(name).__file__
    except ImportError as e:
        out[name] = "ImportError: " + str(e)
print(json.dumps(out))
"""


def source_roots() -> list[Path]:
    """This checkout's import roots: ``src`` and each hub agent's ``python`` dir."""
    return [REPO_ROOT / "src"] + [
        init.parent.parent
        for init in sorted(REPO_ROOT.glob("hub/agents/*/python/*/__init__.py"))
    ]


def pin_checkout(env: dict) -> dict:
    """*env* with this checkout's source roots at the front of ``PYTHONPATH``."""
    roots = [str(root) for root in source_roots()]
    inherited = env.get("PYTHONPATH", "").split(os.pathsep)
    tail = [p for p in inherited if p and p not in roots]
    return {**env, "PYTHONPATH": os.pathsep.join(roots + tail)}


def require_checkout_imports(env: dict) -> None:
    """Refuse to run when a child started with *env* imports another checkout."""
    if env.get("GAIA_ALLOW_EXTERNAL_IMPORTS") == "1":
        return
    out = subprocess.run(
        [sys.executable, "-c", _ORIGINS_SCRIPT, *ANCHOR_MODULES],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    strays = []
    for name, origin in json.loads(out.strip().splitlines()[-1]).items():
        if not origin or origin.startswith("ImportError"):
            strays.append(f"{name} -> {origin or 'no __file__'}")
        elif REPO_ROOT not in Path(origin).resolve().parents:
            strays.append(f"{name} -> {Path(origin).resolve()}")
    if strays:
        raise SystemExit(
            "The backend and eval would not run this checkout:\n  "
            + "\n  ".join(strays)
            + f"\n\nThis checkout: {REPO_ROOT}\n"
            "Re-run `uv pip install -e .` from here, or set "
            "GAIA_ALLOW_EXTERNAL_IMPORTS=1 to score the installed packages."
        )


def lane_categories(lane: str) -> list[str]:
    """The categories ``ci_lanes.json`` assigns to *lane*."""
    doc = json.loads(LANES_FILE.read_text(encoding="utf-8"))
    for entry in doc["lanes"]:
        if entry["lane"] == lane:
            return list(entry["categories"])
    known = ", ".join(e["lane"] for e in doc["lanes"])
    raise SystemExit(f"No lane named {lane!r} in {LANES_FILE}. Lanes: {known}")


def plan(categories: list[str], stage_home: Path, port: int, agent_root: Path) -> dict:
    """Environment, working directory and extra eval args CI would use.

    *stage_home* is where ``stage_eval_env.py --home`` stages this run's
    fixtures; :func:`fixture_server_env` adds the server's port once it is bound.
    *agent_root* is where ``agent_corpus.stage`` copies the corpus documents,
    the agent's working folder outside the gaia_* lanes.
    """
    flags = lane_env(categories)
    corpus = str(agent_corpus_dir(agent_root))
    env = {
        "GAIA_MEMORY_DISABLED": flags["memory_disabled"],
        "GAIA_MEMORY_ADMIN": flags["memory_admin"],
        "GAIA_MEMORY_MCP_ALWAYS": flags["memory_mcp"],
        "GAIA_EVAL_SCRIPTED_USER": "1",
        "GAIA_DOCUMENT_ROOTS": corpus,
        "GAIA_EVAL_CORPUS_DIR": corpus,
        "NO_PROXY": "localhost,127.0.0.1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
    }
    # Never the checkout: its eval/scenarios and corpus manifest hold the answers.
    cwd = agent_root
    extra_args: list[str] = []
    fixtures = flags["gaia_fixtures"] == "1"
    if fixtures:
        cwd = stage_home / "gaia-eval"
        env.update(
            {
                "GAIA_EVAL_ROOT": str(cwd),
                # mini_repo has no .git; stop the agent's git at the staged
                # folder instead of finding the checkout that holds --out.
                "GIT_CEILING_DIRECTORIES": str(stage_home),
                "GAIA_WEB_ALLOWED_HOSTS": "127.0.0.1",
                "GAIA_AUTO_APPROVE_TOOLS": "1",
                "GAIA_EVAL_MAILBOX": str(
                    REPO_ROOT
                    / "tests"
                    / "fixtures"
                    / "gaia"
                    / "email"
                    / "eval_inbox.mbox"
                ),
                # The staged fake gh first: tool calls are auto-approved here.
                "PATH": str(stage_home / ".gaia-eval-bin")
                + os.pathsep
                + os.environ["PATH"],
            }
        )
        extra_args = [
            "--exclude-tag",
            "live",
        ]
    return {
        "env": env,
        "cwd": cwd,
        "extra_args": extra_args,
        "fixtures": fixtures,
        "memory": flags["memory_disabled"] == "0",
        "backend": f"http://127.0.0.1:{port}",
    }


def fixture_server_env(fixture_port: int) -> dict[str, str]:
    """What the backend and the runner need to reach the fixture server."""
    return {
        "GAIA_EVAL_FIXTURE_PORT": str(fixture_port),
        "GAIA_HUB_URL": f"http://127.0.0.1:{fixture_port}/fixture_hub",
    }


def start_fixture_server(hub_dir: Path):
    """Serve the routed fixtures on a free port in a thread; returns the server."""
    spec = importlib.util.spec_from_file_location("serve_fixtures", SERVE_FIXTURES)
    serve_fixtures = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(serve_fixtures)
    server = serve_fixtures.make_server(0, hub_dir=hub_dir)
    threading.Thread(
        target=server.serve_forever, name="fixture-server", daemon=True
    ).start()
    return server


def start_provider_fault_proxy(env: dict):
    """Start the provider fault proxy and point *env* at it.

    The proxy forwards to the Lemonade server *env* names until a scenario
    arms it, so pointing the backend at it changes nothing for scenarios
    that do not fault the provider. Returns the proxy, whose ``url`` the
    runner reads from ``GAIA_PROVIDER_FAULT_URL``. Only the fault-proxy path
    needs the upstream named: there is no guessed default port, because a
    guessed address would silently point the whole lane at a proxy whose
    upstream is wrong or absent.
    """
    upstream = (env.get("LEMONADE_BASE_URL") or "").strip()
    if not upstream:
        raise SystemExit(
            "gaia_resilience starts a provider fault proxy in front of "
            "Lemonade, but LEMONADE_BASE_URL is not set, so there is no "
            "upstream to forward to. Set LEMONADE_BASE_URL to your running "
            "Lemonade (for example http://127.0.0.1:13305) and re-run."
        )
    module = _load_provider_fault()
    proxy = module.ProviderFaultProxy(upstream)
    proxy.start()
    env[module.PROVIDER_FAULT_URL_ENV] = proxy.url
    env["LEMONADE_BASE_URL"] = proxy.url
    print(
        f"provider fault proxy at {proxy.url} (upstream "
        f"{proxy.upstream_origin}); gaia_resilience scenarios arm it per "
        "scenario",
        flush=True,
    )
    return proxy


def stage_fixtures(stage_home: Path, staged_home: Path, env: dict) -> None:
    """Stage this run's fixtures, fake gh and hub under *stage_home*, from scratch.

    Starter skills and the hub's trust land in *staged_home*, the template each
    category's GAIA home is copied from.
    """
    if stage_home.exists():
        _remove_tree(stage_home)
    stage_home.mkdir(parents=True)
    staged_home.mkdir(parents=True)
    subprocess.run(
        [
            sys.executable,
            "tests/fixtures/gaia/stage_eval_env.py",
            "--home",
            str(stage_home),
            "--gaia-home",
            str(staged_home),
            "--hub-out",
            str(stage_home / "fixture-hub"),
        ],
        cwd=REPO_ROOT,
        env=env,
        check=True,
        timeout=STAGE_TIMEOUT_S,
    )


def stage_agent_corpus(agent_root: Path) -> Path:
    """Copy the corpus documents, without their manifests, into *agent_root*."""
    try:
        corpus = agent_corpus.stage(agent_root, REPO_ROOT)
    except (ValueError, OSError) as e:
        raise SystemExit(f"Could not stage the agent's corpus: {e}") from e
    print(f"agent works in {agent_root} (corpus documents only)", flush=True)
    return corpus


def _clear_readonly(func, path, _exc):
    # git writes its objects read-only, which rmtree cannot delete on Windows.
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _remove_tree(path: Path) -> None:
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_clear_readonly)
    else:
        shutil.rmtree(path, onerror=_clear_readonly)


def _get(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError):
        return False


def _ui_headers(env: dict) -> dict:
    """The CSRF header and the API token the backend started with *env* wrote."""
    override = env.get("GAIA_UI_TOKEN_FILE", "").strip()
    path = Path(override) if override else Path(env["GAIA_HOME"]) / "agent-ui-token"
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError as e:
        raise SystemExit(
            f"Cannot read the Agent UI API token at {path} ({e}); the backend "
            "writes it on startup, so check its log."
        ) from e
    if not token:
        raise SystemExit(f"The Agent UI API token file {path} is empty.")
    return {"X-Gaia-UI": "1", "Authorization": f"Bearer {token}"}


def _enable_memory(backend: str, env: dict) -> None:
    req = urllib.request.Request(
        f"{backend}/api/memory/settings",
        data=b'{"memory_enabled": true}',
        method="PUT",
        headers={**_ui_headers(env), "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = json.loads(resp.read())
    if body.get("memory_enabled") is not True:
        raise SystemExit(
            f"The backend did not switch memory on ({body}). This lane measures "
            "long-term memory and cannot run with it off."
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--lane", help="A lane from eval/ci_lanes.json")
    which.add_argument("--category", action="append", help="Category (repeatable)")
    parser.add_argument("--port", type=int, default=4200, help="Backend port")
    parser.add_argument(
        "--judge-model",
        default=None,
        help="Judge and driver (default: CI's, from the flagship baseline's meta.json)",
    )
    parser.add_argument(
        "--agent-model",
        help="Local model the agent runs (written as default_model in each "
        "category's GAIA home). Default: what a fresh home resolves, as in CI.",
    )
    parser.add_argument(
        "--harness",
        default="gaiacpp",
        help="Program that answers as GAIA (written as flagship_agent in each "
        "category's GAIA home): gaiacpp (default, also accepts the legacy gaiapy name), "
        "or a harness this version doesn't offer yet, which also sets "
        "GAIA_UNPROVEN_HARNESS.",
    )
    parser.add_argument(
        "--harness-binary",
        type=Path,
        help="The native harness's program; required with a native --harness.",
    )
    parser.add_argument(
        "--scenario",
        action="append",
        default=[],
        metavar="ID[,ID...]",
        help="Run only these scenario ids (repeatable); each must be in a selected category",
    )
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "eval-out")
    args = parser.parse_args()
    args.judge_model = args.judge_model or baseline_eval_model()
    harness_env = harness_setup(args.harness, args.harness_binary)
    if args.harness:
        from gaia.harnesses import canonical_harness

        args.harness = canonical_harness(args.harness)

    categories = lane_categories(args.lane) if args.lane else args.category
    args.scenarios_by_category = scenarios_by_category(categories, args.scenario)
    if args.scenario:
        categories = [c for c in categories if args.scenarios_by_category[c]]
    args.out.mkdir(parents=True, exist_ok=True)
    # Absolute: the backend's cwd and the scenario paths are built from it.
    stage_home = (args.out / "eval-root").resolve()
    # In the system temp folder: --out defaults to a folder inside the checkout.
    agent_root = Path(tempfile.mkdtemp(prefix="gaia-eval-agent-")).resolve()
    p = plan(categories, stage_home, args.port, agent_root)

    if _get(f"{p['backend']}/api/health"):
        raise SystemExit(
            f"Something already answers on {p['backend']}. Stop it or pass --port: "
            "the eval must drive a backend started with this lane's environment."
        )

    env = pin_checkout({**os.environ, **p["env"]})
    require_checkout_imports(env)
    # Absolute: eval_gaia_home.py check compares the exported paths verbatim.
    homes = (args.out / "gaia-homes").resolve()
    if homes.exists():
        shutil.rmtree(homes)
    staged_home = homes / "_staged"
    server = None
    fault_proxy = None
    try:
        stage_agent_corpus(agent_root)
        if p["fixtures"]:
            stage_fixtures(stage_home, staged_home, env)
            server = start_fixture_server(stage_home / "fixture-hub")
            fixture_port = server.server_address[1]
            env.update(fixture_server_env(fixture_port))
            print(
                f"fixtures staged at {stage_home}, served on "
                f"http://127.0.0.1:{fixture_port}/",
                flush=True,
            )
        # The gaia_resilience provider fault scenarios arm this proxy per
        # scenario; an externally started one (GAIA_PROVIDER_FAULT_URL set)
        # is respected as-is.
        if "gaia_resilience" in categories and not env.get("GAIA_PROVIDER_FAULT_URL"):
            fault_proxy = start_provider_fault_proxy(env)
        failed = []
        for category in categories:
            cat_env = {
                **env,
                **category_home(homes / category, staged_home),
                **harness_env,
            }
            # Score the whole agent, as the baselines did, whatever this PC's RAM.
            write_config_keys(Path(cat_env["GAIA_HOME"]), harness_mode="full")
            if args.agent_model:
                write_agent_model(Path(cat_env["GAIA_HOME"]), args.agent_model)
            if args.harness:
                write_config_keys(
                    Path(cat_env["GAIA_HOME"]), flagship_agent=args.harness
                )
            code = _run_category(category, cat_env, p, args)
            if code != 0:
                failed.append(category)
        if failed:
            print(f"Harness errors (not a score verdict) in: {', '.join(failed)}")
            return 1
        return 0
    finally:
        if fault_proxy is not None:
            fault_proxy.shutdown()
        if server is not None:
            server.shutdown()
            server.server_close()
        shutil.rmtree(homes, ignore_errors=True)
        shutil.rmtree(agent_root, ignore_errors=True)


def scenarios_by_category(categories: list[str], wanted: list[str]) -> dict:
    """The requested scenario ids in each category; fails on an id in none of them."""
    import yaml

    ids = [i.strip() for value in wanted for i in value.split(",") if i.strip()]
    found = {c: [] for c in categories}
    for category in categories:
        for path in sorted(
            (REPO_ROOT / "eval" / "scenarios" / category).glob("*.yaml")
        ):
            sid = yaml.safe_load(path.read_text(encoding="utf-8")).get("id")
            if sid in ids:
                found[category].append(sid)
    missing = sorted(set(ids) - {i for got in found.values() for i in got})
    if missing:
        raise SystemExit(
            f"Scenario id(s) {missing} are not in the selected categories "
            f"{categories}; add the category that holds them."
        )
    return found


def category_home(cat_home: Path, staged_home: Path) -> dict[str, str]:
    """Create *cat_home* empty (plus staged skills) and return its environment."""
    if cat_home.exists():
        raise SystemExit(
            f"{cat_home} already exists; every category must start on a GAIA "
            "home nothing has written to."
        )
    cat_home.mkdir(parents=True)
    if (staged_home / "skills").is_dir():
        shutil.copytree(staged_home / "skills", cat_home / "skills")
    return env_for(cat_home)


#: The variable each native harness's daemon lookup reads its program from.
HARNESS_PATH_ENV = {"gaiacpp": "GAIA_GAIACPP_PATH"}


def harness_setup(name: str | None, binary: Path | None) -> dict[str, str]:
    """The environment every category's backend needs to run harness *name*."""
    if not name:
        if binary is not None:
            raise SystemExit("--harness-binary needs --harness naming its harness.")
        return {}
    sys.path.insert(0, str(REPO_ROOT / "src"))
    from gaia.harnesses import (
        HARNESSES,
        UNPROVEN_HARNESS_ENV,
        canonical_harness,
        harness,
    )

    name = canonical_harness(name)
    known = harness(name)
    if known is None:
        raise SystemExit(
            f"--harness {name!r} is not a harness; choose one of "
            f"{', '.join(h.name for h in HARNESSES)}."
        )
    env: dict[str, str] = {}
    if not known.runnable:
        env[UNPROVEN_HARNESS_ENV] = name
    if not known.native:
        if binary is not None:
            raise SystemExit(f"{name} is not a native harness; drop --harness-binary.")
        return env
    if name not in HARNESS_PATH_ENV:
        raise SystemExit(
            f"This checkout can't start {name} yet: the daemon has no way to find its "
            "program. That comes with the routing for it."
        )
    if binary is None or not binary.is_file():
        raise SystemExit(
            f"--harness {name} needs --harness-binary pointing at its program"
            + (f" ({binary} is not a file)." if binary is not None else ".")
        )
    env[HARNESS_PATH_ENV[name]] = str(binary.resolve())
    return env


def write_agent_model(cat_home: Path, model: str) -> None:
    """Make *model* the agent's model in *cat_home*, as `gaia config set` would."""
    write_default_model(cat_home, model)


def _without_judge(env: dict) -> dict:
    # The agent under test runs shell commands; only the judge gets credentials.
    return {k: v for k, v in env.items() if k not in JUDGE_CREDENTIALS}


def _without_own_skills(env: dict, home: Path, own_home: Path) -> dict:
    """*env* with an empty home folder on a PC whose person has skills of their own.

    The agent approves its own tools here, and GAIA offers what is in
    ``~/.claude/skills``: a skill found there could act with the person's own accounts.
    """
    claude = own_home / ".claude"
    if not any((claude / kind).is_dir() for kind in ("skills", "plugins")):
        return env
    home.mkdir(parents=True)
    print(f"your own skills are hidden from the agent: its home is {home}", flush=True)
    return {**env, "HOME": str(home), "USERPROFILE": str(home)}


def _run_category(category: str, env: dict, p: dict, args) -> int:
    """Start a backend on *category*'s GAIA home, run the eval, stop it."""
    cat_home = Path(env["GAIA_HOME"])
    subprocess.run(
        [sys.executable, "util/eval_gaia_home.py", "check", "--home", str(cat_home)],
        cwd=REPO_ROOT,
        env=env,
        check=True,
    )
    if _get(f"{p['backend']}/api/health"):
        raise SystemExit(
            f"Something already answers on {p['backend']}. Stop it or pass --port: "
            "the eval must drive a backend started with this category's environment."
        )
    if category == "gaia_mcp":
        subprocess.run(
            [sys.executable, MCP_STUB, "install"], cwd=REPO_ROOT, env=env, check=True
        )
    log_path = args.out / f"backend-{category}.log"
    backend = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "gaia.ui.server",
            "--port",
            str(args.port),
            "--host",
            "127.0.0.1",
        ],
        cwd=p["cwd"],
        env=_without_own_skills(
            _without_judge(env), Path(f"{cat_home}-user"), Path.home()
        ),
        stdout=open(log_path, "w", encoding="utf-8"),
        stderr=subprocess.STDOUT,
    )
    code = None
    try:
        deadline = time.monotonic() + 600
        while not _get(f"{p['backend']}/api/health"):
            if backend.poll() is not None:
                raise SystemExit(
                    f"gaia.ui.server exited during startup ({backend.returncode}); "
                    f"see {log_path}"
                )
            if time.monotonic() > deadline:
                raise SystemExit(f"Backend not healthy in 10 min; see {log_path}")
            time.sleep(3)
        if p["memory"]:
            _enable_memory(p["backend"], env)
        _require_empty_memory(p["backend"], Path(env["GAIA_MEMORY_DB"]), category, env)

        print(f"=== {category}  (GAIA_HOME={cat_home})", flush=True)
        with open(args.out / f"{category}.log", "w", encoding="utf-8") as log:
            code = subprocess.run(
                [
                    *GAIA_CLI,
                    "eval",
                    "agent",
                    "--category",
                    category,
                    "--backend",
                    p["backend"],
                    "--model",
                    args.judge_model,
                    *(
                        ["--agent-model", args.agent_model]
                        if getattr(args, "agent_model", None)
                        else []
                    ),
                    *(
                        ["--scenario", ",".join(ids)]
                        if (
                            ids := getattr(args, "scenarios_by_category", {}).get(
                                category
                            )
                        )
                        else []
                    ),
                    *p["extra_args"],
                ],
                cwd=REPO_ROOT,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
            ).returncode
        summary = [
            line.strip()
            for line in (args.out / f"{category}.log")
            .read_text(encoding="utf-8")
            .splitlines()
            if line.startswith(("Results:", "Avg score:", "Output:"))
        ]
        print(f"    exit {code}  " + "  ".join(summary), flush=True)
        return code
    finally:
        if category == "gaia_mcp":
            subprocess.run(
                [sys.executable, MCP_STUB, "remove"], cwd=REPO_ROOT, env=env, check=True
            )
        # The daemon the backend spawned lives in this home; stop it there.
        subprocess.run(
            [*GAIA_CLI, "daemon", "stop"],
            cwd=REPO_ROOT,
            env=env,
            check=False,
        )
        _stop_tree(backend)
        problem = _category_problem(code, args.out / f"{category}.log")
        if problem:
            kept = _keep_home(cat_home, args.out / "kept-homes" / category)
            print(f"    {problem}; its GAIA home is kept at {kept}", flush=True)
        else:
            shutil.rmtree(cat_home, ignore_errors=True)


def _category_problem(code, log_path: Path) -> str | None:
    """Why the category's GAIA home is worth keeping, or None when it passed."""
    if code is None:
        return "the eval did not run to completion"
    if code != 0:
        return f"the eval exited {code}"
    log = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
    outputs = [
        line.split("Output:", 1)[1].strip()
        for line in log.splitlines()
        if line.startswith("Output:")
    ]
    if not outputs:
        return f"{log_path} names no results directory"
    scorecard = Path(outputs[-1]) / "scorecard.json"
    if not scorecard.is_file():
        return f"{scorecard} was not written"
    statuses = [
        s.get("status")
        for s in json.loads(scorecard.read_text(encoding="utf-8")).get("scenarios", [])
    ]
    not_passed = [s for s in statuses if s != "PASS" and not str(s).startswith("SKIP")]
    if not_passed:
        return f"{len(not_passed)} scenario(s) did not pass"
    return None


def _keep_home(cat_home: Path, dest: Path) -> Path:
    """Move *cat_home* out of the per-run tree, which is wiped on exit."""
    if dest.exists():
        dest = dest.with_name(f"{dest.name}-{time.strftime('%Y%m%d-%H%M%S')}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(cat_home), str(dest))
    return dest


def _require_empty_memory(
    backend: str, memory_db: Path, category: str, env: dict
) -> None:
    """Refuse to run *category* unless the backend's own memory store is empty."""
    req = urllib.request.Request(
        f"{backend}/api/memory/stats", headers=_ui_headers(env)
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        stats = json.loads(resp.read())
    held = {
        "knowledge": stats["knowledge"]["total"],
        "procedures": stats["procedures"]["total"],
        "conversation_turns": stats["conversations"]["total_turns"],
    }
    if any(held.values()):
        raise SystemExit(
            f"The backend's memory is not empty at the start of {category}: {held}."
        )
    if not memory_db.exists():
        raise SystemExit(
            f"The backend did not create {memory_db}, so its memory store is not "
            f"{category}'s isolated GAIA home."
        )


def _stop_tree(proc: subprocess.Popen) -> None:
    """Stop *proc* and what it spawned; terminate() alone orphans them on Windows."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True,
            check=False,
        )
    else:
        proc.terminate()
    proc.wait(timeout=30)


if __name__ == "__main__":
    sys.exit(main())
