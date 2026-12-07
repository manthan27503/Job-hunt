"""Pure logic for assisted applying (no browser here, so it is easy to test).

  * which jobs are in the apply queue and which form site they use
  * the answers the agent may type, taken only from resume/facts.json and
    from data/apply_answers.json, a file you fill in yourself
  * matching a form field's label to one of those answers
  * spotting the site's own "thank you" page, a closed job, or a sign-in wall
  * the log of every attempt (data/applications.jsonl)

Nothing here guesses. A question with no answer in those two files is left
empty and reported as "needs you".
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from core.clock import ist_stamp
from core.models import Job

SITES = ("greenhouse", "lever", "ashby", "smartrecruiters")
# Sites in the apply queue. SmartRecruiters refused the automated Edge window
# (HTTP 403) on every job tested on 2026-10-27, so its jobs stay in the report
# for you to apply by hand; `apply <id>` can still try one.
QUEUE_SITES = ("greenhouse", "lever", "ashby")

# Outcomes of one attempt.
APPLIED = "applied"          # the site's own confirmation page appeared after you clicked Submit
NEEDS_YOU = "needs_you"      # stopped with required questions your files do not answer
COULDNT = "couldnt"          # refused, closed, needs an account, or no form found
NOT_FINISHED = "not_finished"  # skipped or window closed before Submit
OUTCOMES = (APPLIED, NEEDS_YOU, COULDNT, NOT_FINISHED)


# --- sites --------------------------------------------------------------------


def site_of(url: str) -> str:
    """The form site for a job link, or '' when it is not one of the four."""
    raw = (url or "").strip().lower()
    host = re.sub(r"^https?://", "", raw).split("/", 1)[0].split("?", 1)[0]
    if host.endswith("greenhouse.io") or re.search(r"[?&]gh_jid=\d+", raw):
        return "greenhouse"
    if host in ("jobs.lever.co", "jobs.eu.lever.co"):
        return "lever"
    if host == "jobs.ashbyhq.com" or re.search(r"[?&]ashby_jid=[0-9a-f-]{36}", raw):
        return "ashby"
    if host in ("jobs.smartrecruiters.com", "careers.smartrecruiters.com"):
        return "smartrecruiters"
    return ""


def form_url(url: str, site: str) -> str:
    """The page that holds the application form."""
    base = (url or "").split("#", 1)[0].split("?", 1)[0].rstrip("/")
    if site == "lever":
        return base if base.endswith("/apply") else base + "/apply"
    if site == "ashby":
        if "ashby_jid=" in (url or "").lower():
            return url
        return base if base.endswith("/application") else base + "/application"
    return url  # Greenhouse: the form is on the job page. SmartRecruiters: opened from the posting.


def smartrecruiters_ids(url: str) -> tuple[str, str]:
    """(company, posting id) from jobs.smartrecruiters.com/<Company>/<id>-<slug>."""
    m = re.search(r"smartrecruiters\.com/([^/?#]+)/(\d+)", url or "")
    return (m.group(1), m.group(2)) if m else ("", "")


# --- answers --------------------------------------------------------------------


@dataclass
class Profile:
    """The only values the agent may type into a form."""

    first: str = ""
    last: str = ""
    full: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""
    city: str = ""
    country: str = ""
    linkedin: str = ""
    github: str = ""
    company: str = ""
    title: str = ""
    school: str = ""
    degree: str = ""
    discipline: str = ""
    grad_year: str = ""
    gpa: str = ""
    extra: list[dict] = field(default_factory=list)  # from data/apply_answers.json

    @classmethod
    def load(cls, facts_path: Path, answers_path: Path | None = None) -> "Profile":
        facts = json.loads(Path(facts_path).read_text(encoding="utf-8"))
        ident = facts.get("identity", {})
        edu = facts.get("education", {})
        exp = (facts.get("experience") or [{}])[0]
        name = ident.get("name", "").strip()
        first, _, last = name.partition(" ")
        url = lambda u: u if not u or u.startswith("http") else "https://" + u  # noqa: E731
        degree = edu.get("degree", "")
        years = re.findall(r"(?:19|20)\d\d", edu.get("dates", ""))
        present = "present" in exp.get("dates", "").lower()
        p = cls(
            first=first, last=last.strip(), full=name,
            email=ident.get("email", ""),
            phone=ident.get("phone", "").replace("-", " "),
            location=ident.get("location", ""),
            city=ident.get("location", "").split(",")[0].strip(),
            country=ident.get("location", "").split(",")[-1].strip() if "," in ident.get("location", "") else "",
            linkedin=url(ident.get("linkedin", "")),
            github=url(ident.get("github", "")),
            # Current employer and title only when facts.json says the job is current.
            company=exp.get("company", "") if present else "",
            title=exp.get("title", "") if present else "",
            school=edu.get("institute", ""),
            degree=degree.split(" in ", 1)[0].strip(),
            discipline=degree.split(" in ", 1)[1].strip() if " in " in degree else "",
            grad_year=years[-1] if years else "",
            gpa=edu.get("gpa", ""),
        )
        if answers_path is not None:
            p.extra = load_answers(answers_path)
        return p


ANSWERS_TEMPLATE = {
    "_README": (
        "Your own answers to form questions that resume/facts.json does not cover. The agent types an answer "
        "only when a form question contains one of the 'question_contains' phrases (any case). Leave 'answer' "
        "empty and that question stays for you to answer in the window. Write only what is true; the agent "
        "never makes up an answer."
    ),
    "answers": [
        {"question_contains": ["notice period"], "answer": ""},
        {"question_contains": ["expected ctc", "expected salary", "salary expectation", "expected compensation"], "answer": ""},
        {"question_contains": ["current ctc", "current salary", "current compensation"], "answer": ""},
        {"question_contains": ["authorized to work in india", "authorised to work in india", "eligible to work in india"], "answer": ""},
        {"question_contains": ["require sponsorship", "need sponsorship", "visa sponsorship"], "answer": ""},
        {"question_contains": ["willing to relocate", "open to relocation"], "answer": ""},
        {"question_contains": ["how did you hear", "how did you find", "source of application"], "answer": ""},
        {"question_contains": ["pronoun"], "answer": ""},
    ],
}


def load_answers(path: Path) -> list[dict]:
    """Rules with a non-empty answer, lowercased phrases. Creates the file
    with empty answers the first time, so you can fill it in."""
    path = Path(path)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(ANSWERS_TEMPLATE, indent=2), encoding="utf-8")
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    rules = []
    for r in data.get("answers", []):
        phrases = r.get("question_contains") or []
        if isinstance(phrases, str):
            phrases = [phrases]
        ans = str(r.get("answer", "")).strip()
        phrases = [p.strip().lower() for p in phrases if str(p).strip()]
        if ans and phrases:
            rule = {"phrases": phrases, "answer": ans}
            if str(r.get("answer_remote", "")).strip():
                rule["answer_remote"] = str(r["answer_remote"]).strip()
            if r.get("only_if_job_in_india"):
                rule["india_only"] = True
            skip = r.get("not_if_question_has") or []
            if isinstance(skip, str):
                skip = [skip]
            if skip:
                rule["skip"] = [str(x).strip().lower() for x in skip if str(x).strip()]
            rules.append(rule)
    return rules


@dataclass
class JobContext:
    """What an answer may depend on: remote or onsite, and whether the job is in India."""

    remote: bool = False
    in_india: bool = True

    @classmethod
    def of(cls, job: Job | None) -> "JobContext":
        if job is None:
            return cls()
        from intelligence.eligibility import in_india, is_remote

        return cls(remote=is_remote(job.location, job.remote), in_india=bool(in_india(job.location)))


def _user_answer(rule: dict, question: str, ctx: JobContext) -> str:
    """Your answer for this job, or '' when it does not apply to it. An answer
    marked only_if_job_in_india (work permit, sponsorship) is used only for a
    job placed in India or a question that names India: 'authorized to work in
    the US? Yes' would be false."""
    if rule.get("india_only") and not ctx.in_india and "india" not in question:
        return ""
    if any(word in question for word in rule.get("skip", [])):
        return ""  # e.g. a yearly salary answer for a question asking per month
    if ctx.remote and rule.get("answer_remote"):
        return rule["answer_remote"]
    return rule["answer"]


