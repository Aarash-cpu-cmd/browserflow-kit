"""Tests for the MCP server tool layer.

Interactive tests drive a real browser against the bundled fixture and are
skipped when mcp/playwright are unavailable.
"""
import os
from pathlib import Path

import pytest

pytest.importorskip("mcp")
pytest.importorskip("playwright")

from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from browserflow import mcp_server  # noqa: E402

FIXTURE = (Path(__file__).resolve().parent.parent / "examples" / "local-fixture.html").as_uri()


@pytest.fixture(autouse=True)
def env_and_teardown(monkeypatch):
    monkeypatch.setenv("BROWSERFLOW_ALLOW_FILE", "1")
    monkeypatch.delenv("BROWSERFLOW_ALLOWED_DOMAINS", raising=False)
    monkeypatch.delenv("BROWSERFLOW_HEADED", raising=False)
    monkeypatch.delenv("BROWSERFLOW_PROFILE_DIR", raising=False)
    yield
    mcp_server.reset_worker()


def test_tool_registration():
    server = mcp_server.create_server()
    assert server.name == "browserflow"


def test_interactive_open_observe_act():
    opened = mcp_server.tool_open(FIXTURE)
    assert opened["title"] == "BrowserFlow fixture"
    selectors = [e["selector"] for e in opened["elements"]]
    assert "#name" in selectors and "#save" in selectors

    typed = mcp_server.tool_type("#name", "BrowserFlow")
    assert typed["typed_chars"] == len("BrowserFlow")

    clicked = mcp_server.tool_click("#save")
    assert "url" in clicked

    extracted = mcp_server.tool_extract_text("#result")
    assert extracted["value"] == "Saved BrowserFlow"

    assert mcp_server.close_session()["closed"] is True


def test_screenshot_returns_image_content():
    mcp_server.tool_open(FIXTURE)
    content = mcp_server.tool_screenshot().to_image_content()
    assert content.type == "image"
    assert content.mime_type == "image/png"
    assert len(content.data) > 100
    mcp_server.close_session()


def test_scope_blocks_file_without_optin(monkeypatch):
    monkeypatch.delenv("BROWSERFLOW_ALLOW_FILE", raising=False)
    mcp_server.reset_worker()
    with pytest.raises(ToolError):
        mcp_server.tool_open(FIXTURE)


def test_scope_restricts_to_declared_domains(monkeypatch):
    monkeypatch.setenv("BROWSERFLOW_ALLOWED_DOMAINS", "example.com")
    mcp_server.reset_worker()
    with pytest.raises(ToolError):
        mcp_server.tool_open("https://not-in-scope.invalid/")


def test_scope_blocks_private_hosts_by_default():
    with pytest.raises(ToolError):
        mcp_server.tool_open("http://127.0.0.1:9/unreachable")


def test_run_workflow_tool(tmp_path, monkeypatch):
    monkeypatch.setenv("BROWSERFLOW_ARTIFACTS", str(tmp_path))
    workflow = {
        "name": "fixture-test",
        "version": 1,
        "allow_file": True,
        "steps": [
            {"action": "navigate", "params": {"url": FIXTURE}},
            {"action": "type_text", "params": {"selector": "#name", "text": "Batch"}},
            {"action": "click", "params": {"selector": "#save"}},
            {"action": "extract_text", "params": {"selector": "#result", "save_as": "result"}},
        ],
    }
    summary = mcp_server.tool_run_workflow(workflow)
    assert summary["status"] == "succeeded"
    assert summary["outputs"].get("result") == "Saved Batch"
    assert summary["artifact_dir"].startswith(str(tmp_path))


def _write_popup_fixture(tmp_path) -> str:
    (tmp_path / "target.html").write_text(
        "<title>Popup Target</title><div id=marker>popup-arrived</div>", encoding="utf-8")
    (tmp_path / "main.html").write_text(
        '<title>Popup Main</title><a id="blank" href="target.html" target="_blank">new tab</a>',
        encoding="utf-8")
    return (tmp_path / "main.html").as_uri()


def test_popup_tab_is_followed(tmp_path):
    url = _write_popup_fixture(tmp_path)
    mcp_server.tool_open(url)
    mcp_server.tool_click("#blank")
    obs = mcp_server.tool_observe()
    assert "target.html" in obs["url"]
    assert obs["title"] == "Popup Target"


def test_crash_recovery(tmp_path):
    mcp_server.tool_open(FIXTURE)

    def kill(worker):
        session = worker.session()
        if session.browser is not None:
            session.browser.close()
        elif session.context is not None:
            session.context.close()
    mcp_server.get_worker().call(kill)

    reopened = mcp_server.tool_open(FIXTURE)
    assert reopened["title"] == "BrowserFlow fixture"


def test_batch_workflow_coexists_with_interactive_session(tmp_path, monkeypatch):
    monkeypatch.setenv("BROWSERFLOW_ARTIFACTS", str(tmp_path))
    mcp_server.tool_open(FIXTURE)
    workflow = {
        "name": "coexist-test",
        "version": 1,
        "allow_file": True,
        "steps": [
            {"action": "navigate", "params": {"url": FIXTURE}},
            {"action": "extract_text", "params": {"selector": "#save", "save_as": "label"}},
        ],
    }
    summary = mcp_server.tool_run_workflow(workflow)
    assert summary["status"] == "succeeded", summary.get("error")
    # the interactive session must still be usable afterwards
    obs = mcp_server.tool_observe()
    assert "local-fixture" in obs["url"]
