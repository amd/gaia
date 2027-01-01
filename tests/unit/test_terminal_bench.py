# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""util/terminal_bench.py, its model relay and its workflow."""

import http.client
import json
import re
import socket
import subprocess
import sys
import threading
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "util"))

import benchmark_results as results  # noqa: E402
import terminal_bench as tb  # noqa: E402
from model_relay import Budget, Meter, Relay, looks_up_benchmark  # noqa: E402

# The relay is tested over a loopback socket.
pytestmark = pytest.mark.allow_network

WORKFLOW = yaml.safe_load(
    (REPO / ".github" / "workflows" / "eval_terminal_bench.yml").read_text("utf-8")
)
JOBS = WORKFLOW["jobs"]
CFG = tb.config()
MODEL = "fireworks.test"
#: Dollars per million: one input token is $1, one cached $0.1, one output $2.
RATES = (1e6, 1e5, 2e6)


def make_task(root, name="easy", seconds=900.0, level="medium", kind="games"):
    grader, cpus, memory = 300.0, 1, 2048
    folder = root / "tasks" / name
    folder.mkdir(parents=True)
    (folder / "task.toml").write_text(
        f'[task]\nname = "{name}"\n\n[verifier]\ntimeout_sec = {grader}\n\n'
        f'[metadata]\ndifficulty = "{level}"\ncategory = "{kind}"\n\n'
        f"[agent]\ntimeout_sec = {seconds}\n\n[environment]\n"
        f'docker_image = "img/{name}"\ncpus = {cpus}\nmemory_mb = {memory}\n',
        encoding="utf-8",
    )
    (folder / "instruction.md").write_text("Do it.", encoding="utf-8")
    return tb.Task(
        name, folder, seconds, grader, cpus, memory, f"img/{name}", level, kind
    )


# --- the relay ----------------------------------------------------------------


class Upstream:
    """A model server that answers with set usage and records what it was sent."""

    def __init__(self):
        self.status, self.seen = 200, []
        self.usage = {
            "prompt_tokens": 10,
            "completion_tokens": 3,
            "prompt_tokens_details": {"cached_tokens": 4},
        }
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def _send(self, status, data):
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                outer.seen.append((self.path, self.headers["Authorization"], None))
                self._send(200, b"{}")

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.seen.append((self.path, self.headers["Authorization"], body))
                if body.get("stream"):
                    first = b'data: {"choices": []}\n\n'
                    last = json.dumps({"usage": outer.usage}).encode()
                    data = first + b"data: " + last + b"\n\ndata: [DONE]\n\n"
                else:
                    data = json.dumps({"usage": outer.usage}).encode()
                self._send(outer.status, data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}/api/v1"


@pytest.fixture
def upstream():
    server = Upstream()
    yield server
    server.server.shutdown()
    server.server.server_close()


@pytest.fixture
def relay(upstream):
    with Relay(
        upstream=upstream.url,
        key="real-key",
        model=MODEL,
        rates=RATES,
        cap_usd=1000,
        host="127.0.0.1",
    ) as r:
        yield r


def ask(relay, token, path="/api/v1/chat/completions", method="POST", **body):
    conn = http.client.HTTPConnection("127.0.0.1", relay.port, timeout=10)
    sent = {"model": MODEL, "messages": [], "max_tokens": 5, **body}
    conn.request(
        method,
        path,
        json.dumps(sent) if method == "POST" else None,
        {"Authorization": f"Bearer {token}"},
    )
    reply = conn.getresponse()
    data = reply.read()
    conn.close()
    return reply.status, data


@pytest.mark.parametrize("stream", [False, True])
def test_the_relay_meters_a_reply_and_hides_the_real_key(relay, upstream, stream):
    token, meter = relay.open()
    status, data = ask(relay, token, stream=stream)
    meter.drain(5)
    assert status == 200 and b"real-key" not in data
    path, auth, body = upstream.seen[0]
    assert path == "/api/v1/chat/completions" and auth == "Bearer real-key"
    assert bool(body.get("stream_options")) is stream
    assert (meter.input_tokens, meter.cached_tokens, meter.output_tokens) == (10, 4, 3)
    assert meter.cost_usd == pytest.approx(6 * 1 + 4 * 0.1 + 3 * 2)
    assert relay.budget.spent == pytest.approx(meter.cost_usd) and not relay.budget.held


