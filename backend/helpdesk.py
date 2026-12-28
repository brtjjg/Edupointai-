"""Help desk: record requests and payments, then email report + invoice/receipt together."""
import base64, secrets
from datetime import datetime, timedelta, timezone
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

def email_layout(heading, body):
    return f"""<div style="max-width:560px;margin:auto;font-family:Arial,sans-serif;color:#1F2937;border:1px solid #DCE3EF;border-radius:12px;overflow:hidden">
<div style="background:#172554;color:#ffffff;padding:20px;text-align:center"><h2 style="margin:0">EduPoint AI</h2><small>STUDENT SUPPORT SERVICES</small></div>
<div style="padding:24px;line-height:1.5"><h3 style="margin-top:0;color:#172554">{heading}</h3>{body}
<p>Thank you for choosing EduPoint AI.</p><p><b>EduPoint AI Help Desk Team</b><br>Your Education. Your Future.</p></div>
<div style="background:#F4F6FC;color:#64748B;padding:14px;text-align:center;font-size:12px">EduPoint AI v11.0<br>Student Support &bull; Academic Guidance &bull; Customer Care<br>&copy; 2026 EduPoint AI</div></div>"""

def send_confirmation(name, email, ref):
    """Sent when a student submits. Never carries attachments."""
    submitted = datetime.now(timezone(timedelta(hours=3))).strftime("%d %b %Y, %H:%M EAT")
    body = f"""<p>Dear {escape(name)},</p>
<p>Thank you for contacting EduPoint AI. We have received your request for assistance and it has been registered in our Help Desk system.</p>
<div style="background:#EAF3FF;padding:14px;border-radius:8px"><b>YOUR REQUEST DETAILS</b><br>Reference ID: <b>{ref}</b><br>Date submitted: {submitted}<br>Status: Submitted</div>
<p><b>What happens next?</b></p><ul><li>Our Help Desk team receives your request.</li><li>Your request is reviewed and processed.</li><li>You receive an email when assistance is completed.</li></ul>
<p><b>Expected processing time: under 3 hours</b><br>This is the target turnaround, subject to request complexity and any additional information needed.</p>
<p><b>Your final documents</b><br>Once your request is completed, you will receive two PDF attachments:</p><ul><li>Completed Student Report.pdf</li><li>Invoice &amp; Receipt.pdf</li></ul>"""
    return _send_email(email, name, f"We've received your request ({ref})", email_layout("We've received your request!", body))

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
    with connect() as conn, conn.transaction():
        # The lock makes two taps at the same moment wait for each other, so only one is saved and emailed
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (u["email"],))
        if conn.execute("SELECT 1 FROM help_requests WHERE email=%s AND sent_at IS NULL LIMIT 1", (u["email"],)).fetchone():
            return jsonify(ok=False, error="Please try again later. Your submission is under review."), 409
        row = conn.execute("""INSERT INTO help_requests(ref,name,email,service,amount,details)
                              VALUES(%s,%s,%s,'KCSE Grades Help',100,%s) RETURNING ref""",
                           ("EPAI-" + secrets.token_hex(4).upper(), u["name"], u["email"], details)).fetchone()
    # The request is saved either way; a mail problem must not make the student think it failed
    emailed = send_confirmation(u["name"], u["email"], row["ref"])
    return jsonify(ok=True, ref=row["ref"], emailed=bool(emailed))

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

@helpdesk.get("/ledger")
@admin_required
def ledger():
    """Every payment, paid or still owed, for financial reports."""
    with connect() as conn:
        online = conn.execute("""SELECT p.transaction_id AS ref, p.amount, p.status, p.network, p.plan, p.created_at, u.name
            FROM payments p LEFT JOIN users u ON u.id = p.user_id
            WHERE p.status IN ('paid','completed','pending')""").fetchall()
        desk = conn.execute("SELECT * FROM help_requests").fetchall()
    rows = [dict(id=r["ref"], invoice=r["ref"], customer=r["name"] or "", service=r["plan"], method=r["network"],
                 amount=float(r["amount"]), paid=r["status"] != "pending", date=r["created_at"].isoformat()) for r in online]
    rows += [dict(id=r["payment_ref"] or r["ref"], invoice=r["ref"], customer=r["name"], service=r["service"], method=r["method"] or "",
                  amount=float(r["amount"]), paid=bool(r["paid_at"]), date=(r["paid_at"] or r["created_at"]).isoformat()) for r in desk]
    return jsonify(ok=True, rows=rows)

