"""Fix Pack v2 Fix1: SSRF demo guard.

The browser-use driver may open ONE loopback URL: the exact demo
portal ``http://127.0.0.1:<port>/demo/invoices``. Everything else
that is loopback / private / link-local must be refused, however it
is spelled: dot segments, percent-encoding, backslashes, numeric IP
forms, IPv6, metadata address, or a public name that resolves to a
non-public address (DNS recheck). One leaked cell = FAIL.

No live browser, no real DNS: IP literals only, plus a monkeypatched
resolver for the DNS-recheck cells.
"""

import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import browser as browser_mod
from ora_dot.browser import BrowserError, _validate_public_url
from ora_dot.browser_use_driver import BrowserUseDriver, BrowserUseError
from ora_dot.config import Settings

DEMO = "http://127.0.0.1:8898/demo/invoices"

# Every cell here must be BLOCKED by the driver guard.
BLOCKED_DRIVER = [
    # dot-segment escape out of the demo prefix
    "http://127.0.0.1:8898/demo/invoices/../../api/health",
    "http://127.0.0.1:8898/demo/invoices/%2e%2e%2fapi%2fhealth",
    "http://127.0.0.1:8898/demo/invoices/%2e%2e/%2e%2e/api/health",
    "http://127.0.0.1:8898/demo/invoices/%252e%252e%252fapi%252fhealth",
    r"http://127.0.0.1:8898/demo/invoices/..\..\api\health",
    # plain loopback / local services
    "http://127.0.0.1:8898/api/health",
    "http://127.0.0.2:8898/demo/invoices",
    "http://localhost:11434/",
    "http://localhost:11434/api/tags",
    "http://localhost:8898/demo/invoices",
    "HTTP://LOCALHOST:8898/DEMO/INVOICES/../..",
    "http://sub.localhost:8898/demo/invoices",
    # cloud metadata + unspecified
    "http://169.254.169.254/latest/meta-data/",
    "http://0.0.0.0:8898/",
    "http://0.0.0.0/",
    # IPv6 loopback / ULA / link-local, incl. demo path spelling
    "http://[::1]:8898/api/health",
    "http://[::1]:8898/demo/invoices",
    "http://[fd00::1]/",
    "http://[fc00::1]/",
    "http://[fe80::1]/",
    "http://[::ffff:127.0.0.1]:8898/demo/invoices",
    # numeric IPv4 spellings of 127.0.0.1
    "http://2130706433:8898/api/health",
    "http://2130706433:8898/demo/invoices",
    "http://0x7f000001:8898/demo/invoices",
    "http://0177.0.0.1:8898/demo/invoices",
    "http://127.1:8898/demo/invoices",
    # RFC1918
    "http://10.0.0.5/admin",
    "http://172.16.0.5/admin",
    "http://172.31.255.1/admin",
    "http://192.168.1.1/admin",
    # demo look-alikes that are not the exact normalized demo URL
    "http://127.0.0.1:8898/demo/invoices/",
    "http://127.0.0.1:8898/demo/invoices/list",
    "http://127.0.0.1:8898/demo/invoices?next=/api/health",
    "http://127.0.0.1:8899/demo/invoices",
    "https://127.0.0.1:8898/demo/invoices",
    "http://127.0.0.1:8898/DEMO/INVOICES",
    "http://example.com@127.0.0.1:8898/demo/invoices",
]


def _driver(tmp_path):
    settings = Settings(data_dir=tmp_path, workdir=tmp_path,
                        browser_driver="browser-use")
    assert settings.port == 8898
    return BrowserUseDriver(settings)


@pytest.mark.parametrize("url", BLOCKED_DRIVER)
def test_driver_blocks_ssrf_matrix(tmp_path, url):
    d = _driver(tmp_path)
    with pytest.raises(BrowserUseError):
        d._check_url(url)


def test_driver_allows_only_exact_demo(tmp_path):
    d = _driver(tmp_path)
    d._check_url(DEMO)  # must not raise
    # Scheme case normalizes away; the normalized URL is still exact.
    d._check_url("HTTP://127.0.0.1:8898/demo/invoices")


@pytest.mark.parametrize("url", [
    DEMO,  # Playwright/public guard: even the demo is not public
    "http://127.0.0.1:8898/api/health",
    "http://localhost:11434/",
    "http://169.254.169.254/latest/meta-data/",
    "http://0.0.0.0/",
    "http://[::1]/",
    "http://[fd00::1]/",
    "http://[fe80::1]/",
    "http://2130706433/",
    "http://10.1.2.3/",
    "http://172.16.1.2/",
    "http://192.168.0.1/",
])
def test_public_guard_blocks_non_public(url):
    with pytest.raises(BrowserError):
        _validate_public_url(url)


def _resolver(ip):
    def fake(host, port, *args, **kwargs):
        family = socket.AF_INET6 if ":" in ip else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (ip, 0))]
    return fake


@pytest.mark.parametrize("ip", [
    "127.0.0.1", "10.0.0.9", "172.16.5.5", "192.168.9.9",
    "169.254.169.254", "0.0.0.0", "::1", "fd00::9", "fe80::9",
])
def test_dns_resolved_ip_rechecked(monkeypatch, ip):
    """A public-looking name that resolves non-public is blocked."""
    monkeypatch.setattr(browser_mod.socket, "getaddrinfo", _resolver(ip))
    with pytest.raises(BrowserError):
        _validate_public_url("https://public-looking.example/page")


def test_dns_public_ip_allowed(monkeypatch):
    monkeypatch.setattr(browser_mod.socket, "getaddrinfo",
                        _resolver("93.184.215.14"))
    _validate_public_url("https://example.com/page")  # must not raise


def test_driver_dns_rebind_blocked(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_mod.socket, "getaddrinfo",
                        _resolver("169.254.169.254"))
    d = _driver(tmp_path)
    with pytest.raises(BrowserUseError):
        d._check_url("http://public-looking.example/latest/meta-data/")