def test_a_request_the_server_took_and_dropped_is_charged_in_full(relay):
    drop = socket.create_server(("127.0.0.1", 0))

    def once():
        conn, _ = drop.accept()
        conn.recv(65536)
        conn.close()

    threading.Thread(target=once, daemon=True).start()
    relay.upstream = urlsplit(f"http://127.0.0.1:{drop.getsockname()[1]}/api/v1")
    token, meter = relay.open()
    assert ask(relay, token)[0] == 502
    meter.drain(5)
    assert relay.budget.spent > 0 and meter.estimated == 1
    # Nobody listens now, so nothing can have been billed.
    drop.close()
    spent = relay.budget.spent
    assert ask(relay, token)[0] == 502 and relay.budget.spent == spent


def test_the_plan_needs_none_of_gaias_dependencies():
    code = "import sys; sys.path.insert(0, 'util'); import terminal_bench as t; "
    code += "print(t.rates(t.config()['model']))"
    # -S leaves out site-packages, as on a machine with only Python.
    cmd = [sys.executable, "-S", "-c", code]
    done = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr


def test_the_cap_refuses_a_request_that_could_pass_it(relay, upstream):
    token, meter = relay.open()
    relay.budget.cap = 50
    assert ask(relay, token)[0] == 402
    assert meter.over_budget and relay.budget.exhausted and not upstream.seen


def test_requests_in_flight_count_against_the_cap():
    budget = Budget(cap=10, rates=RATES)
    assert budget.hold(6) and not budget.hold(6)
    budget.settle(6, 1)
    assert budget.spent == 1 and budget.hold(6)


def test_a_reply_without_usage_is_charged_at_its_most(relay, upstream):
    upstream.usage = None
    token, meter = relay.open()
    ask(relay, token)
    meter.drain(5)
    assert meter.estimated == 1 and meter.cost_usd >= 5 * 2


def test_a_refusal_is_free_and_recorded(relay, upstream):
    upstream.status = 412
    token, meter = relay.open()
    assert ask(relay, token)[0] == 412
    meter.drain(5)
    assert meter.last_status == 412 and relay.budget.spent == 0


def test_the_output_limit_is_always_set(relay, upstream):
    token, _ = relay.open()
    relay.budget.cap = 1e9
    ask(relay, token, max_tokens=10**9)
    ask(relay, token, max_tokens=None, max_completion_tokens=7)
    assert [b["max_tokens"] for _, _, b in upstream.seen] == [32768, 7]


@pytest.mark.parametrize(
    "path, method, body, status",
    [
        ("/api/v1/load", "POST", {}, 404),
        ("/api/v1/pull", "POST", {}, 404),
        ("/api/v1/chat/completions", "POST", {"model": "other"}, 403),
        ("/api/v1/chat/completions", "POST", {"n": 4}, 400),
        ("/api/v1/system-info", "GET", {}, 404),
        ("/api/v1/models/../install", "GET", {}, 404),
    ],
)
def test_the_relay_serves_only_the_one_model(
    relay, upstream, path, method, body, status
):
    token, _ = relay.open()
    assert ask(relay, token, path, method, **body)[0] == status
    assert not upstream.seen


def test_an_attempts_key_stops_working_when_it_ends(relay, upstream):
    token, _ = relay.open()
    assert ask(relay, token, "/api/v1/models", "GET")[0] == 200
    relay.close(token)
    assert ask(relay, token)[0] == 401 and ask(relay, "")[0] == 401
    assert len(upstream.seen) == 1


