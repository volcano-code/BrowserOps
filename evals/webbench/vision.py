"""Isolated offline Transformers worker for the local synthetic benchmark only."""

from __future__ import annotations

import asyncio
import base64
import json
import os
from dataclasses import asdict
from pathlib import Path

from browserops_agent.gateway import ModelUsage
from browserops_agent.grounding import Candidate
from browserops_agent.tools import ToolExecutionError


class VisualModel:
    def __init__(self, python: Path, weights: Path, device: str, mode: str):
        self.python = python
        self.weights = weights
        self.device = device
        self.mode = mode
        self.evidence: list[dict] = []

    async def __aenter__(self):
        env = {
            k: v
            for k, v in os.environ.items()
            if k in {"PATH", "HOME", "LANG", "LD_LIBRARY_PATH", "CUDA_VISIBLE_DEVICES"}
        }
        env.update(HF_HUB_OFFLINE="1", TOKENIZERS_PARALLELISM="false", OMP_NUM_THREADS="6")
        self.proc = await asyncio.create_subprocess_exec(
            str(self.python),
            "-I",
            str(Path(__file__).with_name("vl_worker.py")),
            str(self.weights),
            self.device,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            env=env,
        )
        try:
            if (
                not self.proc.stdout
                or await asyncio.wait_for(self.proc.stdout.readline(), 240) != b"ready\n"
            ):
                raise RuntimeError("vision worker failed to start")
        except BaseException:
            await self.close()
            raise
        return self

    async def choose(
        self, target: str, options: list[Candidate], crops: list[Path]
    ) -> tuple[str, ModelUsage]:
        if len(crops) != len(options) or not self.proc.stdin or not self.proc.stdout:
            raise ToolExecutionError("missing_visual_evidence")
        data = {
            "target": target,
            "mode": self.mode,
            "options": [asdict(c) for c in options],
            "images": [base64.b64encode(f.read_bytes()).decode("ascii") for f in crops],
        }
        self.proc.stdin.write((json.dumps(data) + "\n").encode())
        await self.proc.stdin.drain()
        raw = await asyncio.wait_for(self.proc.stdout.readline(), 90)
        if not raw:
            raise RuntimeError("visual worker interrupted")
        result = json.loads(raw)
        self.evidence.append({"target": target, **result})
        return result["choice"], ModelUsage(result["inputs"], 1)

    async def close(self):
        if self.proc.stdin:
            self.proc.stdin.close()
        try:
            await asyncio.wait_for(self.proc.wait(), 10)
        except TimeoutError:
            self.proc.kill()
            await self.proc.wait()

    async def __aexit__(self, *args):
        await self.close()
