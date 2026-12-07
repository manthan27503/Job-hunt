"""Read a job posting into the requirements a resume has to answer.

Pure rules over the full posting text (title and description), so the same
posting always gives the same result and every item can be traced to words in
the posting. Skills the posting asks for are split into the ones your resumes
show (facts.json) and gaps. Gaps are reported, never added to a resume.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from core.models import Job

# Canonical skill -> patterns that mean it in a posting or a resume.
SKILLS: dict[str, list[str]] = {
    # Tools and languages
    "SQL": [r"\bsql\b", r"\bmysql\b", r"\bpostgre(?:s|sql)\b", r"\bt-?sql\b"],
    "Python": [r"\bpython\b", r"\bpandas\b", r"\bnumpy\b"],
    "Power BI": [r"\bpower\s?bi\b", r"\bdax\b"],
    "Tableau": [r"\btableau\b"],
    "Excel": [r"\bexcel\b", r"\bpivot tables?\b", r"\bpower query\b", r"\bspreadsheets?\b"],
    "Looker Studio": [r"\blooker studio\b", r"\bdata studio\b"],
    "Lovable": [r"\blovable\b"],
    "Google Analytics": [r"\bgoogle analytics\b", r"\bga4\b"],
    "PowerPoint": [r"\bpower\s?point\b", r"\bppt\b", r"\bslide decks?\b"],
    "Matplotlib/Seaborn": [r"\bmatplotlib\b", r"\bseaborn\b"],
    "Google Search Console": [r"\bsearch console\b"],
    # Methods
    "A/B Testing": [r"\ba/?b test", r"\bab test", r"\bexperimentation\b", r"\bsplit test", r"\bcontrolled experiments?\b"],
    "KPI Tracking": [r"\bkpis?\b", r"\bkey performance indicators?\b", r"\bmetrics tracking\b"],
    "Funnel Analysis": [r"\bfunnels?\b"],
    "Exploratory Data Analysis": [r"\bexploratory data analysis\b", r"\beda\b"],
    "Data Cleaning": [r"\bdata clean(?:ing|sing)\b", r"\bclean(?:ing|sing|ed)? (?:raw )?data\b", r"\bdata wrangling\b"],
    "ETL": [r"\betl\b", r"\bdata pipelines?\b", r"\bdata integration\b"],
    "Dashboards": [r"\bdashboards?\b"],
    "Data Visualization": [r"\bdata visuali[sz]ation\b", r"\bvisuali[sz]e\b"],
    "SaaS Metrics": [r"\bsaas\b", r"\bcac\b", r"\bltv\b", r"\bchurn\b", r"\bmrr\b", r"\barr\b"],
    "Go-To-Market": [r"\bgo-to-market\b", r"\bgtm\b"],
    "Conversion Rate Optimization": [r"\bconversion rate\b", r"\bcro\b"],
    "SEO": [r"\bseo\b", r"\bsearch engine optimi[sz]ation\b"],
    # Asked for often, not in your resumes: these become gaps
    "R": [r"\bR\b(?=[\s,/)]|$)"],
    "SAS": [r"\bsas\b"],
    "SPSS": [r"\bspss\b"],
    "Snowflake": [r"\bsnowflake\b"],
    "dbt": [r"\bdbt\b"],
    "Looker": [r"\blooker\b(?!\s+studio)"],
    "Qlik": [r"\bqlik"],
    "Alteryx": [r"\balteryx\b"],
    "Spark": [r"\b(?:py)?spark\b"],
    "Hadoop": [r"\bhadoop\b", r"\bhive\b"],
    "BigQuery": [r"\bbigquery\b"],
    "Databricks": [r"\bdatabricks\b"],
    "AWS": [r"\baws\b", r"\bamazon web services\b"],
    "Azure": [r"\bazure\b"],
    "GCP": [r"\bgcp\b", r"\bgoogle cloud\b"],
    "Airflow": [r"\bairflow\b"],
    "JIRA": [r"\bjira\b"],
    "Confluence": [r"\bconfluence\b"],
    "Salesforce": [r"\bsalesforce\b"],
    "SAP": [r"\bsap\b"],
    "VBA": [r"\bvba\b", r"\bmacros\b"],
    "Machine Learning": [r"\bmachine learning\b", r"\bml models?\b"],
    "Statistics": [r"\bstatistic(?:s|al)\b", r"\bregression\b", r"\bhypothesis testing\b"],
    "Agile/Scrum": [r"\bagile\b", r"\bscrum\b"],
    "BPMN/UML": [r"\bbpmn\b", r"\buml\b", r"\bprocess mapping\b", r"\bvisio\b"],
    "Mixpanel/Amplitude": [r"\bmixpanel\b", r"\bamplitude\b"],
    "Figma": [r"\bfigma\b"],
}

# A broad skill counts as shown when your resumes show a tool that proves it
# (Power BI dashboards are data visualization). Used only to avoid reporting
# false gaps; nothing is added to a resume because of this.
IMPLIED_BY: dict[str, list[str]] = {
    "Data Visualization": ["Power BI", "Tableau", "Looker Studio", "Dashboards"],
    "Dashboards": ["Power BI", "Tableau", "Looker Studio"],
    "KPI Tracking": ["Dashboards"],
}

# Duties a posting describes, matched as phrases.
RESPONSIBILITIES: dict[str, list[str]] = {
    "requirements gathering": [r"\brequirements? (?:gathering|elicitation|analysis)\b", r"\bgather(?:ing)? requirements\b", r"\buser stories\b", r"\bbrd\b"],
    "stakeholder communication": [r"\bstakeholders?\b", r"\bcross-functional\b", r"\bbusiness teams?\b"],
    "reporting": [r"\breport(?:s|ing)\b", r"\bmis\b"],
    "dashboards": [r"\bdashboards?\b"],
    "KPI tracking": [r"\bkpis?\b", r"\bmetrics\b"],
    "insights and recommendations": [r"\binsights?\b", r"\brecommendations?\b", r"\bdata-driven decisions?\b", r"\bdecision[- ]making\b"],
    "data cleaning": [r"\bdata clean", r"\bdata quality\b", r"\bdata accuracy\b"],
    "querying data": [r"\bqueries\b", r"\bquerying\b", r"\bwrite sql\b"],
    "experimentation": [r"\ba/?b test", r"\bexperiment"],
    "process improvement": [r"\bprocess improvement\b", r"\bautomation\b", r"\bautomate\b", r"\bstreamlin"],
    "market and competitor research": [r"\bmarket research\b", r"\bcompetit(?:or|ive) (?:analysis|research|intelligence)\b", r"\bindustry research\b"],
    "presentations": [r"\bpresentations?\b", r"\bpresent (?:findings|insights)\b", r"\bstorytelling\b"],
    "client work": [r"\bclients?\b", r"\bclient-facing\b"],
    "trend analysis": [r"\btrends?\b"],
    "segmentation": [r"\bsegment(?:ation|s)?\b", r"\bcohorts?\b"],
    "growth and marketing": [r"\bgrowth\b", r"\bcampaigns?\b", r"\bmarketing\b", r"\bseo\b"],
    "product analytics": [r"\bproduct (?:metrics|analytics|decisions|roadmap)\b", r"\buser behaviou?r\b", r"\bfeature adoption\b", r"\bretention\b"],
    "forecasting": [r"\bforecast"],
    "documentation": [r"\bdocument(?:ation|ing)\b"],
}

_PREFERRED = re.compile(r"\b(prefer(?:red|ably)?|nice[- ]to[- ]have|good[- ]to[- ]have|a plus|bonus|desirable|advantage)\b", re.I)
_SENIOR = re.compile(r"\b(senior|sr\.?|lead|principal|staff|manager|head|director|vp)\b", re.I)
_ENTRY = re.compile(r"\b(junior|jr\.?|associate|trainee|intern|graduate|fresher|entry[- ]level|analyst i\b|new grad)", re.I)
_EDU = [
    ("MBA", r"\bmba\b|\bpgdm\b"),
    ("Master's degree", r"\bmaster'?s\b|\bm\.?tech\b|\bm\.?sc\b|\bpost-?graduat"),
    ("Bachelor's degree", r"\bbachelor'?s?\b|\bb\.?tech\b|\bb\.?e\.?\b|\bgraduat(?:e|ion) degree\b|\bundergraduate\b"),
    ("CGPA or percentage cut-off", r"\bcgpa\b|\bgpa\b|\b\d{2}\s?%\s*(?:marks|aggregate|throughout)"),
]
_STOP = set(
    "the and for with from that this your you our are will have has into across using able work team role "
    "data business skills experience strong good years year who what when where which their them they its "
    "can may also must should would such other more most well within about including include includes "
    "provide ensure support help new all any each per via based job candidate candidates company opportunity "
    "responsibilities requirements qualifications preferred required ability knowledge understanding".split()
)


def find(patterns: list[str], text: str) -> bool:
    return any(re.search(p, text, re.I if not p.startswith(r"\bR\b") else 0) for p in patterns)


def shown(skill: str, text: str) -> bool:
    """True when the text shows the skill, directly or through a tool that proves it."""
    if find(SKILLS[skill], text):
        return True
    return any(find(SKILLS[t], text) for t in IMPLIED_BY.get(skill, []))


@dataclass
class Requirements:
    title: str
    seniority: str                          # entry, mid or senior
    families: dict[str, int]                # role families with their signal strength
    responsibilities: list[str]
    skills_required: list[str]
    skills_preferred: list[str]
    skills_supported: list[str] = field(default_factory=list)   # asked for and shown in your resumes
    skills_missing: list[str] = field(default_factory=list)     # asked for, not in your resumes
    experience: str = ""
    education: list[str] = field(default_factory=list)
    terms: set[str] = field(default_factory=set)

    @property
    def skills_asked(self) -> list[str]:
        return self.skills_required + [s for s in self.skills_preferred if s not in self.skills_required]

    def summary(self) -> dict:
        return {
            "title": self.title,
            "seniority": self.seniority,
            "families": self.families,
            "responsibilities": self.responsibilities,
            "skills_required": self.skills_required,
            "skills_preferred": self.skills_preferred,
            "skills_supported": self.skills_supported,
            "skills_missing": self.skills_missing,
            "experience": self.experience,
            "education": self.education,
        }


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?;])\s+|\n+|\s[•·]\s|\s-\s(?=[A-Z])", text) if s.strip()]


def extract(job: Job, evidence_text: str = "") -> Requirements:
    """Requirements from the full posting. `evidence_text` is the text of your
    resumes / fact bank, used to split asked-for skills into supported and gaps."""
    from intelligence.eligibility import parse_experience
    from resume.picker import classify

    title = job.role or ""
    body = job.description or ""
    full = f"{title}\n{body}"

    required: list[str] = []
    preferred: list[str] = []
    for sentence in _sentences(full):
        is_pref = bool(_PREFERRED.search(sentence))
        for skill, pats in SKILLS.items():
            if find(pats, sentence):
                bucket = preferred if is_pref else required
                if skill not in bucket:
                    bucket.append(skill)
    preferred = [s for s in preferred if s not in required]

    duties = [name for name, pats in RESPONSIBILITIES.items() if find(pats, full)]

    seniority = "senior" if _SENIOR.search(title) else "entry" if _ENTRY.search(title) else "mid"
    exp = parse_experience(full)
    education = [name for name, rx in _EDU if re.search(rx, full, re.I)]

    words = re.findall(r"[a-z][a-z+/#-]{2,}", full.lower())
    terms = {w for w in words if w not in _STOP}

    req = Requirements(
        title=title,
        seniority=seniority,
        families=classify(job),
        responsibilities=duties,
        skills_required=required,
        skills_preferred=preferred,
        experience=exp.label(),
        education=education,
        terms=terms,
    )
    if evidence_text:
        req.skills_supported = [s for s in req.skills_asked if shown(s, evidence_text)]
        req.skills_missing = [s for s in req.skills_asked if s not in req.skills_supported]
    return req
