"""One authenticated GET against a service's own API, mapped to a
status word. Used by the service catalog (CV-5). The token is sent only
as a Bearer header to the URL the CATALOG gave — never a URL from user
or model input — and is never returned. Tests inject the same fake
transport as github.py (``github.set_fake_transport``)."""

from . import github


def ping_get(url: str, token: str) -> str:
    """works | expired | insufficient | network."""
    if not url.startswith("https://"):
        raise ValueError("a service ping must be https")
    transport = github._FAKE_TRANSPORT or github._HttpxTransport()
    headers = {"Accept": "application/json",
               "Authorization": f"Bearer {token}"}
    try:
        status, _data = transport.request("GET", url, headers, None)
    except Exception:  # noqa: BLE001 — a failed call is data
        return "network"
    if status == 200:
        return "works"
    if status == 401:
        return "expired"
    if status == 403:
        return "insufficient"
    return "network"
