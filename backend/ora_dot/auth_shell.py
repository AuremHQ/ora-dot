"""G3 auth shell routes — /login, /invite, /reset par app shell.

StaticFiles(html=True) sirf directory par index.html deta hai,
/login jaisi SPA path par 404 — deployed build par yehi hua
(2026-12-16: member login page tak pahunch hi nahi sakta tha,
access.py shell allowlist ke bawjood). Ye routes static mount se
PEHLE register hote hain; access.py bina login ke sirf shell
deta hai, /api/* aur /auth/* data routes gated rehte hain.
Alag module isliye taaki regression test poora main.py import
kiye bina asal helper + asal static mount chala sake.
"""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse

AUTH_SHELL_PATHS = ("/login", "/invite", "/reset")


def register_auth_shell_routes(app: FastAPI, dist_dir: Path,
                               placeholder: str) -> None:
    index = dist_dir / "index.html"

    def _shell():
        if index.is_file():
            return FileResponse(
                index, headers={"Cache-Control":
                                "no-cache, no-store, must-revalidate"})
        return HTMLResponse(placeholder)

    for path in AUTH_SHELL_PATHS:
        app.add_api_route(path, _shell, methods=["GET"],
                          include_in_schema=False)
