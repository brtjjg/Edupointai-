"""Help desk: record requests and payments, then email report + invoice/receipt together."""
import base64, secrets
from html import escape
from flask import Blueprint, request, jsonify
from auth import admin_required, login_required, current_user
from db import connect
from services.invoices import generate_invoice_pdf
from services.notifications import _send_email

helpdesk = Blueprint("helpdesk", __name__, url_prefix="/api/admin/help")
METHODS = ("Cash", "Bank transfer", "PayPal", "Pesapal", "Other")

with connect() as conn:
    conn.execute("""CREATE TABLE IF NOT EXISTS help_requests(
        id SERIAL PRIMARY KEY, ref TEXT UNIQUE NOT NULL, name TEXT NOT NULL, email TEXT NOT NULL,
        service TEXT NOT NULL, amount NUMERIC(10,2) NOT NULL, method TEXT, payment_ref TEXT,
        recorded_by TEXT, paid_at TIMESTAMPTZ, sent_at TIMESTAMPTZ, created_at TIMESTAMPTZ DEFAULT now())""")
    conn.execute("ALTER TABLE help_requests ADD COLUMN IF NOT EXISTS details TEXT")

student_help = Blueprint("student_help", __name__)

@student_help.post("/api/help")
@login_required
def ask():
    d, u = request.get_json(silent=True) or {}, current_user()
    year, index, note = (str(d.get(k, "")).strip()[:n] for k, n in (("year", 4), ("index", 30), ("note", 500)))
    subjects = d.get("subjects")
    if not (year.isdigit() and len(year) == 4) or not isinstance(subjects, list) or len(subjects) != 7:
        return jsonify(ok=False, error="Enter your KCSE year and all 7 subjects."), 400
    grades = ", ".join(f"{str(s.get('subject'))[:40]} {str(s.get('grade'))[:2]}" for s in subjects if isinstance(s, dict))
    details = f"KCSE {year}. Index: {index or 'not given'}. {grades}. Note: {note or 'none'}"
    with connect() as conn:
        # One open request per student: sending again updates it
        row = conn.execute("""UPDATE help_requests SET details=%s WHERE email=%s AND paid_at IS NULL
                              AND service='KCSE Grades Help' RETURNING ref""", (details, u["email"])).fetchone()
        if not row:
            row = conn.execute("""INSERT INTO help_requests(ref,name,email,service,amount,details)
                                  VALUES(%s,%s,%s,'KCSE Grades Help',100,%s) RETURNING ref""",
                               ("EPAI-" + secrets.token_hex(4).upper(), u["name"], u["email"], details)).fetchone()
    return jsonify(ok=True, ref=row["ref"])

def bad(msg, code=400):
    return jsonify(ok=False, error=msg), code

@helpdesk.get("")
@admin_required
def listing():
    with connect() as conn:
        rows = conn.execute("SELECT * FROM help_requests ORDER BY id DESC LIMIT 100").fetchall()
    return jsonify(ok=True, requests=[{**dict(r), "amount": float(r["amount"])} for r in rows])

@helpdesk.post("")
@admin_required
def create():
    d = request.get_json(silent=True) or {}
    name, email, service = (str(d.get(k, "")).strip()[:120] for k in ("name", "email", "service"))
    try:
        amount = float(d.get("amount"))
    except (TypeError, ValueError):
        return bad("Enter an amount.")
    if not name or "@" not in email or service not in ("KCSE Grades Help", "General Help") or not 0 < amount < 1000000:
        return bad("Check the name, email, service and amount.")
    with connect() as conn:
        conn.execute("INSERT INTO help_requests(ref,name,email,service,amount) VALUES(%s,%s,%s,%s,%s)",
                     ("EPAI-" + secrets.token_hex(4).upper(), name, email, service, amount))
    return jsonify(ok=True)

@helpdesk.post("/<int:rid>/pay")
@admin_required
def pay(rid):
    d = request.get_json(silent=True) or {}
    method, ref = d.get("method"), str(d.get("reference", "")).strip()[:80]
    if method not in METHODS or (method != "Cash" and not ref):
        return bad("Choose a method. A transaction reference is required unless it is cash.")
    try:
        amount = float(d["amount"]) if d.get("amount") else None
    except (TypeError, ValueError):
        return bad("Enter a valid amount.")
    if amount is not None and not 0 < amount < 1000000:
        return bad("Enter a valid amount.")
    with connect() as conn:
        row = conn.execute("""UPDATE help_requests SET amount=COALESCE(%s, amount), method=%s, payment_ref=%s, recorded_by=%s, paid_at=now()
                              WHERE id=%s AND paid_at IS NULL RETURNING id""",
                           (amount, method, ref, request.headers.get("X-Staff-Email", "admin"), rid)).fetchone()
    return jsonify(ok=True) if row else bad("Already paid or not found.", 409)

