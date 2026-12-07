"""Eligibility and relevance, kept separate from the match score.

The point of this module is that an attractive score must never hide a
requirement you do not meet. A posting can mention SQL, Power BI and Python
and still ask for six years of experience or sit in Berlin. Those are not
"lower scores", they are reasons you cannot apply, and the decider caps such
jobs below APPLY no matter how many keywords line up.

Three independent judgements come out of here:

  experience   what the posting asks for, parsed from phrases near the word
               "experience" so "founded 20 years ago" is not read as a bar
  location     whether the job is in India or remote in a way that includes India
  relevance    whether the title and work are one of your target families,
               rather than any job that happens to contain "analyst"
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# --- location ---------------------------------------------------------------

INDIA_PLACES = (
    "india", "bengaluru", "bangalore", "mumbai", "pune", "hyderabad", "gurugram",
    "gurgaon", "noida", "delhi", "new delhi", "chennai", "kolkata", "ahmedabad",
    "jaipur", "kochi", "coimbatore", "chandigarh", "indore", "thane", "navi mumbai",
    "trivandrum", "thiruvananthapuram", "vadodara", "nagpur", "bhubaneswar",
    "mysore", "mysuru", "lucknow", "visakhapatnam", "goa", "mohali", "karnataka",
    "maharashtra", "telangana", "tamil nadu", "haryana", "uttar pradesh",
    "west bengal", "gujarat", "kerala",
)
# Workday prefixes like "IND-Bangalore" or "IND PUNE".
_IND_CODE = re.compile(r"(?<![a-z])ind(?:ia)?(?=[\s\-_,]|$)", re.I)

FOREIGN_HINTS = (
    # regions and US/Canada forms
    "usa", "united states", " us ", "u.s.", "canada", "united kingdom", " uk ", " uk,",
    "europe", "emea", "latam", "americas", "apac only", "north america",
    ", ca", ", ny", ", wa", ", tx", ", ma", ", il", ", nj", ", ga", ", nc", ", fl", ", co", ", az",
    ", pa", ", oh", ", mn", ", va", ", md", ", or", ", ut", ", ct", ", on", ", bc",
    # countries
    "germany", "france", "netherlands", "belgium", "luxembourg", "switzerland", "austria",
    "ireland", "spain", "portugal", "italy", "greece", "poland", "czech", "slovakia", "hungary",
    "romania", "bulgaria", "serbia", "croatia", "slovenia", "lithuania", "latvia", "estonia",
    "ukraine", "denmark", "norway", "sweden", "finland", "iceland", "turkey", "türkiye", "turkiye",
    "israel", "egypt", "morocco", "nigeria", "kenya", "ghana", "south africa", "saudi arabia",
    "ksa", "qatar", "kuwait", "bahrain", "oman", "uae", "united arab emirates", "kazakhstan",
    "uzbekistan", "pakistan", "bangladesh", "sri lanka", "nepal", "china", "hong kong", "taiwan",
    "japan", "korea", "singapore", "malaysia", "indonesia", "thailand", "vietnam", "philippines",
    "australia", "new zealand", "brazil", "mexico", "argentina", "chile", "colombia", "peru",
    "costa rica", "uruguay", "guatemala", "jamaica", "pakistan",
    # country codes / regional markers seen in Workday & ATS feeds
    " gbr", "gbr ", "gbr-", "-gbr", "pol-", ", pk", "pk,",
    # major cities and US/foreign states that often appear without a country
    "london", "berlin", "munich", "frankfurt", "hamburg", "paris", "amsterdam", "dublin", "madrid",
    "barcelona", "lisbon", "milan", "rome", "zurich", "geneva", "vienna", "warsaw", "krakow",
    "prague", "budapest", "bucharest", "sofia", "athens", "istanbul", "copenhagen", "oslo",
    "stockholm", "helsinki", "tel aviv", "cairo", "johannesburg", "cape town", "nairobi", "lagos",
    "riyadh", "jeddah", "doha", "dubai", "abu dhabi", "almaty", "karachi", "lahore", "islamabad", "dhaka",
    "colombo", "kathmandu", "shanghai", "beijing", "shenzhen", "taipei", "tokyo", "osaka", "seoul",
    "kuala lumpur", "jakarta", "bangkok", "ho chi minh", "hanoi", "manila", "sydney", "melbourne",
    "auckland", "new york", "san francisco", "seattle", "boston", "chicago", "austin", "atlanta",
    "denver", "dallas", "houston", "los angeles", "toronto", "vancouver", "montreal",
    "sao paulo", "são paulo", "mexico city", "buenos aires", "santiago", "bogota", "lima",
    "california", "texas", "arizona", "massachusetts", "wisconsin", "maryland", "colorado",
    "virginia", "oregon", "montana", "illinois", "purchase, new york", "o'fallon",
    "northbrook", "hillsboro", "tempe", "madison", "farnborough", "hengelo", "dammam",
    "velizy-villacoublay", "neuilly-sur-seine", "gdynia", "oficina cdr lampa",
    # more European cities, including local spellings (accents are stripped first)
    "wien", "munchen", "muenchen", "koln", "cologne", "dusseldorf", "stuttgart", "leipzig",
    "dresden", "hannover", "nurnberg", "nuremberg", "bremen", "essen", "bonn", "eschborn",
    "basel", "bern", "lausanne", "geneve", "lugano", "praha", "brno", "ostrava", "warszawa",
    "wroclaw", "gdansk", "poznan", "lodz", "katowice", "bratislava", "ljubljana", "zagreb",
    "beograd", "belgrade", "cluj", "iasi", "timisoara", "debrecen", "plovdiv", "thessaloniki",
    "nicosia", "valletta", "lisboa", "porto", "valencia", "seville", "sevilla", "bilbao", "malaga",
    "milano", "roma", "turin", "torino", "bologna", "naples", "lyon", "marseille", "toulouse",
    "lille", "bordeaux", "nantes", "bruxelles", "brussels", "antwerp", "ghent", "den haag",
    "the hague", "rotterdam", "eindhoven", "utrecht", "edinburgh", "glasgow", "manchester",
    "birmingham", "leeds", "belfast", "cardiff", "bristol", "cork", "galway", "limerick",
    "gothenburg", "malmo", "aarhus", "bergen", "tampere", "espoo", "tallinn", "riga", "vilnius",
    "kyiv", "kiev", "lviv", "tbilisi", "yerevan", "baku", "astana", "tashkent",
    # more of the Americas
    "new jersey", "jersey city", "charlotte", "raleigh", "tampa", "jacksonville", "pittsburgh",
    "philadelphia", "detroit", "minneapolis", "st. louis", "kansas city", "phoenix", "san diego",
    "san jose", "sacramento", "portland", "salt lake", "nashville", "columbus", "cincinnati",
    "cleveland", "indianapolis", "milwaukee", "baltimore", "wilmington", "irving", "plano",
    "frisco", "calgary", "ottawa", "edmonton", "winnipeg", "halifax", "quebec", "guadalajara",
    "monterrey", "medellin", "quito", "panama", "san juan", "montevideo",
    # more of Asia, Middle East, Africa, Oceania
    "guangzhou", "dalian", "chengdu", "wuhan", "suzhou", "hangzhou", "hsinchu", "kaohsiung",
    "busan", "yokohama", "nagoya", "fukuoka", "cebu", "makati", "taguig", "quezon", "penang",
    "cyberjaya", "johor", "surabaya", "bandung", "da nang", "phnom penh", "yangon", "amman",
    "beirut", "muscat", "manama", "kuwait city", "casablanca", "tunis", "accra", "addis ababa",
    "kampala", "kigali", "dar es salaam", "lusaka", "harare", "durban", "pretoria", "port louis",
    "mauritius", "brisbane", "perth", "adelaide", "canberra", "wellington", "christchurch",
)


def _fold(text: str) -> str:
    """Lowercase and strip accents, so 'Zürich' matches 'zurich' and
    'São Paulo' matches 'sao paulo'."""
    import unicodedata

    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()

_REMOTE = re.compile(r"\b(remote|work from home|wfh|anywhere|distributed)\b", re.I)
_GLOBAL_REMOTE = re.compile(r"\b(anywhere|worldwide|global(ly)?|any location)\b", re.I)
# A location that says the work is at an office, so a remote flag alone does not count.
_ON_SITE = re.compile(r"\b(hybrid|on-?site|in[- ]office|office[- ]based)\b", re.I)
# Whole words only: "Indiana" and "Indianapolis" are not India.
_INDIA_WORDS = re.compile(r"(?<![a-z])(" + "|".join(re.escape(p) for p in INDIA_PLACES) + r")(?![a-z])")

# Remote postings that are limited to people who live in, or may legally work
# in, one country. You cannot take those from India, so they are ineligible.
RESIDENCY_LIMIT = re.compile(
    r"\b(must|should|need to|needs to|required to|will need to)\s+(currently\s+)?(be\s+)?(currently\s+)?"
    r"(reside|residing|resident|live|living|located|based)\s+(in|within)\b"
    r"|\b(legally\s+)?(authori[sz]ed|eligible|permitted|entitled)\s+to\s+work\s+in\b"
    r"|\bright\s+to\s+work\s+in\b"
    r"|\bwork(ing)?\s+(authori[sz]ation|permit)\b"
    r"|\b(no|not|unable to|cannot|can't|do not|does not|will not|won't|is not able to)\s+"
    r"(offer\s+|provide\s+|able to\s+)?(visa\s+|immigration\s+)?sponsor"
    r"|\b(us|u\.s\.|usa|uk|eu|canada|europe|emea|latam)[- ](only|residents?|based candidates)\b"
    r"|\bonly\s+(open|available)\s+to\s+(candidates|applicants|residents|people)\b"
    r"|\b(?:open|available)\s+(?:only\s+)?to\s+(?:candidates|applicants|residents)\s+(?:in|from|based\s+in)\b"
    r"|\bresidents?\s+of\s+(the\s+)?(united states|us|usa|u\.s\.|uk|united kingdom|canada|eu|european union)\b",
    re.I,
)


def in_india(location: str) -> bool:
    text = f" {_fold(location or '')} "
    return bool(_INDIA_WORDS.search(text)) or bool(_IND_CODE.search(text))


def location_confirmed(location: str, remote: bool = False) -> bool:
    """True when the listing positively places the job in India, or makes it
    remote (in India, with no country limit, or listed abroad). Remote jobs
    abroad count since 2026-10-24 at your request; a posting that limits them
    to residents of that country is marked ineligible separately."""
    return location_verdict(location, remote)[0] in ("india", "remote_india", "remote_abroad")


def is_remote(location: str, remote: bool = False) -> bool:
    """The location says remote, or the employer's system flags the job as
    remote and the location does not name an office arrangement."""
    loc = location or ""
    return bool(_REMOTE.search(loc)) or (bool(remote) and not _ON_SITE.search(loc))


def residency_limit(text: str) -> str:
    """The phrase that limits a remote posting to one country's residents or
    work permit holders, or "" when there is none. A limit to India is fine."""
    for m in RESIDENCY_LIMIT.finditer(text or ""):
        after = (text or "")[m.start(): m.end() + 60]
        if re.search(r"\bindia\b", after, re.I):
            continue
        return " ".join(after[: m.end() - m.start() + 40].split())
    return ""


def location_verdict(location: str, remote: bool = False) -> tuple[str, str]:
    """Return (verdict, note). verdict is one of: india, remote_india,
    remote_abroad, unknown, foreign.

    remote_india: remote in India, or remote with no country limit.
    remote_abroad: remote, but the listing names a place outside India
    ("Remote - US"). Whether the posting is open to people in India is
    checked from the job text in assess().
    """
    loc = (location or "").strip()
    low = f" {re.sub(r'[()]', ' ', _fold(loc))} "
    if not loc or re.fullmatch(r"\d+\s+locations?", loc.lower()):
        return "unknown", "location not stated in the listing"
    if in_india(loc):
        if _REMOTE.search(loc):
            return "remote_india", f"remote, India: {loc}"
        return "india", f"India: {loc}"
    foreign = any(h in low for h in FOREIGN_HINTS)
    remote_here = is_remote(loc, remote)
    if remote_here and not foreign:
        if _GLOBAL_REMOTE.search(loc) or loc.lower().strip() in {"remote", "work from home"}:
            return "remote_india", f"remote with no country limit stated: {loc}"
    if foreign:
        if remote_here:
            return "remote_abroad", f"remote, listed abroad: {loc}"
        return "foreign", f"outside India: {loc}"
    return "unknown", f"could not tell whether {loc} is in India"


# --- experience -------------------------------------------------------------

_NUM = r"(\d{1,2}(?:\.\d{1,2})?)"
_DASH = rf"(?:-|to|{chr(0x2013)}|{chr(0x2014)})"  # hyphen, "to", and the two long dash characters
_UNIT = r"(?:years?|yrs?)(?![a-z])"
_RANGE = re.compile(rf"{_NUM}\s*(?:\+|plus)?\s*{_DASH}\s*{_NUM}\s*\+?\s*{_UNIT}", re.I)
_MIN = re.compile(
    rf"(?:minimum(?: of)?|min\.?|at least|over|more than)?\s*{_NUM}\s*(\+|plus)?\s*{_UNIT}", re.I
)
_EXP_CONTEXT = re.compile(r"experience|\bexpn?\b|work(ing)? in|background in|track record", re.I)
_FRESHER = re.compile(
    r"\b(fresher|freshers|fresh graduate|recent graduate|new grad|graduate programme|"
    r"graduate program|campus|entry[- ]level|early[- ]career|no experience required|"
    r"0\s*(?:-|to)\s*[12]\s*(?:years?|yrs?)|batch of 202[4-7]|202[5-7] (?:batch|graduates?|pass ?outs?))\b",
    re.I,
)
# Sentence breaks, but not after "Min." / "Exp." / "approx." / "yrs." abbreviations.
_SPLIT = re.compile(
    r"(?<=[.;\n•·|])(?<!min\.)(?<!exp\.)(?<!yrs\.)(?<!approx\.)(?<!e\.g\.)(?<!i\.e\.)\s+|\s{2,}", re.I
)

# A figure followed by one of these is a requirement even when the sentence
# never says "experience": "6+ years as a Business Analyst", "5 years in analytics".
_STRONG_AFTER = re.compile(
    r"^\s*\+?\s*(?:of\s+)?(?:(?:relevant|related|proven|professional|industry|hands[- ]on|progressive|prior|"
    r"post[- ]?(?:graduate|qualification)|full[- ]time|overall|total|working)\b|(?:as|in|into|within|across|with)\s)",
    re.I,
)
# "N years of ..." counts when the sentence reads like a requirement.
_OF_AFTER = re.compile(r"^\s*\+?\s*of\s", re.I)
_REQ_CUE = re.compile(
    r"\b(minimum|at least|required|requires?|requirements?|must|should|need(?:ed|s)?|you|your|candidates?|"
    r"applicants?|qualifications?|bachelor\w*|master\w*|degree|graduates?|proven|seeking|looking for|ideal(?:ly)?|"
    r"preferred|desired|hands[- ]on)\b",
    re.I,
)
# Figures that describe something other than your experience.
_NOT_REQ_AFTER = re.compile(
    r"^\s*\+?\s*(?:old\b|ago\b|back\b|of age\b|of (?:study|studies|college|education|schooling|history|existence|"
    r"excellence|legacy|trust|innovation|partnership)\b|degree|course|programme|program\b|apprenticeship|contract|"
    r"tenure|bond|warranty|in business\s*(?:[.,;]|$)|in operation\b|in a row|running|consecutive)",
    re.I,
)
_NOT_REQ_BEFORE = re.compile(
    r"(?:\bages?d?|\bfounded|\bestablished|\bsince|\bpast|\blast|\bnext|\bwithin|\bfor (?:over|nearly|almost)|"
    r"\bperiod of(?: at least| over)?|\bcommit\w*(?: to)?(?: at least)?|\bengage\w*(?: over)?(?: a period of)?(?: at least)?)\s*$",
    re.I,
)
# A sentence about the company ("we have 20 years of experience serving clients").
_COMPANY = re.compile(
    r"\b(?i:we|we've|we're|our|ours|founded|established|history|heritage|legacy|top workplace)\b|\bus\b"
)
# Words next to a figure that make it a requirement whatever heading it sits under.
_REQ_WORDS = re.compile(r"\b(required|mandatory|must|minimum|at least|essential)\b", re.I)
# A "preferred" heading covers the lines under it, not the rest of the posting.
_PREF_SECTION_CHARS = 800

# Degree that a figure is tied to, for postings that give one figure per degree.
# Your degree is a bachelor's (resume/facts.json), so the bachelor's figure applies.
_HIGHER_DEGREE = re.compile(
    r"\b(master['’]?s?|masters|mba|pgdm|pgdba|m\.\s?tech|mtech|m\.\s?sc|msc|m\.\s?com|"
    r"post[- ]?graduat\w*|postgraduate|ph\.?\s?d|doctorate|doctoral)\b",
    re.I,
)
_BACHELOR = re.compile(
    r"\b(bachelor['’]?s?|bachelors|b\.\s?tech|btech|b\.\s?e\.|b\.\s?sc|bsc|b\.\s?com|bcom|"
    r"under[- ]?graduate|(?<!post-)(?<!post )(?<!post)graduates?|(?<!post-)(?<!post )(?<!post)graduation|any degree)\b",
    re.I,
)
_LOWER_DEGREE = re.compile(r"\b(diploma|high school|12th|hsc|associate['’]?s degree)\b", re.I)

# Preferred, not required.
_PREF_WORDS = re.compile(
    r"\b(preferred|preferably|preferable|nice[- ]to[- ]have|good[- ]to[- ]have|ideally|is a plus|a plus|"
    r"an advantage|advantageous|added advantage|desirable|bonus)\b",
    re.I,
)
_PREF_HEAD = re.compile(
    r"\b(?:preferred|desired|desirable|nice[- ]to[- ]have|good[- ]to[- ]have|bonus|additional|preferable)\s+"
    r"(?:skills?|qualifications?|experience|requirements?|attributes|criteria)\b|"
    r"\bnice[- ]to[- ]haves?\s*[:\-]|\bgood[- ]to[- ]have\s*[:\-]|\bbonus points\b|\bpreferred\s*[:\-]",
    re.I,
)
_REQ_HEAD = re.compile(
    r"\b(?:basic|minimum|required|essential|mandatory|must[- ]have|key|core)\s+"
    r"(?:skills?|qualifications?|requirements?|experience|criteria)\b|"
    r"\b(?:requirements|qualifications|what you(?:'ll| will)? need|you(?:'ll| will) need|"
    r"what we(?:'re| are) looking for|who you are|about you|must[- ]haves?|required)\s*[:\-]",
    re.I,
)

_WORD_NUMS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
              "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15}
_WORD_NUM = re.compile(
    r"\b(" + "|".join(_WORD_NUMS) + r")\b(?=\s*(?:\(\s*\d+\s*\)\s*)?\+?\s*(?:or more\s+|plus\s+)?(?:years?|yrs?)\b)",
    re.I,
)


def _normalise(text: str) -> str:
    """'three (3) years' -> '3 years', '3 or more years' -> '3+ years'."""
    text = _WORD_NUM.sub(lambda m: str(_WORD_NUMS[m.group(1).lower()]), text)
    text = re.sub(r"\b(\d{1,2})\s*\(\s*\1\s*\)", r"\1", text)
    text = re.sub(r"\b(\d{1,2})\s+or\s+more\s+(years?|yrs?)\b", r"\1+ \2", text, flags=re.I)
    return text


def _years(value: str) -> float | int:
    n = float(value)
    return int(n) if n.is_integer() else n


@dataclass
class Experience:
    min_years: float | None = None
    max_years: float | None = None
    fresher_ok: bool = False
    text: str = ""

    def label(self) -> str:
        if self.min_years is None:
            return "fresher friendly" if self.fresher_ok else "not stated"
        if self.max_years is not None and self.max_years != self.min_years:
            return f"{self.min_years}-{self.max_years} years"
        return f"{self.min_years}+ years"


@dataclass
class _Figure:
    lo: float
    hi: float | None
    text: str
    degree: str        # "bachelor", "higher", "lower" or ""
    preferred: bool


def _segments(sentence: str) -> list[tuple[int, str]]:
    """Split on "or" so each degree alternative keeps its own figure.
    A part with no figure joins the next one ("Bachelor's or Master's with
    2+ years" stays one alternative)."""
    parts, pos = [], 0
    for m in re.finditer(r"\bor\b", sentence, re.I):
        parts.append((pos, sentence[pos:m.start()]))
        pos = m.end()
    parts.append((pos, sentence[pos:]))
    out: list[tuple[int, str]] = []
    carry_start = None
    for start, seg in parts:
        if carry_start is not None:
            seg = sentence[carry_start:start + len(seg)]
            start = carry_start
            carry_start = None
        if not re.search(r"\d\s*\+?\s*(?:plus\s*)?(?:years?|yrs?)", seg, re.I) and not re.search(rf"{_DASH}\s*\d", seg):
            carry_start = start
            continue
        out.append((start, seg))
    if carry_start is not None:
        if out:
            s0, _ = out[-1]
            out[-1] = (s0, sentence[s0:])
        else:
            out.append((carry_start, sentence[carry_start:]))
    return out


def _degree_of(segment: str) -> str:
    if _BACHELOR.search(segment):
        return "bachelor"
    if _HIGHER_DEGREE.search(segment):
        return "higher"
    if _LOWER_DEGREE.search(segment):
        return "lower"
    return ""


def _figures(text: str) -> list[_Figure]:
    heads = sorted(
        [(m.start(), "preferred") for m in _PREF_HEAD.finditer(text)]
        + [(m.start(), "required") for m in _REQ_HEAD.finditer(text)]
    )

    def section_at(pos: int) -> str:
        mode, since = "required", 0
        for start, kind in heads:
            if start >= pos:
                break
            mode, since = kind, start
        if mode == "preferred" and pos - since > _PREF_SECTION_CHARS:
            return "required"
        return mode

    out: list[_Figure] = []
    sent_start = 0
    sentences = []
    for m in _SPLIT.finditer(text):
        sentences.append((sent_start, text[sent_start:m.start()]))
        sent_start = m.end()
    sentences.append((sent_start, text[sent_start:]))

    for s_pos, sentence in sentences:
        context = bool(_EXP_CONTEXT.search(sentence))
        cue = bool(_REQ_CUE.search(sentence))
        if _COMPANY.search(sentence) and not cue:
            continue
        for g_pos, seg in _segments(sentence):
            degree = _degree_of(seg)
            spans: list[tuple[int, int]] = []
            found: list[tuple[int, int, int, float, float | None, str]] = []
            for m in _RANGE.finditer(seg):
                lo, hi = _years(m.group(1)), _years(m.group(2))
                if 0 <= lo <= 20 and lo <= hi <= 30:
                    found.append((m.start(), m.start(1), m.end(), lo, hi, m.group(0)))
                    spans.append((m.start(), m.end()))
            for m in _MIN.finditer(seg):
                if any(a <= m.start(1) < b for a, b in spans):
                    continue
                # The tail of a range, e.g. "2 years" in "0-2 years".
                if re.search(rf"{_DASH}\s*$", seg[:m.start(1)]):
                    continue
                n = _years(m.group(1))
                if 0 <= n <= 20:
                    found.append((m.start(), m.start(1), m.end(), n, None, m.group(0).strip()))
            for start, nstart, end, lo, hi, raw in found:
                after = seg[end:end + 45]
                before = seg[max(0, nstart - 30):nstart]
                if _NOT_REQ_AFTER.match(after) or _NOT_REQ_BEFORE.search(before):
                    continue
                if not (context or degree or _STRONG_AFTER.match(after) or (cue and _OF_AFTER.match(after))):
                    continue
                near = seg[max(0, start - 30):start] + " " + re.split(r"[,;]", after, maxsplit=1)[0]
                if _PREF_WORDS.search(near):
                    preferred = True
                elif _REQ_WORDS.search(near):
                    preferred = False
                else:
                    preferred = section_at(s_pos + g_pos + start) == "preferred"
                out.append(_Figure(lo, hi, raw, degree, preferred))
    return out


def parse_experience(text: str) -> Experience:
    """Read the experience bar from the posting text.

    The bar is the highest figure the posting requires, so "minimum 2 years
    ... minimum of 4 years of related experience" reads as 4. Figures marked
    preferred or nice to have only count when nothing is required. When a
    posting gives one figure per degree, the bachelor's figure is used.
    """
    text = _normalise(text or "")
    exp = Experience(fresher_ok=bool(_FRESHER.search(text)))
    figs = _figures(text)
    if not figs:
        return exp
    bachelor = [f for f in figs if f.degree == "bachelor"]
    untied = [f for f in figs if f.degree == ""]
    pool = bachelor + untied if bachelor else untied or figs
    required = [f for f in pool if not f.preferred]
    best = max(required, key=lambda f: f.lo) if required else min(pool, key=lambda f: f.lo)
    exp.min_years, exp.max_years, exp.text = best.lo, best.hi, best.text
    return exp


# --- role relevance ---------------------------------------------------------

# Target families and the title words that signal them.
FAMILY_TITLES: dict[str, tuple[str, ...]] = {
    "business_analysis": ("business analyst", "business analysis", "business systems analyst",
                          "business process analyst", "functional analyst", "requirements analyst",
                          "business analytics", "business insights", "decision support", "mis analyst"),
    "data_analytics": ("data analyst", "data analytics", "analytics associate", "analytics analyst",
                       "insights analyst", "data insights", "reporting analyst", "bi analyst",
                       "business intelligence", "reporting and analytics", "data quality analyst",
                       "analytics specialist"),
    "product_ops": ("product analyst", "product operations analyst", "business operations",
                    "operations analyst", "revenue analyst", "revenue operations", "sales operations analyst",
                    "growth analyst", "performance analyst", "pmo analyst", "program analyst"),
    "strategy_consulting": ("consulting analyst", "associate consultant", "analytics consultant",
                            "graduate consultant", "junior consultant", "management consulting",
                            "strategy analyst", "strategy and operations", "strategy & operations",
                            "business transformation", "technology consulting", "advisory analyst",
                            "business advisory", "corporate strategy", "data and analytics consultant",
                            "data & analytics consultant", "risk consulting analyst", "consultant - analytics"),
    "research": ("business research", "market research", "market intelligence", "research analyst",
                 "customer insights"),
    "graduate_programme": ("graduate analyst", "management trainee", "graduate programme",
                           "graduate program", "analyst programme", "analyst program",
                           "full time analyst", "campus analyst"),
}

# Analyst titles in functions you are not targeting. Without this, every
# "Payroll Analyst" and "Cyber Security Analyst" got half the title points.
OFF_TARGET_TITLES = re.compile(
    r"\b(customer support|customer service|technical support|service desk|service operations|"
    r"support associate|support specialist|call cent(er|re)|voice process|"
    r"security|cyber|soc|payroll|accounts? (payable|receivable)|ar analyst|ap analyst|"
    r"accountant|accounting|tax|audit(or)?|treasury|kyc|kyb|aml|fraud|credit risk|"
    r"compliance|legal|qa|quality assurance|test(ing)?|software|developer|engineer(ing)?|"
    r"devops|sre|network|helpdesk|help desk|desktop support|it support|support analyst|"
    r"hris|workday analyst|sap|salesforce (admin|developer)|java|\.net|cloud|"
    r"client support|client services?|"
    r"data engineer|machine learning|ml engineer|scientist|designer|recruit\w*|talent|"
    r"nurse|clinical|pharmac\w*|medical coder|underwriter|actuar\w*|trader|investment banking|"
    r"equity capital|private equity|valuations?|fund accounting|loan|collections|"
    r"production executive|perfumery|business development|product control(ler)?|"
    r"transfer pricing|cash|administrator|liquidity risk|market risk|operations? risk|impairment)\b",
    re.I,
)

# Functions outside your domain (analytics, business, product, growth,
# consulting, strategy). Unlike OFF_TARGET_TITLES these win even when the
# title also names a target role: "Management Trainee-HR", "HR Data Analyst",
# "Associate Consultant HR M&A" and "Operations Analyst - Middle Office" all
# reached the main list as target roles on 2026-10-27.
OUT_OF_DOMAIN = re.compile(
    r"\b(hr|hrbp|hrss|hris|hrms|human resources?|people (operations|ops|partner|analytics|team|services)|"
    r"generalist|compensation|benefits|total rewards|payroll|learning (and|&) development|l&d|"
    r"talent|recruit\w*|staffing|onboarding|employee (relations|experience|engagement|services)|workforce|"
    r"app(lication)? support|production support|technical support|it support|desktop support|"
    r"customer support|product support|support operations|"
    r"middle office|back office|reconciliations?|settlements?|clearing|fund administration|"
    r"fund accounting|collaterals?|lease administration|invoice|travel (and|&) expense|"
    r"accounts? (payable|receivable))\b",
    re.I,
)


def out_of_domain(title: str) -> bool:
    return bool(OUT_OF_DOMAIN.search(title or ""))

# Course and certification adverts that community job sheets pick up. Not a
# job at all, so this wins even when the title names a target role.
NOT_A_JOB = re.compile(
    r"\b(certification|certificate course|course|bootcamp|webinar|masterclass)\b", re.I
)

# Words that on their own make an analyst title plausibly relevant.
# "consultant", "operations", "customer" and a bare "business" used to be here:
# "consultant" matched every consultant title itself, and the others let
# "Loyalty Operations Associate", "Business Associate" and "Analyst- HR
# Operations" through as relevant.
DOMAIN_WORDS = re.compile(
    r"\b(data|analytics|analytical|insights?|reporting|intelligence|strategy|strategic|"
    r"product|growth|revenue|research|market|commercial|performance|mis|decision|"
    r"transformation|advisory|planning|pricing|marketing|quant|"
    r"business (analy\w*|intelligence|insights?|solutions|strategy|research|planning|"
    r"transformation|excellence|consult\w*))\b",
    re.I,
)

# Signs in the job text that a vaguely titled job ("Analyst", "Associate 2")
# is analytics work. Needs several, one of them a data tool: "Excel" and
# "stakeholder" alone appear in almost every posting, and the old substring
# check also read "excellent" as Excel.
ANALYTIC_SIGNS = re.compile(
    r"\b(sql|power ?bi|tableau|python|looker|google analytics|dashboards?|data analysis|"
    r"data analytics|data visuali[sz]ation|analytics|kpis?|a/b test\w*|statistical|excel)\b",
    re.I,
)
DATA_TOOLS = {"sql", "power bi", "powerbi", "tableau", "python", "looker", "google analytics"}
ANALYTIC_MIN = 3

SENIOR_TITLE = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead|head|director|vp|vice president|avp|"
    r"manager|architect|chief|expert|specialist ii|level iii|iii|iv)\b",
    re.I,
)
# Titles that are usually a level above entry even when no years are given.
MID_TITLE = re.compile(r"\b(specialist|analyst ii|associate ii|consultant ii|level ii|ii)\b", re.I)

