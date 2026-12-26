# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Answer a student model's chat calls with a teacher, and record every call.

Sits in front of Lemonade like evaluate/fake_pc_proxy.py (same fake small PC), but:
- a chat completion for --student is sent to --teacher instead, and the request plus
  the reconstructed reply are appended to --record as one JSONL row;
- /load for the student succeeds without loading anything, and /health lists the
  student as loaded, so GAIA keeps the student's prompt, tools and thinking schedule
  while nothing touches the local GPU.

With --handoff the real student is loaded and answers the first k replies of each user
turn, then the teacher takes over; every recorded row says which one answered ("by").
The student's own load, unload and health calls then pass through untouched.

With --stuck N, for single-task runs (one proxy per run), the loaded student drives until
it is stuck: gaiacpp's repeat guard fired, its last two tool calls both failed, or it gave
N replies (--stuck-on picks which of these count). The teacher then answers every later
call of the run, and each row says why it took over ("why").

usage: record_proxy.py --listen PORT --upstream LEMONADE_URL --record calls.jsonl \
    --teacher TEACHER_MODEL_ID [--student Qwen3.5-2B-GGUF] [--tag TAG] \
    [--teacher-url OTHER_LEMONADE_URL]  (its key is read from FT_TEACHER_KEY) \
    [--handoff 1,2,4,7,999,999 | --stuck 25 [--stuck-on guard,failed,cap]]
"""

import argparse
import hashlib
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

HOP = {
    "connection",
    "keep-alive",
    "transfer-encoding",
    "content-length",
    "content-encoding",
}
LOCK = threading.Lock()
RECORDED_FIELDS = (
    "messages",
    "tools",
    "chat_template_kwargs",
    "max_tokens",
    "temperature",
)
STUCK_TRIGGERS = ("guard", "failed", "cap")
# gaiacpp's repeat guard, as it appears in a tool result or a nudge to the model.
GUARD = re.compile(
    r"Not run: (this is the|you already called)|nearly the same command 3 times"
)


def merge_stream(raw: bytes) -> dict:
    """Rebuild the assistant message from an OpenAI SSE stream."""
    msg = {
        "role": "assistant",
        "content": "",
        "reasoning_content": "",
        "tool_calls": [],
    }
    finish = None
    for line in raw.decode("utf-8", "replace").splitlines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data or data == "[DONE]":
            continue
        chunk = json.loads(data)
        for ch in chunk.get("choices") or []:
            d = ch.get("delta") or {}
            msg["content"] += d.get("content") or ""
            msg["reasoning_content"] += (
                d.get("reasoning_content") or d.get("reasoning") or ""
            )
            for tc in d.get("tool_calls") or []:
                i = tc.get("index", len(msg["tool_calls"]))
                while len(msg["tool_calls"]) <= i:
                    msg["tool_calls"].append(
                        {
                            "id": "",
                            "type": "function",
                            "function": {"name": "", "arguments": ""},
                        }
                    )
                slot = msg["tool_calls"][i]
                slot["id"] = tc.get("id") or slot["id"]
                fn = tc.get("function") or {}
                slot["function"]["name"] += fn.get("name") or ""
                slot["function"]["arguments"] += fn.get("arguments") or ""
            finish = ch.get("finish_reason") or finish
    msg["finish_reason"] = finish
    return msg


def text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict))
    return ""


def handoff_plan(messages: list, choices: list, salt: str = "") -> tuple:
    """(step, k) for one call: student for a turn's first k replies, then teacher.

    step counts the assistant replies since the last user message. k is fixed per turn by
    a hash of that message, so every call of a turn agrees with no state in the proxy.
    """
    users = [i for i, m in enumerate(messages) if m.get("role") == "user"]
    if not users:
        return 0, choices[0]
    last = users[-1]
    step = sum(1 for m in messages[last + 1 :] if m.get("role") == "assistant")
    key = f"{salt}|{len(users)}|{text_of(messages[last].get('content'))}"
    digest = int(hashlib.sha256(key.encode("utf-8")).hexdigest(), 16)
    return step, choices[digest % len(choices)]


def who_answers(messages: list, handoff: list, salt: str) -> tuple:
    """("student" or "teacher", step, k) for one of the student's chat calls."""
    if not handoff:
        return "teacher", None, None
    step, k = handoff_plan(messages, handoff, salt)
    return ("student" if step < k else "teacher"), step, k


