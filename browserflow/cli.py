"""Command-line interface for BrowserFlow Kit."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright, Error as PlaywrightError

from . import __version__
from .errors import BrowserFlowError
from .runner import run_workflow
from .workflow import load_workflow, write_example


def _print_error(e: Exception) -> int:
    print(f"browserflow: {e}", file=sys.stderr)
    return 2


def cmd_validate(args) -> int:
    try:
        wf = load_workflow(args.workflow)
    except Exception as e:
        return _print_error(e)
    print(json.dumps({"ok": True, "name": wf.name, "steps": len(wf.steps)}, ensure_ascii=False))
    return 0


def cmd_init(args) -> int:
    p = write_example(args.path)
    print(str(p))
    return 0


def cmd_run(args) -> int:
    try:
        wf = load_workflow(args.workflow)
        summary = run_workflow(
            wf,
            artifacts_dir=args.artifacts,
            browser_executable=args.browser,
            port=args.port,
            headless=not args.headed,
            user_data_dir=args.profile_dir,
            keep_browser=args.keep_browser,
        )
    except Exception as e:
        return _print_error(e)
    print(json.dumps(summary.to_dict(), indent=2, ensure_ascii=False))
    return 0 if summary.status == "succeeded" else 1


def cmd_tabs(args) -> int:
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{args.port}")
            items = [
                {"url": page.url, "title": page.title()}
                for context in browser.contexts
                for page in context.pages
            ]
    except (PlaywrightError, Exception) as e:
        return _print_error(e)
    print(json.dumps(items, indent=2, ensure_ascii=False))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="browserflow", description="Scope-controlled browser automation workflows")
    parser.add_argument("--version", action="version", version=f"browserflow {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="write an example workflow JSON")
    p.add_argument("path", nargs="?", default="workflow.json")
    p.set_defaults(fn=cmd_init)

    p = sub.add_parser("validate", help="validate a workflow without opening a browser")
    p.add_argument("workflow")
    p.set_defaults(fn=cmd_validate)

    p = sub.add_parser("run", help="run a workflow and write artifacts")
    p.add_argument("workflow")
    p.add_argument("--artifacts", help="artifact output directory")
    p.add_argument("--browser", help="Chromium/Chrome executable path")
    p.add_argument("--port", type=int, help="attach to an existing CDP browser port")
    p.add_argument("--headed", action="store_true", help="show the browser window")
    p.add_argument("--profile-dir", help="use a dedicated local browser profile directory")
    p.add_argument("--keep-browser", action="store_true", help="do not terminate a browser started by this command")
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("tabs", help="list targets on an existing CDP browser")
    p.add_argument("--port", type=int, default=9222)
    p.set_defaults(fn=cmd_tabs)

    args = parser.parse_args(argv)
    try:
        return args.fn(args)
    except BrowserFlowError as e:
        return _print_error(e)


if __name__ == "__main__":
    raise SystemExit(main())
