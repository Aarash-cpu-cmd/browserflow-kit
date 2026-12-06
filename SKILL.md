---
name: browserflow-kit
description: Build and run scope-controlled browser automation workflows for authorized web operations. Use when asked to automate browser interactions on a site the user owns or is explicitly permitted to automate.
---

# BrowserFlow Kit

BrowserFlow Kit executes declarative JSON browser workflows with Playwright. Selectors accept Playwright syntax (CSS by default, plus text=, role=, xpath= engines), and click/fill/select auto-wait for actionability. Use it for QA, internal operations, accessibility checks, approved data entry, fixture testing, and other authorized automation.

## MCP mode (preferred when available)

If the `browserflow` MCP server is connected, prefer its tools over writing batch workflows blindly. Interactive loop: call `browser_open` with the target URL, read the returned interactive elements, act with `browser_click` / `browser_type` / `browser_press_key`, then call `browser_observe` or `browser_screenshot` again before the next action. Never chain multiple actions without observing in between. Use `browser_run_workflow` only when the full procedure is known and repeatable. The MCP server enforces its own scope rules through environment variables — a `ScopeError` means the operation is outside the operator-approved boundary; do not try to work around it.

## Mandatory safety rules

1. Always declare exact `allowed_domains` for HTTP workflows.
2. Use `allow_local: true` only for localhost/private fixtures the user controls.
3. Use `allow_file: true` only for trusted local HTML fixtures.
4. Do not automate credential submission, MFA, CAPTCHA, account creation, spam, scraping prohibited by the target service, or evasion of access controls.
5. Do not add proxy rotation, fingerprint evasion, CAPTCHA solving, or anti-bot bypass logic.
6. If authentication is required, prefer a dedicated local profile directory and let the user sign in manually in a headed browser. Never ask the user to paste passwords or cookies into the chat.
7. Validate a workflow before running it.

## Workflow construction

Minimum shape:

```json
{
  "name": "short-kebab-name",
  "base_url": "https://example.com/",
  "allowed_domains": ["example.com"],
  "min_interval_ms": 250,
  "steps": [
    {"action": "wait_for_selector", "params": {"selector": "main"}},
    {"action": "screenshot", "params": {"path": "screen.png"}}
  ]
}
```

Prefer stable selectors: `data-testid`, semantic controls, labels reflected in DOM attributes, or stable IDs. Avoid brittle positional selectors unless the page is a controlled fixture.

For each step choose:

- `timeout_ms`: usually 5000–15000
- `retries`: 0 for navigation, 1–2 for flaky UI interactions
- `delay_ms`: only when the UI genuinely needs settling time
- `optional`: true only when absence is acceptable

Use `extract_text` or `extract_attribute` with `save_as` to produce machine-readable outputs. Outputs appear in `run.json` and can fill `{placeholder}` values in later steps.

## Commands

```bash
python -m browserflow.cli validate workflow.json
python -m browserflow.cli run workflow.json --artifacts runs/<run-name>
python -m browserflow.cli run workflow.json --headed --profile-dir .browser-profile
python -m browserflow.cli tabs --port 9222
```

## Debugging loop

1. Run `validate` first.
2. Run headed when interaction behavior matters.
3. Inspect `run.json` and `failure.png` in the artifact directory.
4. Fix one failing step at a time; do not hide failures by making every step optional.
5. If a redirect leaves `allowed_domains`, stop and confirm whether the user is authorized to automate that destination before expanding scope.