def tool_failed(content) -> bool:
    """Whether one tool result reports a failure: an error, a non-zero exit, a traceback."""
    text = text_of(content)
    try:
        body = json.loads(text)
    except ValueError:
        return "Traceback (most recent call last)" in text
    if not isinstance(body, dict):
        return False
    return bool(body.get("error")) or body.get("exit_code") not in (None, 0)


def stuck_plan(messages: list, cap: int, on=STUCK_TRIGGERS) -> tuple:
    """(replies so far, why the teacher takes over or None) for a single-task run.

    The triggers in `on`: "guard" once the repeat guard has fired, "failed" when the last
    two tool calls both failed, "cap" at cap assistant replies.
    """
    step = sum(1 for m in messages if m.get("role") == "assistant")
    if "guard" in on and any(
        GUARD.search(text_of(m.get("content")) or str(m.get("content")))
        for m in messages
        if m.get("role") in ("tool", "user")
    ):
        return step, "repeat guard"
    tools = [m for m in messages if m.get("role") == "tool"]
    if (
        "failed" in on
        and len(tools) >= 2
        and all(tool_failed(m.get("content")) for m in tools[-2:])
    ):
        return step, "two failed calls"
    if "cap" in on and step >= cap:
        return step, "reply cap"
    return step, None


def who_answers_stuck(messages: list, cap: int, on, took: dict) -> tuple:
    """("student" or "teacher", step, why) in --stuck mode.

    took is the run's state: once the teacher has taken over it keeps the run, even when
    a later call would not trigger on its own.
    """
    step, why = stuck_plan(messages, cap, on)
    if why:
        took.setdefault("why", why)
    why = took.get("why")
    return ("teacher" if why else "student"), step, why


def parse_stuck_on(spec: str) -> tuple:
    """--stuck-on's comma list, each one of guard, failed, cap."""
    on = tuple(x.strip() for x in spec.split(",") if x.strip())
    bad = [x for x in on if x not in STUCK_TRIGGERS]
    if bad or not on:
        raise argparse.ArgumentTypeError(
            f"--stuck-on wants a comma list of {','.join(STUCK_TRIGGERS)}, got {spec!r}"
        )
    return on


def parse_handoff(spec: str) -> list:
    """--handoff's comma list of k values; empty means the teacher answers every call."""
    try:
        ks = [int(x) for x in spec.split(",") if x.strip()]
    except ValueError as e:
        raise argparse.ArgumentTypeError(
            f"--handoff wants comma-separated integers such as 1,2,4,999, got {spec!r}"
        ) from e
    if any(k < 0 for k in ks):
        raise argparse.ArgumentTypeError(f"--handoff values must be >= 0, got {spec!r}")
    return ks


def to_teacher(req: dict, teacher: str) -> dict:
    """The student's chat request, re-addressed to the teacher."""
    out = dict(req, model=teacher)
    out.pop("max_completion_tokens", None)
    # Think where the student would: GAIA sets enable_thinking per call.
    thinks = bool((req.get("chat_template_kwargs") or {}).get("enable_thinking"))
    out["thinking"] = {"type": "enabled" if thinks else "disabled"}
    return out