@helpdesk.post("/<int:rid>/request")
@admin_required
def request_payment(rid):
    message = str((request.get_json(silent=True) or {}).get("message", "")).strip()[:600]
    if not message:
        return bad("Write how the student should pay.")
    with connect() as conn:
        r = conn.execute("SELECT * FROM help_requests WHERE id=%s AND paid_at IS NULL", (rid,)).fetchone()
    if not r:
        return bad("Already paid or not found.", 409)
    invoice = generate_invoice_pdf(
        {"name": escape(r["name"]), "email": escape(r["email"]), "id": r["ref"]},
        {"transaction_id": r["ref"], "amount": float(r["amount"]), "status": "pending",
         "created_at": r["created_at"], "service": r["service"]})
    ok = _send_email(r["email"], r["name"], f"EduPointAI invoice {r['ref']}: KES {float(r['amount']):,.0f}",
                     f"<p>Hello {escape(r['name'])},</p><p>{escape(message)}</p><p>Your invoice is attached.</p>",
                     [{"name": "EduPointAI_Invoice.pdf", "content": base64.b64encode(invoice.getvalue()).decode()}])
    return jsonify(ok=True) if ok else bad("Email was not sent. Check the Brevo settings.", 502)

def build_report(r):
    """Same report online payers get, built from the grades the student sent."""
    from app import process_calculation, generate_report_pdf, SCHOLARSHIPS  # imported late to avoid a loop
    with connect() as conn:
        u = conn.execute("SELECT * FROM users WHERE email=%s", (r["email"],)).fetchone()
    head = r["details"].split(" Note: ")[0].rstrip(".")
    pairs = [p.rsplit(" ", 1) for p in head.rsplit(". ", 1)[1].split(", ")]
    subjects = {str(i): p[0] for i, p in enumerate(pairs)}
    grades = {str(i): p[1] for i, p in enumerate(pairs)}
    calc = process_calculation(u, subjects, grades)
    return generate_report_pdf(u["name"], u["email"], calc["cluster_points"], calc["results"],
                               subjects, grades, SCHOLARSHIPS).getvalue()

@helpdesk.post("/<int:rid>/send")
@admin_required
def send(rid):
    try:
        report = base64.b64decode((request.get_json(silent=True) or {}).get("report", ""), validate=True)
    except ValueError:
        return bad("The report could not be read.")
    if report and (not report.startswith(b"%PDF") or len(report) > 5_000_000):
        return bad("Upload a PDF report under 5 MB.")
    # Claim the request first so a double tap cannot send twice
    with connect() as conn:
        r = conn.execute("""UPDATE help_requests SET sent_at=now()
                            WHERE id=%s AND paid_at IS NOT NULL AND sent_at IS NULL RETURNING *""", (rid,)).fetchone()
    if not r:
        return bad("Record the payment first, or this was already sent.", 409)
    ok = False
    try:
        if not report:
            if not r["details"]:
                return bad("No grades on this request. Choose a report PDF.")
            report = build_report(r)
        receipt = generate_invoice_pdf(
            {"name": escape(r["name"]), "email": escape(r["email"]), "id": r["ref"]},
            {"transaction_id": r["ref"], "amount": float(r["amount"]), "status": "paid", "created_at": r["paid_at"],
             "method": r["method"], "payment_ref": escape(r["payment_ref"] or ""), "service": r["service"]})
        files = [("EduPointAI_Student_Report.pdf", report), ("EduPointAI_Invoice_Receipt.pdf", receipt.getvalue())]
        ok = _send_email(r["email"], r["name"], "Your EduPointAI report and receipt",
                         f"<p>Hello {escape(r['name'])},</p><p>Your {r['service']} report and payment receipt are attached.</p>",
                         [{"name": n, "content": base64.b64encode(b).decode()} for n, b in files])
    finally:
        if not ok:
            with connect() as conn:
                conn.execute("UPDATE help_requests SET sent_at=NULL WHERE id=%s", (rid,))
    return jsonify(ok=True) if ok else bad("Email was not sent. Check the Brevo settings and try again.", 502)
