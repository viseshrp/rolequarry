"""Public job detail redirects and a small transient-error retry budget."""

import re
from collections import Counter
from urllib.parse import urljoin, urlsplit


def detail_target(url, location):
    """Require a stable job identifier. A careers landing page is not a posting."""
    if not location or len(location) > 2048 or re.search(r"[\x00-\x20\\]", location):
        return
    try:
        before = urlsplit(url)
        after = urlsplit(urljoin(url, location))
        if after.hostname == "atoz.amazon" and after.fragment.startswith("origurl="):
            after = after._replace(fragment="")
        if (
            after.scheme != "https"
            or not after.hostname
            or after.port not in (None, 443)
            or after.username is not None
            or after.password is not None
            or after.fragment
            or re.search(r"(?:login|sign[-_]?in|oauth|captcha|challenge)", after.path, re.I)
        ):
            return
    except ValueError:
        return
    if before.hostname != after.hostname:
        if (before.hostname, after.hostname) != ("www.amazon.jobs", "atoz.amazon"):
            return
    ids = re.findall(r"(?<!\d)\d{5,}(?!\d)", before.path)
    if ids:
        if ids[-1] not in re.findall(r"(?<!\d)\d{5,}(?!\d)", after.path):
            return
    else:
        slug = before.path.rstrip("/").split("/")[-1]
        if len(slug) < 10 or after.path.rstrip("/").split("/")[-1] != slug:
            return
    if after.geturl() != url:
        return after.geturl()


class TransientBudget:
    """Retry a small sample, never a whole outage or a throttled origin."""

    def __init__(self):
        self.hosts = set()
        self.groups = Counter()

    def denial(self, host, group, reason):
        if reason not in (
            "408",
            "500",
            "502",
            "503",
            "504",
            "DownloadTimeoutError",
            "TimeoutError",
            "ConnectError",
            "ConnectionLost",
            "ResponseFailed",
            "ResponseNeverReceived",
            "TCPTimedOutError",
            "ConnectionResetError",
        ):
            return "not transient"
        if host in self.hosts:
            return "service retry budget"
        if self.groups[group] >= 3:
            return "source retry budget"
        if len(self.hosts) >= 60:
            return "global retry budget"
        return ""

    def allow(self, host, group, reason):
        if self.denial(host, group, reason):
            return False
        self.hosts.add(host)
        self.groups[group] += 1
        return True
