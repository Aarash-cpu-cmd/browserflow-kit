"""Playwright-backed browser session with scope enforcement.

This module is the single browser boundary for BrowserFlow. Both the batch
workflow runner and interactive consumers (such as an MCP server) drive a
BrowserSession; nothing else in the package talks to Playwright directly.
"""
from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from typing import Any

from .errors import ScopeError, StepError
from .policy import Scope

try:
    from playwright.sync_api import sync_playwright, Error as PlaywrightError
except ImportError as e:  # pragma: no cover - import guard
    raise ImportError(
        "browserflow requires Playwright: pip install playwright "
        "(use a system Chrome/Edge, or run 'playwright install chromium')"
    ) from e


_OBSERVE_JS = r"""
(()=>{
  const out=[];
  const cssPath=(el)=>{
    if(el.id && !/^[0-9]/.test(el.id)) return '#'+CSS.escape(el.id);
    const parts=[];
    let node=el;
    while(node && node.nodeType===1){
      let part=node.tagName.toLowerCase();
      const nm=node.getAttribute('name');
      if(nm)part+='[name="'+CSS.escape(nm)+'"]';
      const parent=node.parentElement;
      if(parent){
        const same=[...parent.children].filter(c=>c.tagName===node.tagName);
        if(same.length>1)part+=':nth-of-type('+(same.indexOf(node)+1)+')';
      }
      parts.unshift(part);
      const sel=parts.join('>');
      // Stop as soon as the accumulated path uniquely identifies the element;
      // otherwise keep climbing. Without this, repeated structures (file rows,
      // list items) all collapse onto the same ambiguous selector.
      try{if(document.querySelectorAll(sel).length===1)return sel}catch(e){}
      if(!parent||node.tagName==='BODY')break;
      node=parent;
    }
    return parts.join('>');
  };
  const visible=(el)=>{
    const r=el.getBoundingClientRect();
    const s=getComputedStyle(el);
    return r.width>0&&r.height>0&&s.visibility!=='hidden'&&s.display!=='none';
  };
  const pick=(el)=>{
    const tag=el.tagName.toLowerCase();
    const text=(el.innerText||el.textContent||el.value||el.getAttribute('aria-label')||el.getAttribute('placeholder')||el.getAttribute('title')||'').trim().replace(/\s+/g,' ').slice(0,120);
    out.push({
      tag,
      type:el.getAttribute('type')||null,
      role:el.getAttribute('role')||null,
      text,
      selector:cssPath(el),
      href:tag==='a'?(el.getAttribute('href')||null):null,
      disabled:!!el.disabled
    });
  };
  const seen=new Set();
  for(const el of document.querySelectorAll('a[href],button,input,select,textarea,[role="button"],[contenteditable="true"],summary')){
    if(seen.has(el)||!visible(el))continue;
    seen.add(el);pick(el);
    if(out.length>=80)break;
  }
  return {url:location.href,title:document.title,elements:out};
})()
"""


