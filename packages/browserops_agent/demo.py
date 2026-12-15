"""An isolated synthetic demo subprocess with an explicitly owned SQLite file."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx


class DemoSandbox:
    """Cloud/Linux test helper; not a security sandbox for untrusted applications."""

    _application = "browserops_demo.app:app"

    def __init__(self, directory: str | Path, *, dataset_id: str = "crm-baseline-v1") -> None:
        self.directory = Path(directory).resolve()
        self.database_path = self.directory / "demo.sqlite3"
        self.origin = ""
        self.dataset_id = dataset_id
        self._process: subprocess.Popen[bytes] | None = None

    def __enter__(self) -> DemoSandbox:
        self.directory.mkdir(parents=True, exist_ok=True)
        if self.database_path.exists():
            raise FileExistsError("demo sandbox requires a fresh database path")
        # Evaluation profiles are applied only to this freshly owned synthetic
        # database, before any application request or grading baseline exists.
        from browserops_demo.store import DemoStore

        from .evaluation_data import prepare_evaluation_dataset

        fixture_store = DemoStore(self.database_path)
        fixture_store.close()
        prepare_evaluation_dataset(self.database_path, self.dataset_id)
        environment = os.environ.copy()
        environment["BROWSEROPS_DEMO_DB_PATH"] = str(self.database_path)
        environment["BROWSEROPS_AUTH_MODE"] = "demo"
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(128)
            self.origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
            with (self.directory / "server.log").open("wb") as log:
                self._process = subprocess.Popen(
                    [
                        sys.executable, "-m", "uvicorn", self._application,
                        "--fd", str(listener.fileno()), "--log-level", "error", "--no-access-log",
                    ],
                    env=environment,
                    pass_fds=(listener.fileno(),),
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
        try:
            deadline = time.monotonic() + 15
            with httpx.Client(timeout=0.5, trust_env=False) as client:
                while time.monotonic() < deadline:
                    if self._process.poll() is not None:
                        raise RuntimeError("demo server exited during startup; inspect server.log")
                    try:
                        response = client.get(self.origin + "/health")
                        if response.status_code == 200:
                            return self
                    except httpx.HTTPError:
                        pass
                    time.sleep(0.05)
            raise TimeoutError("demo server did not become ready")
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        if self._process is not None:
            self._process.terminate()
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait(timeout=5)
            finally:
                self._process = None

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()