# Questions the agent never fills from facts.json. Demographic and
# equal-opportunity questions are filled only from an answer you wrote in
# apply_answers.json; anything you agree to or sign is always left to you.
DEMOGRAPHIC = re.compile(
    r"gender|\bsex\b|\brace\b|ethnic|veteran|disabilit|sexual orientation|religio|\bcaste\b|"
    r"date of birth|\bdob\b|\bage\b|marital"
)
AGREEMENT = re.compile(
    r"i agree|i consent|consent to|privacy (policy|notice)|terms (and|&) conditions|terms of (use|service)|"
    r"acknowledg|i certify|i declare|i confirm|attest|signature"
)

# (pattern, profile attribute). Tried on the visible question first and on
# the field's internal name only when the question says nothing. First match wins.
RULES: list[tuple[re.Pattern, str]] = [(re.compile(p), a) for p, a in (
    (r"preferred[\s_-]*(first[\s_-]*)?name|nick[\s_-]*name", ""),  # leave for you
    (r"\bfirst[\s_-]*name|\bgiven[\s_-]*name|\bfirstname", "first"),
    (r"\blast[\s_-]*name|\bsurname|\bfamily[\s_-]*name|\blastname", "last"),
    (r"^(your )?(full |legal )?name$|\bfull[\s_-]*name|legal name|_systemfield_name", "full"),
    (r"e-?mail", "email"),
    (r"phone|mobile|contact number", "phone"),
    (r"linkedin", "linkedin"),
    (r"github", "github"),
    (r"current (company|employer|organi[sz]ation)|^org$|most recent (company|employer)", "company"),
    (r"current (job )?(title|role|position|designation)|most recent (job )?title", "title"),
    (r"^city$|current city|city of residence|your city|address\W+city$", "city"),
    (r"^country$|country of residence|current country|address\W+country$|^phone country", "country"),
    (r"current location|^location$|where are you (currently )?(located|based)|your location|^location \(city\)",
     "location"),
    (r"^(school|university|college|institute|institution)( name)?$|name of (your )?(school|university|college|institut)",
     "school"),
    (r"^degree$|degree (earned|obtained|type)|highest (degree|qualification|level of education)|^education level$",
     "degree"),
    (r"^discipline$|^major$|field of study|^branch$|^specialization$|^specialisation$", "discipline"),
    (r"graduation (year|date)|year of graduation|passing year|year of passing|grad(uation)? year", "grad_year"),
    (r"\bgpa\b|\bcgpa\b|grade point", "gpa"),
)]