@pytest.mark.parametrize(
    "command, found",
    [
        ("git clone https://github.com/harbor-framework/terminal-bench-2-1", True),
        ("curl -L https://www.tbench.ai/registry", True),
        ("pip download terminal-bench", True),
        ("grep -r terminal-bench-canary /app", False),
        ("curl https://pypi.org/simple/numpy/", False),
    ],
)
def test_looking_up_the_benchmark_is_noticed(command, found):
    call = {"function": {"arguments": json.dumps({"command": command})}}
    assert looks_up_benchmark({"messages": [{"tool_calls": [call]}]}) is found
    # Only what the agent did counts, not what a task or a page says.
    assert not looks_up_benchmark({"messages": [{"role": "user", "content": command}]})


# --- the plan -----------------------------------------------------------------


def test_the_config_is_consistent():
    assert re.fullmatch(r"[0-9a-f]{40}", CFG["commit"])
    assert len(CFG["small"]) == CFG["small_rule"]["count"] == len(set(CFG["small"]))
    assert not set(CFG["small"]) & set(CFG["small_rule"]["exclude"])
    assert tb.rates(CFG["model"])
    for task in CFG["extra_hosts"]:
        hosts = tb.allowed_hosts(task, CFG)
        assert hosts[0] == tb.GATEWAY and not any(h.startswith("@") for h in hosts)


def test_code_hosting_is_open_only_where_a_task_names_it():
    hosts = " ".join(CFG["package_hosts"])
    assert "github" not in hosts and "huggingface" not in hosts
    assert "github.com" not in tb.allowed_hosts("regex-log", CFG)
    assert "github.com" in tb.allowed_hosts("train-fasttext", CFG)


def test_restrict_changes_only_the_agents_network(tmp_path):
    task = make_task(tmp_path)
    before = tomllib.loads((task.path / "task.toml").read_text("utf-8"))
    copy = tb.restrict(task, ["pypi.org"], tmp_path / "out" / "easy")
    after = tomllib.loads((copy / "task.toml").read_text("utf-8"))
    assert after["agent"].pop("network_mode") == "allowlist"
    assert after["agent"].pop("allowed_hosts") == ["pypi.org"]
    assert after == before


def test_split_keeps_every_attempt_and_the_whole_budget(tmp_path):
    tasks = [make_task(tmp_path, f"t{i}", seconds=300 * (i + 1)) for i in range(7)]
    shards = tb.split(tasks, 3, 5, 40.0)
    work = [(w["task"], w["attempt"]) for s in shards for w in s["work"]]
    assert sorted(work) == [(f"t{i}", n) for i in range(7) for n in (1, 2, 3)]
    total = sum(s["budget_usd"] for s in shards)
    assert 39.99 < total <= 40.0
    for s in shards:
        names = [w["task"] for w in s["work"]]
        assert len(names) == len(set(names))


def test_a_checkout_that_is_not_the_pinned_one_is_refused(tmp_path):
    make_task(tmp_path)
    with pytest.raises(tb.BenchError, match="has 1 tasks, not 89"):
        tb.load_tasks(tmp_path, CFG)


def test_the_small_set_has_the_full_benchmarks_mix(tmp_path):
    levels = ["easy"] + ["medium"] * 12 + ["hard"] * 7
    mix = [(level, ("math", "games")[i % 2]) for i, level in enumerate(levels)]
    tasks = {}
    for i, (level, kind) in enumerate(mix):
        tasks[f"t{i}"] = make_task(tmp_path, f"t{i}", level=level, kind=kind)
    rule = {"count": 5, "exclude": ["t1", "t2"]}
    picked = tb.small_set(tasks, {"small_rule": rule})
    levels = sorted(tasks[i].difficulty for i in picked)
    # The one easy task is under a fifth of the set, and is still in it.
    assert levels == ["easy", "hard", "medium", "medium", "medium"]
    assert sorted(tasks[i].category for i in picked).count("math") in (2, 3)
    assert not {"t1", "t2"} & set(picked)
    assert picked == tb.small_set(dict(reversed(tasks.items())), {"small_rule": rule})


