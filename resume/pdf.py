"""Small helpers for reading back tailored resume PDFs.

Tailored resumes are rendered with your LaTeX template (resume/latex.py).
The old fpdf2 renderer (Calibri on A4, up to two pages) was removed on
2026-10-23; it did not look like your resumes and 55 of its 62 PDFs ran to
two pages.

The PDF Subject metadata is "jobhunt:<job id> <FORMAT_TAG>" (latex-v7.2 since
2026-10-30), so a file can never be mixed up with another vacancy's, and files
from the old renderer (Subject "jobhunt:<job id>"), from before one-line
bullets ("... latex-v7") or from before short pages were filled ("... latex-v7.1")
are recognised as out of date.
"""

from __future__ import annotations

from pathlib import Path


def _subject(path: Path) -> str:
    try:
        from pypdf import PdfReader

        return str((PdfReader(str(path)).metadata or {}).get("/Subject", "") or "")
    except Exception:  # noqa: BLE001
        return ""


def pdf_job_id(path: Path) -> str:
    subject = _subject(path)
    if "jobhunt:" not in subject:
        return ""
    rest = subject.split("jobhunt:", 1)[1].strip()
    return rest.split()[0] if rest else ""


def is_current_format(path: Path) -> bool:
    """True when the PDF was made from the approved LaTeX template."""
    from resume.latex import FORMAT_TAG

    return Path(path).exists() and _subject(Path(path)).endswith(FORMAT_TAG)
