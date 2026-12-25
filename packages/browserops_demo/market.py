"""Local shopping jobs, with optional durable leases and scoped event replay."""

import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, RLock, Thread
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from browserops_agent.execution import digest
from browserops_agent.part_numbers import annotate


class MarketQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    question: str = Field(min_length=1, max_length=1200)
    arm: Literal[
        "adaptive38",
        "legacy_review38",
        "evidence39",
        "precision40",
        "judge40",
        "coverage40",
        "adaptive41",
        "intent41",
        "entity42",
        "task43",
    ] = "evidence39"


@dataclass
class Job:
    owner: tuple[str, str, str]
    request: MarketQuestion
    id: str = field(default_factory=lambda: uuid4().hex)
    token: str = ""
    attempts: int = 1
    start: float = field(default_factory=time.monotonic)
    end: float | None = None
    status: str = "running"
    events: list[dict] = field(default_factory=list)
    result: dict | None = None
    stop: Event = field(default_factory=Event)


def child_environment(src: Path):
    allow = (
        "PATH",
        "LANG",
        "LC_ALL",
        "BROWSEROPS_R1_GPU",
        "BROWSEROPS_R1_THREADS",
        "BROWSEROPS_CHROMIUM_EXECUTABLE",
        "BROWSEROPS_WEBMALL_ROOT",
        "BROWSEROPS_R1_PORT",
        "BROWSEROPS_EMBED_PORT",
        "PLAYWRIGHT_BROWSERS_PATH",
    )
    return {
        **{k: os.environ[k] for k in allow if k in os.environ},
        "PYTHONPATH": os.pathsep.join([str(src / "packages"), str(src)]),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
    }


