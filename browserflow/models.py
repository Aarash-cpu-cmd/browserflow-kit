"""Workflow data model and validation.

The workflow format is deliberately small and inspectable. It is JSON rather
than executable configuration so a reviewer can understand what a run will do
before starting a browser.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .errors import WorkflowError

ACTIONS = {
    "navigate",
    "wait",
    "wait_for_selector",
    "wait_for_url",
    "wait_for_function",
    "click",
    "type_text",
    "press_key",
    "select_option",
    "set_checkbox",
    "scroll",
    "extract_text",
    "extract_attribute",
    "screenshot",
    "save_html",
    "evaluate",
    "media_state",
}

_REQUIRED_PARAMS = {
    "navigate": {"url"},
    "wait": {"ms"},
    "wait_for_selector": {"selector"},
    "wait_for_url": {"contains"},
    "wait_for_function": {"expression"},
    "click": {"selector"},
    "type_text": {"selector", "text"},
    "press_key": {"key"},
    "select_option": {"selector", "value"},
    "set_checkbox": {"selector", "checked"},
    "scroll": set(),
    "extract_text": {"selector"},
    "extract_attribute": {"selector", "attribute"},
    "screenshot": set(),
    "save_html": set(),
    "evaluate": {"expression"},
    "media_state": set(),
}


def _expect_mapping(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise WorkflowError(f"{label} must be an object")
    return value


def _expect_bool(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise WorkflowError(f"{label} must be a boolean")
    return value


def _expect_int(value: Any, label: str, minimum: int = 0, maximum: int = 600_000) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise WorkflowError(f"{label} must be an integer")
    if not minimum <= value <= maximum:
        raise WorkflowError(f"{label} must be between {minimum} and {maximum}")
    return value


@dataclass(frozen=True)
class Step:
    action: str
    params: dict[str, Any] = field(default_factory=dict)
    name: str | None = None
    timeout_ms: int = 10_000
    retries: int = 0
    delay_ms: int = 0
    optional: bool = False

    @classmethod
    def from_dict(cls, raw: dict[str, Any], index: int) -> "Step":
        raw = _expect_mapping(raw, f"steps[{index}]")
        action = raw.get("action")
        if not isinstance(action, str) or not action:
            raise WorkflowError(f"steps[{index}].action must be a non-empty string")
        if action not in ACTIONS:
            raise WorkflowError(f"steps[{index}].action {action!r} is not supported")
        params = dict(_expect_mapping(raw.get("params", {}), f"steps[{index}].params"))
        missing = sorted(_REQUIRED_PARAMS[action] - set(params))
        if missing:
            raise WorkflowError(f"steps[{index}] is missing required params: {', '.join(missing)}")
        name = raw.get("name")
        if name is not None and not isinstance(name, str):
            raise WorkflowError(f"steps[{index}].name must be a string")
        return cls(
            action=action,
            params=params,
            name=name,
            timeout_ms=_expect_int(raw.get("timeout_ms", 10_000), f"steps[{index}].timeout_ms", 1),
            retries=_expect_int(raw.get("retries", 0), f"steps[{index}].retries", 0, 10),
            delay_ms=_expect_int(raw.get("delay_ms", 0), f"steps[{index}].delay_ms", 0),
            optional=bool(raw.get("optional", False)),
        )


@dataclass(frozen=True)
class Workflow:
    name: str
    steps: tuple[Step, ...]
    base_url: str | None = None
    allowed_domains: tuple[str, ...] = ()
    variables: dict[str, Any] = field(default_factory=dict)
    min_interval_ms: int = 250
    allow_local: bool = False
    allow_file: bool = False
    allow_javascript: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Workflow":
        raw = _expect_mapping(raw, "workflow")
        name = raw.get("name")
        if not isinstance(name, str) or not name.strip():
            raise WorkflowError("workflow.name must be a non-empty string")
        base_url = raw.get("base_url")
        if base_url is not None and not isinstance(base_url, str):
            raise WorkflowError("workflow.base_url must be a string")
        domains_raw = raw.get("allowed_domains", [])
        if not isinstance(domains_raw, list) or not all(isinstance(x, str) for x in domains_raw):
            raise WorkflowError("workflow.allowed_domains must be a list of host names")
        domains = tuple(_validate_domain(x) for x in domains_raw)
        steps_raw = raw.get("steps")
        if not isinstance(steps_raw, list) or not steps_raw:
            raise WorkflowError("workflow.steps must be a non-empty list")
        steps = tuple(Step.from_dict(s, i) for i, s in enumerate(steps_raw))
        variables = dict(_expect_mapping(raw.get("variables", {}), "workflow.variables"))
        metadata = dict(_expect_mapping(raw.get("metadata", {}), "workflow.metadata"))
        min_interval = _expect_int(raw.get("min_interval_ms", 250), "workflow.min_interval_ms", 0, 60_000)
        allow_local = _expect_bool(raw.get("allow_local", False), "workflow.allow_local")
        allow_file = _expect_bool(raw.get("allow_file", False), "workflow.allow_file")
        allow_javascript = _expect_bool(raw.get("allow_javascript", False), "workflow.allow_javascript")
        wf = cls(
            name=name.strip(),
            base_url=base_url,
            allowed_domains=domains,
            steps=steps,
            variables=variables,
            min_interval_ms=min_interval,
            allow_local=allow_local,
            allow_file=allow_file,
            allow_javascript=allow_javascript,
            metadata=metadata,
        )
        needs_scope = any(s.action == "navigate" and str(s.params.get("url", "")).startswith(("http://", "https://")) for s in steps)
        if (base_url and base_url.startswith(("http://", "https://")) or needs_scope) and not domains and not allow_local:
            raise WorkflowError("HTTP workflows must declare allowed_domains or set allow_local=true")
        return wf


def _validate_domain(domain: str) -> str:
    d = domain.strip().lower().rstrip(".")
    if not d or d == "*" or "*" in d:
        raise WorkflowError(f"wildcard domain {domain!r} is not allowed; list exact host names")
    if "/" in d or ":" in d:
        raise WorkflowError(f"allowed_domains entries must be host names, not URLs or host:port: {domain!r}")
    return d.lstrip(".")


def substitute(value: Any, variables: dict[str, Any]) -> Any:
    """Recursively replace  placeholders in strings."""
    if isinstance(value, str):
        out = value
        for key, replacement in variables.items():
            out = out.replace("{" + key + "}", str(replacement))
        return out
    if isinstance(value, list):
        return [substitute(v, variables) for v in value]
    if isinstance(value, dict):
        return {k: substitute(v, variables) for k, v in value.items()}
    return value