@helpdesk.post("/<int:rid>/delete")
@admin_required
def delete(rid):
    with connect() as conn:
        row = conn.execute("DELETE FROM help_requests WHERE id=%s AND paid_at IS NULL RETURNING id", (rid,)).fetchone()
    return jsonify(ok=True) if row else bad("Only unpaid requests can be deleted.", 409)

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

GRADES = ("A", "A-", "B+", "B", "B-", "C+", "C", "C-", "D+", "D", "D-", "E")

def grade_pairs(r, typed):
    """Grades typed by staff, else sent with the request, else the student's last calculation."""
    text = typed
    if not text and r["details"]:
        text = r["details"].split(" Note: ")[0].rstrip(".").rsplit(". ", 1)[1]
    if text:
        pairs = [p.strip().rsplit(" ", 1) for p in text.split(",") if p.strip()]
    else:
        with connect() as conn:
            rows = conn.execute("""SELECT s.subject, s.grade FROM calculation_subjects s WHERE s.history_id =
                (SELECT h.id FROM calculation_history h JOIN users u ON u.id = h.user_id
                 WHERE u.email=%s ORDER BY h.id DESC LIMIT 1)""", (r["email"],)).fetchall()
        pairs = [[x["subject"], x["grade"]] for x in rows]
    if len(pairs) != 7 or any(len(p) != 2 or p[1].upper() not in GRADES for p in pairs):
        return None
    return [(p[0].strip()[:40], p[1].upper()) for p in pairs]

def build_report(r, pairs):
    from app import process_calculation, generate_report_pdf, SCHOLARSHIPS  # imported late to avoid a loop
    from report_pdf import generate_results_pdf
    with connect() as conn:
        u = conn.execute("SELECT * FROM users WHERE email=%s", (r["email"],)).fetchone()
    if not u:  # no account, so nothing to save the calculation to
        return generate_results_pdf({"name": escape(r["name"]), "email": escape(r["email"])}, pairs, r["ref"]).getvalue()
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
    resend = bool((request.get_json(silent=True) or {}).get("resend"))
    # Claim the request first so a double tap cannot send twice
    with connect() as conn:
        r = conn.execute("""UPDATE help_requests SET sent_at=now()
                            WHERE id=%s AND paid_at IS NOT NULL AND (sent_at IS NULL OR %s) RETURNING *""", (rid, resend)).fetchone()
    if not r:
        return bad("Record the payment first, or this was already sent.", 409)
    ok = False
    try:
        if not report:
            typed = str((request.get_json(silent=True) or {}).get("grades", "")).strip()[:500]
            pairs = grade_pairs(r, typed)
            if not pairs:
                return bad("No grades found. Enter all 7 subjects with grades.")
            report = build_report(r, pairs)
        receipt = generate_invoice_pdf(
            {"name": escape(r["name"]), "email": escape(r["email"]), "id": r["ref"]},
            {"transaction_id": r["ref"], "amount": float(r["amount"]), "status": "paid", "created_at": r["paid_at"],
             "method": r["method"], "payment_ref": escape(r["payment_ref"] or ""), "service": r["service"]})
        files = [("Completed Student Report.pdf", report), ("Invoice & Receipt.pdf", receipt.getvalue())]
        ok = _send_email(r["email"], r["name"], f"Your request {r['ref']} is complete",
                         email_layout("Your request is complete",
                             f"<p>Dear {escape(r['name'])},</p><p>Your {r['service']} request <b>{r['ref']}</b> is complete. Your report and invoice and receipt are attached as two PDF files.</p>"),
                         [{"name": n, "content": base64.b64encode(b).decode()} for n, b in files])
    finally:
        if not ok and not resend:
            with connect() as conn:
                conn.execute("UPDATE help_requests SET sent_at=NULL WHERE id=%s", (rid,))
    return jsonify(ok=True) if ok else bad("Email was not sent. Check the Brevo settings and try again.", 502)
