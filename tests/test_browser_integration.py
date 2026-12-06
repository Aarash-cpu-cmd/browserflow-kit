"""Real-browser integration tests. Skipped automatically when no Chrome is available."""
import json
import tempfile
import unittest
from pathlib import Path

from browserflow.errors import ScopeError, StepError
from browserflow.models import Workflow
from browserflow.policy import Scope
from browserflow.runner import run_workflow
from browserflow.session import BrowserSession

FIXTURE = Path(__file__).parent.parent / "examples" / "local-fixture.html"
FIXTURE_URL = "file:///" + str(FIXTURE).replace("\\", "/").lstrip("/")


def browser_available() -> bool:
    try:
        with BrowserSession(scope=Scope(allow_local=True, allow_file=True)):
            return True
    except StepError:
        return False


@unittest.skipUnless(FIXTURE.exists(), "fixture missing")
class BrowserIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not browser_available():
            raise unittest.SkipTest("no Chrome/Chromium available on this machine")

    def test_full_fixture_workflow(self):
        wf = Workflow.from_dict({
            "name": "integration-fixture",
            "base_url": FIXTURE_URL,
            "allow_file": True,
            "allow_local": True,
            "steps": [
                {"action": "wait_for_selector", "params": {"selector": "[data-testid='name-input']"}},
                {"action": "type_text", "params": {"selector": "[data-testid='name-input']", "text": "BrowserFlow"}},
                {"action": "click", "params": {"selector": "[data-testid='save-button']"}},
                {"action": "extract_text", "params": {"selector": "[data-testid='result']", "save_as": "result"}},
                {"action": "screenshot", "params": {"path": "shot.png"}},
            ],
        })
        with tempfile.TemporaryDirectory() as tmp:
            summary = run_workflow(wf, artifacts_dir=tmp)
        self.assertEqual(summary.status, "succeeded", summary.error)
        self.assertEqual(summary.outputs.get("result"), "Saved BrowserFlow")

    def test_scope_blocks_outside_navigation(self):
        with BrowserSession(scope=Scope(allowed_domains=("example.com",))) as s:
            with self.assertRaises((ScopeError, StepError)):
                s.open_url("https://example.net/")

    def test_observe_returns_interactive_elements(self):
        with BrowserSession(scope=Scope(allow_file=True, allow_local=True)) as s:
            s.open_url(FIXTURE_URL)
            obs = s.observe()
        self.assertGreaterEqual(obs["element_count"], 2)
        tags = [e["tag"] for e in obs["elements"]]
        self.assertIn("input", tags)
        self.assertIn("button", tags)
        self.assertTrue(all(e["selector"] for e in obs["elements"]))


if __name__ == "__main__":
    unittest.main()
