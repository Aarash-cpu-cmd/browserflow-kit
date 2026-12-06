"""Explicit authorization scope for browser automation.

BrowserFlow does not infer permission. A workflow declares the hostnames it is
allowed to operate on, and the runner checks navigations and redirects against
that list. Localhost/private addresses and file URLs are blocked unless the
workflow explicitly opts in for local testing.
"""
from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from urllib.parse import urlparse

from .errors import ScopeError


def normalize_host(host: str | None) -> str:
    return (host or "").strip().lower().strip("[]").rstrip(".")


def host_matches(host: str, allowed: str) -> bool:
    host = normalize_host(host)
    allowed = normalize_host(allowed).lstrip(".")
    return host == allowed or host.endswith("." + allowed)


def is_local_or_private_host(host: str) -> bool:
    host = normalize_host(host)
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_multicast or ip.is_reserved)


@dataclass(frozen=True)
class Scope:
    allowed_domains: tuple[str, ...] = ()
    allow_local: bool = False
    allow_file: bool = False

    def check_url(self, url: str, label: str = "url") -> None:
        parsed = urlparse(url)
        scheme = parsed.scheme.lower()
        if scheme == "file":
            if not self.allow_file:
                raise ScopeError(f"{label} uses file://; set allow_file=true only for trusted local fixtures")
            return
        if scheme not in {"http", "https"}:
            raise ScopeError(f"{label} must use http:// or https://, got {scheme or 'no scheme'}")
        host = normalize_host(parsed.hostname)
        if not host:
            raise ScopeError(f"{label} does not contain a host")
        if is_local_or_private_host(host) and not self.allow_local:
            raise ScopeError(f"{label} targets local/private host {host}; set allow_local=true for authorized local testing")
        if self.allowed_domains and any(host_matches(host, d) for d in self.allowed_domains):
            return
        if not self.allowed_domains and self.allow_local and is_local_or_private_host(host):
            return
        raise ScopeError(f"{label} host {host!r} is outside allowed_domains")


def validate_step_urls(workflow) -> None:
    scope = Scope(workflow.allowed_domains, workflow.allow_local, workflow.allow_file)
    if workflow.base_url:
        scope.check_url(workflow.base_url, "base_url")
    for i, step in enumerate(workflow.steps):
        if step.action == "navigate":
            scope.check_url(str(step.params["url"]), f"steps[{i}].params.url")
