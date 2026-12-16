"""Sidebar v3 chunk 3: documents upload API (text + PDF, max 10 MB)."""

import base64
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_local_voice import _authed_client


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def _pdf(text: str) -> bytes:
    """A tiny valid one-page PDF with `text` (no PDF library needed)."""
    objs = []
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objs.append(b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>")
    objs.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] "
                b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>")
    stream = f"BT /F1 18 Tf 20 100 Td ({text}) Tj ET".encode()
    objs.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream
                + b"\nendstream")
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = b"%PDF-1.4\n"
    offs = []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offs:
        out += b"%010d 00000 n \n" % off
    out += (b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
            % (len(objs) + 1, xref))
    return out


def _up(c, h, name, data: bytes):
    return c.post("/api/documents/upload", headers=h,
                  json={"filename": name, "content_base64": _b64(data)})


def test_upload_text_file_creates_a_searchable_document(tmp_path):
    c, h = _authed_client(tmp_path)
    r = _up(c, h, "notes.md", b"# Plan\nbuy green tea").json()
    assert r["ok"], r
    doc = r["document"]
    assert doc["title"] == "notes"
    found = c.get("/api/documents", headers=h, params={"q": "green tea"}).json()
    assert [d["id"] for d in found["documents"]] == [doc["id"]]


def test_upload_pdf_extracts_text(tmp_path):
    c, h = _authed_client(tmp_path)
    r = _up(c, h, "invoice.pdf", _pdf("Hello Invoice 42")).json()
    assert r["ok"], r
    got = c.get(f"/api/documents/{r['document']['id']}", headers=h).json()
    assert "Hello Invoice 42" in got["document"]["content"]


def test_upload_audits_without_content(tmp_path):
    c, h = _authed_client(tmp_path)
    _up(c, h, "secret.txt", b"password is hunter2 in this file")
    ev = c.get("/api/audit", headers=h).json()["events"]
    row = [e for e in ev if e["kind"] == "document" and e["action"] == "upload"]
    assert row and "hunter2" not in str(row)


def test_wrong_type_is_refused_plainly(tmp_path):
    c, h = _authed_client(tmp_path)
    for name in ("run.exe", "a.docx", "x", "evil.html", "p.PDF.exe"):
        r = _up(c, h, name, b"abc").json()
        assert r["ok"] is False and "type" in r["error"].lower(), name


def test_too_big_is_refused(tmp_path):
    c, h = _authed_client(tmp_path)
    r = _up(c, h, "big.txt", b"a" * (10 * 1024 * 1024 + 1)).json()
    assert r["ok"] is False and "10 MB" in r["error"]


def test_exactly_at_the_limit_is_accepted(tmp_path):
    c, h = _authed_client(tmp_path)
    r = _up(c, h, "edge.txt", b"a" * (10 * 1024 * 1024)).json()
    assert r["ok"] is True


def test_empty_file_refused(tmp_path):
    c, h = _authed_client(tmp_path)
    assert _up(c, h, "e.txt", b"").json()["ok"] is False


def test_bad_base64_refused(tmp_path):
    c, h = _authed_client(tmp_path)
    r = c.post("/api/documents/upload", headers=h,
               json={"filename": "a.txt", "content_base64": "!!!not-b64"}).json()
    assert r["ok"] is False


def test_binary_inside_txt_refused(tmp_path):
    c, h = _authed_client(tmp_path)
    r = _up(c, h, "a.txt", b"abc\x00\x01\x02def" * 10).json()
    assert r["ok"] is False


def test_fake_pdf_refused(tmp_path):
    c, h = _authed_client(tmp_path)
    r = _up(c, h, "a.pdf", b"this is not a pdf").json()
    assert r["ok"] is False and "pdf" in r["error"].lower()


def test_corrupt_pdf_never_crashes(tmp_path):
    c, h = _authed_client(tmp_path)
    r = _up(c, h, "a.pdf", b"%PDF-1.4\n garbage garbage").json()
    assert r["ok"] is False


def test_path_traversal_in_filename_is_only_a_title(tmp_path):
    c, h = _authed_client(tmp_path)
    r = _up(c, h, "../../etc/passwd.txt", b"hello").json()
    assert r["ok"], r
    assert "/" not in r["document"]["title"] and ".." not in r["document"]["title"]
    assert tmp_path in Path(r["document"]["path"]).resolve().parents


def test_unicode_and_long_filename(tmp_path):
    c, h = _authed_client(tmp_path)
    r = _up(c, h, ("ਨੋਟਸ" * 200) + ".txt", "ਸਤ ਸ੍ਰੀ ਅਕਾਲ".encode()).json()
    assert r["ok"], r
    assert len(r["document"]["title"]) <= 200


def test_duplicate_upload_makes_two_documents(tmp_path):
    c, h = _authed_client(tmp_path)
    a = _up(c, h, "a.txt", b"same").json()
    b = _up(c, h, "a.txt", b"same").json()
    assert a["ok"] and b["ok"] and a["document"]["id"] != b["document"]["id"]


def test_upload_needs_the_token(tmp_path):
    c, _ = _authed_client(tmp_path)
    r = c.post("/api/documents/upload", headers={"host": "127.0.0.1:8898"},
               json={"filename": "a.txt", "content_base64": _b64(b"x")})
    assert r.status_code in (401, 403)


def test_huge_body_is_stopped_before_decoding(tmp_path):
    c, h = _authed_client(tmp_path)
    r = c.post("/api/documents/upload", headers=h,
               json={"filename": "a.txt",
                     "content_base64": "A" * (14 * 1024 * 1024 + 100)})
    assert r.status_code in (200, 413)
    if r.status_code == 200:
        assert r.json()["ok"] is False


def test_mass_assignment_fields_ignored(tmp_path):
    c, h = _authed_client(tmp_path)
    r = c.post("/api/documents/upload", headers=h, json={
        "filename": "a.txt", "content_base64": _b64(b"hi"),
        "path": "/etc/passwd", "managed": 0, "id": 999}).json()
    assert r["ok"], r
    assert r["document"]["path"] != "/etc/passwd" and r["document"]["id"] != 999