def teacher_target(upstream: str, path: str, headers: dict, teacher_url: str, key: str):
    """Where a teacher call goes: the upstream Lemonade, or another one with its own key."""
    if not teacher_url:
        return upstream + path, headers
    if not key:
        raise SystemExit(
            "--teacher-url is set but FT_TEACHER_KEY is empty: export the API key of "
            "the Lemonade at " + teacher_url
        )
    sent = {k: v for k, v in headers.items() if k.lower() != "authorization"}
    sent["Authorization"] = "Bearer " + key
    return teacher_url.rstrip("/") + "/chat/completions", sent


def reply_of(raw: bytes, streamed: bool) -> dict:
    """The teacher's assistant message, with its finish_reason, from the raw response."""
    if streamed:
        return merge_stream(raw)
    ch = json.loads(raw)["choices"][0]
    return dict(ch["message"], finish_reason=ch.get("finish_reason"))


def record_row(
    req: dict,
    reply: dict,
    status: int,
    t0: float,
    secs: float,
    tag: str,
    *,
    by: str,
    step=None,
    handoff_k=None,
    why=None,
):
    """One JSONL row: the student's request (teacher-only fields dropped) and the reply."""
    return {
        "t": t0,
        "secs": round(secs, 2),
        "status": status,
        "tag": tag,
        "by": by,
        "step": step,
        "handoff_k": handoff_k,
        "why": why,
        "request": {k: req[k] for k in RECORDED_FIELDS if k in req},
        "reply": reply,
    }


def fake_system_info(info: dict, ram: float, carve_out: float) -> dict:
    """/system-info rewritten to describe a small iGPU PC with no NPU."""
    info["Physical Memory"] = f"{ram:.2f} GB"
    devices = info.setdefault("devices", {})
    devices["amd_gpu"] = [
        {
            "available": True,
            "integrated": True,
            "name": "AMD Radeon(TM) 860M Graphics",
            "vram_gb": carve_out,
            "virtual_mem_gb": (ram - carve_out) / 2,
        }
    ]
    devices.pop("amd_npu", None)
    return info


