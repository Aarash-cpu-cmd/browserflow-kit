"""Load and validate JSON workflow documents."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from .errors import WorkflowError
from .models import Workflow
from .policy import validate_step_urls

_ENV_RE = re.compile(re.escape(chr(36) + chr(123)) + r"ENV:([A-Za-z_][A-Za-z0-9_]*)" + re.escape(chr(125)))


def expand_env(value: Any) -> Any:
    """Expand environment references without ever printing secret values."""
    if isinstance(value, str):
        def repl(match):
            key = match.group(1)
            if key not in os.environ:
                raise WorkflowError(f"environment variable {key} is required by the workflow")
            return os.environ[key]
        return _ENV_RE.sub(repl, value)
    if isinstance(value, list):
        return [expand_env(v) for v in value]
    if isinstance(value, dict):
        return {k: expand_env(v) for k, v in value.items()}
    return value


def load_workflow(path: str | Path) -> Workflow:
    p = Path(path)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise WorkflowError(f"{p}: invalid JSON at line {e.lineno}: {e.msg}") from e
    wf = Workflow.from_dict(expand_env(raw))
    validate_step_urls(wf)
    return wf


EXAMPLE = {
    "name": "example-com-smoke",
    "base_url": "https://example.com/",
    "allowed_domains": ["example.com"],
    "min_interval_ms": 250,
    "steps": [
        {"action": "wait_for_selector", "params": {"selector": "h1"}},
        {"action": "extract_text", "params": {"selector": "h1", "save_as": "heading"}},
        {"action": "screenshot", "params": {"path": "example.png"}},
    ],
}


def write_example(path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(EXAMPLE, indent=2, ensure_ascii=False) + chr(10), encoding="utf-8")
    return p