# Language requirements you have not listed. English and Hindi are assumed.
LANGUAGE_REQ = re.compile(
    r"\b(german|french|japanese|mandarin|chinese|spanish|arabic|thai|dutch|italian|korean|"
    r"portuguese|russian|turkish|polish|vietnamese|bahasa|indonesian|hebrew|swedish|danish|norwegian)\b"
    r"(?:[^.]{0,40}\b(must|required|mandatory|fluen\w*|proficien\w*|b1|b2|c1|c2|native|speaking|speaker)\b)",
    re.I,
)
LANGUAGE_TITLE = re.compile(
    r"\b(german|french|japanese|mandarin|spanish|arabic|thai|dutch|italian|korean|portuguese|"
    r"russian|turkish|polish|vietnamese)[- ]?((native|fluent|bilingual)[- ]?)?(speaking|speaker|language)\b",
    re.I,
)

# Below this many characters a listing has no real job text yet.
THIN_TEXT = 300
# Relevance given to a generic title before its full text is read.
PROVISIONAL = 30
GENERIC_TITLE = r"\b(analyst|associate|consultant|trainee|graduate|apprentice)\b"

# --- what the job text says the work is -------------------------------------
# Seen 2026-10-27: "Business Analyst - Knowledge Management" (HR knowledge base),
# "Business Analyst(Mid)" (HR SuccessFactors project) and KPMG "Associate
# Consultant" jobs doing visa paperwork, due diligence or desktop support all
# reached the main list because only the title was judged.