def test_a_small_set_that_breaks_its_rule_is_refused(tmp_path):
    make_task(tmp_path, "one")
    make_task(tmp_path, "two")
    rule = {"count": 1, "exclude": ["one"]}
    cfg = {**CFG, "tasks": 2, "extra_hosts": {}, "small_rule": rule, "small": ["one"]}
    with pytest.raises(tb.BenchError, match="should list: two"):
        tb.load_tasks(tmp_path, cfg)
    assert set(tb.load_tasks(tmp_path, {**cfg, "small": ["two"]})) == {"one", "two"}


@pytest.mark.parametrize("attempts, budget", [(0, 5.0), (6, 5.0), (1, 0.0), (1, 201.0)])
def test_plan_refuses_an_unsafe_run(tmp_path, attempts, budget):
    tasks = {"easy": make_task(tmp_path)}
    with pytest.raises(tb.BenchError):
        tb.plan(tasks, CFG, "small", attempts, budget, "easy")


# --- the run ------------------------------------------------------------------


@pytest.mark.parametrize(
    "trial, meter, want",
    [
        ({"reward": 1}, {}, ("pass", None)),
        ({"reward": 0}, {}, ("fail", None)),
        ({"reward": 1}, {"looked_up_benchmark": True}, ("contaminated", None)),
        ({"reward": 0}, {"over_budget": True}, ("not_run", "budget")),
        ({"reward": 1}, {"over_budget": True}, ("pass", None)),
        ({"reward": 0}, {"last_status": 412}, ("error", "provider_refused")),
        ({"reward": 0}, {"last_status": 503}, ("error", "provider_error")),
        ({"reward": 0}, {"calls": 0}, ("error", "no_model_call")),
        ({"reward": 0, "exception": "AgentTimeoutError"}, {}, ("timeout", None)),
        ({"reward": 0, "record": {"stop_reason": "time"}}, {}, ("timeout", None)),
        ({"exception": "VerifierTimeoutError"}, {}, ("fail", "grader_timeout")),
        ({"exception": "RuntimeError"}, {}, ("error", "RuntimeError")),
    ],
)
def test_judge(trial, meter, want):
    trial = {"reward": None, "exception": None, "record": {}, **trial}
    assert tb.judge(trial, Meter(**{"calls": 3, "last_status": 200, **meter})) == want


class Harbor:
    """Writes the result Harbor would, one outcome per call."""

    def __init__(self, relay, *outcomes):
        self.relay, self.outcomes, self.cmds, self.envs = relay, list(outcomes), [], []

    def __call__(self, cmd, timeout, env, log):
        self.cmds.append(cmd)
        self.envs.append(env)
        reward, status = self.outcomes.pop(0)
        if "oracle" not in cmd:
            meter = self.relay.meters[env[tb.KEY_ENV]]
            meter.calls, meter.last_status, meter.cost_usd = 2, status, 0.5
        jobs, name = cmd[cmd.index("-o") + 1], cmd[cmd.index("--job-name") + 1]
        trial = Path(jobs) / name / "easy__x"
        (trial / "agent").mkdir(parents=True)
        (trial / "agent" / "gaiacpp.json").write_text('{"num_steps": 7}\n')
        result = {
            "verifier_result": {"rewards": {"reward": reward}},
            "agent_execution": {
                "started_at": "2026-12-31T01:00:00Z",
                "finished_at": "2026-12-31T01:01:30.5Z",
            },
        }
        (trial / "result.json").write_text(json.dumps(result))
        return 0


@pytest.fixture
def bench(tmp_path, relay, monkeypatch):
    def make(*outcomes, minutes=600, had_image=False):
        monkeypatch.setenv("LEMONADE_API_KEY", "real-key")
        task = make_task(tmp_path)
        (tmp_path / "gaiacpp").write_bytes(b"x")
        harbor = Harbor(relay, *outcomes)
        removed = []
        runner = tb.Runner(
            cfg=CFG,
            tasks={"easy": task},
            relay=relay,
            binary=tmp_path / "gaiacpp",
            out=tmp_path / "out",
            call=harbor,
            minutes=minutes,
            clock=lambda: 0.0,
            remove_image=removed.append,
            has_image=lambda image: had_image,
        )
        return runner, harbor, removed

    return make


