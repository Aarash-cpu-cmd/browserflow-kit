import json
import os
import tempfile
import unittest
from pathlib import Path

from browserflow.errors import ScopeError, StepError, WorkflowError
from browserflow.actions import artifact_path
from browserflow.models import Workflow, substitute
from browserflow.policy import Scope, host_matches
from browserflow.workflow import expand_env, load_workflow


def valid_workflow():
    return {
        "name": "unit-smoke",
        "base_url": "https://example.com/",
        "allowed_domains": ["example.com"],
        "steps": [
            {"action": "wait_for_selector", "params": {"selector": "h1"}},
            {"action": "extract_text", "params": {"selector": "h1", "save_as": "heading"}},
        ],
    }


class WorkflowValidationTests(unittest.TestCase):
    def test_valid_workflow_loads(self):
        wf = Workflow.from_dict(valid_workflow())
        self.assertEqual(wf.name, "unit-smoke")
        self.assertEqual(len(wf.steps), 2)
        self.assertEqual(wf.allowed_domains, ("example.com",))

    def test_unknown_action_rejected(self):
        raw = valid_workflow()
        raw["steps"][0]["action"] = "solve_captcha"
        with self.assertRaises(WorkflowError):
            Workflow.from_dict(raw)

    def test_wildcard_domain_rejected(self):
        raw = valid_workflow()
        raw["allowed_domains"] = ["*"]
        with self.assertRaises(WorkflowError):
            Workflow.from_dict(raw)

    def test_missing_required_param_rejected(self):
        raw = valid_workflow()
        raw["steps"][0]["params"] = {}
        with self.assertRaises(WorkflowError):
            Workflow.from_dict(raw)

    def test_http_workflow_requires_scope(self):
        raw = valid_workflow()
        raw["allowed_domains"] = []
        with self.assertRaises(WorkflowError):
            Workflow.from_dict(raw)

    def test_substitution_is_recursive(self):
        value = {"url": "https://example.com/{page}", "items": ["{page}"]}
        self.assertEqual(
            substitute(value, {"page": "about"}),
            {"url": "https://example.com/about", "items": ["about"]},
        )

    def test_load_workflow_file(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "workflow.json"
            path.write_text(json.dumps(valid_workflow()), encoding="utf-8")
            wf = load_workflow(path)
            self.assertEqual(wf.name, "unit-smoke")

    def test_environment_expansion(self):
        os.environ["BROWSERFLOW_TEST_VALUE"] = "ok"
        try:
            token = chr(36) + chr(123) + "ENV:BROWSERFLOW_TEST_VALUE" + chr(125)
            self.assertEqual(expand_env({"x": token}), {"x": "ok"})
        finally:
            os.environ.pop("BROWSERFLOW_TEST_VALUE", None)


class ScopeTests(unittest.TestCase):
    def test_exact_and_subdomain_match(self):
        self.assertTrue(host_matches("example.com", "example.com"))
        self.assertTrue(host_matches("app.example.com", "example.com"))
        self.assertFalse(host_matches("badexample.com", "example.com"))

    def test_allowed_domain_passes(self):
        Scope(("example.com",)).check_url("https://app.example.com/path")

    def test_outside_domain_rejected(self):
        with self.assertRaises(ScopeError):
            Scope(("example.com",)).check_url("https://evil.example.net/")

    def test_localhost_requires_opt_in(self):
        with self.assertRaises(ScopeError):
            Scope((), allow_local=False).check_url("http://127.0.0.1:8000/")
        Scope((), allow_local=True).check_url("http://127.0.0.1:8000/")

    def test_file_requires_opt_in(self):
        with self.assertRaises(ScopeError):
            Scope((), allow_file=False).check_url("file:///tmp/fixture.html")
        Scope((), allow_file=True).check_url("file:///tmp/fixture.html")

    def test_non_http_rejected(self):
        with self.assertRaises(ScopeError):
            Scope(("example.com",)).check_url("javascript:alert(1)")


class ArtifactTests(unittest.TestCase):
    def test_artifact_path_blocks_traversal(self):
        with self.assertRaises(StepError):
            artifact_path("runs", "../escape.png", "default.png")

    def test_default_artifact_path_created_inside_root(self):
        with tempfile.TemporaryDirectory() as td:
            path = artifact_path(td, None, "nested/out.png")
            self.assertTrue(str(path).startswith(str(Path(td))))


if __name__ == "__main__":
    unittest.main()
