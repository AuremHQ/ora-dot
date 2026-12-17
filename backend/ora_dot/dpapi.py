"""Windows DPAPI wrapping for the vault key (Dot v2, lane F, item G39).

The problem: a 0600 file is not enough on a shared PC. Anyone who
can copy ``vault.key`` off the disk — another admin, a backup, a
stolen laptop image — owns every saved login, TOTP secret and secure
note, because the Fernet key is the whole vault.

The fix: on Windows the key file is wrapped with Windows DPAPI
(``CryptProtectData`` / ``CryptUnprotectData`` in crypt32, via
ctypes — no new dependency, no custom crypto). DPAPI binds the blob
to the Windows user account that created it, with app-specific
entropy, so the file is useless anywhere else: another Windows user,
another machine, or an offline copy cannot unprotect it. The blob
never leaves the PC and the entropy string is not a secret — the
protection is the user's Windows logon, not the string.

What DPAPI does NOT do (stated plainly, no overclaim):
- DPAPI is bound to the Windows USER account, not to a fingerprint.
  The "Hello identity" binding is the combination: the vault only
  unprotects after a live Hello check when ``hello_vault`` is on
  (the gate in hello.py), and the key at rest is DPAPI-bound to the
  account whose Hello unlocks the machine. A person at the keyboard
  still needs to pass Hello; a copied file still needs the account.
- DPAPI does not protect against code running live in Dot's own
  process — nothing can; it protects the file at rest.
- DPAPI never shows a prompt here: ``CRYPTPROTECT_UI_FORBIDDEN``
  is always passed, so the server process never pops a dialog.

File format: ``MAGIC + DPAPI blob``. The magic prefix tells
``vault.get_key`` whether the file is wrapped (unprotect it) or a
legacy plaintext Fernet key (use it, and wrap it in place when
DPAPI is available — the G39 migration). A file that is neither a
valid Fernet key nor a valid DPAPI blob fails loudly, like a corrupt
key always has.

On a machine without DPAPI (Linux, or a Windows box whose crypt32
cannot be reached) everything behaves exactly as before: the key
file stays a 0600 plaintext Fernet key, and ``is_available()`` says
so. The low-level calls live in ``_call_protect`` /
``_call_unprotect`` so tests can substitute a fake for crypt32 —
the real WinRT/DPAPI round-trip needs the PC (see the lane report).
"""

import ctypes
import sys
from ctypes import wintypes

MAGIC = b"DOT-DPAPI-v1\n"
# A text-mode copy/backup-restore can turn the magic's LF into CRLF
# (seen live 2026-12-16: vault.key header "DOT-DPAPI-v1\r\n", blob
# intact, but is_wrapped said False and the vault reported the key
# "corrupt", so every token save failed). The CRLF form is the same
# wrapped key — accept it, and vault.get_key heals the file back to
# the canonical LF magic after a successful unprotect.
MAGIC_CRLF = b"DOT-DPAPI-v1\r\n"
# App-specific entropy: the blob cannot be unprotected without it.
# It is NOT a secret and NOT a password — the protection is the
# user's Windows logon. It only stops a bare DPAPI call with no
# entropy from opening the blob.
ENTROPY = b"ORA Dot vault key"

CRYPTPROTECT_UI_FORBIDDEN = 0x1


class DPAPIError(Exception):
    """DPAPI is unavailable, or a protect/unprotect call failed."""


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_char))]


def _load_crypt32():
    """crypt32.dll, or None (not Windows, or it cannot be loaded)."""
    if sys.platform != "win32":
        return None
    try:
        return ctypes.windll.crypt32
    except Exception:  # noqa: BLE001 — any load failure = unavailable
        return None


def is_available() -> bool:
    """Can this machine DPAPI-protect data? False on Linux."""
    return _load_crypt32() is not None


def is_wrapped(data: bytes) -> bool:
    """Does this file content carry the DPAPI magic prefix? The CRLF
    form (text-copy damage to the header only) counts too."""
    data = bytes(data)
    return data.startswith(MAGIC) or data.startswith(MAGIC_CRLF)


def canonical(data: bytes) -> bytes:
    """The same wrapped key with the canonical LF magic. Identity
    for an already-canonical value."""
    data = bytes(data)
    if data.startswith(MAGIC_CRLF):
        return MAGIC + data[len(MAGIC_CRLF):]
    return data


def _make_blob(data: bytes):
    """A DATA_BLOB over a live buffer. The caller must keep the
    buffer alive for the duration of the crypt32 call."""
    buf = ctypes.create_string_buffer(bytes(data), len(data))
    blob = _DATA_BLOB(len(data),
                      ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    return blob, buf


def _call_protect(data: bytes) -> bytes:
    """One CryptProtectData call. Returns the raw DPAPI blob."""
    crypt32 = _load_crypt32()
    if crypt32 is None:
        raise DPAPIError("Windows DPAPI is not available on this PC.")
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB), wintypes.LPVOID, wintypes.LPVOID,
        wintypes.DWORD, ctypes.POINTER(_DATA_BLOB)]
    in_blob, _in_buf = _make_blob(data)
    entropy_blob, _entropy_buf = _make_blob(ENTROPY)
    out_blob = _DATA_BLOB()
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob), None, ctypes.byref(entropy_blob),
        None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob))
    if not ok:
        raise DPAPIError(
            "Windows DPAPI could not protect the vault key "
            f"(error {ctypes.get_last_error()}).")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out_blob.pbData)


def _call_unprotect(blob: bytes) -> bytes:
    """One CryptUnprotectData call. Returns the protected data."""
    crypt32 = _load_crypt32()
    if crypt32 is None:
        raise DPAPIError("Windows DPAPI is not available on this PC.")
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DATA_BLOB), wintypes.LPVOID, wintypes.LPVOID,
        wintypes.DWORD, ctypes.POINTER(_DATA_BLOB)]
    in_blob, _in_buf = _make_blob(blob)
    entropy_blob, _entropy_buf = _make_blob(ENTROPY)
    out_blob = _DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob), None, ctypes.byref(entropy_blob),
        None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob))
    if not ok:
        raise DPAPIError(
            "Windows DPAPI could not unlock the vault key — it was "
            "protected for a different Windows user or machine "
            f"(error {ctypes.get_last_error()}).")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out_blob.pbData)


def protect(data: bytes) -> bytes:
    """DPAPI-wrap data for this Windows user. Returns the file
    format: MAGIC + blob. Raises DPAPIError when DPAPI is
    unavailable or the call fails."""
    if not data:
        raise DPAPIError("nothing to protect")
    return MAGIC + _call_protect(bytes(data))


def unprotect(wrapped: bytes) -> bytes:
    """Unwrap a MAGIC + blob value. Raises DPAPIError when the value
    is not wrapped, DPAPI is unavailable, or the call fails (wrong
    user / wrong machine)."""
    if not is_wrapped(wrapped):
        raise DPAPIError("not a DPAPI-wrapped vault key")
    return _call_unprotect(canonical(wrapped)[len(MAGIC):])