YES_NO = re.compile(r"^(are|do|does|have|has|had|will|would|is|was|can|could|did|should|were)\b")
RESUME_FIELD = re.compile(r"resume|\bcv\b|curriculum")
COVER_FIELD = re.compile(r"cover[\s_-]*letter|^additional information$|^comments$")

# Other ways a choice list may write the same fact.
ALIASES = {
    "degree": ["Bachelor of Technology", "B.Tech", "BTech", "B. Tech", "Bachelor's Degree", "Bachelor's", "Bachelors",
               "Bachelor"],
    # The same institute under the names lists use (it was the Indian School of Mines before 2016).
    "school": ["Indian Institute of Technology Dhanbad", "IIT (ISM) Dhanbad", "IIT Dhanbad", "Indian School of Mines",
               "Indian Institute of Technology (Indian School of Mines)"],
    # Environmental Engineering is an engineering discipline; lists without it usually have "Engineering".
    "discipline": ["Environmental Engineering", "Engineering"],
}


@dataclass
class FormField:
    """One question on the form, as the browser reported it."""

    idx: str
    kind: str          # text, textarea, select, file, radio, checkbox, email, tel, url, number
    label: str
    name: str = ""
    required: bool = False
    filled: bool = False
    options: list[str] = field(default_factory=list)  # select options or radio/checkbox choices

    @property
    def question(self) -> str:
        """The visible question, lowercased, without the required-field star."""
        return re.sub(r"\s+", " ", (self.label or "").replace("*", "")).strip().lower()

    @property
    def key(self) -> str:
        return f"{self.question} {(self.name or '').lower()}".strip()


@dataclass
class Plan:
    """What to type where, and what is left for you."""

    fill: list[tuple[FormField, str]] = field(default_factory=list)   # (field, value or option text)
    upload: list[tuple[FormField, str]] = field(default_factory=list)  # (file field, path)
    left: list[FormField] = field(default_factory=list)                # required, no answer in your files
    alts: dict[str, list[str]] = field(default_factory=dict)           # search-box fields: other wordings to try

    @property
    def unanswered(self) -> list[str]:
        return [short_label(f.label or f.name) for f in self.left]


def short_label(text: str, limit: int = 90) -> str:
    text = re.sub(r"\s+", " ", (text or "").replace("*", "")).strip()
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _rule_attr(text: str) -> str | None:
    """Profile attribute for a question, '' for 'leave it', None for no rule."""
    for pat, attr in RULES:
        if pat.search(text):
            return attr
    return None