class BrowserSession:
    """A scoped browser session: one browser, one context, one page."""

    def __init__(
        self,
        scope: Scope | None = None,
        headless: bool = True,
        executable: str | None = None,
        port: int | None = None,
        user_data_dir: str | None = None,
    ):
        self.scope = scope or Scope(allow_local=True)
        self.headless = headless
        self.executable = executable
        self.port = port
        self.user_data_dir = user_data_dir
        self._pw = None
        self.browser = None
        self.context = None
        self.page = None
        self._owns_browser = False
        self._persistent = False

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> "BrowserSession":
        self._pw = sync_playwright().start()
        if self.port:
            try:
                self.browser = self._pw.chromium.connect_over_cdp(f"http://127.0.0.1:{self.port}")
            except PlaywrightError as e:
                raise StepError(f"could not attach to CDP browser on port {self.port}: {e}") from e
            self.context = self.browser.contexts[0] if self.browser.contexts else self.browser.new_context()
        elif self.user_data_dir:
            self.context = self._launch(persistent=True)
            self._persistent = True
        else:
            self.browser = self._launch(persistent=False)
            self._owns_browser = True
            self.context = self.browser.new_context()
        self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        self._install_scope_guard()
        return self

    def _launch(self, persistent: bool):
        attempts = []
        options: list[dict[str, Any]] = []
        if self.executable:
            options.append({"executable_path": self.executable})
        else:
            options.append({"channel": "chrome"})
            options.append({"channel": "msedge"})
            options.append({})  # playwright-managed chromium, requires `playwright install`
        errors = []
        for opt in options:
            try:
                kwargs = {"headless": self.headless, **opt}
                if persistent:
                    return self._pw.chromium.launch_persistent_context(self.user_data_dir, **kwargs)
                return self._pw.chromium.launch(**kwargs)
            except PlaywrightError as e:
                errors.append(f"{opt or 'bundled chromium'}: {str(e).splitlines()[0][:160]}")
                attempts.append(opt)
        raise StepError(
            "no usable Chromium/Chrome found. Install Google Chrome, pass an executable "
            "path, or run 'playwright install chromium'. Tried: " + " | ".join(errors)
        )

    def _install_scope_guard(self) -> None:
        scope = self.scope

        def guard(route, request):
            try:
                if request.is_navigation_request():
                    try:
                        is_main = request.frame == self.page.main_frame
                    except PlaywrightError:
                        # Frame lookup fails for navigations issued before the
                        # frame object exists — that is the initial main-frame
                        # navigation, which must be scope-checked.
                        is_main = True
                    if is_main:
                        scope.check_url(request.url, "navigation")
            except ScopeError:
                route.abort("blockedbyclient")
                return
            route.continue_()

        try:
            self.context.route("**/*", guard)
        except PlaywrightError:
            pass

    # ------------------------------------------------------------------ navigation
    def check_current_scope(self) -> None:
        url = self.page.url or ""
        if not url or url in {"about:blank", "chrome-error://chromewebdata/"}:
            return
        if url.startswith("chrome-error://"):
            return
        self.scope.check_url(url, "current page")

    def open_url(self, url: str, timeout_ms: int = 15000) -> dict[str, Any]:
        self.scope.check_url(url, "navigate.url")
        try:
            self.page.goto(url, timeout=timeout_ms, wait_until="domcontentloaded")
        except PlaywrightError as e:
            self.check_current_scope()  # raises if the failure was a scope redirect
            raise StepError(f"navigation to {url} failed: {str(e).splitlines()[0][:200]}") from e
        final = self.page.url
        self.scope.check_url(final, "navigated page")
        return {"url": final, "title": self.page.title()}

    # ------------------------------------------------------------------ observation
    def observe(self) -> dict[str, Any]:
        """Structured snapshot for agent consumers: url, title, interactive elements."""
        data = self.page.evaluate(_OBSERVE_JS)
        data["element_count"] = len(data.get("elements", []))
        return data

    def screenshot_bytes(self, full_page: bool = False) -> bytes:
        return self.page.screenshot(type="png", full_page=full_page)

    def screenshot_b64(self, full_page: bool = False) -> str:
        return base64.b64encode(self.screenshot_bytes(full_page)).decode()

    # ------------------------------------------------------------------ teardown
    def close(self) -> None:
        for obj, meth in [
            (self.context if self._persistent else None, "close"),
            (self.browser if self._owns_browser else None, "close"),
        ]:
            if obj is not None:
                try:
                    getattr(obj, meth)()
                except Exception:
                    pass
        if self.context and not self._persistent:
            try:
                self.context.close()
            except Exception:
                pass
        if self._pw:
            try:
                self._pw.stop()
            except Exception:
                pass
        self._pw = self.browser = self.context = self.page = None

    def __enter__(self) -> "BrowserSession":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.close()


def artifact_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False)
