# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Harbor agent that runs a released gaiacpp inside a Terminal-Bench task.

Harbor imports it (``-a terminal_bench_agent:GaiacppAgent``); it needs only
Harbor and the standard library. util/terminal_bench.py starts it.
"""

from __future__ import annotations

import json
import os
import shlex
from pathlib import Path

from harbor.agents.installed.base import BaseInstalledAgent
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

GAIACPP = "/opt/gaiacpp/gaiacpp"
RESULT = "gaiacpp.json"
KEY_ENV = "GAIA_BENCH_KEY"
#: Fixed for every run and listed in the results file.
FLAGS = ("--yolo", "--bare", "--max-steps", "--time-limit")


class GaiacppAgent(BaseInstalledAgent):
    """gaiacpp, headless, one turn per task."""

    def __init__(
        self, *args, binary: str, relay_url: str, time_limit: int, **kwargs
    ) -> None:
        super().__init__(*args, **kwargs)
        self.binary = Path(binary)
        self.relay_url = relay_url
        self.time_limit = int(time_limit)

    @staticmethod
    def name() -> str:
        return "gaiacpp"

    def get_version_command(self) -> str | None:
        return f"{GAIACPP} --version"

    async def install(self, environment: BaseEnvironment) -> None:
        await self.exec_as_root(environment, command="mkdir -p /opt/gaiacpp")
        await environment.upload_file(self.binary, GAIACPP)
        await self.exec_as_root(
            environment, command=f"chmod 755 {GAIACPP} && {GAIACPP} --version"
        )

    async def run(
        self, instruction: str, environment: BaseEnvironment, context: AgentContext
    ) -> None:
        await self._upload_config_text(
            environment,
            content=instruction,
            remote_path="/tmp/gaiacpp-instruction.md",
            filename="instruction.md",
        )
        # A non-zero exit is a result, not a harness error: the task is still graded.
        await self.exec_as_agent(
            environment,
            command=(
                f"{GAIACPP} -p --prompt-file /tmp/gaiacpp-instruction.md "
                f"-m {shlex.quote(self.model_name or '')} "
                f"--base-url {shlex.quote(self.relay_url)} --api-key-env {KEY_ENV} "
                f"--output-format json --yolo --bare --max-steps 0 --time-limit {self.time_limit} "
                f"> /logs/agent/{RESULT} 2> /logs/agent/gaiacpp.stderr.txt || true"
            ),
            env={KEY_ENV: os.environ[KEY_ENV]},
        )

    def populate_context_post_run(self, context: AgentContext) -> None:
        path = self.logs_dir / RESULT
        lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
        try:
            record = json.loads(lines[-1]) if lines else {}
        except ValueError:
            record = {}
        context.n_input_tokens = record.get("input_tokens")
        context.n_output_tokens = record.get("output_tokens")
        context.n_cache_tokens = record.get("cached_tokens")
