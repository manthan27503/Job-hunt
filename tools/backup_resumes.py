"""tools/backup_resumes.py - Verify, compile missing direct-ATS PDFs, and back up all resumes
needed for REPORT-latest.html (jobhunt dashboard) and zero-login browser auto-apply.

Creates: c:\\Users\\asus\\jobhunt\\backups\\resumes-jobhunt-backup\\
  - base-resumes/             (all PDFs from resumes/ and resumes/reference/)
  - tailored-resumes/         (all PDFs linked in REPORT-latest.html & queued data/jobs.csv + tex/records)
  - direct-no-login-resumes/  (dedicated PDFs for Greenhouse, Lever, Ashby, Workable, etc.)
  - REPORT-latest.html        (portable dashboard copy)
  - direct_no_login_jobs.json (exact index of zero-login jobs & assigned PDFs)
  - MANIFEST.json             (verification & byte counts)
"""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path
from urllib.parse import urlparse

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))

from applying.forms import APPLIED, ApplicationLog, form_url, site_of
from config import load_settings
from core.clock import ist_stamp
from core.engine import Engine
from core.models import Decision, Verification
from core.report import validated_resume

DIRECT_NO_LOGIN_HOSTS = (
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
    "smartrecruiters.com",
    "workable.com",
    "bamboohr.com",
    "applytojob.com",
    "teamtailor.com",
    "breezy.hr",
    "recruitee.com",
    "freshteam.com",
    "keka.com",
    "zohorecruit",
    "pinpointhq.com",
    "dover.com",
    "jobvite.com",
    "ats.rippling.com",
    "jobs.gem.com",
)


def is_direct_no_login_url(url: str) -> bool:
    u = (url or "").strip().lower()
    if not u.startswith("http"):
        return False
    if site_of(u) in ("greenhouse", "lever", "ashby", "smartrecruiters"):
        return True
    host = urlparse(u).netloc.lower()
    return any(d in host for d in DIRECT_NO_LOGIN_HOSTS)


def _copy_if_newer(src: Path, dst: Path) -> bool:
    if not src.exists() or not src.is_file():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() and dst.stat().st_size == src.stat().st_size and dst.stat().st_mtime >= src.stat().st_mtime:
        return False
    shutil.copy2(src, dst)
    return True


def _build_missing_tailored(engine: Engine, s, job, jobs: dict) -> str:
    from resume.picker import pick as pick_resume
    from resume.tailor import tailor, write as write_resume

    if engine.bank is None:
        return ""
    rec = pick_resume(job, engine.bank, s.resume_dir)
    lib = engine.content_library()
    llm = engine.llm if (lib is not None and hasattr(engine, "llm") and engine.llm.available()) else None
    doc = tailor(job, engine.bank, rec, library=lib, llm=llm)
    path = write_resume(job, doc, s.tailored_dir, rec=rec, bank=engine.bank)
    job.tailored_resume = str(path)
    job.resume_variant, job.resume_file = rec.variant, rec.file
    job.touch()
    engine.csv.save(jobs)
    return str(Path(path).resolve()) if validated_resume(job) else str(path)


