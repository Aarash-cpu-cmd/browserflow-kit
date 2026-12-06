"""Workflow runner: browser lifecycle, retries, pacing, artifacts."""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .actions import execute_step
from .errors import StepError
from .models import Workflow
from .policy import Scope
from .session import BrowserSession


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


_NETWORK_ACTIONS = {"navigate", "click", "type_text", "press_key", "select_option", "set_checkbox"}


def run_workflow(
    workflow: Workflow,
    artifacts_dir: str | Path | None = None,
    browser_executable: str | None = None,
    port: int | None = None,
    headless: bool = True,
    user_data_dir: str | None = None,
    keep_browser: bool = False,
    session: BrowserSession | None = None,
) -> RunSummary:
    """Execute a validated workflow and return a RunSummary.

    Pass an existing ``session`` to run inside a caller-managed browser
    (used by interactive hosts); otherwise a scoped browser is launched
    and torn down around the run.
    """
    stamp = time.strftime("%Y%m%d-%H%M%S")
    root = Path(artifacts_dir or Path("runs") / f"{stamp}-{_slug(workflow.name)}")
    root.mkdir(parents=True, exist_ok=True)
    scope = Scope(workflow.allowed_domains, workflow.allow_local, workflow.allow_file)

    owns_session = session is None
    if owns_session:
        session = BrowserSession(
            scope=scope,
            headless=headless,
            executable=browser_executable,
            port=port,
            user_data_dir=user_data_dir,
        )

    variables = dict(workflow.variables)
    initial_keys = set(variables)
    summary = RunSummary(status="running", artifact_dir=str(root))
    started = time.time()

    try:
        session.start()
        if workflow.base_url:
            session.open_url(workflow.base_url, timeout_ms=30_000)

        last_network_action = 0.0
        for index, step in enumerate(workflow.steps):
            record = {"index": index, "action": step.action, "name": step.name, "status": "running", "attempts": []}
            summary.steps.append(record)
            failed: Exception | None = None
            for attempt in range(step.retries + 1):
                try:
                    if step.delay_ms:
                        time.sleep(step.delay_ms / 1000)
                    if step.action in _NETWORK_ACTIONS:
                        elapsed = time.time() - last_network_action
                        minimum = workflow.min_interval_ms / 1000
                        if elapsed < minimum:
                            time.sleep(minimum - elapsed)
                        last_network_action = time.time()
                    result = execute_step(
                        session,
                        step,
                        variables,
                        root,
                        scope,
                        allow_javascript=workflow.allow_javascript,
                    )
                    session.check_current_scope()
                    record["status"] = "succeeded"
                    record["result"] = result
                    record["attempts"].append({"attempt": attempt + 1, "status": "succeeded"})
                    failed = None
                    break
                except Exception as e:  # retry boundary: one step at a time
                    failed = e
                    record["attempts"].append({"attempt": attempt + 1, "status": "failed", "error": str(e)[:500]})
                    if attempt < step.retries:
                        time.sleep(min(2 ** attempt, 8))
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
            if session and session.page:
                (root / "failure.png").write_bytes(session.screenshot_bytes())
        except Exception:
            pass
    finally:
        summary.outputs = {k: v for k, v in variables.items() if k not in initial_keys}
        report = summary.to_dict()
        report["workflow"] = workflow.name
        report["duration_ms"] = int((time.time() - started) * 1000)
        try:
            (root / "run.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        except Exception:
            pass
        if owns_session and session and not keep_browser:
            session.close()
    return summary
