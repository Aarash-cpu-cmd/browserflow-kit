"""Workflow runner: browser lifecycle, retries, pacing, artifacts."""
from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .actions import execute_step
from .browser import BrowserProcess, find_browser
from .cdp import close_tab, new_tab, TabSession
from .errors import BrowserFlowError, StepError
from .models import Workflow
from .policy import Scope


def _slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip("-") or "run"


@dataclass
class RunSummary:
    status: str
    artifact_dir: str
    steps: list[dict[str, Any]] = field(default_factory=list)
    outputs: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "artifact_dir": self.artifact_dir,
            "steps": self.steps,
            "outputs": self.outputs,
            "error": self.error,
        }


async def _check_current_scope(tab, scope: Scope) -> None:
    url = await tab.current_url()
    if not url or url in {"about:blank", "chrome-error://chromewebdata/"}:
        return
    scope.check_url(url, "current page")


async def run_workflow_async(
    workflow: Workflow,
    artifacts_dir: str | Path | None = None,
    browser_executable: str | None = None,
    port: int | None = None,
    headless: bool = True,
    user_data_dir: str | None = None,
    keep_browser: bool = False,
) -> RunSummary:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    root = Path(artifacts_dir or Path("runs") / f"{stamp}-{_slug(workflow.name)}")
    root.mkdir(parents=True, exist_ok=True)
    scope = Scope(workflow.allowed_domains, workflow.allow_local, workflow.allow_file)

    browser: BrowserProcess | None = None
    browser_port = port
    if browser_port is None:
        browser = BrowserProcess(find_browser(browser_executable), headless=headless, user_data_dir=user_data_dir)
        await browser.start()
        browser_port = browser.port

    target = None
    tab = None
    variables = dict(workflow.variables)
    initial_keys = set(variables)
    summary = RunSummary(status="running", artifact_dir=str(root))
    started = time.time()
    try:
        initial_url = workflow.base_url or "about:blank"
        if workflow.base_url:
            scope.check_url(workflow.base_url, "base_url")
        target = await new_tab(initial_url, port=browser_port)
        tab = await TabSession.open(target)
        if workflow.base_url:
            await tab.wait_ready()
            await _check_current_scope(tab, scope)

        last_network_action = 0.0
        for index, step in enumerate(workflow.steps):
            record = {"index": index, "action": step.action, "name": step.name, "status": "running", "attempts": []}
            summary.steps.append(record)
            failed: Exception | None = None
            for attempt in range(step.retries + 1):
                try:
                    if step.delay_ms:
                        await asyncio.sleep(step.delay_ms / 1000)
                    if step.action in {"navigate", "click", "type_text", "press_key", "select_option", "set_checkbox"}:
                        elapsed = time.time() - last_network_action
                        minimum = workflow.min_interval_ms / 1000
                        if elapsed < minimum:
                            await asyncio.sleep(minimum - elapsed)
                        last_network_action = time.time()
                    result = await execute_step(
                        tab,
                        step,
                        variables,
                        root,
                        scope,
                        allow_javascript=workflow.allow_javascript,
                    )
                    await _check_current_scope(tab, scope)
                    record["status"] = "succeeded"
                    record["result"] = result
                    record["attempts"].append({"attempt": attempt + 1, "status": "succeeded"})
                    failed = None
                    break
                except Exception as e:  # retry boundary: one step at a time
                    failed = e
                    record["attempts"].append({"attempt": attempt + 1, "status": "failed", "error": str(e)[:500]})
                    if attempt < step.retries:
                        await asyncio.sleep(min(2 ** attempt, 8))
            if failed is not None:
                if step.optional:
                    record["status"] = "skipped"
                    record["error"] = str(failed)[:500]
                    continue
                raise StepError(f"step {index} ({step.action}) failed: {failed}") from failed

        summary.status = "succeeded"
    except Exception as e:
        summary.status = "failed"
        summary.error = str(e)[:1000]
        try:
            if tab:
                data = await tab.capture_screenshot()
                if data:
                    import base64
                    (root / "failure.png").write_bytes(base64.b64decode(data))
        except Exception:
            pass
    finally:
        summary.outputs = {k: v for k, v in variables.items() if k not in initial_keys}
        report = summary.to_dict()
        report["workflow"] = workflow.name
        report["duration_ms"] = int((time.time() - started) * 1000)
        try:
            (root / "run.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + chr(10), encoding="utf-8")
        except Exception:
            pass
        if tab:
            try:
                await tab.close()
            except Exception:
                pass
        if target and browser_port:
            try:
                await close_tab(target.get("id", ""), port=browser_port)
            except Exception:
                pass
        if browser and not keep_browser:
            await browser.stop()
    return summary


def run_workflow(workflow: Workflow, **kwargs) -> RunSummary:
    try:
        return asyncio.run(run_workflow_async(workflow, **kwargs))
    except BrowserFlowError:
        raise