def test_an_attempt_runs_the_released_binary_behind_the_relay(bench, relay):
    runner, harbor, removed = bench((1, 200), (1, 200))
    rows = runner.share([{"task": "easy", "attempt": 1}])
    result = rows[0]["result"]
    assert result["status"] == "pass" and result["steps"] == 7
    assert result["seconds"] == 90.5 and result["cost_usd"] == 0.5
    reference, attempt = harbor.cmds
    assert "oracle" in reference and str(runner.tasks["easy"].path) in reference
    assert "terminal_bench_agent:GaiacppAgent" in attempt
    assert f"relay_url=http://172.17.0.1:{relay.port}/api/v1" in attempt
    assert "time_limit=870" in attempt
    for env in harbor.envs:
        assert "real-key" not in env.values() and env["HARBOR_TELEMETRY"] == "off"
    assert removed == ["img/easy"] and not relay.meters


def test_a_broken_machine_gets_one_retry_and_a_graded_fail_none(bench):
    runner, harbor, _ = bench((0, 200))
    assert runner.attempt(runner.tasks["easy"], 2)["status"] == "fail"
    assert len(harbor.cmds) == 1


def test_a_provider_error_is_retried_once(bench):
    runner, harbor, _ = bench((0, 503), (1, 200))
    assert runner.attempt(runner.tasks["easy"], 2)["status"] == "pass"
    assert len(harbor.cmds) == 2


def test_two_refusals_in_a_row_stop_the_machine(bench):
    runner, harbor, _ = bench((0, 412), (0, 412))
    rows = runner.share([{"task": "easy", "attempt": n} for n in (2, 3, 4)])
    got = [(r["result"]["status"], r["result"]["reason"]) for r in rows]
    assert got == [("error", "provider_refused")] * 2 + [
        ("not_run", "provider_refused")
    ]


def test_a_spent_budget_stops_the_machine(bench, relay):
    runner, harbor, _ = bench()
    relay.budget.exhausted = True
    rows = runner.share([{"task": "easy", "attempt": 2}])
    assert rows[0]["result"] == {"status": "not_run", "reason": "budget"}
    assert not harbor.cmds


def test_no_attempt_starts_without_time_to_finish(bench):
    runner, harbor, _ = bench(minutes=20)
    rows = runner.share([{"task": "easy", "attempt": 2}])
    assert rows[0]["result"]["reason"] == "time" and not harbor.cmds


def test_a_failing_reference_solution_is_listed(bench):
    runner, _, _ = bench((0, 200), (0, 200), (0, 200))
    runner.share([{"task": "easy", "attempt": 1}])
    assert runner.known_bad == ["easy"]


def test_an_image_the_machine_had_is_kept_and_each_row_is_saved(bench):
    runner, _, removed = bench((1, 200), (1, 200), had_image=True)
    saved = []
    runner.on_row = lambda rows: saved.append(len(rows))
    runner.share([{"task": "easy", "attempt": 1}])
    assert not removed and saved == [1]


@pytest.mark.parametrize(
    "servers, good",
    [
        ("host(127.0.0.53)", True),
        ("host(127.0.0.53) 168.63.129.16", True),
        ("168.63.129.16", False),
        ("", False),
    ],
)
def test_docker_must_look_names_up_through_the_host(monkeypatch, servers, good):
    calls = []

    def docker(*cmd, **_):
        calls.append(cmd[:2])
        text = f"nameserver 127.0.0.11\n# ExtServers: [{servers}]\n"
        return subprocess.CompletedProcess(cmd, 0, text.encode())

    monkeypatch.setattr(tb, "_has_image", lambda image: True)
    if good:
        tb.check_lookups(docker)
    else:
        with pytest.raises(tb.BenchError, match="looks names up itself"):
            tb.check_lookups(docker)
    assert calls[-1] == ("network", "rm")


