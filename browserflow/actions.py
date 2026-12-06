"""Execution of declarative workflow steps."""
from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

from .errors import ScopeError, StepError
from .media import MEDIA_STATE_JS
from .models import Step, substitute
from .policy import Scope


def jq(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def artifact_path(root: str | Path, requested: str | None, default_name: str) -> Path:
    rel = requested or default_name
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts:
        raise StepError("artifact paths must stay inside the run artifact directory")
    out = Path(root) / p
    out.parent.mkdir(parents=True, exist_ok=True)
    return out


async def _eval(tab, expression: str, timeout_ms: int) -> Any:
    return await tab.evaluate(expression, timeout_ms=timeout_ms)


async def execute_step(tab, step: Step, variables: dict[str, Any], artifacts_dir: str | Path,
                       scope: Scope, allow_javascript: bool = False) -> Any:
    params = substitute(step.params, variables)
    action = step.action
    timeout = step.timeout_ms

    if action == "navigate":
        url = str(params["url"])
        scope.check_url(url, "navigate.url")
        await tab.navigate(url, timeout_ms=timeout)
        current = await tab.current_url()
        scope.check_url(current, "navigated page")
        return {"url": current}

    if action == "wait":
        ms = int(params["ms"])
        if ms < 0 or ms > 120_000:
            raise StepError("wait.ms must be between 0 and 120000")
        await asyncio.sleep(ms / 1000)
        return {"waited_ms": ms}

    if action == "wait_for_selector":
        selector = str(params["selector"])
        visible = bool(params.get("visible", False))
        expression = f"""
(async()=>{{
 const sel={jq(selector)}; const needVisible={str(visible).lower()}; const deadline=Date.now()+{int(timeout)};
 while(Date.now()<deadline){{
   const el=document.querySelector(sel);
   if(el && (!needVisible || !!(el.offsetWidth||el.offsetHeight||el.getClientRects().length))) return true;
   await new Promise(r=>setTimeout(r,100));
 }}
 return false;
}})()
"""
        ok = await _eval(tab, expression, timeout + 1000)
        if not ok:
            raise StepError(f"selector did not appear: {selector}")
        return {"selector": selector, "found": True}

    if action == "wait_for_url":
        needle = str(params["contains"])
        expression = f"""
(async()=>{{const needle={jq(needle)};const deadline=Date.now()+{int(timeout)};
while(Date.now()<deadline){{if(location.href.includes(needle))return location.href;await new Promise(r=>setTimeout(r,100));}}
return false}})()
"""
        url = await _eval(tab, expression, timeout + 1000)
        if not url:
            raise StepError(f"URL did not contain {needle!r} before timeout")
        scope.check_url(str(url), "wait_for_url result")
        return {"url": url}

    if action == "wait_for_function":
        if not allow_javascript:
            raise ScopeError("wait_for_function requires allow_javascript=true in the workflow")
        expression = str(params["expression"])
        wrapper = (
            "(async()=>{const deadline=Date.now()+" + str(int(timeout)) + ";" + chr(10) +
            "while(Date.now()<deadline){if((" + expression + "))return true;" +
            "await new Promise(r=>setTimeout(r,100));}" + chr(10) +
            "return false})()"
        )
        ok = await _eval(tab, wrapper, timeout + 1000)
        if not ok:
            raise StepError("wait_for_function expression did not become truthy")
        return {"passed": True}

    if action == "click":
        selector = str(params["selector"])
        expression = f"""
(()=>{{const el=document.querySelector({jq(selector)});if(!el)return false;
el.scrollIntoView({{block:'center',inline:'center'}});el.click();return true}})()
"""
        ok = await _eval(tab, expression, timeout)
        if not ok:
            raise StepError(f"click target not found: {selector}")
        if int(params.get("wait_ms", 0)):
            await asyncio.sleep(int(params["wait_ms"]) / 1000)
        return {"clicked": selector}

    if action == "type_text":
        selector = str(params["selector"])
        text = str(params["text"])
        clear = bool(params.get("clear", True))
        expression = f"""
(()=>{{const el=document.querySelector({jq(selector)});if(!el)return false;
el.focus();const text={jq(text)};const clear={str(clear).lower()};
if(el.isContentEditable){{el.textContent=clear?text:(el.textContent+text)}}
else{{el.value=clear?text:(el.value+text)}}
el.dispatchEvent(new Event('input',{{bubbles:true}}));el.dispatchEvent(new Event('change',{{bubbles:true}}));return true}})()
"""
        ok = await _eval(tab, expression, timeout)
        if not ok:
            raise StepError(f"type target not found: {selector}")
        return {"typed_chars": len(text), "selector": selector}

    if action == "press_key":
        key = str(params["key"])
        if len(key) > 32:
            raise StepError("press_key.key is too long")
        await tab.press_key(key)
        return {"key": key}

    if action == "select_option":
        selector = str(params["selector"])
        value = str(params["value"])
        expression = f"""
(()=>{{const el=document.querySelector({jq(selector)});if(!el||el.tagName!=='SELECT')return false;
el.value={jq(value)};el.dispatchEvent(new Event('change',{{bubbles:true}}));return el.value==={jq(value)}}})()
"""
        ok = await _eval(tab, expression, timeout)
        if not ok:
            raise StepError(f"option could not be selected on {selector}")
        return {"selector": selector, "value": value}

    if action == "set_checkbox":
        selector = str(params["selector"])
        checked = bool(params["checked"])
        expression = f"""
(()=>{{const el=document.querySelector({jq(selector)});if(!el)return false;
el.checked={str(checked).lower()};el.dispatchEvent(new Event('change',{{bubbles:true}}));return true}})()
"""
        ok = await _eval(tab, expression, timeout)
        if not ok:
            raise StepError(f"checkbox target not found: {selector}")
        return {"selector": selector, "checked": checked}

    if action == "scroll":
        selector = params.get("selector")
        x = int(params.get("x", 0))
        y = int(params.get("y", 600))
        if selector:
            expression = f"""
(()=>{{const el=document.querySelector({jq(str(selector))});if(!el)return false;
el.scrollIntoView({{block:'center',inline:'center'}});return true}})()
"""
        else:
            expression = f"(()=>{{window.scrollBy({x},{y});return true}})()"
        ok = await _eval(tab, expression, timeout)
        if not ok:
            raise StepError(f"scroll target not found: {selector}")
        return {"scrolled": True}

    if action == "extract_text":
        selector = str(params["selector"])
        all_matches = bool(params.get("all", False))
        expression = f"""
(()=>{{const nodes=[...document.querySelectorAll({jq(selector)})];
if(!nodes.length)return null;
const text=(el)=>(el.innerText||el.textContent||'').trim();
return {str(all_matches).lower()}?nodes.map(text):text(nodes[0])}})()
"""
        value = await _eval(tab, expression, timeout)
        if value is None and not step.optional:
            raise StepError(f"extract target not found: {selector}")
        if params.get("save_as"):
            variables[str(params["save_as"])] = value
        return value

    if action == "extract_attribute":
        selector = str(params["selector"])
        attribute = str(params["attribute"])
        all_matches = bool(params.get("all", False))
        expression = f"""
(()=>{{const nodes=[...document.querySelectorAll({jq(selector)})];
if(!nodes.length)return null;
const attr=(el)=>el.getAttribute({jq(attribute)});
return {str(all_matches).lower()}?nodes.map(attr):attr(nodes[0])}})()
"""
        value = await _eval(tab, expression, timeout)
        if value is None and not step.optional:
            raise StepError(f"extract target not found: {selector}")
        if params.get("save_as"):
            variables[str(params["save_as"])] = value
        return value

    if action == "screenshot":
        path = artifact_path(artifacts_dir, params.get("path"), "screenshot.png")
        data = await tab.capture_screenshot()
        if not data:
            raise StepError("browser returned an empty screenshot")
        path.write_bytes(base64.b64decode(data))
        return {"path": str(path)}

    if action == "save_html":
        path = artifact_path(artifacts_dir, params.get("path"), "page.html")
        html = await _eval(tab, "document.documentElement.outerHTML", timeout)
        path.write_text(str(html or ""), encoding="utf-8")
        return {"path": str(path), "bytes": path.stat().st_size}

    if action == "evaluate":
        if not allow_javascript:
            raise ScopeError("evaluate requires allow_javascript=true in the workflow")
        expression = str(params["expression"])
        value = await _eval(tab, expression, timeout)
        if params.get("save_as"):
            variables[str(params["save_as"])] = value
        return value

    if action == "media_state":
        value = await _eval(tab, MEDIA_STATE_JS, timeout)
        if params.get("save_as"):
            variables[str(params["save_as"])] = value
        return value

    raise StepError(f"unsupported action: {action}")
