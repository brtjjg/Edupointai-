"""Comprehensive Cluster & Course Report (the PDF emailed after payment)."""
import io
import secrets
from datetime import datetime
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import (BaseDocTemplate, Frame, PageTemplate, PageBreak,
                                Paragraph, Spacer, Table, TableStyle)

from data import P, SCHOLARSHIPS, W, BEST, MAX, get_subject_requirements

NAVY = HexColor("#172554")
MUTED = HexColor("#64748B")
TEXT = HexColor("#1F2937")
BORDER = HexColor("#DCE3EF")
HEAD_BG = HexColor("#F4F6FC")
STRIPE = HexColor("#F8FAFC")
GREEN = HexColor("#15803D")
ORANGE = HexColor("#B45309")
RED = HexColor("#B91C1C")
CLOSE_MARGIN = 2.0

PAGE_W, PAGE_H = A4
MARGIN = 51
WIDTH = PAGE_W - 2 * MARGIN


def _style(size=8, color=TEXT, bold=False, leading=None, **kw):
    return ParagraphStyle("s", fontName="Helvetica-Bold" if bold else "Helvetica",
                          fontSize=size, leading=leading or size * 1.3125,
                          textColor=color, **kw)


CELL = _style()
LABEL = _style(6.8, MUTED, True)
WHITE_LABEL = _style(6.8, colors.white, True)
H1 = _style(22, NAVY, True, 26)
H2 = _style(13, NAVY, True, 16, spaceAfter=5)
INTRO = _style(9, MUTED, leading=13, spaceAfter=10)


def _p(text, style=CELL):
    return Paragraph(escape(str(text)), style)


def _page_frame(canvas, doc):
    canvas.saveState()
    canvas.setFillColor(NAVY)
    canvas.rect(0, PAGE_H - 22.7, PAGE_W, 22.7, stroke=0, fill=1)
    canvas.setStrokeColor(BORDER)
    canvas.line(MARGIN, 45, PAGE_W - MARGIN, 45)
    canvas.setFillColor(MUTED)
    canvas.setFont("Helvetica", 7)
    canvas.drawString(MARGIN, 30, "EduPointAI  |  Your Education. Your Future.")
    canvas.drawRightString(PAGE_W - MARGIN, 30, f"Page {doc.page}")
    canvas.restoreState()


def _table(rows, widths, extra, **kw):
    table = Table(rows, colWidths=widths, **kw)
    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ] + extra))
    return table


def _course_table(courses, header_color):
    rows = [[_p(h, WHITE_LABEL) for h in
             ("COURSE", "UNIVERSITY", "CUTOFF", "GAP", "DUR", "KEY SUBJECTS REQUIRED")]]
    for c in courses:
        required, other, _note = get_subject_requirements(c["n"])
        subjects = ", ".join(required) + (f" \u2022 {other}" if other else "")
        rows.append([_p(c["n"]), _p(c["u"]), _p(f"{c['c']:.3f}"), _p(f"{c['gap']:+.2f}"),
                     _p(f"{c['y']}y"), _p(subjects)])
    return _table(rows, [124.8, 93.5, 36.8, 34.1, 28.3, 141.7], [
        ("BACKGROUND", (0, 0), (-1, 0), header_color),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, STRIPE]),
        ("GRID", (0, 0), (-1, -1), 0.3, BORDER),
        ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 2),
    ], repeatRows=1)


def match_courses(points):
    """Split every course into (qualified, close, not_yet), highest cutoff first."""
    qualified, close, not_yet = [], [], []
    for course in sorted(P, key=lambda c: c["c"], reverse=True):
        gap = round(points - course["c"], 3)
        item = {**course, "gap": gap}
        if gap >= 0:
            qualified.append(item)
        elif gap >= -CLOSE_MARGIN:
            close.append(item)
        else:
            not_yet.append(item)
    return qualified, close, not_yet


