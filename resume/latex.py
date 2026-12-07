"""Render a tailored resume with your own LaTeX template, and check the PDF.

The template in resume/latex/ is your Overleaf resume (approved 2026-10-23):
main.tex and custom-commands.tex are used unchanged, src/heading.tex and
src/education.tex are copied as they are, and only the content files
(summary, experience, projects, skills, certifications, achievements) are
written per job, using exactly the macros and spacing of your v7 files.

Compiled with Tectonic (tools/tectonic/tectonic.exe), a self-contained LaTeX
engine. Nothing is styled after the fact: fonts, sizes, margins and spacing
all come from your preamble.

check() reads the finished PDF back and reports every problem:
  * page count must be exactly 1
  * no line runs into the right margin (overfull boxes in the LaTeX log)
  * no missing characters and only the template's fonts (Lato, Font
    Awesome, the bullet symbol and the GROUP BY code font)
  * the text is selectable and contains your name and every claim placed on
    the page, so nothing was cut off
  * nothing sits below the bottom margin, no section heading is stranded at
    the foot of the page, and lines do not overlap
  * the job id in the PDF metadata matches the job
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_DIR = Path(__file__).resolve().parent / "latex"
# v7.1 (2026-10-28): same template, one-line bullets. v7.2 (2026-10-30): a
# short page is filled with held-back content. v7.3 (2026-10-31): bold job
# title with a small gap below it. v7.4 (2026-11-03): your name first in the
# file name, four-sentence summaries, two more projects, Python project only
# when asked. PDFs tagged with an older value count as out of date and are
# rebuilt on the next run.
FORMAT_TAG = "latex-v7.4"
STATIC_FILES = ("main.tex", "custom-commands.tex", "src/heading.tex", "src/education.tex")
ALLOWED_FONTS = ("Lato-", "FontAwesome5", "CMSY", "LMMono", "CMTT")
BOTTOM_LIMIT_PT = 30.0          # lowest allowed baseline; the template's bottom margin is about 0.5in
HEADING_SIZE_PT = 11.9          # \large section headings


class LatexError(RuntimeError):
    """Tectonic is missing or the document did not compile."""


def find_tectonic(explicit: str | os.PathLike | None = None) -> Path | None:
    for cand in (explicit, os.getenv("TECTONIC"), ROOT / "tools" / "tectonic" / "tectonic.exe",
                 ROOT / "tools" / "tectonic" / "tectonic", shutil.which("tectonic")):
        if cand and Path(cand).exists():
            return Path(cand)
    return None


# --- turning bank text into LaTeX --------------------------------------------

_UNICODE = {
    "\u2019": "'", "\u2018": "`", "\u201c": "``", "\u201d": "''", "\u2013": "--", "\u2014": "---",
    "\u2026": "...", "\u00a0": " ", "\u20b9": "Rs.", "\u2022": "-",
}
_SPECIAL = {
    "\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_",
    "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}",
    "<": r"\textless{}", ">": r"\textgreater{}", "|": r"\textbar{}",
}


def escape(text: str) -> str:
    for a, b in _UNICODE.items():
        text = text.replace(a, b)
    out = "".join(_SPECIAL.get(ch, ch) for ch in text)
    # "--" in a claim is a typed double hyphen, not an en dash request.
    out = out.replace("--", "-{}-")
    return "".join(ch if ord(ch) < 128 else "" for ch in out)


def styled(text: str, bold: list[str] | tuple = (), code: list[str] | tuple = ()) -> str:
    """Escape text and set the given phrases in bold or typewriter, as the
    template does ('an \\textbf{SEO strategy} that'). Each phrase is marked
    once, at its first whole-word occurrence."""
    marks: list[tuple[int, int, str]] = []
    for kind, phrases in (("b", bold), ("c", code)):
        for ph in phrases or ():
            m = re.search(rf"(?<![\w]){re.escape(ph)}(?![\w])", text)
            if m and all(m.end() <= s or m.start() >= e for s, e, _ in marks):
                marks.append((m.start(), m.end(), kind))
    marks.sort()
    out, pos = [], 0
    for s, e, kind in marks:
        out.append(escape(text[pos:s]))
        inner = escape(text[s:e])
        out.append(rf"\textbf{{{inner}}}" if kind == "b" else rf"\texttt{{{inner}}}")
        pos = e
    out.append(escape(text[pos:]))
    return "".join(out)


def _url(url: str) -> str:
    return url.replace("%", r"\%").replace("#", r"\#")


def _label_split(text: str) -> tuple[str, str]:
    """'Udemy: Data Analyst ...' -> ('Udemy', 'Data Analyst ...')."""
    head, sep, rest = text.partition(": ")
    if sep and len(head) <= 60:
        return head, rest
    return "", text


def render_sources(doc) -> dict[str, str]:
    """The per-job content files, written with your template's own macros."""
    files: dict[str, str] = {}

    summary = " ".join(styled(t, b) for t, b in doc.summary_parts)
    files["src/summary.tex"] = (
        "%-----------SUMMARY-----------%\n"
        "\\section{Summary}\n"
        "\\begin{itemize}[leftmargin=0.15in, label={}]\n"
        "    \\small{\\item{\n"
        f"        {summary}\n"
        "    }}\n"
        "\\end{itemize}\n"
    )

    exp = ["\\section{Experience}", "\\resumeSubHeadingListStart", ""]
    for e in doc.experience:
        dates = escape(e.get("dates", "")).replace(" - ", " -- ")
        exp += [
            "\\resumeSubheading",
            f"    {{{escape(e.get('company', ''))}}}{{{dates}}}",
            # Job title in bold, with a small gap before the bullets (2026-10-31).
            f"    {{\\textbf{{{escape(e.get('title', ''))}}}}}{{{escape(e.get('place', ''))}}}",
            "\\vspace{2pt}",
            "\\resumeItemListStart",
        ]
        exp += [f"    \\resumeItem{{{styled(b.text, b.bold, b.code)}}}" for b in e["bullets"]]
        exp += ["\\resumeItemListEnd", ""]
    # Like your experience.tex, the list stays open; main.tex closes it at the end.
    files["src/experience.tex"] = "\n".join(exp) + "\n"

    proj = ["\\section{Projects}"]
    for i, p in enumerate(doc.projects):
        last = i == len(doc.projects) - 1
        name = escape(p.name)
        head = (
            "{\\textbf{\\href{" + _url(p.url) + "}{\\underline{" + name + "}}} $|$ \\textbf{\\emph{"
            + escape(p.stack) + "}}}{}"
            if p.url else f"{{\\textbf{{{name}}} $|$ \\textbf{{\\emph{{{escape(p.stack)}}}}}}}{{}}"
        )
        items = [f"    \\resumeItem{{{styled(b.text, b.bold, b.code)}}}" for b in p.bullets]
        if not last:   # spacing of the first project in your projects.tex
            proj += ["\\resumeProjectHeading", head, "\\vspace{-1pt}", "\\resumeItemListStart", "\\vspace{7pt}",
                     *items, "    \\vspace{7pt}", "", "\\resumeItemListEnd", ""]
        else:          # spacing of the second (last) project
            proj += ["\\resumeProjectHeading", head, "\\vspace{7pt}", "\\resumeItemListStart",
                     *items, "\\resumeItemListEnd"]
    files["src/projects.tex"] = "\n".join(proj) + "\n"

    lines = []
    for i, (label, text) in enumerate(doc.skill_lines):
        end = " \\\\" if i < len(doc.skill_lines) - 1 else ""
        lines += [f"\\textbf{{{escape(label)}}}{{: {escape(text)}}}{end}", ""]
    files["src/skills.tex"] = (
        "%-----------PROFESSIONAL SKILLS-----------%\n"
        "\\section{Skills \\& Technologies}\n"
        "\\begin{itemize}[leftmargin=0.15in, label={}]\n"
        "\\small{\\item{\n\n" + "\n".join(lines) + "\n}}\n"
        "\\end{itemize}\n"
    ) if doc.skill_lines else ""

    certs = []
    for b in doc.certifications:
        head, rest = _label_split(b.text)
        certs += [f"    \\item \\textbf{{{escape(head)}}}: {escape(rest)}" if head else f"    \\item {escape(rest)}", ""]
    files["src/achievements.tex"] = (
        "%-----------CERTIFICATIONS-----------%\n"
        "\\section{Certifications}\n"
        "{\\small\n"
        "\\begin{itemize}[leftmargin=0.30in, itemsep=0pt, parsep=0pt]\n\n"
        + "\n".join(certs).rstrip("\n") + "\n    \\vspace{-3pt}\n    \n\n"
        "\\end{itemize}\n}\n"
    ) if doc.certifications else ""

    ach = []
    for b in doc.achievements:
        head, rest = _label_split(b.text)
        ach.append(f"    \\resumeItem{{ \\textbf{{{escape(head)}:}} {escape(rest)}}}" if head
                   else f"    \\resumeItem{{ {escape(rest)}}}")
    files["src/socialEngagements.tex"] = (
        "%-----------ACHIEVEMENTS-----------%\n"
        "\\section{Achievements and Social-Engagement}\n"
        "{\\small\n"
        "\\begin{itemize}[leftmargin=0.30in, itemsep=0pt, parsep=0pt]\n"
        + "\n".join(ach) + "\n\n\n\n"
        "\\end{itemize}\n}\n"
    ) if doc.achievements else ""

    safe = lambda s: re.sub(r"[^A-Za-z0-9 ,.()/-]+", " ", s or "").strip()  # noqa: E731
    files["jobhunt-meta.tex"] = (
        "\\hypersetup{"
        f"pdftitle={{{safe(doc.name)} - Resume}}, pdfauthor={{{safe(doc.name)}}}, "
        f"pdfsubject={{jobhunt:{safe(doc.job_id)} {FORMAT_TAG}}}, pdfkeywords={{{safe(doc.target)}}}, "
        "pdfcreator={jobhunt}}\n"
    )
    return files