def run_backup(build_missing_direct: bool = True) -> dict:
    s = load_settings()
    engine = Engine(s)
    jobs = engine.all_jobs()
    latest = ApplicationLog(s.data_dir / "applications.jsonl").latest()

    backup_root = WORKSPACE_ROOT / "backups" / "resumes-jobhunt-backup"
    base_dir = backup_root / "base-resumes"
    tailored_dir = backup_root / "tailored-resumes"
    tex_dir = tailored_dir / "tex"
    rec_dir = tailored_dir / "records"
    direct_dir = backup_root / "direct-no-login-resumes"
    for d in (base_dir, tailored_dir, tex_dir, rec_dir, direct_dir):
        d.mkdir(parents=True, exist_ok=True)

    # 1. Back up all base resumes + reference resumes
    base_copied = []
    if s.resume_dir.exists():
        for pdf in sorted(s.resume_dir.rglob("*.pdf")):
            rel = pdf.relative_to(s.resume_dir)
            _copy_if_newer(pdf, base_dir / rel)
            base_copied.append(str(rel))

    # 2. Identify active queued jobs + direct no-login ATS jobs
    queued = [
        j for j in jobs.values()
        if not j.acted
        and j.decision in (Decision.APPLY.value, Decision.APPLY_LATER.value)
        and j.verification not in (Verification.CLOSED.value, Verification.EXPIRED.value)
        and not (j.job_id in latest and latest[j.job_id].get("result") == APPLIED)
        and (j.job_url or "").startswith("http")
    ]
    direct_jobs = [j for j in queued if is_direct_no_login_url(j.job_url)]

    built_now = []
    build_errors = []
    if build_missing_direct:
        for j in direct_jobs:
            if not validated_resume(j):
                try:
                    built_path = _build_missing_tailored(engine, s, j, jobs)
                    if built_path:
                        built_now.append({"job_id": j.job_id, "company": j.company, "role": j.role, "pdf": Path(built_path).name})
                except Exception as exc:
                    build_errors.append({"job_id": j.job_id, "company": j.company, "role": j.role, "error": str(exc)})

    # 3. Collect ALL PDFs referenced by REPORT-latest.html AND queued jobs
    report_html = s.draft_dir / "REPORT-latest.html"
    required_pdfs: set[Path] = set()
    if report_html.exists():
        html_txt = report_html.read_text(encoding="utf-8")
        for match in re.findall(r"file:///([^\s'\"<>]+?\.pdf)", html_txt, re.I):
            p = Path(match)
            if p.exists():
                required_pdfs.add(p.resolve())
        _copy_if_newer(report_html, backup_root / "REPORT-latest.html")

    if (s.tailored_dir).exists():
        for pdf_file in s.tailored_dir.glob("*.pdf"):
            required_pdfs.add(pdf_file.resolve())
        for j in queued:
            if j.tailored_resume and Path(j.tailored_resume).exists():
                required_pdfs.add(Path(j.tailored_resume).resolve())

    # Copy all required tailored PDFs + their companion .tex & .json records
    src_tex_root = s.tailored_dir / "tex"
    src_rec_root = s.tailored_dir / "records"
    for pdf_path in sorted(required_pdfs):
        _copy_if_newer(pdf_path, tailored_dir / pdf_path.name)
        stem = pdf_path.stem
        tex_file = src_tex_root / f"{stem}.tex"
        rec_file = src_rec_root / f"{stem}.json"
        if tex_file.exists():
            _copy_if_newer(tex_file, tex_dir / tex_file.name)
        if rec_file.exists():
            _copy_if_newer(rec_file, rec_dir / rec_file.name)

    # 4. Copy dedicated resume PDFs for every direct no-login ATS job
    default_resume = s.resume_dir / "Manthanraj_resume-latest.pdf"
    direct_index = []
    for j in sorted(direct_jobs, key=lambda x: (-x.score, x.company.lower())):
        chosen_src = None
        if j.tailored_resume and Path(j.tailored_resume).exists():
            chosen_src = Path(j.tailored_resume)
        elif j.resume_file and (s.resume_dir / j.resume_file).exists():
            chosen_src = s.resume_dir / j.resume_file
        elif default_resume.exists():
            chosen_src = default_resume

        if chosen_src:
            _copy_if_newer(chosen_src, direct_dir / chosen_src.name)

        site = site_of(j.job_url) or urlparse(j.job_url).netloc.lower()
        direct_index.append({
            "job_id": j.job_id,
            "company": j.company,
            "role": j.role,
            "score": j.score,
            "verification": j.verification,
            "ats": site,
            "job_url": j.job_url,
            "form_url": form_url(j.job_url, site_of(j.job_url)),
            "resume_filename": chosen_src.name if chosen_src else "",
            "tailored": bool(j.tailored_resume and Path(j.tailored_resume).exists()),
            "backup_pdf": str((direct_dir / chosen_src.name)) if chosen_src else "",
        })

    (backup_root / "direct_no_login_jobs.json").write_text(
        json.dumps(direct_index, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    manifest = {
        "created_at": ist_stamp(),
        "backup_root": str(backup_root),
        "base_resumes_count": len(base_copied),
        "base_resumes": base_copied,
        "tailored_pdfs_backed_up": len(list(tailored_dir.glob("*.pdf"))),
        "direct_no_login_jobs_count": len(direct_jobs),
        "direct_no_login_pdfs_backed_up": len(list(direct_dir.glob("*.pdf"))),
        "missing_direct_built_now": built_now,
        "build_errors": build_errors,
        "report_html_backed_up": (backup_root / "REPORT-latest.html").exists(),
    }
    (backup_root / "MANIFEST.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    return manifest


if __name__ == "__main__":
    info = run_backup(build_missing_direct=True)
    print(json.dumps(info, indent=2, ensure_ascii=False))