def generate_results_pdf(user, subject_grades, reference=None):
    """
    user           : dict with "name" and "email"
    subject_grades : list of (subject, grade), e.g. [("Mathematics", "A"), ...]
    reference      : optional report reference
    Returns a BytesIO positioned at the start.
    """
    rows = [(s, str(g).strip().upper()) for s, g in subject_grades]
    if len(rows) != 7 or any(g not in W for _, g in rows):
        raise ValueError("Exactly 7 subjects with valid KCSE grades are required")

    total = sum(W[g] for _, g in rows)
    points = round(total / BEST * MAX, 3)
    qualified, close, not_yet = match_courses(points)
    reference = reference or f"EP-{datetime.now().year}-{secrets.randbelow(900000) + 100000}"

    story = []

    # Cover
    banner = _table([[
        _p("EduPointAI", _style(17, colors.white, True)),
        _p("COMPREHENSIVE CLUSTER & COURSE REPORT", _style(8.5, colors.white)),
    ]], [215, WIDTH - 215], [
        ("BACKGROUND", (0, 0), (-1, -1), NAVY), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 12),
    ], rowHeights=[62])
    story += [banner, Spacer(1, 20),
              _p("Your cluster points & full course eligibility", H1), Spacer(1, 6),
              _p("Every course in our database, grouped by whether your cluster meets, is close to, "
                 "or is below the cutoff \u2014 with the specific subjects each course requires.", INTRO)]

    story.append(_table(
        [[_p(h, LABEL) for h in ("STUDENT", "EMAIL", "REPORT REFERENCE")],
         [_p(user.get("name") or "Student"), _p(user.get("email") or ""), _p(reference)]],
        [170, 170, WIDTH - 340],
        [("BACKGROUND", (0, 0), (-1, -1), HEAD_BG), ("GRID", (0, 0), (-1, -1), 0.5, BORDER),
         ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    story.append(Spacer(1, 12))

    big = _style(18, NAVY, True, 22)
    tints = ["#EAF3FF", "#E8F8EF", "#FEF6E0", "#FDEDED"]
    story.append(_table(
        [[_p(h, LABEL) for h in ("CLUSTER POINTS", "QUALIFIED", "CLOSE (\u00b12)", "NOT YET")],
         [_p(f"{points:.3f}", big), _p(len(qualified), big), _p(len(close), big), _p(len(not_yet), big)]],
        [WIDTH / 4] * 4,
        [("BACKGROUND", (i, 0), (i, -1), HexColor(t)) for i, t in enumerate(tints)] +
        [("GRID", (0, 0), (-1, -1), 0.6, BORDER), ("TOPPADDING", (0, 0), (-1, -1), 10),
         ("BOTTOMPADDING", (0, 0), (-1, -1), 10)]))
    story += [Spacer(1, 18), _p("01 Your KCSE Subject Breakdown", H2)]

    story.append(_table(
        [[_p(h, LABEL) for h in ("SUBJECT", "GRADE", "POINTS")]] +
        [[_p(s), _p(g), _p(W[g])] for s, g in rows],
        [312, 85, 85],
        [("BACKGROUND", (0, 0), (-1, 0), HEAD_BG), ("GRID", (0, 0), (-1, -1), 0.5, BORDER),
         ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    story += [Spacer(1, 6), Paragraph(
        f"<i>Formula:</i> (sum of best 7 subject points \u00f7 84) \u00d7 48 = "
        f"({total} \u00f7 84) \u00d7 48 = <b>{points:.3f}</b>", INTRO)]

    def section(title, intro, courses, color):
        story.extend([PageBreak(), _p(title, H2), _p(intro, INTRO)])
        story.append(_course_table(courses, color) if courses else _p("No courses in this group."))

    section("02 Top 10 Recommended Courses",
            "These are the highest-cutoff courses you currently qualify for. Your cluster "
            f"({points:.3f}) meets or exceeds their cutoffs \u2014 great choices to prioritise in KUCCPS.",
            qualified[:10], GREEN)
    section(f"03 All Courses You Qualify For ({len(qualified)})",
            "Your cluster meets or exceeds every cutoff listed below. These are safe / competitive choices.",
            qualified, GREEN)
    section(f"04 Close Matches \u2014 Within 2.0 Points ({len(close)})",
            "You are just below the cutoff. These may become reachable through a grade revision, "
            "diploma route, or inter-institution transfer later.",
            sorted(close, key=lambda c: c["c"], reverse=True), ORANGE)
    section(f"05 Not Yet Qualified ({len(not_yet)})",
            "Cutoff is more than 2.0 points above your cluster. Use these as a roadmap for upgrading "
            "grades, retaking, or entering via a diploma pathway.", not_yet, RED)

    story += [PageBreak(), _p("06 Scholarship Opportunities", H2), Spacer(1, 3)]
    story.append(_table(
        [[_p(h, LABEL) for h in ("SCHOLARSHIP", "AMOUNT", "LINK")]] +
        [[_p(s["name"]), _p(s["amount"]),
          Paragraph(f'<a href="{s["link"]}">{s["link"]}</a>', CELL)] for s in SCHOLARSHIPS],
        [184.3, 127.5, WIDTH - 311.8],
        [("BACKGROUND", (0, 0), (-1, 0), HexColor("#F1ECFB")), ("GRID", (0, 0), (-1, -1), 0.45, BORDER),
         ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    story += [Spacer(1, 10), Paragraph(
        "<i>Note:</i> Cutoff points change every year based on competition. Always verify subject "
        "requirements and cluster weighting on the official KUCCPS portal before submitting your "
        "application.", INTRO)]

    buffer = io.BytesIO()
    doc = BaseDocTemplate(buffer, pagesize=A4, title="EduPointAI Cluster & Course Report")
    frame = Frame(MARGIN, 52, WIDTH, PAGE_H - 52 - 48, 0, 0, 0, 0)
    doc.addPageTemplates([PageTemplate(id="p", frames=[frame], onPage=_page_frame)])
    doc.build(story)
    buffer.seek(0)
    return buffer
