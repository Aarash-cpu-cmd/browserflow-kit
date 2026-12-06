<div align="center">

<img src=".github/assets/browserflow-banner.png" alt="BrowserFlow Kit banner" width="100%">

# BrowserFlow Kit

**Scope-controlled browser automation workflows powered by Playwright.**

[![Python](https://img.shields.io/badge/python-3.11%2B-55e6a5?style=flat-square)](requirements.txt)
[![Workflows](https://img.shields.io/badge/workflows-declarative%20JSON-4ed7ff?style=flat-square)](examples/example-com.json)
[![License](https://img.shields.io/badge/license-MIT-ffb454?style=flat-square)](LICENSE)
[![Boundary](https://img.shields.io/badge/scope-explicit%20allowlist-9487ff?style=flat-square)](#hard-boundaries)

</div>

BrowserFlow Kit turns an inspectable JSON workflow into a real browser session driven by Playwright, executes each step with auto-waiting actions, and writes a replayable artifact bundle for authorized web operations.

It is designed for legitimate operational work: regression checks, internal admin workflows, accessibility audits, fixture-driven QA, data entry approved by the target service, and browser-mediated tasks on systems you own or are explicitly allowed to automate.

## What it provides

- **Declarative workflows** — JSON documents with named steps, timeouts, retries, pacing, and variable substitution.
- **Explicit scope control** — every HTTP workflow declares `allowed_domains`; redirects outside scope stop the run. Localhost and `file://` fixtures require explicit opt-in.
- **Full browser lifecycle** — launch system Chrome/Edge or Playwright-managed Chromium, attach to an existing browser over CDP, use a dedicated local profile directory, or run headless on a server.
- **Interactive sessions** — `BrowserSession` exposes `open_url` / `observe` / action primitives so an AI agent can drive the browser step by step, not only through batch workflows.
- **Practical browser actions** — navigate, wait, click, type, select, checkbox, scroll, extract text/attributes, inspect media state, capture HTML and screenshots.
- **Run evidence** — each run writes `run.json`, step results, failure screenshots when available, and requested page artifacts.
- **Agent-friendly contract** — `SKILL.md` explains how an AI agent should construct and validate workflows before running them.
- **MCP server** — `browserflow-mcp` exposes the browser as standard MCP tools so MCP-capable agents can drive it directly, interactively or in batch.

## Hard boundaries

BrowserFlow Kit intentionally does **not** include CAPTCHA solving, anti-bot evasion, proxy rotation, credential harvesting, course-completion automation, or site-specific bypass logic. Do not use it to violate a service's terms, access controls, academic integrity rules, or rate limits.

## Quick start

```bash
python -m pip install -r requirements.txt

# Optional: use Playwright-managed Chromium if you have no system Chrome/Edge
python -m playwright install chromium

# Write and validate an example workflow
python -m browserflow.cli init workflow.json
python -m browserflow.cli validate workflow.json

# Run it with a locally installed Chromium/Chrome
python -m browserflow.cli run workflow.json --artifacts runs/example
```

Useful options:

```bash
# Show the browser instead of running headless
python -m browserflow.cli run workflow.json --headed

# Attach to Chrome already started with a debugging port
python -m browserflow.cli run workflow.json --port 9222

# Use a dedicated local profile for a service you are authorized to access
python -m browserflow.cli run workflow.json --profile-dir .browser-profile

# List tabs in an existing CDP browser
python -m browserflow.cli tabs --port 9222
```

## MCP server (agent integration)

Install with the MCP extra and run the stdio server:

```bash
pip install -e .[mcp]
browserflow-mcp
```

MCP client configuration (Claude Desktop style):

```json
{
  "mcpServers": {
    "browserflow": {
      "command": "browserflow-mcp",
      "env": {
        "BROWSERFLOW_HEADED": "1"
      }
    }
  }
}
```

Interactive tools: `browser_open` / `browser_observe` / `browser_click` / `browser_type` / `browser_press_key` / `browser_select_option` / `browser_set_checkbox` / `browser_scroll` / `browser_extract_text` / `browser_screenshot` / `browser_close_session`. Batch tool: `browser_run_workflow` executes a full workflow document in a fresh scoped browser. The typical agent loop is: open a URL, inspect the returned interactive elements, act, observe again.

Scope configuration through environment variables:

| Variable | Effect |
|----------|--------|
| `BROWSERFLOW_ALLOWED_DOMAINS` | comma-separated exact hosts; unset means any public host is allowed |
| `BROWSERFLOW_ALLOW_LOCAL=1` | permit localhost/private addresses |
| `BROWSERFLOW_ALLOW_FILE=1` | permit `file://` URLs (trusted fixtures only) |
| `BROWSERFLOW_HEADED=1` | show the browser window instead of headless |
| `BROWSERFLOW_PROFILE_DIR` | persistent profile directory (reuse authorized logins) |
| `BROWSERFLOW_ARTIFACTS` | output directory for batch run artifacts |

Local/private addresses and `file://` URLs are always blocked unless explicitly enabled. Even with no domain list configured, the network-layer scope guard stays active.

## Workflow format

```json
{
  "name": "example-com-smoke",
  "base_url": "https://example.com/",
  "allowed_domains": ["example.com"],
  "min_interval_ms": 250,
  "steps": [
    {"action": "wait_for_selector", "params": {"selector": "h1"}},
    {"action": "extract_text", "params": {"selector": "h1", "save_as": "heading"}},
    {"action": "screenshot", "params": {"path": "example.png"}}
  ]
}
```

A step may set `timeout_ms`, `retries`, `delay_ms`, or `optional`. Extracted values can be reused in later steps with `{heading}`-style placeholders.

For trusted fixtures, local testing must be explicit:

```json
{
  "allow_local": true,
  "allow_file": true
}
```

JavaScript evaluation is powerful and therefore opt-in:

```json
{
  "allow_javascript": true
}
```

## Supported actions

| Action | Purpose |
|---|---|
| `navigate` | Open an in-scope URL |
| `wait` | Wait a fixed number of milliseconds |
| `wait_for_selector` | Wait until a selector exists, optionally visible |
| `wait_for_url` | Wait until the URL contains a string |
| `wait_for_function` | Wait for a JavaScript predicate; requires `allow_javascript` |
| `click` | Click a selector |
| `type_text` | Focus and type into an input, textarea, or editable node |
| `press_key` | Send a real key event through Playwright |
| `select_option` | Select a `<select>` value |
| `set_checkbox` | Set checkbox state |
| `scroll` | Scroll the page or bring an element into view |
| `extract_text` | Extract one or all matching text values |
| `extract_attribute` | Extract one or all matching attributes |
| `screenshot` | Save a PNG screenshot |
| `save_html` | Save current page HTML |
| `evaluate` | Evaluate trusted JavaScript; requires `allow_javascript` |
| `media_state` | Read-only state of media elements |

## Development

```bash
python -m unittest discover -s tests -v
python -m browserflow.cli validate examples/example-com.json
```

The unit tests cover workflow validation and scope enforcement without requiring a browser.

## Repository note

This repository has been repurposed as a generic browser automation toolkit. The current tree removes prior site-specific automation and keeps only reusable, policy-bounded browser infrastructure.
