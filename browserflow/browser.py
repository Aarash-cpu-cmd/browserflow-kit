"""Browser process lifecycle management."""
from __future__ import annotations

import asyncio
import os
import shutil
import socket
import subprocess
import tempfile
import time
from dataclasses import dataclass, field

from .cdp import version
from .errors import StepError

CANDIDATES = (
    "chromium",
    "chromium-browser",
    "google-chrome",
    "google-chrome-stable",
    "chrome",
    "msedge",
)


def find_browser(explicit: str | None = None) -> str:
    if explicit:
        return explicit
    for name in CANDIDATES:
        path = shutil.which(name)
        if path:
            return path
    common = [
        "/usr/bin/chromium",
        "/usr/bin/google-chrome",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        os.path.expandvars(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    ]
    for path in common:
        if os.path.exists(path):
            return path
    raise StepError("no Chromium/Chrome executable found; pass --browser /path/to/chrome")


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@dataclass
class BrowserProcess:
    executable: str
    port: int = field(default_factory=free_port)
    headless: bool = True
    user_data_dir: str | None = None
    process: subprocess.Popen | None = None
    _tempdir: tempfile.TemporaryDirectory | None = None

    async def start(self) -> None:
        if self.user_data_dir is None:
            self._tempdir = tempfile.TemporaryDirectory(prefix="browserflow-profile-")
            self.user_data_dir = self._tempdir.name
        args = [
            self.executable,
            f"--remote-debugging-port={self.port}",
            f"--user-data-dir={self.user_data_dir}",
            "--no-first-run",
            "--disable-session-crashed-bubble",
            "about:blank",
        ]
        if self.headless:
            args.insert(1, "--headless=new")
        self.process = subprocess.Popen(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
        )
        deadline = time.time() + 20
        while time.time() < deadline:
            if self.process.poll() is not None:
                raise StepError(f"browser exited during startup with code {self.process.returncode}")
            try:
                await version(self.port)
                return
            except Exception:
                await asyncio.sleep(0.25)
        raise StepError("browser debugging endpoint did not become ready")

    async def stop(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                await asyncio.to_thread(self.process.wait, 10)
            except Exception:
                self.process.kill()
        if self._tempdir:
            self._tempdir.cleanup()