def make_handler(a):
    took = {}
    fake_health = {
        "model_name": a.student,
        "loaded": True,
        "status": "ready",
        "type": "llm",
        "recipe": "llamacpp",
        "device": "gpu",
        "is_busy": False,
        "is_streaming": False,
        "backend_alive": True,
        "backend_health": "ready",
        "pinned": False,
        "recipe_options": {"ctx_size": a.ctx},
        "max_context_window": a.ctx,
        "checkpoint": a.student_checkpoint,
    }

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            sys.stderr.write("rec: " + fmt % args + "\n")

        def _send_json(self, code, obj):
            payload = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _forward(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else None
            route = self.path.split("?")[0].rstrip("/")
            req = None
            if body and self.command == "POST":
                try:
                    req = json.loads(body)
                except ValueError:
                    req = None
            fake_student = not (a.handoff or a.stuck)
            if (
                fake_student
                and route.endswith("/load")
                and req
                and req.get("model_name") == a.student
            ):
                return self._send_json(
                    200,
                    {"status": "success", "message": f"{a.student} (teacher-backed)"},
                )
            if (
                fake_student
                and route.endswith("/unload")
                and req
                and req.get("model_name") in (a.student, None)
            ):
                return self._send_json(200, {"status": "success"})
            record = bool(
                route.endswith("/chat/completions")
                and req
                and req.get("model") == a.student
            )
            by = step = handoff_k = why = None
            if record and a.stuck:
                by, step, why = who_answers_stuck(
                    req.get("messages") or [], a.stuck, a.stuck_on, took
                )
            elif record:
                by, step, handoff_k = who_answers(
                    req.get("messages") or [], a.handoff, a.tag
                )
            teach = by == "teacher"
            if teach:
                body = json.dumps(to_teacher(req, a.teacher)).encode()
            headers = {
                k: v for k, v in self.headers.items() if k.lower() not in HOP | {"host"}
            }
            if body is not None:
                headers["Content-Length"] = str(len(body))
            url = a.upstream + self.path
            if teach:
                url, headers = teacher_target(
                    a.upstream, self.path, headers, a.teacher_url, a.teacher_key
                )
            t0 = time.time()
            r = requests.request(
                self.command,
                url,
                data=body,
                headers=headers,
                stream=True,
                timeout=(10, 3600),
            )
            if fake_student and route.endswith("/health") and r.status_code == 200:
                info = r.json()
                info.setdefault("all_models_loaded", []).insert(0, fake_health)
                info["model_loaded"] = a.student
                return self._send_json(200, info)
            if route.endswith("/system-info") and r.status_code == 200:
                return self._send_json(
                    200, fake_system_info(r.json(), a.ram, a.carve_out)
                )
            self.send_response(r.status_code)
            for k, v in r.headers.items():
                if k.lower() not in HOP:
                    self.send_header(k, v)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            raw = b""
            for chunk in r.iter_content(chunk_size=None):
                if chunk:
                    if record:
                        raw += chunk
                    self.wfile.write(f"{len(chunk):X}\r\n".encode() + chunk + b"\r\n")
                    self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            if record:
                row = record_row(
                    req,
                    reply_of(raw, bool(req.get("stream"))),
                    r.status_code,
                    t0,
                    time.time() - t0,
                    self.headers.get("X-Record-Tag") or a.tag,
                    by=by,
                    step=step,
                    handoff_k=handoff_k,
                    why=why,
                )
                with LOCK, open(a.record, "a", encoding="utf-8") as f:
                    f.write(json.dumps(row) + "\n")
            return None

        do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _forward

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--listen", type=int, required=True)
    ap.add_argument(
        "--upstream",
        required=True,
        help="the real Lemonade, e.g. http://127.0.0.1:PORT",
    )
    ap.add_argument("--student", default="Qwen3.5-2B-GGUF")
    ap.add_argument("--student-checkpoint", default="unsloth/Qwen3.5-2B-GGUF:Q4_K_M")
    ap.add_argument("--teacher", required=True)
    ap.add_argument(
        "--teacher-url",
        default="",
        help="another Lemonade's /api/v1 serving --teacher; key in FT_TEACHER_KEY",
    )
    ap.add_argument("--record", required=True)
    ap.add_argument("--tag", default="")
    ap.add_argument(
        "--handoff",
        type=parse_handoff,
        default=[],
        help="comma list of k: the loaded student answers a turn's first k replies, "
        "then the teacher takes over (999 = student only); k is picked per turn",
    )
    ap.add_argument(
        "--stuck",
        type=int,
        default=0,
        help="single-task runs: the loaded student drives until it is stuck or has "
        "given this many replies, then the teacher keeps the run",
    )
    ap.add_argument(
        "--stuck-on",
        type=parse_stuck_on,
        default=STUCK_TRIGGERS,
        help="which of guard, failed, cap hand a --stuck run to the teacher",
    )
    ap.add_argument("--ctx", type=int, default=65536)
    ap.add_argument("--ram", type=float, default=8.0)
    ap.add_argument("--carve-out", type=float, default=2.0)
    a = ap.parse_args()
    if a.handoff and a.stuck:
        ap.error("--handoff and --stuck are two recording modes; pick one")
    if a.stuck < 0:
        ap.error(f"--stuck must be >= 0, got {a.stuck}")
    a.teacher_key = os.environ.get("FT_TEACHER_KEY", "")
    teacher_target(a.upstream, "", {}, a.teacher_url, a.teacher_key)
    server = ThreadingHTTPServer(("127.0.0.1", a.listen), make_handler(a))
    print(
        f"recording {a.student} -> {a.teacher} on :{a.listen}, to {a.record}"
        + (f", handoff after {a.handoff}" if a.handoff else "")
        + (
            f", teacher once stuck on {','.join(a.stuck_on)} (cap {a.stuck})"
            if a.stuck
            else ""
        ),
        flush=True,
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
