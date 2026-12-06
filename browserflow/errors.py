"""Typed errors raised by BrowserFlow."""


class BrowserFlowError(Exception):
    """Base error for the package."""


class WorkflowError(BrowserFlowError, ValueError):
    """The workflow document is malformed or unsupported."""


class ScopeError(BrowserFlowError, PermissionError):
    """A URL or action is outside the declared automation scope."""


class StepError(BrowserFlowError, RuntimeError):
    """A workflow step failed."""
