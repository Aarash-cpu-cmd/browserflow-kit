"""Small Chrome DevTools Protocol client.

The client intentionally uses the normal CDP surface only: opening tabs,
navigating, evaluating page JavaScript, keyboard input, and screenshots. It
contains no anti-bot, CAPTCHA, proxy-rotation, or fingerprint-evasion logic.
"""
from __future__ import annotations

import asyncio
import json
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from .errors import StepError

DEFAULT_PORT = 9222


async def _json_request(url: str, method: str = "GET") -> Any:
    def do():
        req = urllib.request.Request(url, method=method)
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode("utf-8"))
    return await asyncio.to_thread(do)


async def targets(port: int = DEFAULT_PORT) -> list[dict[str, Any]]:
    return await _json_request(f"http://127.0.0.1:{port}/json/list")


async def version(port: int = DEFAULT_PORT) -> dict[str, Any]:
    return await _json_request(f"http://127.0.0.1:{port}/json/version")


async def new_tab(url: str = "about:blank", port: int = DEFAULT_PORT) -> dict[str, Any]:
    return await _json_request(
        f"http://127.0.0.1:{port}/json/new?{urllib.parse.quote(url, safe='')}", method="PUT")


async def close_tab(target_id: str, port: int = DEFAULT_PORT) -> Any:
    try:
        return await _json_request(f"http://127.0.0.1:{port}/json/close/{urllib.parse.quote(target_id)}")
    except Exception:
        return None


def find_page(pages: list[dict[str, Any]], match: str | None = None) -> dict[str, Any]:
    pages = [p for p in pages if p.get("type") == "page"]
    if not pages:
        raise StepError("no browser page targets are available")
    if match is None:
        return pages[0]
    for p in pages:
        if p.get("id") == match:
            return p
    hits = [p for p in pages if match in (p.get("url") or "")]
    if not hits:
        raise StepError(f"no page target matching {match!r}")
    return hits[0]


class CdpConnection:
    """Sequential CDP websocket connection with a background response reader."""

    def __init__(self, ws):
        self.ws = ws
        self._next_id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._reader_task = asyncio.create_task(self._reader())
        self._write_lock = asyncio.Lock()

    @classmethod
    async def connect(cls, websocket_url: str, timeout: float = 20.0) -> "CdpConnection":
        try:
            import websockets
        except ImportError as e:
            raise StepError("websockets is required for browser runs; install browserflow[browser]") from e
        ws = await websockets.connect(websocket_url, open_timeout=timeout, max_size=100 * 1024 * 1024)
        return cls(ws)

    async def _reader(self) -> None:
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                mid = msg.get("id")
                if mid in self._pending:
                    fut = self._pending.pop(mid)
                    if not fut.done():
                        fut.set_result(msg)
        except Exception as e:
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(e)
            self._pending.clear()

    async def cmd(self, method: str, params: dict[str, Any] | None = None, timeout: float = 30.0) -> dict[str, Any]:
        self._next_id += 1
        mid = self._next_id
        fut = asyncio.get_running_loop().create_future()
        self._pending[mid] = fut
        payload = json.dumps({"id": mid, "method": method, "params": params or {}})
        async with self._write_lock:
            await self.ws.send(payload)
        try:
            response = await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(mid, None)
        if "error" in response:
            raise StepError(f"CDP {method} failed: {response['error']}")
        return response

    async def close(self) -> None:
        self._reader_task.cancel()
        try:
            await self.ws.close()
        except Exception:
            pass


@dataclass
class TabSession:
    conn: CdpConnection
    target_id: str

    @classmethod
    async def open(cls, target: dict[str, Any]) -> "TabSession":
        ws_url = target.get("webSocketDebuggerUrl")
        if not ws_url:
            raise StepError("target has no webSocketDebuggerUrl")
        conn = await CdpConnection.connect(ws_url)
        tab = cls(conn=conn, target_id=target.get("id", ""))
        await conn.cmd("Runtime.enable")
        await conn.cmd("Page.enable")
        return tab

    async def close(self) -> None:
        await self.conn.close()

    async def evaluate(self, expression: str, timeout_ms: int = 10_000) -> Any:
        r = await self.conn.cmd(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
                "timeout": timeout_ms,
            },
            timeout=max(5.0, timeout_ms / 1000 + 5),
        )
        result = r.get("result", {})
        if "exceptionDetails" in result or "exceptionDetails" in r:
            detail = result.get("exceptionDetails") or r.get("exceptionDetails")
            text = detail.get("text", "JavaScript exception") if isinstance(detail, dict) else str(detail)
            raise StepError(f"page evaluation failed: {text}")
        return result.get("result", {}).get("value")

    async def navigate(self, url: str, timeout_ms: int = 15_000) -> None:
        await self.conn.cmd("Page.navigate", {"url": url}, timeout=max(5.0, timeout_ms / 1000 + 5))
        await self.wait_ready(timeout_ms)

    async def wait_ready(self, timeout_ms: int = 15_000) -> None:
        expression = """
(async()=>{const deadline=Date.now()+arguments[0];while(Date.now()<deadline){
if(document.readyState==='complete'||document.readyState==='interactive')return true;
await new Promise(r=>setTimeout(r,100));}return false})()
"""
        # Runtime.evaluate does not expose arguments in this minimal client, so inline the integer.
        ok = await self.evaluate(expression.replace("arguments[0]", str(int(timeout_ms))), timeout_ms + 1000)
        if not ok:
            raise StepError("page did not become ready before timeout")

    async def current_url(self) -> str:
        return str(await self.evaluate("location.href") or "")

    async def capture_screenshot(self) -> str:
        r = await self.conn.cmd("Page.captureScreenshot", {"format": "png", "fromSurface": True}, timeout=30)
        return r.get("result", {}).get("data", "")

    async def press_key(self, key: str) -> None:
        keymap = {
            "enter": ("Enter", "Enter", 13),
            "tab": ("Tab", "Tab", 9),
            "escape": ("Escape", "Escape", 27),
            "backspace": ("Backspace", "Backspace", 8),
        }
        k = key.lower()
        key_value, code, vk = keymap.get(k, (key, key, ord(key.upper()[0]) if key else 0))
        for event_type in ("keyDown", "keyUp"):
            params = {"type": event_type, "key": key_value, "code": code, "windowsVirtualKeyCode": vk}
            if len(key) == 1 and event_type == "keyDown":
                params["text"] = key
            await self.conn.cmd("Input.dispatchKeyEvent", params)