# Sentences that are company boilerplate rather than the work.
BOILERPLATE = re.compile(
    r"\b(equal (employment )?opportunit\w*|eeo|discriminat\w*|accommodations?|disabilit\w*|veterans?|"
    r"fraud\w*|scams?|never ask|benefits?|perks|we offer|insurance|paid (time off|leave)|parental|"
    r"wellness|well-?being|privacy|recruit\w* agenc\w*|background (check|verification)\w*|"
    r"pay range|salary range|gender identity|sexual orientation|national origin|religion|"
    r"applicants?|our (people|culture|values|employees)|hiring process|interview process|why join)\b",
    re.I,
)
# HR work, as opposed to HR words that appear in every posting.
HR_WORK = re.compile(
    r"\b(hr|hrms|hris|hrbp|human resources?|people services|people team|talent acquisition|payroll|"
    r"employee (data|records?|lifecycle|life cycle|experience|relations|queries|onboarding|engagement)|"
    r"onboarding|offboarding|attendance|leave (management|records?|balances?)|headcount|"
    r"hr polic\w*|workday hcm|successfactors|grievances?|induction|exit interviews?|chro)\b",
    re.I,
)
HR_WORK_MIN = 4
# Signs of analytics, business analysis, research or strategy work.
DOMAIN_WORK = re.compile(
    r"\b(sql|python|power ?bi|tableau|looker|excel|dashboards?|analytics|data analysis|analy[sz]e data|"
    r"insights?|kpis?|metrics|market research|business requirements?|requirements? gathering|user stories|"
    r"process improvements?|strategy|strategic|forecast\w*|modell?ing|visuali[sz]\w*|a/b test\w*|"
    r"business case|competitive analysis|market sizing|go-to-market|funnel|campaigns?|data-driven|"
    r"trend analysis|root cause|statistic\w*|research)\b",
    re.I,
)
DOMAIN_MIN = 3
# Target phrases that name a level or a programme but not the work.
BROAD_TARGETS = {
    "associate consultant", "graduate consultant", "junior consultant", "operations analyst",
    "business operations", "program analyst", "pmo analyst", "management trainee", "graduate analyst",
    "graduate programme", "graduate program", "analyst programme", "analyst program",
    "full time analyst", "campus analyst",
}
# A word in the title that does name the work, so the title is not broad.
SPECIFIC_TITLE = re.compile(
    r"\b(business|data|analytics|bi|insights?|reporting|strategy|product|research|market|growth|"
    r"revenue|mis|decision|marketing|intelligence)\b",
    re.I,
)
NOTE_NOT_A_JOB = "a course or certification advert, not a job"
NOTE_OUT_OF_DOMAIN = "title is in a function outside your domain (HR, support or back office)"
NOTE_HR_WORK = "the job text is mainly HR work"
NOTE_BROAD_NO_WORK = "broad title, and the job text does not describe analytics, business or consulting work"
HARD_NOTES = {NOTE_NOT_A_JOB, NOTE_OUT_OF_DOMAIN, NOTE_HR_WORK, NOTE_BROAD_NO_WORK}

