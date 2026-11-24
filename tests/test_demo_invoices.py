"""Tests for the demo invoice portal: the login, the unpaid list, the
PDF download, and the payment-date move. No server is started — the
route handlers are called directly with a bare Request."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from fastapi import Request  # noqa: E402

from ora_dot import demo_invoices  # noqa: E402


def _request(cookies=None):
    headers = []
    if cookies:
        cookie = "; ".join(f"{k}={v}" for k, v in cookies.items())
        headers.append((b"cookie", cookie.encode()))
    return Request({"type": "http", "method": "GET", "headers": headers})


def _body(response):
    return response.body.decode("utf-8", errors="replace")


def test_login_page_names_demo_credentials():
    html = _body(demo_invoices.demo_login_page())
    assert "demo@harborline.example" in html
    assert "demo" in html
    assert "id='email'" in html and "id='password'" in html
    assert "id='sign-in'" in html


def test_login_wrong_password_stays_on_login():
    resp = demo_invoices.demo_login("demo@harborline.example", "wrong")
    assert "Wrong email or password" in _body(resp)


def test_login_correct_redirects_and_sets_session_cookie():
    resp = demo_invoices.demo_login("demo@harborline.example", "demo")
    assert resp.status_code == 303
    assert resp.headers["location"] == "/demo/invoices/list"
    assert "demo_session=1" in resp.headers["set-cookie"]


def test_list_needs_login():
    resp = demo_invoices.demo_list(_request())
    assert resp.status_code == 303
    assert resp.headers["location"] == "/demo/invoices"


def test_list_shows_three_unpaid_total_27615_50():
    html = _body(demo_invoices.demo_list(_request({"demo_session": "1"})))
    assert "3 unpaid invoices, $27,615.50" in html
    for inv in ("INV-2047", "INV-2049", "INV-2050"):
        assert inv in html
    assert "INV-2047.pdf" in html


def test_invoice_pdf_is_valid():
    pdf = demo_invoices._invoice_pdf("INV-2047")
    assert pdf.startswith(b"%PDF-1.4")
    assert pdf.rstrip().endswith(b"%%EOF")
    assert b"INV-2047" in pdf
    assert b"12,400.00" in pdf
    # The xref offsets must point at the real object headers.
    xref_at = pdf.index(b"xref")
    trailer = pdf[xref_at:]
    offsets = re.findall(rb"(\d{10}) 00000 n", trailer)
    assert len(offsets) == 5
    for i, off in enumerate(offsets, start=1):
        assert pdf[int(off):].startswith(f"{i} 0 obj".encode())


def test_pdf_download_needs_login_and_serves_attachment():
    resp = demo_invoices.demo_pdf(_request(), "INV-2047")
    assert resp.status_code == 303
    resp = demo_invoices.demo_pdf(_request({"demo_session": "1"}), "INV-2047")
    assert resp.media_type == "application/pdf"
    assert 'filename="INV-2047.pdf"' in resp.headers["content-disposition"]
    assert resp.body.startswith(b"%PDF")


def test_move_date_returns_confirmation_pd_58213():
    resp = demo_invoices.demo_move_date(
        _request({"demo_session": "1"}), "INV-2047")
    html = _body(resp)
    assert "Confirmation PD-58213" in html
    assert "INV-2047 payment moved to 28 Nov 2026" in html
    assert "$27,615.50" in html