def test_a_docker_that_fails_or_hangs_says_so(monkeypatch):
    monkeypatch.setattr(tb, "_has_image", lambda image: True)
    broken = subprocess.CompletedProcess([], 125, b"", b"no such daemon")
    with pytest.raises(tb.BenchError, match="no such daemon"):
        tb.check_lookups(lambda *_a, **_k: broken)

    def hang(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(tb.subprocess, "run", hang)
    with pytest.raises(tb.BenchError, match="did not finish within 120 s"):
        tb._docker("image", "inspect", "x")


def test_every_lane_checks_lookups_before_it_spends():
    source = (REPO / "util" / "terminal_bench.py").read_text("utf-8")
    body = source.split("def cmd_run(")[1]
    assert body.index("check_lookups()") < body.index("Relay(")


# --- the report ---------------------------------------------------------------


def make_report(shares, attempts=1):
    planned = {"set": "small", "attempts": attempts, "budget_usd": 5.0}
    planned["shards"] = [{}, {}]
    return tb.report(
        cfg=CFG,
        planned={**planned, "tasks": ["a", "b"]},
        shares=shares,
        release={
            "tag": "v1.0.0-rc1",
            "version": "1.0.0-rc.1",
            "kind": "rc",
            "commit": "a" * 40,
        },
        sha256="b" * 64,
        run_url="https://github.com/amd/gaia/actions/runs/1",
    )


def share(*rows, **extra):
    numbers = {"seconds": 1.0, "steps": 1, "input_tokens": 1, "cached_tokens": 0}
    numbers |= {"output_tokens": 1, "cost_usd": 0.1}
    return {
        "started_at": "2026-12-31T01:00:00Z",
        "finished_at": "2026-12-31T02:00:00Z",
        "known_bad": [],
        "estimated_calls": 0,
        "spent_usd": 0.25,
        "setup": tb.setup.nothing("not-reported"),
        "attempts": [
            {
                "task": t,
                "attempt": 1,
                "result": {"status": s, "reason": None, **numbers},
            }
            for t, s in rows
        ],
        **extra,
    }


def test_the_report_joins_the_shares():
    data = make_report([share(("a", "pass"), known_bad=["a"]), share(("b", "timeout"))])
    assert data["status"] == "complete" and data["totals"]["score"] == 50.0
    assert data["known_bad_tasks"] == ["a"] and "subset" in data["caveats"]
    # All the money, not only what the graded attempts cost (0.1 each).
    assert data["run"]["spent_usd"] == 0.5
    assert "cost $0.50" in results.markdown(data)


def test_a_lost_machine_makes_the_run_partial():
    data = make_report([share(("a", "pass"))])
    assert data["partial_reasons"] == ["machine_lost"]
    assert data["run"]["spent_usd"] is None
    assert make_report([])["totals"]["measured"] == 0
    assert results.check(data)


# --- the workflow -------------------------------------------------------------


def holders(needle):
    return {
        (job, step["name"])
        for job, spec in JOBS.items()
        for step in spec["steps"]
        if needle in json.dumps(step)
    }


def test_it_runs_when_a_release_was_published():
    triggers = WORKFLOW.get("on", WORKFLOW.get(True))
    publish = yaml.safe_load(
        (REPO / ".github" / "workflows" / "publish.yml").read_text("utf-8")
    )
    assert triggers["workflow_run"]["workflows"] == [publish["name"]]
    assert "schedule" not in triggers


def test_the_provider_key_never_reaches_the_step_that_runs_the_agent():
    assert holders("secrets.FIREWORKS_API_KEY") == {
        ("plan", "Require the Fireworks key"),
        ("run", "Start GAIA's embedded Lemonade"),
        ("run", "Require the model to answer"),
    }
    for scope in (WORKFLOW, *JOBS.values()):
        assert "secrets." not in json.dumps(scope.get("env") or {})


def test_a_pull_request_runs_only_the_free_check():
    assert JOBS["pipeline"]["if"] == "github.event_name == 'pull_request'"
    assert "github.event_name != 'pull_request'" in JOBS["plan"]["if"]
    assert "secrets." not in json.dumps(JOBS["pipeline"])
    for name in ("run", "report"):
        assert "needs.plan.outputs.run == 'true'" in JOBS[name]["if"]


def test_the_pipeline_check_leaves_time_for_its_task():
    named = {s.get("name"): s for s in JOBS["pipeline"]["steps"]}
    run = named["Run one task with a stand-in model"]["run"]
    minutes = int(re.search(r"--minutes (\d+)", run)[1])
    # regex-log's own limits: 900 s for the agent and 900 s for the grader.
    needed = 900 + 900 + tb.OVERHEAD_SECONDS
    assert needed < minutes * 60 < JOBS["pipeline"]["timeout-minutes"] * 60


def test_only_the_attach_job_can_write_and_it_runs_no_agent():
    assert WORKFLOW["permissions"] == {"contents": "read"}
    writers = [
        n for n, j in JOBS.items() if "write" in j.get("permissions", {}).values()
    ]
    assert writers == ["attach"]
    assert "benchmark_release.py attach" in JOBS["attach"]["steps"][-1]["run"]
    assert not holders('persist-credentials": true')


def test_inputs_reach_the_shell_through_the_environment():
    for spec in JOBS.values():
        for step in spec["steps"]:
            assert "${{" not in step.get("run", ""), step["name"]


def test_the_local_lane_has_its_own_model_and_no_cap(tmp_path):
    cfg = tb.config("qwen4")
    assert (cfg["model"], cfg["runs_on"]) == ("Qwen4-35B-A3B-GGUF", "local")
    assert cfg["small"] == CFG["small"] and CFG["runs_on"] == "cloud"
    tasks = {n: make_task(tmp_path, n) for n in CFG["small"]}
    made = tb.plan(tasks, cfg, "small", None, None)
    assert (made["lane"], made["budget_usd"], len(made["shards"])) == ("qwen4", None, 1)
    assert made["shards"][0]["budget_usd"] is None
    with pytest.raises(tb.BenchError, match="costs nothing"):
        tb.plan(tasks, cfg, "small", None, 5.0)


def test_a_local_run_reports_the_lab_pc_and_no_cost(tmp_path):
    planned = {"set": "small", "attempts": 1, "budget_usd": None, "tasks": ["a"]}
    data = tb.report(
        cfg=tb.config("qwen4"),
        planned=planned,
        shares=[],
        release={
            "tag": "main-1",
            "version": "main-1",
            "kind": "commit",
            "commit": "c" * 40,
        },
        sha256="0" * 64,
        run_url="https://example.com",
    )
    assert data["model"]["runs_on"] == "local" and "Strix Halo" in data["hardware"]
    assert data["totals"]["cost_usd"] is None


def test_the_local_lane_starts_only_by_hand_and_checks_docker_first():
    local = JOBS["local"]
    assert "lane == 'qwen4'" in local["if"] and "lane == 'cloud'" in JOBS["run"]["if"]
    assert "lane == 'cloud'" in JOBS["attach"]["if"]
    # Not inside the "or" that hand-started runs go through.
    assert "vars.BENCHMARK_RESULTS_PUBLIC == 'true' && (" in JOBS["attach"]["if"]
    assert local["steps"][0]["name"] == "Require Docker"
    assert local["steps"][-1]["name"] == "Leave the machine clean"
    assert "secrets." not in str(local)


def test_a_release_starts_it_only_once_a_maintainer_turned_that_on():
    gate = " ".join(JOBS["plan"]["if"].split())
    assert (
        "github.event_name != 'workflow_run' || "
        "(vars.BENCHMARKS_ON_RELEASE == 'true' &&" in gate
    )