JUNIOR_TITLE = re.compile(
    r"\b(junior|jr\.?|entry[- ]level|associate|graduate|trainee|fresher|analyst i\b|"
    r"early career|campus|apprentice)\b",
    re.I,
)


def role_relevance(title: str, description: str = "") -> tuple[int, str, list[str]]:
    """Score 0-100 for how well the title and work match your target families.

    100 means the title is one of your target roles. 55 means an analyst or
    consultant title with a relevant domain word. 0 means an off-target
    function even if the word "analyst" appears.
    """
    t = (title or "").lower()
    if NOT_A_JOB.search(t):
        return 0, NOTE_NOT_A_JOB, []
    if OUT_OF_DOMAIN.search(t):
        return 0, NOTE_OUT_OF_DOMAIN, []
    body = (description or "").lower()
    has_text = len(body.strip()) >= THIN_TEXT
    work = _work_text(body) if has_text else ""
    if has_text and len(HR_WORK.findall(work)) >= HR_WORK_MIN:
        return 0, NOTE_HR_WORK, []
    matched = {f: [w for w in words if w in t] for f, words in FAMILY_TITLES.items()}
    families = [f for f, ws in matched.items() if ws]
    specific = [f for f, ws in matched.items() if any(w not in BROAD_TARGETS for w in ws)]
    if families and not specific and not SPECIFIC_TITLE.search(t):
        # "Associate Consultant", "Operations Analyst" or "Management Trainee"
        # says nothing about the work, so the job text decides.
        if OFF_TARGET_TITLES.search(t):
            return 0, "title is in a function you are not targeting", []
        if has_text and len(_domain_signs(work)) < DOMAIN_MIN:
            return 0, NOTE_BROAD_NO_WORK, []
    if OFF_TARGET_TITLES.search(t) and not families:
        return 0, "title is in a function you are not targeting", []
    if families:
        return 100, f"title is a target role ({families[0].replace('_', ' ')})", families
    if re.search(r"\b(analyst|consultant|associate)\b", t) and DOMAIN_WORDS.search(t):
        return 55, "analyst or consultant title with a relevant domain", []
    if re.search(r"\b(analyst|associate|consultant)\b", t) and _analytic_work(body):
        return 40, "generic title, but the work described is analytics (data tools named)", []
    if len(body.strip()) < THIN_TEXT and re.search(GENERIC_TITLE, t):
        # Workday and similar lists give a title and almost no text. Dropping
        # "Process Analyst" or "Graduate 2027" unread lost real matches, so the
        # job is kept until its full text is read and it is judged again.
        return PROVISIONAL, "generic title; the full job text has not been read yet", []
    return 0, "title does not match your target roles", []


