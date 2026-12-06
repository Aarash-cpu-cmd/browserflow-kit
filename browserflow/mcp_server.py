"""MCP server exposing BrowserFlow as interactive agent tools.

An AI agent connects over stdio and drives a real browser step by step:
open a page, observe its interactive elements, act, observe again. Batch
workflow execution is available as a single tool for repeatable tasks.

Configuration via environment variables:

- BROWSERFLOW_ALLOWED_DOMAINS  comma-separated exact host names; when set,
  navigation is restricted to those hosts. When unset, any public host is
  allowed but local/private addresses stay blocked.
- BROWSERFLOW_ALLOW_LOCAL=1    permit localhost/private addresses
- BROWSERFLOW_ALLOW_FILE=1     permit file:// URLs (trusted fixtures only)
- BROWSERFLOW_HEADED=1         show the browser window
- BROWSERFLOW_PROFILE_DIR      persistent browser profile directory
- BROWSERFLOW_ARTIFACTS        directory for screenshots and run artifacts
"""
from __future__ import annotations

import os
import queue
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from mcp.server.mcpserver import MCPServer, Image

from .errors import ScopeError, StepError
from .models import Workflow
from .policy import Scope, host_matches, is_local_or_private_host, normalize_host, validate_step_urls
from .runner import run_workflow
from .session import BrowserSession


class InteractiveScope(Scope):
    """Scope semantics for interactive use: declared domains are enforced
    exactly; when no domains are declared, public hosts are permitted while
    local/private/file targets still require explicit opt-in."""

    def check_url(self, url: str, label: str = "url") -> None:
        parsed = urlparse(url)
        scheme = parsed.scheme.lower()
        if scheme == "file":
            if not self.allow_file:
                raise ScopeError(f"{label} uses file://; set BROWSERFLOW_ALLOW_FILE=1 only for trusted local fixtures")
            return
        if scheme not in {"http", "https"}:
            raise ScopeError(f"{label} must use http:// or https://, got {scheme or 'no scheme'}")
        host = normalize_host(parsed.hostname)
        if not host:
            raise ScopeError(f"{label} does not contain a host")
        if is_local_or_private_host(host) and not self.allow_local:
            raise ScopeError(f"{label} targets local/private host {host}; set BROWSERFLOW_ALLOW_LOCAL=1 for authorized local testing")
        if self.allowed_domains and not any(host_matches(host, d) for d in self.allowed_domains):
            raise ScopeError(f"{label} host {host!r} is outside BROWSERFLOW_ALLOWED_DOMAINS")


def scope_from_env() -> InteractiveScope:
    raw = os.environ.get("BROWSERFLOW_ALLOWED_DOMAINS", "")
    domains = tuple(d.strip().lower() for d in raw.split(",") if d.strip())
    return InteractiveScope(
        allowed_domains=domains,
        allow_local=os.environ.get("BROWSERFLOW_ALLOW_LOCAL") == "1",
        allow_file=os.environ.get("BROWSERFLOW_ALLOW_FILE") == "1",
    )


def artifacts_root() -> Path:
    root = Path(os.environ.get("BROWSERFLOW_ARTIFACTS") or Path.home() / ".browserflow" / "artifacts")
    root.mkdir(parents=True, exist_ok=True)
    return root


