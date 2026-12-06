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
from mcp.server.mcpserver.exceptions import ToolError
from playwright.sync_api import Error as PlaywrightError

from .errors import BrowserFlowError, ScopeError, StepError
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
        # MCP treats non-ToolError exceptions as crashes and withholds their
        # text from the client. BrowserFlow and Playwright failures are
        # anticipated operational errors the agent must read to recover, so
        # translate them; anything else keeps crash semantics.
        if isinstance(value, ToolError):
            raise value
        if isinstance(value, (BrowserFlowError, PlaywrightError)):
            detail = " ".join(str(value).split())[:500]
            raise ToolError(detail) from value
        raise value

    # -- helpers executed on the worker thread --

    def _session_alive(self, session: BrowserSession) -> bool:
        """Cheap liveness probe: a crashed or externally closed browser makes
        any page operation raise, so evaluate a trivial expression."""
        try:
            session.page.evaluate("1")
            return True
        except Exception:
            return False

    def session(self) -> BrowserSession:
        if self._session is not None and self._session.page is not None:
            if self._session_alive(self._session):
                return self._session
            # Stale browser (crashed, killed, or window closed): tear it down
            # quietly and fall through to recreation.
            try:
                self._session.close()
            except Exception:
                pass
            self._session = None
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


def _act(action: Callable[[BrowserSession], dict[str, Any]]) -> dict[str, Any]:
    """Run a page-mutating action on the worker thread, then settle.

    Settling means: follow a newly opened tab (e.g. target=_blank links),
    give any triggered navigation a chance to commit, then report the
    resulting page state. Without this the agent observes pre-action state
    or reads the old tab after the browser moved on.
    """
    def _run(worker):
        session = worker.session()
        before = list(session.context.pages)
        before_url = session.page.url
        result = action(session)
        # The sync Playwright client only processes browser events (including
        # popup creation) while an API roundtrip is in flight — sleeping does
        # not pump them. Alternate evaluation roundtrips with short sleeps to
        # give a target=_blank tab a chance to materialize.
        new_pages = []
        for _ in range(5):
            new_pages = [p for p in session.context.pages if p not in before]
            if new_pages:
                break
            try:
                session.page.evaluate("1")
            except Exception:
                break
            time.sleep(0.05)
        if new_pages:
            session.page = new_pages[-1]
        try:
            session.page.wait_for_load_state("domcontentloaded", timeout=2500)
        except Exception:
            pass
        # SPA soft navigations (Turbo/pjax/history.pushState) never hit
        # wait_for_load_state. Poll briefly for a URL change so the response
        # reflects where the browser actually ended up.
        navigated = new_pages != [] or session.page.url != before_url
        if not navigated:
            for _ in range(6):
                time.sleep(0.1)
                if session.page.url != before_url:
                    navigated = True
                    break
                try:
                    session.page.evaluate("1")
                except Exception:
                    break
            if navigated:
                try:
                    session.page.wait_for_load_state("domcontentloaded", timeout=1500)
                except Exception:
                    pass
        session.check_current_scope()
        try:
            title = session.page.title()
        except Exception:
            title = ""
        return {**result, "url": session.page.url, "title": title, "navigated": navigated}
    return get_worker().call(_run)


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
    def action(session):
        session.page.click(selector, timeout=10_000)
        return {"clicked": selector}
    return _act(action)


def tool_type(selector: str, text: str, clear: bool = True) -> dict[str, Any]:
    """Type text into an input or editable element."""
    def action(session):
        if clear:
            session.page.fill(selector, text, timeout=10_000)
        else:
            session.page.click(selector, timeout=10_000)
            session.page.keyboard.type(text)
        return {"typed_chars": len(text)}
    return _act(action)


def tool_press_key(key: str) -> dict[str, Any]:
    """Press a keyboard key such as Enter, Tab, Escape, or Control+A."""
    def action(session):
        session.page.keyboard.press(key)
        return {"key": key}
    return _act(action)


def tool_select_option(selector: str, value: str) -> dict[str, Any]:
    """Select an option in a <select> element by value."""
    def action(session):
        session.page.select_option(selector, value=value, timeout=10_000)
        return {"selected": value}
    return _act(action)


def tool_set_checkbox(selector: str, checked: bool) -> dict[str, Any]:
    """Check or uncheck a checkbox input."""
    def action(session):
        session.page.set_checked(selector, checked, timeout=10_000)
        return {"checked": checked}
    return _act(action)


def tool_scroll(selector: str | None = None, x: int = 0, y: int = 600) -> dict[str, Any]:
    """Scroll the page by x/y pixels, or scroll an element into view."""
    def action(session):
        if selector:
            session.page.locator(selector).first.scroll_into_view_if_needed(timeout=10_000)
        else:
            session.page.mouse.wheel(x, y)
        return {"scrolled": True}
    return _act(action)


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
    def _run(worker):
        # The sync Playwright API permits only one driver instance per thread,
        # and the interactive session already owns the worker thread's instance.
        # Batch workflows therefore run on their own short-lived thread.
        box: dict[str, Any] = {}

        def _batch():
            try:
                wf = Workflow.from_dict(workflow)
                validate_step_urls(wf)
                stamp = time.strftime("%Y%m%d-%H%M%S")
                out = artifacts_root() / f"{stamp}-{int(time.time() * 1000) % 100000}-{wf.name}"
                summary = run_workflow(
                    wf,
                    artifacts_dir=out,
                    headless=os.environ.get("BROWSERFLOW_HEADED") != "1",
                    user_data_dir=os.environ.get("BROWSERFLOW_PROFILE_DIR") or None,
                )
                box["result"] = summary.to_dict()
            except Exception as exc:
                box["error"] = exc

        thread = threading.Thread(target=_batch, daemon=True, name="browserflow-batch")
        thread.start()
        thread.join()
        if "error" in box:
            raise box["error"]
        return box["result"]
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