def _answers_for(f: FormField, profile: Profile, cover_note: str, ctx: JobContext | None = None) -> list[str]:
    """Candidate values in order of preference; empty when the agent must not answer."""
    q, key = f.question, f.key
    ctx = ctx or JobContext()
    if AGREEMENT.search(q):
        return []
    for rule in profile.extra:  # your own answers come first
        if any(p in key for p in rule["phrases"]):
            ans = _user_answer(rule, q, ctx)
            return [ans] if ans else []
    if DEMOGRAPHIC.search(q):
        return []
    if COVER_FIELD.search(q) or (not q and COVER_FIELD.search(f.name.lower())):
        return [cover_note] if f.kind == "textarea" and cover_note else []
    if YES_NO.search(q) or len(q.split()) > 10:
        return []  # a yes/no or long question is about you, not a field of your profile
    attr = _rule_attr(q) if q else None
    if attr is None and not q:
        attr = _rule_attr((f.name or "").lower())
    if not attr:
        return []
    value = getattr(profile, attr)
    if not value:
        return []
    if attr == "location" and profile.city:
        return [value, profile.city]  # a search list may write it differently; your city alone finds it
    return [value] + ALIASES.get(attr, [])


def _norm_option(text: str) -> str:
    """Lowercase, without a phone dialling code ('India +91') or punctuation."""
    text = re.sub(r"\+\s*\d[\d\s-]*$", "", (text or "").strip().lower())
    return re.sub(r"[^a-z0-9']+", " ", text).strip()


def pick_option(options: list[str], answer: str) -> str:
    """The option that equals the answer, else the only one that contains it as
    whole words, else ''. Never guesses between two candidates."""
    want = _norm_option(answer)
    if not want:
        return ""
    clean = [(o, _norm_option(o)) for o in options if o.strip()]
    exact = {o for o, low in clean if low == want}
    if exact:
        return next(o for o, low in clean if low == want)  # same text twice (e.g. two lists) is one answer
    word = re.compile(rf"\b{re.escape(want)}\b")
    hits = {low: o for o, low in clean if word.search(low)}
    if len(hits) == 1:
        return next(iter(hits.values()))
    inside = {low: o for o, low in clean if len(low) > 3 and re.search(rf"\b{re.escape(low)}\b", want)}
    return next(iter(inside.values())) if len(inside) == 1 else ""


def plan_form(fields: list[FormField], profile: Profile, resume_pdf: str, cover_note: str = "",
              job: Job | None = None) -> Plan:
    plan = Plan()
    ctx = JobContext.of(job)
    resume_done = False
    for f in fields:
        if f.kind == "file":
            if RESUME_FIELD.search(f.key) and not resume_done and resume_pdf:
                plan.upload.append((f, resume_pdf))
                resume_done = True
            elif f.required and not f.filled:
                plan.left.append(f)
            continue
        if f.filled:
            continue
        value = ""
        cands = _answers_for(f, profile, cover_note, ctx)
        if f.kind == "combobox" and cands:
            plan.alts[f.idx] = cands  # the options only appear after typing; try each wording
        for cand in cands:
            if f.kind in ("select", "radio", "checkbox"):
                cand = pick_option(f.options, cand)
            if cand:
                value = cand
                break
        if value and f.kind == "checkbox" and len(f.options) < 2:
            value = ""  # a lone tick box is an agreement or a yes/no; you decide
        if value:
            plan.fill.append((f, value))
        elif f.required:
            plan.left.append(f)
    return plan


# --- reading the page -----------------------------------------------------------

CONFIRM = re.compile(
    r"thank(s| you) for (applying|your application|submitting)|"
    r"application (has been |was )?(successfully )?(submitted|received)|"
    r"we('ve| have) received your application|your application is (in|complete)|"
    r"successfully applied",
    re.I,
)
CONFIRM_URL = re.compile(r"/confirmation\b|/thanks\b|/thank-you\b|application-submitted|/success\b", re.I)

CLOSED = re.compile(
    r"no longer (accepting|available|open)|position has been filled|job (posting )?(has )?(expired|closed)|"
    r"this (job|position|posting|role) (is )?(closed|unavailable|not available)|"
    r"(page|job) (you are looking for )?(cannot|can't|could not|couldn't) be found|job not found|posting not found",
    re.I,
)
ACCOUNT = re.compile(r"sign in to apply|log ?in to apply|create (an )?account to (continue|apply)", re.I)