def _work_text(body: str) -> str:
    """The job text without company boilerplate (perks, equal opportunity,
    fraud warnings), so "competitive benefits" or "our recruiters will never
    ask for money" is not read as HR work."""
    parts = re.split(r"(?<=[.!?])\s+|\n+|\s[-•·]\s", body or "")
    return " ".join(p for p in parts if p.strip() and not BOILERPLATE.search(p))


def _domain_signs(work: str) -> set[str]:
    return {re.sub(r"\s+", " ", m.lower()).rstrip("s") for m in DOMAIN_WORK.findall(work)}


def hard_no(note: str) -> bool:
    """True for relevance notes that an exact target-title match must not
    override (the title or the job text puts it outside your domain)."""
    return note in HARD_NOTES


def _analytic_work(body: str) -> bool:
    found = {re.sub(r"\s+", " ", m.lower()) for m in ANALYTIC_SIGNS.findall(body)}
    has_tool = any(f in DATA_TOOLS for f in found)
    distinct = {f.rstrip("s") for f in found}  # "dashboards" and "dashboard" count once
    return len(distinct) >= ANALYTIC_MIN and has_tool


# --- combined verdict -------------------------------------------------------


@dataclass
class EligibilityResult:
    status: str = ""             # eligible, stretch, ineligible
    notes: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    experience: Experience = field(default_factory=Experience)
    location: str = "unknown"


