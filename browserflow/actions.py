"""Execution of declarative workflow steps on a Playwright-backed session.

Selectors accept Playwright selector syntax: plain CSS by default, plus the
``text=``, ``role=``, ``xpath=`` and other Playwright engines. Playwright
auto-waits for actionability on click/fill/select, so workflows stay stable
on dynamic pages without manual sleep tuning.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from playwright.sync_api import Error as PlaywrightError

from .errors import ScopeError, StepError
from .media import MEDIA_STATE_JS
from .models import Step, substitute
from .policy import Scope


def artifact_path(root: str | Path, requested: str | None, default_name: str) -> Path:
    rel = requested or default_name
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts:
        raise StepError("artifact paths must stay inside the run artifact directory")
    out = Path(root) / p
    out.parent.mkdir(parents=True, exist_ok=True)
    return out


def _fail(action: str, selector: str, e: Exception) -> StepError:
    message = str(e).splitlines()[0][:240] if str(e) else type(e).__name__
    return StepError(f"{action} failed on {selector!r}: {message}")


def execute_step(session, step: Step, variables: dict[str, Any], artifacts_dir: str | Path,
                 scope: Scope, allow_javascript: bool = False) -> Any:
    params = substitute(step.params, variables)
    action = step.action
    timeout = step.timeout_ms
    page = session.page

    try:
        if action == "navigate":
            return session.open_url(str(params["url"]), timeout_ms=timeout)

        if action == "wait":
            ms = int(params["ms"])
            if ms < 0 or ms > 120_000:
                raise StepError("wait.ms must be between 0 and 120000")
            page.wait_for_timeout(ms)
            return {"waited_ms": ms}

        if action == "wait_for_selector":
            selector = str(params["selector"])
            state = "visible" if params.get("visible") else "attached"
            page.wait_for_selector(selector, timeout=timeout, state=state)
            return {"selector": selector, "found": True}

        if action == "wait_for_url":
            needle = str(params["contains"])
            glob = f"**{needle}**" if not needle.startswith(("*", "/", "http")) else needle
            try:
                page.wait_for_url(glob, timeout=timeout)
            except PlaywrightError:
                page.wait_for_url(lambda u: needle in str(u), timeout=timeout)
            url = page.url
            scope.check_url(url, "wait_for_url result")
            return {"url": url}

        if action == "wait_for_function":
            if not allow_javascript:
                raise ScopeError("wait_for_function requires allow_javascript=true in the workflow")
            expression = str(params["expression"])
            page.wait_for_function(expression, timeout=timeout)
            return {"passed": True}

        if action == "click":
            selector = str(params["selector"])
            page.click(selector, timeout=timeout)
            wait_ms = int(params.get("wait_ms", 0))
            if wait_ms:
                page.wait_for_timeout(wait_ms)
            return {"clicked": selector}

        if action == "type_text":
            selector = str(params["selector"])
            text = str(params["text"])
            clear = bool(params.get("clear", True))
            if clear:
                page.fill(selector, text, timeout=timeout)
            else:
                page.click(selector, timeout=timeout)
                page.keyboard.type(text)
            return {"typed_chars": len(text), "selector": selector}

        if action == "press_key":
            key = str(params["key"])
            if len(key) > 64:
                raise StepError("press_key.key is too long")
            page.keyboard.press(key)
            return {"key": key}

        if action == "select_option":
            selector = str(params["selector"])
            value = str(params["value"])
            page.select_option(selector, value=value, timeout=timeout)
            return {"selector": selector, "value": value}

        if action == "set_checkbox":
            selector = str(params["selector"])
            checked = bool(params["checked"])
            page.set_checked(selector, checked, timeout=timeout)
            return {"selector": selector, "checked": checked}

        if action == "scroll":
            selector = params.get("selector")
            if selector:
                page.locator(str(selector)).first.scroll_into_view_if_needed(timeout=timeout)
            else:
                x = int(params.get("x", 0))
                y = int(params.get("y", 600))
                page.mouse.wheel(x, y)
            return {"scrolled": True}

        if action == "extract_text":
            selector = str(params["selector"])
            all_matches = bool(params.get("all", False))
            locator = page.locator(selector)
            if locator.count() == 0:
                if step.optional:
                    value = None
                else:
                    raise StepError(f"extract target not found: {selector}")
            elif all_matches:
                value = [t.strip() for t in locator.all_inner_texts()]
            else:
                value = locator.first.inner_text(timeout=timeout).strip()
            if params.get("save_as"):
                variables[str(params["save_as"])] = value
            return value

        if action == "extract_attribute":
            selector = str(params["selector"])
            attribute = str(params["attribute"])
            all_matches = bool(params.get("all", False))
            locator = page.locator(selector)
            if locator.count() == 0:
                if step.optional:
                    value = None
                else:
                    raise StepError(f"extract target not found: {selector}")
            elif all_matches:
                value = locator.evaluate_all(
                    "(nodes, attr) => nodes.map(n => n.getAttribute(attr))", attribute
                )
            else:
                value = locator.first.get_attribute(attribute, timeout=timeout)
            if params.get("save_as"):
                variables[str(params["save_as"])] = value
            return value

        if action == "screenshot":
            path = artifact_path(artifacts_dir, params.get("path"), "screenshot.png")
            page.screenshot(path=str(path), full_page=bool(params.get("full_page", False)))
            return {"path": str(path)}

        if action == "save_html":
            path = artifact_path(artifacts_dir, params.get("path"), "page.html")
            path.write_text(page.content(), encoding="utf-8")
            return {"path": str(path), "bytes": path.stat().st_size}

        if action == "evaluate":
            if not allow_javascript:
                raise ScopeError("evaluate requires allow_javascript=true in the workflow")
            value = page.evaluate(str(params["expression"]))
            if params.get("save_as"):
                variables[str(params["save_as"])] = value
            return value

        if action == "media_state":
            value = page.evaluate(MEDIA_STATE_JS)
            if params.get("save_as"):
                variables[str(params["save_as"])] = value
            return value

    except (ScopeError, StepError):
        raise
    except PlaywrightError as e:
        raise _fail(action, str(params.get("selector") or params.get("url") or ""), e) from e

    raise StepError(f"unsupported action: {action}")


# Artifact filename sanitation shared by callers that build derived artifacts.
def safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip("-") or "artifact"
