"""Serve a site folder on loopback, open it, read it back.

The proof for "the website works": the page must actually load over HTTP
and carry the expected text. The server only listens on 127.0.0.1, only
serves files inside the folder, and stops when the check ends.

CLI: ``python -m ora_dot.site_check <dir> [expect]`` prints SITE_OK only on
success (exit 0), so a goal step can prove it with ``contains SITE_OK``.
"""

from __future__ import annotations

import functools
import http.client
import http.server
import sys
import threading
from pathlib import Path

HOST = "127.0.0.1"
_MAX_READ = 2_000_000
_TIMEOUT_S = 10


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a, **k):
        return


def _files(root: Path) -> list[str]:
    out = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and not p.is_symlink():
            out.append(p.relative_to(root).as_posix())
        if len(out) >= 200:
            break
    return out


def check(site_dir, expect: str = "", path: str = "/") -> dict:
    """Serve ``site_dir``, GET ``path``, and judge it. Never raises."""
    root = Path(str(site_dir))
    res: dict = {"ok": False, "why": "", "status": None, "text": "",
                 "files": [], "host": HOST, "port": 0}
    if not root.is_dir():
        res["why"] = "site folder does not exist"
        return res
    root = root.resolve()
    res["files"] = _files(root)
    if not (root / "index.html").is_file():
        res["why"] = "index.html is missing"
        return res
    handler = functools.partial(_Quiet, directory=str(root))
    try:
        srv = http.server.ThreadingHTTPServer((HOST, 0), handler)
    except OSError as e:
        res["why"] = f"could not start the local server: {e}"[:200]
        return res
    res["port"] = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        conn = http.client.HTTPConnection(HOST, res["port"],
                                          timeout=_TIMEOUT_S)
        conn.request("GET", path)
        r = conn.getresponse()
        res["status"] = r.status
        body = r.read(_MAX_READ).decode("utf-8", "replace")
        conn.close()
    except (OSError, http.client.HTTPException) as e:
        res["why"] = f"could not read the page: {type(e).__name__}"
        return res
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=5)
    if res["status"] != 200:
        res["why"] = f"page answered {res['status']}"
        return res
    res["text"] = body
    if not body.strip():
        res["why"] = "the page is empty"
        return res
    if expect and expect not in body:
        res["why"] = f"expected text not found: {expect[:60]}"
        return res
    res["ok"] = True
    return res


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: site_check <dir> [expect]")
        return 2
    r = check(argv[0], argv[1] if len(argv) > 1 else "")
    print("FILES: " + ", ".join(r["files"][:50]))
    if r["ok"]:
        print("SITE_OK")
        return 0
    print("SITE_FAIL: " + r["why"])
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