def assess(
    title: str,
    description: str,
    location: str,
    remote: bool,
    max_years: int = 2,
    stretch_years: int | None = None,
    gpa: float | None = 7.23,
) -> EligibilityResult:
    """stretch_years: a bar up to this many years is a stretch rather than
    a no. It defaults to max_years, so anything above your range is out."""
    out = EligibilityResult()
    stretch_years = max_years if stretch_years is None else stretch_years
    # A figure in the title is the employer's own headline, e.g.
    # "Analyst | 0-2 Years | Bangalore" or "Data Analyst (3-5 YRS)".
    exp_t = parse_experience("experience " + " ".join(re.sub(r"[|•·;]+", " ", title or "").split()))
    exp = exp_t if exp_t.min_years is not None else parse_experience(description)
    if exp_t.min_years is not None:
        exp.fresher_ok = exp.fresher_ok or parse_experience(description).fresher_ok
    out.experience = exp
    hard: list[str] = []
    soft: list[str] = []

    # Experience
    if exp.min_years is not None:
        if exp.min_years <= max_years:
            out.notes.append(f"asks for {exp.label()}, inside your range")
        elif exp.min_years <= stretch_years:
            soft.append(f"asks for {exp.label()}, a stretch for your current experience")
        else:
            hard.append(f"asks for {exp.label()}, above your {max_years} year limit")
    elif exp.fresher_ok:
        out.notes.append("open to freshers or graduates")

    # Seniority in the title. "Senior Associate" is senior even though it
    # contains "associate", so a junior word never cancels a senior one.
    # Senior titles are on your exclude list, so they are out at any stated bar.
    if SENIOR_TITLE.search(title or ""):
        hard.append("senior title")
    elif MID_TITLE.search(title or "") and exp.min_years is None and not exp.fresher_ok:
        soft.append("title usually means a level above entry; experience not stated")

    # Location. A foreign city in the title ("Bangkok-based") counts too.
    verdict, note = location_verdict(location, remote)
    if verdict in ("unknown", "remote_india") and not in_india(location):
        t_low = f" {re.sub(r'[^a-z ]+', ' ', _fold(title or ''))} "
        hit = next((h.strip(" ,") for h in FOREIGN_HINTS if len(h.strip(" ,")) > 3 and f" {h.strip(' ,')} " in t_low), "")
        if hit:
            if verdict == "remote_india" or (is_remote(title or "") and not _ON_SITE.search(title or "")):
                verdict, note = "remote_abroad", f"remote, title places it abroad ({hit})"
            else:
                verdict, note = "foreign", f"title places the job outside India ({hit})"
    # A remote job not placed in India: does the posting accept people in India?
    limit = ""
    if verdict in ("remote_india", "remote_abroad") and not in_india(location):
        limit = residency_limit(f"{location}. {description or ''}")
    out.location = verdict
    if verdict == "foreign":
        hard.append(note)
    elif limit:
        hard.append(f"remote, but limited to people in that country (\"{limit[:70]}\")")
    elif verdict == "remote_abroad":
        soft.append(f"{note}; check that they hire from India")
    elif verdict == "unknown":
        soft.append(note)
    else:
        out.notes.append(note)

    # Languages you have not listed
    lang = LANGUAGE_REQ.search(description or "") or LANGUAGE_TITLE.search(title or "")
    if lang:
        hard.append(f"requires {lang.group(1).capitalize()} language skills")

    # Qualifications you do not have
    body = (description or "").lower()
    if re.search(r"\b(mba|pgdm|post[- ]graduate|master'?s degree)\b[^.]{0,40}\b(required|mandatory|must)\b", body) or re.search(
        r"\b(must|required to) have\b[^.]{0,30}\b(mba|pgdm|master'?s)\b", body
    ):
        hard.append("requires an MBA or master's degree")
    elif re.search(r"\b(mba|pgdm)\b", body):
        soft.append("mentions an MBA, check whether it is required")
    # "Finance Analyst- CA, FP&A": a capital CA in a finance title is the
    # Chartered Accountant qualification (not California, hence the finance words).
    ca_title = re.search(r"(?<![A-Za-z])(CA|CFA)(?![A-Za-z])", title or "") and re.search(
        r"\b(financ\w*|fp&a|account\w*|audit\w*|tax|controller\w*)", title or "", re.I
    )
    if ca_title or re.search(r"\b(ca|chartered accountant|cfa)\b[^.]{0,30}\b(required|mandatory|qualified)\b", body):
        hard.append("requires a CA or CFA")
    m = re.search(r"(\d(?:\.\d{1,2})?)\s*(?:cgpa|gpa)|(?:cgpa|gpa)[^.\d]{0,25}(\d(?:\.\d{1,2})?)", body)
    if m and gpa is not None:
        try:
            bar = float(m.group(1) or m.group(2))
            if 5.0 <= bar <= 10.0 and bar > gpa:
                hard.append(f"states a CGPA bar of {bar}, yours is {gpa}")
        except ValueError:
            pass
    m = re.search(r"(\d{2})\s*%\s*(?:throughout|in all|aggregate|and above)", body)
    if m and int(m.group(1)) >= 75:
        soft.append(f"states a {m.group(1)}% academic cut-off, check your marks")

    if hard:
        out.status = "ineligible"
    elif soft:
        out.status = "stretch"
    else:
        out.status = "eligible"
    out.risks = hard + soft
    return out
