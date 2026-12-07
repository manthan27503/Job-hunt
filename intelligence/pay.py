"""Pay, exactly as the employer states it.

Read from the posting text (LPA, lakhs, CTC, rupee amounts, and foreign
amounts written next to a pay word) or from a pay field the job system
provides. Nothing is estimated: when a posting gives no figure, the answer
is "not stated". Most Indian postings give none.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

NOT_STATED = "not stated"

_DASH = rf"(?:-|to|{chr(0x2013)}|{chr(0x2014)})"  # hyphen, "to", and the two long dash characters
_RS = r"(?:₹|rs\.?|inr)"
_N = r"(\d{1,3}(?:\.\d{1,2})?)"
_AMT = r"(\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
_LAKH = r"(lpa|l\.p\.a\.?|lakhs?|lacs?|l)(?![a-z])"
_FX = r"(us\$|usd|\$|eur|€|gbp|£)"

_LAKH_RANGE = re.compile(
    rf"(up[- ]?to\s*)?({_RS})?\s*{_N}\s*(?:{_LAKH})?\s*{_DASH}\s*(?:{_RS})?\s*{_N}\s*{_LAKH}", re.I
)
_LAKH_ONE = re.compile(rf"(up[- ]?to\s*)?({_RS})?\s*{_N}\s*{_LAKH}", re.I)
_RUPEES = re.compile(
    rf"(up[- ]?to\s*)?{_RS}\s*{_AMT}\s*(k)?(?:\s*(?:/-)?\s*{_DASH}\s*(?:{_RS})?\s*{_AMT}\s*(k)?)?", re.I
)
_FOREIGN = re.compile(
    rf"(up[- ]?to\s*)?{_FX}\s*{_AMT}\s*(k)?(?:\s*{_DASH}\s*(?:{_FX})?\s*{_AMT}\s*(k)?)?", re.I
)

# A pay word shortly before a figure says the figure is pay.
_PAY_WORD = re.compile(
    r"\b(salary|salaries|ctc|compensation|stipend|pay|paid|package|remuneration|ranging|range|"
    r"earn|earnings?|wages?|rate|base|ote|offered|annual|annually|fixed)\b",
    re.I,
)
# Figures that are revenue, funding or headcount, not pay.
_NOT_PAY_AFTER = re.compile(
    r"^\s*\+?\s*(crores?|cr\b|million|mn\b|billion|bn\b|m\b|b\b|lakhs?\s+(?:users|customers|people)|"
    r"(?:users|customers|employees|people|clients|downloads|revenue|funding|valuation|assets|aum))",
    re.I,
)
_MONTH = re.compile(r"^[\s/-]*(?:per\s+month|/\s*month|/\s*mo\b|p\.?\s?m\.?(?![a-z])|monthly|a\s+month|pm\b)", re.I)
_YEAR = re.compile(
    r"^[\s/-]*(?:per\s+(?:annum|year)|/\s*(?:annum|year|yr)|p\.?\s?a\.?(?![a-z])|annually|yearly|a\s+year|per\s+yr)",
    re.I,
)
_HOUR = re.compile(r"^[\s/-]*(?:per\s+hour|/\s*h(?:ou)?r\b|an\s+hour|hourly|ph\b)", re.I)

_CURRENCY = {"₹": "INR", "rs": "INR", "rs.": "INR", "inr": "INR", "$": "$", "us$": "USD", "usd": "USD",
             "€": "EUR", "eur": "EUR", "£": "GBP", "gbp": "GBP"}


@dataclass
class Pay:
    lo: float
    hi: float
    currency: str      # INR, USD, $, EUR, GBP
    period: str        # year, month, hour
    up_to: bool = False

    def annual(self) -> tuple[int, int] | None:
        """(low, high) a year, or None for hourly pay."""
        mult = {"year": 1, "month": 12}.get(self.period)
        if mult is None:
            return None
        return int(self.lo * mult), int(self.hi * mult)

    def label(self) -> str:
        if self.currency == "INR" and self.period == "year":
            lo, hi = _num(self.lo / 1e5), _num(self.hi / 1e5)
            text = f"INR {lo} LPA" if lo == hi else f"INR {lo}-{hi} LPA"
        else:
            per = {"year": "a year", "month": "a month", "hour": "an hour"}[self.period]
            lo, hi = _money(self.lo), _money(self.hi)
            amount = lo if lo == hi else f"{lo}-{hi}"
            text = f"{self.currency}{amount} {per}" if self.currency == "$" else f"{self.currency} {amount} {per}"
        return f"up to {text}" if self.up_to else text


def _num(x: float) -> str:
    return f"{round(x, 2):g}"


def _money(x: float) -> str:
    return f"{int(round(x)):,}" if x >= 100 else _num(x)


def _amount(raw: str, k: str | None) -> float:
    value = float(raw.replace(",", ""))
    return value * 1000 if k else value


def _pay_word_before(text: str, start: int, width: int = 70) -> bool:
    return bool(_PAY_WORD.search(text[max(0, start - width):start]))


def _period_after(text: str, end: int) -> str:
    tail = text[end:end + 30]
    if _HOUR.match(tail):
        return "hour"
    if _MONTH.match(tail):
        return "month"
    if _YEAR.match(tail):
        return "year"
    return ""


def extract_pay(text: str) -> Pay | None:
    """The first pay figure the posting states, preferring rupees."""
    text = text or ""
    found: list[tuple[int, Pay]] = []
    taken: list[tuple[int, int]] = []

    def free(a: int, b: int) -> bool:
        return all(b <= s or a >= e for s, e in taken)

    # 1. Lakhs: "8.5 LPA", "15-25 LPA", "Rs 4-6 lakhs per annum", "INR 15L - 20L"
    for rx in (_LAKH_RANGE, _LAKH_ONE):
        for m in rx.finditer(text):
            if not free(m.start(), m.end()):
                continue
            g = m.groups()
            if rx is _LAKH_RANGE:
                up, rs, lo, hi, unit = g[0], g[1], g[2], g[4], g[5]
            else:
                up, rs, lo, unit = g
                hi = lo
            unit = (unit or "").lower()
            if unit == "l" and not rs:
                continue  # a bare "L" is only lakhs next to a rupee sign
            if _NOT_PAY_AFTER.match(text[m.end():m.end() + 25]):
                continue
            if not unit.startswith(("lpa", "l.p.a")) and not rs and not _pay_word_before(text, m.start()):
                continue  # "5 lakh customers" is not pay
            lo_v, hi_v = float(lo), float(hi)
            if not (0.5 <= lo_v <= 200 and lo_v <= hi_v <= 300):
                continue
            period = "month" if _period_after(text, m.end()) == "month" else "year"
            found.append((m.start(), Pay(lo_v * 1e5, hi_v * 1e5, "INR", period, bool(up))))
            taken.append((m.start(), m.end()))

    # 2. Rupee amounts: "INR 15,00,000 to INR 25,00,000", "Rs. 25,000 per month"
    for m in _RUPEES.finditer(text):
        if not free(m.start(), m.end()):
            continue
        up, lo, k1, hi, k2 = m.groups()
        after = text[m.end():m.end() + 25]
        if _NOT_PAY_AFTER.match(after) or re.match(r"^\s*(lpa|lakhs?|lacs?)\b", after, re.I):
            continue
        lo_v = _amount(lo, k1)
        hi_v = _amount(hi, k2) if hi else lo_v
        if hi_v < lo_v:
            continue
        period = _period_after(text, m.end())
        if not period and not _pay_word_before(text, m.start()):
            continue
        if not period:
            period = "year" if lo_v >= 100000 else "month" if lo_v >= 5000 else ""
        if not period or (period == "year" and not 50000 <= lo_v <= 2e7) or (period == "month" and not 3000 <= lo_v <= 2e6):
            continue
        found.append((m.start(), Pay(lo_v, hi_v, "INR", period, bool(up))))
        taken.append((m.start(), m.end()))

    if found:
        return min(found, key=lambda x: x[0])[1]

    # 3. Other currencies, only next to a pay word or with a stated period.
    for m in _FOREIGN.finditer(text):
        up, cur, lo, k1, _cur2, hi, k2 = m.groups()
        if _NOT_PAY_AFTER.match(text[m.end():m.end() + 25]):
            continue
        lo_v = _amount(lo, k1)
        hi_v = _amount(hi, k2) if hi else lo_v
        if hi_v < lo_v or lo_v <= 0:
            continue
        period = _period_after(text, m.end())
        if not period:
            if not _pay_word_before(text, m.start()) or lo_v < 10000:
                continue
            period = "year"
        found.append((m.start(), Pay(lo_v, hi_v, _CURRENCY.get(cur.lower(), cur.upper()), period, bool(up))))
        break
    return found[0][1] if found else None


def job_pay(job) -> Pay | None:
    """Pay for a job: the figure in the posting first (it carries the
    period), then a pay field the job system filled in."""
    pay = extract_pay(job.description or "")
    if pay is not None:
        return pay
    lo, hi = int(job.salary_min or 0), int(job.salary_max or 0)
    if lo or hi:
        lo, hi = lo or hi, hi or lo
        return Pay(lo, hi, job.salary_currency or "INR", "year")
    return None


def pay_label(job) -> str:
    pay = job_pay(job)
    return pay.label() if pay is not None else NOT_STATED