class MarketLab:
    """One active job per server. Durable mode uses a separate queue file."""

    def __init__(self, source: Path, validate: Callable[[str], str], storage: Path | None = None):
        from browserops_demo.market_queue import MarketQueue

        self.queue = MarketQueue(storage) if storage is not None else None
        self.source = source.resolve()
        self.validate = validate
        self.lock = RLock()
        self.jobs: dict[str, Job] = {}
        self.thread: Thread | None = None
        self.closed = False

    def _prune(self):
        for uid, job in list(self.jobs.items()):
            if job.end is not None and time.monotonic() - job.end >= 1800:
                del self.jobs[uid]

    def history(self, owner):
        with self.lock:
            if self.queue is None:
                return []
            return [
                {k: r[k] for k in ("id", "status", "question", "arm", "attempts")}
                for r in self.queue.visible(owner)
            ]

    def resume(self, owner, uid, permitted):
        with self.lock:
            if not self.queue:
                raise HTTPException(404, "持久化未启用。")
            data = self.read(owner, uid)
            if data["status"] != "interrupted":
                raise HTTPException(409, "该任务不可恢复。")
            request = MarketQuestion(question=data["question"], arm=data["arm"])
            return self.start(owner, request, permitted, existing=uid)

    def start(self, owner, request, permitted, *, existing=None):
        try:
            question = self.validate(request.question)
        except ValueError:
            raise HTTPException(422, "仅支持本地四店商品页，最多两个参考商品。") from None
        with self.lock:
            self._prune()
            uid = existing or uuid4().hex
            if self.queue and not existing and request.request_id:
                uid = digest([owner, request.request_id])[:32]
                prior = self.queue.visible(owner, uid)
                if prior:
                    if prior[0]["question"] != question or prior[0]["arm"] != request.arm:
                        raise HTTPException(409, "该请求编号已用于其他任务。")
                    return {"id": uid}
            if self.closed or self.thread is not None and self.thread.is_alive():
                raise HTTPException(409, "本机已有任务执行中，请稍后再试。")
            while len(self.jobs) >= 16:
                del self.jobs[next(iter(self.jobs))]
            job = Job(owner, request.model_copy(update={"question": question}), id=uid)
            if self.queue:
                if existing is None:
                    try:
                        _, created = self.queue.submit(job.id, owner, job.request)
                    except ValueError:
                        raise HTTPException(409, "同一请求编号的内容不一致。") from None
                    if not created:
                        return {"id": job.id}
                token = self.queue.claim(job.id)
                if not token:
                    raise HTTPException(409, "任务已被领取或已结束。")
                job.token = token
                job.attempts = (self.queue.get_agent_run(job.id) or {})["attempt_count"]
            self.jobs[job.id] = job
            self.thread = Thread(target=self._worker, args=(job, permitted), daemon=True)
            self.thread.start()
            return {"id": job.id}

    def read(self, owner, uid, *, cancel=False) -> dict:
        with self.lock:
            self._prune()
            job = self.jobs.get(uid)
            if self.queue:
                rows = self.queue.visible(owner, uid)
                if not rows:
                    raise HTTPException(404, "任务不存在。")
                if cancel:
                    self.queue.request_agent_run_cancel(uid)
                    if job:
                        job.stop.set()
                    rows = self.queue.visible(owner, uid)
                return annotate(rows[0])
            if not job or job.owner != owner:
                raise HTTPException(404, "任务不存在或记录已过期。")
            if cancel and job.end is None:
                job.stop.set()
            return dict(
                id=uid,
                status=job.status,
                arm=job.request.arm,
                question=job.request.question,
                events=list(job.events),
                result=job.result,
                elapsed=round((job.end or time.monotonic()) - job.start, 1),
            )

    def close(self):
        with self.lock:
            self.closed = True
            for job in self.jobs.values():
                job.stop.set()
        if self.thread:
            self.thread.join(timeout=5)
        if self.queue and not (self.thread and self.thread.is_alive()):
            self.queue.close()

    def _snapshot(self, job):
        return dict(events=list(job.events), elapsed=round(time.monotonic() - job.start, 1))

    def _finalize(self, job, status):
        queue = self.queue
        if not queue:
            return "cancelled" if job.stop.is_set() else status
        phase = "reading"
        path = queue.state_path(job.id)
        if path.exists():
            db = sqlite3.connect(path)
            try:
                row = db.execute("SELECT phase FROM task").fetchone()
                phase = row[0] if row else "reading"
            except sqlite3.Error:
                phase = "unknown"
            finally:
                db.close()
        if phase in ("submitting", "unknown"):
            status = "review"
        retry = (self.closed or status == "interrupted") and status not in ("completed", "review")
        if queue.save(job.id, job.token, self._snapshot(job), release=retry) and not retry:
            queue.finish(job.id, job.token, status, job.result)
        return "interrupted" if retry else status

    def _worker(self, job, permitted):
        status = "failed"
        try:
            if not permitted():
                status = "cancelled"
                return
            with TemporaryDirectory(prefix="browserops-market-") as folder:
                status = self._run(job, Path(folder), permitted)
        except Exception:
            # No browser output, filesystem paths or account metadata in HTTP errors.
            status = "failed"
        finally:
            with self.lock:
                job.end = time.monotonic()
                job.status = self._finalize(job, status)
                if job.status != "completed":
                    job.result = None

    def _run(self, job, folder, permitted):
        out = folder / "events.jsonl"
        command = [
            sys.executable,
            "-u",
            "-m",
            "evals.miniwob.shop39",
            str(folder / "run"),
            "--arm",
            job.request.arm,
        ]
        if self.queue:
            command.extend(
                [
                    "--checkpoint",
                    str(self.queue.state_path(job.id)),
                    "--supervisor",
                    str(os.getpid()),
                ]
            )
        env = child_environment(self.source)
        env["HOME"] = str(folder)
        with out.open("xb") as sink, out.open("rb") as reader:
            proc = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=sink,
                stderr=subprocess.DEVNULL,
                env=env,
                cwd=self.source,
                start_new_session=True,
            )
            try:
                assert proc.stdin is not None
                proc.stdin.write(job.request.question.encode())
                proc.stdin.close()
                while True:
                    if self.queue and not self.queue.pulse(job.id, job.token):
                        return "cancelled"
                    if job.stop.is_set() or not permitted():
                        return "cancelled"
                    if time.monotonic() - job.start > 900:
                        return "timeout"
                    done = proc.poll() is not None
                    while True:
                        pos = reader.tell()
                        line = reader.readline(65536)
                        if len(line) >= 65536:
                            return "failed"
                        if not line.endswith(b"\n"):
                            reader.seek(pos)
                            break
                        msg = json.loads(line)
                        with self.lock:
                            if msg["kind"] in ("browser", "model") and len(job.events) < 80:
                                job.events.append(msg)
                            elif msg["kind"] != "receipt":
                                return "failed"
                    if self.queue and not self.queue.save(job.id, job.token, self._snapshot(job)):
                        return "cancelled"
                    if done:
                        if proc.returncode:
                            return "interrupted" if proc.returncode < 0 and self.queue else "failed"
                        result = json.loads((folder / "run/receipt.json").read_bytes())
                        if result["arm"] != job.request.arm or result["status"] not in (
                            "ungraded",
                            "abstained",
                        ):
                            return "failed"
                        with self.lock:
                            job.result = result
                        return "completed"
                    job.stop.wait(0.8)
            finally:
                if proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                proc.wait()
