"""Excel export with working hyperlinks.

jobs.csv already carries the full URL in the job_url column, but Excel treats
a URL imported from a CSV as plain text, so you would have to copy and paste
every one. This writes a real .xlsx where the company name is a clickable
link to the posting and the contact is a mailto link.

Also does the things you would otherwise do by hand every time: freeze the
header, turn on filters, set sensible column widths, colour the decision
column, and sort best first. The description is dropped because it is
thousands of characters and makes the sheet unusable; it stays in the CSV.
"""

from __future__ import annotations

from pathlib import Path

from core.models import Job

# (header, attribute, width)
COLUMNS = [
    ("Score", "score", 7),
    ("Decision", "decision", 13),
    ("Company", "company", 24),
    ("Role", "role", 40),
    ("Location", "location", 22),
    ("Pay (as posted)", "pay", 18),
    ("Experience asked", "experience", 14),
    ("Posted", "posted_at", 12),
    ("Source", "source", 15),
    ("Contact", "contact_email", 26),
    ("Named person", "contact_name", 18),
    ("Resume", "resume_variant", 10),
    ("Status", "status", 11),
    ("Why it scored this way", "reason", 60),
    ("Matched skills", "matched_skills", 32),
    ("Notes", "notes", 34),
    ("Link", "job_url", 46),
    ("id", "job_id", 12),
]

DECISION_FILL = {
    "APPLY": "C6EFCE",        # green
    "APPLY_LATER": "FFEB9C",  # amber
    "WATCH": "DDEBF7",        # pale blue
    "SKIP": "F2F2F2",         # grey
}
DECISION_FONT = {
    "APPLY": "006100",
    "APPLY_LATER": "9C6500",
    "WATCH": "1F4E79",
    "SKIP": "808080",
}


def export(jobs: dict[str, Job], path: Path, include_skipped: bool = False) -> Path:
    """Write an .xlsx. Raises ImportError if openpyxl is missing, which the
    CLI turns into a readable install hint."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    rows = [
        j for j in jobs.values()
        if include_skipped or j.decision != "SKIP"
    ]
    rows.sort(key=lambda j: (-j.score, j.company.lower()))

    wb = Workbook()
    ws = wb.active
    ws.title = "Jobs"

    header_fill = PatternFill("solid", fgColor="1F3864")
    header_font = Font(bold=True, color="FFFFFF")
    link_font = Font(color="0563C1", underline="single")

    for col, (title, _attr, width) in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=1, column=col, value=title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(vertical="center")
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.row_dimensions[1].height = 22

    for r, job in enumerate(rows, start=2):
        for c, (_title, attr, _w) in enumerate(COLUMNS, start=1):
            value = getattr(job, attr, "")
            cell = ws.cell(row=r, column=c)

            if attr == "company" and job.job_url:
                # The company name itself opens the posting. One click.
                cell.value = value or "(open posting)"
                cell.hyperlink = job.job_url
                cell.font = link_font

            elif attr == "job_url" and value:
                cell.value = "open"
                cell.hyperlink = value
                cell.font = link_font

            elif attr == "contact_email" and value:
                subject = f"{job.role} at {job.company}".replace(" ", "%20")
                cell.value = value
                cell.hyperlink = f"mailto:{value}?subject={subject}"
                cell.font = link_font

            elif attr == "posted_at" and value:
                cell.value = str(value)[:10]

            else:
                cell.value = value

            cell.alignment = Alignment(vertical="top", wrap_text=attr in {"reason", "notes"})

            if attr == "decision":
                key = str(value)
                if key in DECISION_FILL:
                    cell.fill = PatternFill("solid", fgColor=DECISION_FILL[key])
                    cell.font = Font(bold=True, color=DECISION_FONT[key])

    last_col = get_column_letter(len(COLUMNS))
    last_row = max(2, len(rows) + 1)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{last_col}{last_row}"

    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path