# --- compiling -----------------------------------------------------------------


@dataclass
class Build:
    pdf: Path
    log: str
    workdir: Path
    pages: int = 0
    text: str = ""
    fonts: list[str] = field(default_factory=list)
    lines: list[tuple[float, float, float, str]] = field(default_factory=list)   # (baseline, x, size, text)
    subject: str = ""


def prepare(doc, workdir: Path, template_dir: Path = TEMPLATE_DIR) -> Path:
    if workdir.exists():
        shutil.rmtree(workdir, ignore_errors=True)
    (workdir / "src").mkdir(parents=True, exist_ok=True)
    for rel in STATIC_FILES:
        shutil.copy2(template_dir / rel, workdir / rel)
    main = (workdir / "main.tex").read_text(encoding="utf-8")
    # The only change to the build copy of main.tex: load the PDF metadata.
    main = main.replace("\\include{custom-commands}", "\\include{custom-commands}\n\\input{jobhunt-meta}", 1)
    (workdir / "main.tex").write_text(main, encoding="utf-8")
    for rel, content in render_sources(doc).items():
        (workdir / rel).write_text(content, encoding="utf-8")
    return workdir / "main.tex"


def compile_tex(main: Path, tectonic: Path, timeout: int = 180) -> tuple[Path, str]:
    workdir = main.parent
    base = [str(tectonic), "-X", "compile", main.name, "--keep-logs", "--untrusted"]
    proc = None
    for extra in (["--only-cached"], []):   # offline first; fetch a missing package once if needed
        proc = subprocess.run(base + extra, cwd=workdir, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
        if proc.returncode == 0:
            break
    log_path = workdir / "main.log"
    log = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
    pdf = workdir / "main.pdf"
    if proc is None or proc.returncode != 0 or not pdf.exists():
        tail = ((proc.stderr if proc else "") or "")[-600:]
        raise LatexError(f"LaTeX compile failed: {tail.strip()}")
    return pdf, log


def build(doc, workdir: Path, tectonic: Path | None = None) -> Build:
    tectonic = tectonic or find_tectonic()
    if tectonic is None:
        raise LatexError("Tectonic not found; expected tools/tectonic/tectonic.exe (or set TECTONIC)")
    main = prepare(doc, workdir)
    pdf, log = compile_tex(main, tectonic)
    b = Build(pdf=pdf, log=log, workdir=workdir)
    inspect(b)
    return b


# --- reading the PDF back ------------------------------------------------------


def pdf_lines(path: Path) -> tuple[int, list[tuple[float, float, float, str]], list[str]]:
    """(pages, lines of the first page as (baseline, left x, largest size, text), fonts)."""
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    runs: list[tuple[float, float, float, str]] = []

    def visit(text, cm, tm, font, size):
        if not text.strip():
            return
        a, b, c, d, e, f = tm
        A, B, C, D, E, F = cm
        x = e * A + f * C + E
        y = e * B + f * D + F
        scale = (abs(d) or abs(a)) * (abs(D) or 1)
        runs.append((y, x, round(size * scale, 2), text))

    fonts: set[str] = set()
    for page in reader.pages:
        res = page.get("/Resources") or {}
        for _, ref in (res.get("/Font") or {}).items():
            fonts.add(str(ref.get_object().get("/BaseFont", "?")).split("+")[-1])
    if reader.pages:
        reader.pages[0].extract_text(visitor_text=visit)

    rows: list[list] = []
    for y, x, size, text in sorted(runs, key=lambda r: -r[0]):
        for row in rows:
            if abs(row[0] - y) <= 2.5:
                row[1].append((x, size, text))
                break
        else:
            rows.append([y, [(x, size, text)]])
    lines = []
    for y, items in rows:
        items.sort()
        body = re.sub(r"\s+", " ", "".join(t for _, _, t in items)).strip()
        lines.append((round(y, 2), round(items[0][0], 2), max(s for _, s, _ in items), body))
    return len(reader.pages), lines, sorted(fonts)


def inspect(b: Build) -> Build:
    from pypdf import PdfReader

    reader = PdfReader(str(b.pdf))
    b.pages = len(reader.pages)
    b.text = "\n".join(p.extract_text() or "" for p in reader.pages)
    b.subject = str((reader.metadata or {}).get("/Subject", "") or "")
    _, b.lines, b.fonts = pdf_lines(b.pdf)
    return b


def norm(text: str) -> str:
    text = (text or "").replace("\ufb01", "fi").replace("\ufb02", "fl").replace("\ufb00", "ff") \
        .replace("\ufb03", "ffi").replace("\ufb04", "ffl").replace("\u2019", "'")
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def overfull(log: str, tolerance_pt: float = 1.0) -> list[str]:
    out = []
    for m in re.finditer(r"Overfull \\hbox \((\d+(?:\.\d+)?)pt too wide\)[^\n]*", log):
        if float(m.group(1)) > tolerance_pt:
            out.append(m.group(0))
    return out


def check(b: Build, doc) -> tuple[list[str], list[str]]:
    """(problems, warnings). Any problem means the PDF must not be used."""
    problems: list[str] = []
    warnings: list[str] = []
    if not b.pdf.exists() or b.pdf.read_bytes()[:5] != b"%PDF-":
        return ["PDF was not written"], warnings
    if b.pages != 1:
        problems.append(f"PDF has {b.pages} pages, must be exactly 1")
    for line in overfull(b.log)[:3]:
        problems.append(f"line runs into the margin: {line[:80]}")
    missing = re.findall(r"Missing character: There is no (\S+)", b.log)
    if missing:
        problems.append(f"characters missing from the font: {' '.join(sorted(set(missing))[:5])}")
    odd = [f for f in b.fonts if not f.startswith(ALLOWED_FONTS)]
    if odd:
        problems.append(f"unexpected fonts in the PDF: {', '.join(odd)}")
    if b.subject != f"jobhunt:{doc.job_id} {FORMAT_TAG}":
        problems.append("PDF metadata does not match this job")

    flat = norm(b.text)
    if not flat:
        problems.append("PDF has no selectable text")
    if norm(doc.name) not in flat:
        problems.append("candidate name missing from PDF text")
    for claim in doc.claims():
        if norm(claim) not in flat:
            problems.append(f"text missing or altered in PDF: {claim[:60]}")

    if b.lines:
        low = min(y for y, _, _, _ in b.lines)
        if low < BOTTOM_LIMIT_PT:
            problems.append(f"text sits below the bottom margin (baseline {low:.0f}pt)")
        last = min(b.lines, key=lambda r: r[0])
        if last[2] >= HEADING_SIZE_PT:
            problems.append(f"section heading stranded at the foot of the page: {last[3]}")
        ys = sorted((y for y, _, _, _ in b.lines), reverse=True)
        tight = [round(a - c, 1) for a, c in zip(ys, ys[1:]) if a - c < 7.0]
        if tight:
            problems.append(f"lines overlap (gaps {tight[:3]} pt)")
        if low > 200:
            warnings.append(f"page is short: content ends {low:.0f}pt above the bottom edge")
    return problems, warnings


def flatten(workdir: Path) -> str:
    """One self-contained .tex (all \\input files inlined) for Overleaf."""
    def inline(text: str, depth: int = 0) -> str:
        def repl(m):
            name = m.group(2)
            path = workdir / (name if name.endswith(".tex") else name + ".tex")
            if depth > 3 or not path.exists():
                return m.group(0)
            return inline(path.read_text(encoding="utf-8"), depth + 1)
        return re.sub(r"\\(input|include)\{([^}]+)\}", repl, text)

    return inline((workdir / "main.tex").read_text(encoding="utf-8"))
