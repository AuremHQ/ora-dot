"""CV-4: a 422 must not echo the request body.

FastAPI's default validation error carries the offending ``input`` —
and for a MISSING field or broken JSON that input is the WHOLE body, so
a credential posted with one field missing came straight back in the
response (and from there into any client log). This handler keeps what
the caller needs to fix the request — the error type, the field path and
the message — and drops ``input``, ``ctx`` and ``url``.
"""

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

_KEEP = ("type", "loc", "msg")


def scrub(errors: list[dict]) -> list[dict]:
    return [{k: e[k] for k in _KEEP if k in e}
            for e in errors if isinstance(e, dict)]


async def validation_error_handler(request: Request,
                                   exc: RequestValidationError):
    return JSONResponse({"detail": scrub(list(exc.errors()))},
                        status_code=422)