class BrowserWorker:
    """Single dedicated thread owning the Playwright session.

    The sync Playwright API is bound to the thread that started it, while
    MCP sync tools execute on arbitrary threadpool threads. All browser
    interaction is therefore funneled through this worker's command queue.
    """

    def __init__(self) -> None:
        self._q: queue.Queue = queue.Queue()
        self._session: BrowserSession | None = None
        self._thread = threading.Thread(target=self._loop, daemon=True, name="browserflow-worker")
        self._thread.start()

    def _loop(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                return
            fn, result_q = item
            try:
                result_q.put((True, fn(self)))
            except Exception as exc:  # surfaced to the calling tool
                result_q.put((False, exc))

    def call(self, fn: Callable[["BrowserWorker"], Any]) -> Any:
        result_q: queue.Queue = queue.Queue()
        self._q.put((fn, result_q))
        ok, value = result_q.get()
        if ok:
            return value
        raise value

    # -- helpers executed on the worker thread --

    def session(self) -> BrowserSession:
        if self._session is None or self._session.page is None:
            self._session = BrowserSession(
                scope=scope_from_env(),
                headless=os.environ.get("BROWSERFLOW_HEADED") != "1",
                user_data_dir=os.environ.get("BROWSERFLOW_PROFILE_DIR") or None,
            )
            self._session.start()
        return self._session

    def shutdown(self) -> None:
        def _close(worker: "BrowserWorker") -> None:
            if worker._session is not None:
                worker._session.close()
                worker._session = None
        try:
            self.call(_close)
        finally:
            self._q.put(None)


_worker: BrowserWorker | None = None
_worker_lock = threading.Lock()


def get_worker() -> BrowserWorker:
    global _worker
    with _worker_lock:
        if _worker is None or not _worker._thread.is_alive():
            _worker = BrowserWorker()
        return _worker


def reset_worker() -> None:
    """Test hook: tear down the worker and its browser."""
    global _worker
    with _worker_lock:
        if _worker is not None:
            _worker.shutdown()
            _worker = None


def _after_action(session) -> dict[str, Any]:
    session.check_current_scope()
    return {"url": session.page.url, "title": session.page.title()}


# ---------------------------------------------------------------- tools
# Plain functions so tests can exercise them without the MCP transport.


def tool_open(url: str) -> dict[str, Any]:
    """Navigate the browser to a URL and return the page's interactive elements."""
    def _run(worker):
        session = worker.session()
        info = session.open_url(url)
        obs = session.observe()
        return {**info, "elements": obs["elements"], "element_count": obs["element_count"]}
    return get_worker().call(_run)


def tool_observe() -> dict[str, Any]:
    """Return the current page's URL, title, and interactive elements with selectors."""
    return get_worker().call(lambda w: w.session().observe())


def tool_click(selector: str) -> dict[str, Any]:
    """Click an element. Accepts CSS or Playwright engines like text=Submit or role=button."""
    def _run(worker):
        session = worker.session()
        session.page.click(selector, timeout=10_000)
        return {"clicked": selector, **_after_action(session)}
    return get_worker().call(_run)


def tool_type(selector: str, text: str, clear: bool = True) -> dict[str, Any]:
    """Type text into an input or editable element."""
    def _run(worker):
        session = worker.session()
        if clear:
            session.page.fill(selector, text, timeout=10_000)
        else:
            session.page.click(selector, timeout=10_000)
            session.page.keyboard.type(text)
        return {"typed_chars": len(text), **_after_action(session)}
    return get_worker().call(_run)


def tool_press_key(key: str) -> dict[str, Any]:
    """Press a keyboard key such as Enter, Tab, Escape, or Control+A."""
    def _run(worker):
        session = worker.session()
        session.page.keyboard.press(key)
        return {"key": key, **_after_action(session)}
    return get_worker().call(_run)


def tool_select_option(selector: str, value: str) -> dict[str, Any]:
    """Select an option in a <select> element by value."""
    def _run(worker):
        session = worker.session()
        session.page.select_option(selector, value=value, timeout=10_000)
        return {"selected": value, **_after_action(session)}
    return get_worker().call(_run)


def tool_set_checkbox(selector: str, checked: bool) -> dict[str, Any]:
    """Check or uncheck a checkbox input."""
    def _run(worker):
        session = worker.session()
        session.page.set_checked(selector, checked, timeout=10_000)
        return {"checked": checked, **_after_action(session)}
    return get_worker().call(_run)


def tool_scroll(selector: str | None = None, x: int = 0, y: int = 600) -> dict[str, Any]:
    """Scroll the page by x/y pixels, or scroll an element into view."""
    def _run(worker):
        session = worker.session()
        if selector:
            session.page.locator(selector).first.scroll_into_view_if_needed(timeout=10_000)
        else:
            session.page.mouse.wheel(x, y)
        return {"scrolled": True, **_after_action(session)}
    return get_worker().call(_run)


def tool_extract_text(selector: str, all_matches: bool = False) -> dict[str, Any]:
    """Extract visible text from elements matching a selector."""
    def _run(worker):
        session = worker.session()
        locator = session.page.locator(selector)
        if locator.count() == 0:
            raise StepError(f"extract target not found: {selector}")
        if all_matches:
            value: Any = [t.strip() for t in locator.all_inner_texts()]
        else:
            value = locator.first.inner_text(timeout=10_000).strip()
        return {"selector": selector, "value": value}
    return get_worker().call(_run)


def tool_screenshot(full_page: bool = False) -> Image:
    """Capture a PNG screenshot of the current page and return it as an image."""
    data = get_worker().call(lambda w: w.session().screenshot_bytes(full_page=full_page))
    return Image(data=data, format="png")


def tool_run_workflow(workflow: dict[str, Any]) -> dict[str, Any]:
    """Run a complete BrowserFlow workflow document in a fresh scoped browser
    and return the run summary. Use this for repeatable, reviewable tasks."""
    wf = Workflow.from_dict(workflow)
    validate_step_urls(wf)

    def _run(worker):
        stamp = time.strftime("%Y%m%d-%H%M%S")
        out = artifacts_root() / f"{stamp}-{wf.name}"
        summary = run_workflow(
            wf,
            artifacts_dir=out,
            headless=os.environ.get("BROWSERFLOW_HEADED") != "1",
            user_data_dir=os.environ.get("BROWSERFLOW_PROFILE_DIR") or None,
        )
        return summary.to_dict()
    return get_worker().call(_run)


def close_session() -> dict[str, Any]:
    """Close the interactive browser session and release its resources."""
    def _close(worker):
        if worker._session is not None:
            worker._session.close()
            worker._session = None
        return {"closed": True}
    return get_worker().call(_close)


def create_server() -> MCPServer:
    server = MCPServer(
        name="browserflow",
        instructions=(
            "Interactive browser automation for authorized web operations. "
            "Typical loop: browser_open a URL, inspect the returned interactive "
            "elements, act with click/type/press_key, then browser_observe or "
            "browser_screenshot again. Prefer browser_run_workflow for repeatable "
            "multi-step tasks. Never use this to bypass access controls, CAPTCHAs, "
            "or a service's terms of use."
        ),
    )
    for fn in (
        tool_open,
        tool_observe,
        tool_click,
        tool_type,
        tool_press_key,
        tool_select_option,
        tool_set_checkbox,
        tool_scroll,
        tool_extract_text,
        tool_screenshot,
        tool_run_workflow,
        close_session,
    ):
        server.tool(name=f"browser_{fn.__name__.removeprefix('tool_')}")(fn)
    return server


def main() -> None:
    try:
        create_server().run(transport="stdio")
    finally:
        reset_worker()


if __name__ == "__main__":
    main()
