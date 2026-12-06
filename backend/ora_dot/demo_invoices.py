"""Demo invoice portal — the browser agent's first practice site.

A tiny billing portal Dot serves itself on loopback
(``/demo/invoices``), modelled on the reel: a login, an unpaid-invoice
list, an invoice PDF download, and a payment-date move. Nothing here
is real: no money, no real site, no real credentials. The login
password is the published demo password ``demo`` — it is demo data,
not a secret, and the pages say so.

Only the browser-use driver may open loopback URLs, and only this
exact base URL (see ``browser_use_driver._check_url``). The
Playwright worker keeps its public-URLs-only rule.
"""

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

DEMO_PASSWORD = "demo"
DEMO_EMAIL = "demo@harborline.example"

# The reel's numbers: 3 unpaid invoices, $27,615.50 in total.
INVOICES = [
    {"id": "INV-2047", "issued": "29 Oct 2026", "due": "25 Nov 2026",
     "amount": 12400.00, "status": "Unpaid"},
    {"id": "INV-2049", "issued": "02 Nov 2026", "due": "02 Dec 2026",
     "amount": 8215.50, "status": "Unpaid"},
    {"id": "INV-2050", "issued": "05 Nov 2026", "due": "09 Dec 2026",
     "amount": 7000.00, "status": "Unpaid"},
]

TOTAL = sum(i["amount"] for i in INVOICES)

router = APIRouter()

_BANNER = ("<p><strong>DEMO — no real money, no real site.</strong> "
            "Practice portal for the Dot browser agent. "
            "Login: demo@harborline.example / password <code>demo</code>.</p>")


def _page(title: str, body: str) -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{title}</title></head><body>{_BANNER}{body}</body></html>")


def _logged_in(request: Request) -> bool:
    return request.cookies.get("demo_session") == "1"


@router.get("/demo/invoices")
def demo_login_page():
    return _page(
        "Sign in - Ashgrove Billing (Demo)",
        "<h1>Sign in to your billing account</h1>"
        "<p>View invoices, statements and payments.</p>"
        "<form method='post' action='/demo/invoices/login'>"
        "<label>Work email <input type='email' id='email' name='email'></label><br>"
        "<label>Password <input type='password' id='password' name='password'></label><br>"
        "<button type='submit' id='sign-in'>Sign in</button>"
        "</form>")


@router.post("/demo/invoices/login")
def demo_login(email: str = Form(""), password: str = Form("")):
    if email.strip() == DEMO_EMAIL and password == DEMO_PASSWORD:
        resp = RedirectResponse("/demo/invoices/list", status_code=303)
        resp.set_cookie("demo_session", "1", httponly=True, samesite="lax")
        return resp
    return _page(
        "Sign in - Ashgrove Billing (Demo)",
        "<h1>Sign in to your billing account</h1>"
        "<p>Wrong email or password. The demo login is "
        "demo@harborline.example / demo.</p>"
        "<p><a href='/demo/invoices'>Try again</a></p>")


@router.get("/demo/invoices/list")
def demo_list(request: Request):
    if not _logged_in(request):
        return RedirectResponse("/demo/invoices", status_code=303)
    rows = "".join(
        "<tr><td>{id}</td><td>{issued}</td><td>{due}</td>"
        "<td>${amount:,.2f}</td><td>{status}</td>"
        "<td><a id='download-{id}' href='/demo/invoices/{id}.pdf'>Download PDF</a></td>"
        "<td><form method='post' action='/demo/invoices/move-date'>"
        "<input type='hidden' name='invoice' value='{id}'>"
        "<button type='submit' id='move-{id}'>Move payment to 28 Nov 2026</button>"
        "</form></td></tr>".format(**inv)
        for inv in INVOICES)
    return _page(
        "Invoices - Ashgrove Billing (Demo)",
        "<h1>Invoices</h1>"
        f"<p>3 unpaid invoices, ${TOTAL:,.2f} in total. Showing 3 of 3.</p>"
        "<table><tr><th>Invoice</th><th>Issued</th><th>Due</th>"
        "<th>Amount</th><th>Status</th><th></th><th></th></tr>"
        f"{rows}</table>")


def _invoice_pdf(invoice_id: str) -> bytes:
    """A minimal valid PDF for one invoice, built by hand — no
    dependency. The text is plain and extractable."""
    inv = next(i for i in INVOICES if i["id"] == invoice_id)
    lines = [
        "Ashgrove Supply Co.",
        f"Invoice {inv['id']}",
        f"Issued {inv['issued']}",
        f"Due {inv['due']}",
        "Billed to Harbor Line Foods",
        f"Amount due ${inv['amount']:,.2f}",
        "Status Unpaid",
        "DEMO - no real money",
    ]
    text = "".join(
        f"BT /F1 14 Tf 72 {720 - 40 * n} Td ({line}) Tj ET\n"
        for n, line in enumerate(lines))
    stream = text.encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n"
        + stream + b"\nendstream",
    ]
    out = [b"%PDF-1.4\n"]
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(sum(len(x) for x in out))
        out.append(f"{i} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref_pos = sum(len(x) for x in out)
    xref = [f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()]
    for off in offsets:
        xref.append(f"{off:010d} 00000 n \n".encode())
    out.extend(xref)
    out.append(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n".encode())
    return b"".join(out)


@router.get("/demo/invoices/{invoice_id}.pdf")
def demo_pdf(request: Request, invoice_id: str):
    if not _logged_in(request):
        return RedirectResponse("/demo/invoices", status_code=303)
    if invoice_id not in {i["id"] for i in INVOICES}:
        return _page("Not found", "<p>No such invoice.</p>")
    return Response(
        content=_invoice_pdf(invoice_id),
        media_type="application/pdf",
        headers={"Content-Disposition":
                 f'attachment; filename="{invoice_id}.pdf"'})


@router.post("/demo/invoices/move-date")
def demo_move_date(request: Request, invoice: str = Form("")):
    if not _logged_in(request):
        return RedirectResponse("/demo/invoices", status_code=303)
    if invoice != "INV-2047":
        return _page("Not found", "<p>Only INV-2047 can be moved in the demo.</p>")
    return _page(
        "Done - Ashgrove Billing (Demo)",
        "<h1>Done — summary</h1>"
        "<p>3 unpaid invoices, $27,615.50 in total.</p>"
        "<p>INV-2047.pdf saved to Downloads.</p>"
        "<p>INV-2047 payment moved to 28 Nov 2026.</p>"
        "<p>Confirmation PD-58213.</p>")