def confirmed(url: str, text: str, baseline: str) -> bool:
    """True only for a confirmation that appeared after the form loaded (a
    job description that happens to say 'thanks for applying' does not count)."""
    if CONFIRM_URL.search(url or ""):
        return True
    now = {m.group(0).lower() for m in CONFIRM.finditer(text or "")}
    before = {m.group(0).lower() for m in CONFIRM.finditer(baseline or "")}
    return bool(now - before)


def closed_reason(status: int, text: str) -> str:
    if status in (404, 410):
        return f"job page is gone (HTTP {status})"
    if status == 403:
        return "the site refused the browser (HTTP 403)"
    if status >= 400:
        return f"the site answered HTTP {status}"
    m = CLOSED.search(text or "")
    return f"job closed: page says \"{m.group(0)}\"" if m else ""


# --- queue ----------------------------------------------------------------------


def queue(jobs: dict[str, Job], log: "ApplicationLog", only: str = "", retry: bool = False) -> list[Job]:
    """Jobs to apply to: in the report's main list (verified open, eligible
    or stretch, APPLY or APPLY_LATER, not acted on), on one of the four sites.
    Jobs that could not be applied to before are left out unless retry."""
    from core.report import is_main

    last = log.latest()
    out = []
    for j in jobs.values():
        if only and not j.job_id.startswith(only):
            continue
        site = site_of(j.job_url)
        if not site or (not only and site not in QUEUE_SITES):
            continue
        if not only and not is_main(j):
            continue
        if only and j.acted:
            continue
        if not retry and not only and last.get(j.job_id, {}).get("result") == COULDNT:
            continue
        out.append(j)
    return sorted(out, key=lambda j: (-j.score, j.company.lower()))


# --- log ------------------------------------------------------------------------


class ApplicationLog:
    """data/applications.jsonl: one line per attempt, never rewritten."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def read(self) -> list[dict]:
        if not self.path.exists():
            return []
        rows = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return rows

    def latest(self) -> dict[str, dict]:
        """Last attempt per job; an 'applied' entry is never replaced by a later non-applied one."""
        out: dict[str, dict] = {}
        for r in self.read():
            prev = out.get(r.get("job_id", ""))
            if prev and prev.get("result") == APPLIED and r.get("result") != APPLIED:
                continue
            out[r.get("job_id", "")] = r
        return out

    def add(self, job: Job, result: str, reason: str = "", how: str = "agent-filled, you submitted",
            unanswered: list[str] | None = None, filled: list[str] | None = None, resume: str = "") -> dict:
        assert result in OUTCOMES
        row = {
            "at": ist_stamp(), "job_id": job.job_id, "company": job.company, "role": job.role,
            "site": site_of(job.job_url) or "other", "url": job.job_url, "result": result,
            "reason": reason, "how": how if result == APPLIED else "",
            "unanswered": unanswered or [], "filled": filled or [], "resume": resume,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return row


def applied_groups(jobs: dict[str, Job], log: ApplicationLog) -> dict[str, list[dict]]:
    """Rows for the report's Applied tab, grouped by outcome, newest first.
    Jobs you marked APPLIED by hand are included even without a log entry."""
    latest = log.latest()
    groups: dict[str, list[dict]] = {k: [] for k in OUTCOMES}
    for jid, r in latest.items():
        job = jobs.get(jid)
        if r.get("result") != APPLIED and job is not None and job.acted:
            continue  # you dealt with it another way since
        if r.get("result") == APPLIED and job is not None and job.status != "APPLIED":
            continue  # you undid it with `mark <id> --status SCORED`
        groups[r.get("result", NOT_FINISHED)].append({**r, "short_id": jid[:8]})
    for j in jobs.values():
        if j.status == "APPLIED" and (j.job_id not in latest or latest[j.job_id].get("result") != APPLIED):
            how = "by hand (date not recorded)"
            if (j.notes or "").strip():
                how = j.notes.strip()[:120]
            groups[APPLIED].append({
                "at": "", "job_id": j.job_id, "short_id": j.job_id[:8], "company": j.company, "role": j.role,
                "site": site_of(j.job_url) or "other", "url": j.job_url, "result": APPLIED,
                "reason": "", "how": how, "unanswered": [],
            })
    for rows in groups.values():
        rows.sort(key=lambda r: r.get("at", ""), reverse=True)
    return groups


def report_data(jobs: dict[str, Job], log: ApplicationLog) -> dict:
    """Everything the report's Applied tab shows."""
    data: dict = applied_groups(jobs, log)
    data["queued"] = len(queue(jobs, log))
    return data
