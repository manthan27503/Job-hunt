"""The visible browser part of `jobhunt apply`.

For each job it opens the form in its own Microsoft Edge window (a fresh
profile with none of your normal sign-ins or cookies), uploads the resume,
types the answers from applying.forms, and then waits. You check the form,
answer what is left, deal with any check the site shows, and click Submit
yourself. The agent never clicks Submit and never tries to get past a bot
check; it only watches for the site's own confirmation page.
"""

from __future__ import annotations

import queue as _queue
import re
import sys
import threading
import time
from dataclasses import dataclass, field

from applying.forms import (
    ACCOUNT,
    APPLIED,
    COULDNT,
    NEEDS_YOU,
    NOT_FINISHED,
    FormField,
    Plan,
    Profile,
    closed_reason,
    confirmed,
    form_url,
    pick_option,
    plan_form,
    short_label,
    site_of,
    smartrecruiters_ids,
)
from core.models import Job

# Reads every field on the page and tags it with data-jh so Python can find it
# again. Radio buttons and same-name tick boxes become one question each.
COLLECT_JS = r"""
() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const textOf = node => { if (!node) return ''; const c = node.cloneNode(true);
    c.querySelectorAll('input, select, textarea, option, ul, [role=listbox], [role=option]').forEach(n => n.remove());
    return clean(c.innerText || c.textContent); };
  // The nearest label written just before the field(s), looking only inside
  // the field's own small container, so another question's label is never used.
  const LABELS = 'label, legend, .application-label, [class*=question], [class*=label]';
  const preceding = members => {
    const first = members[0];
    let p = first.parentElement;
    while (p && !members.every(x => p.contains(x))) p = p.parentElement;
    for (let i = 0; i < 3 && p && p !== document.body; i++, p = p.parentElement) {
      const others = Array.from(p.querySelectorAll('input, select, textarea')).filter(x => !members.includes(x)
        && !['hidden', 'submit', 'button'].includes((x.getAttribute('type') || '').toLowerCase()));
      if (others.length) return '';  // container holds another question; stop
      let best = '';
      for (const l of p.querySelectorAll(LABELS)) {
        if (members.some(x => l.contains(x) || (l.tagName === 'LABEL' && l.control === x))) continue;
        if (!(l.compareDocumentPosition(first) & Node.DOCUMENT_POSITION_FOLLOWING)) continue;
        const t = textOf(l); if (t) best = t;
      }
      if (best) return best;
    }
    return '';
  };
  const labelOf = el => {
    let t = '';
    if (el.labels && el.labels.length) t = Array.from(el.labels).map(textOf).join(' ');
    const lb = el.getAttribute('aria-labelledby');
    if (!t && lb) t = lb.split(/\s+/).map(id => textOf(document.getElementById(id))).join(' ');
    if (!t) t = el.getAttribute('aria-label') || '';
    if (!t) t = preceding([el]);
    if (!t) t = el.getAttribute('placeholder') || '';
    return clean(t).slice(0, 300);
  };
  const groupLabel = el => {
    const fs = el.closest('fieldset'); if (fs) { const lg = fs.querySelector('legend'); if (lg) return textOf(lg); }
    const members = el.name ? Array.from(document.querySelectorAll('input')).filter(x => x.name === el.name) : [el];
    return members.length > 1 ? preceding(members) : '';
  };
  const required = (el, label) => !!(el.required || el.getAttribute('aria-required') === 'true'
      || /[*✱]/.test(label) || (el.closest('[class*=required]') !== null));
  // Helper boxes some forms hide next to a drop-down (only there for validation).
  const helper = el => el.getAttribute('aria-hidden') === 'true' || getComputedStyle(el).opacity === '0';
  let n = 0;
  const tag = el => { if (!el.dataset.jh) el.dataset.jh = 'f' + Date.now().toString(36) + (n++); return el.dataset.jh; };
  const out = []; const groups = {};
  for (const el of document.querySelectorAll('input, select, textarea')) {
    const type = (el.getAttribute('type') || el.tagName).toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset', 'search'].includes(type)) continue;
    if (type === 'password') { if (vis(el)) out.push({kind: 'password', idx: tag(el), label: '', name: '', required: false, filled: false, options: []}); continue; }
    if (type !== 'file' && (!vis(el) || helper(el))) continue;
    if (type === 'radio' || type === 'checkbox') {
      const key = type + ':' + (el.name || tag(el));
      const opt = clean(el.labels && el.labels.length ? textOf(el.labels[0]) : (el.getAttribute('aria-label') || el.value));
      if (!groups[key]) { groups[key] = {kind: type, idx: tag(el), label: groupLabel(el) || opt, name: el.name || '',
          required: false, filled: false, options: [], ids: []}; out.push(groups[key]); }
      const g = groups[key]; g.options.push(opt); g.ids.push(tag(el));
      g.required = g.required || required(el, g.label); g.filled = g.filled || el.checked;
      continue;
    }
    const label = labelOf(el);
    let kind = el.tagName === 'SELECT' ? 'select' : el.tagName === 'TEXTAREA' ? 'textarea' : type;
    let filled = !!clean(el.value);
    if (el.getAttribute('role') === 'combobox' && el.tagName === 'INPUT') {
      kind = 'combobox';
      const box = el.closest('[class*=control], [class*=select]');
      filled = filled || !!(box && box.querySelector('[class*=single-value], [class*=singleValue], [class*=multi-value]'));
    }
    if (kind === 'select') filled = el.selectedIndex > 0 && !!clean(el.value);
    if (kind === 'file') filled = el.files && el.files.length > 0;
    out.push({kind, idx: tag(el), label, name: el.name || el.id || '', required: required(el, label), filled,
              options: kind === 'select' ? Array.from(el.options).map(o => clean(o.text)) : [], ids: []});
  }
  return out;
}
"""

APPLY_BUTTON = re.compile(r"i'?m interested|apply( now| for this job)?$|^apply", re.I)


@dataclass
class Attempt:
    result: str
    reason: str = ""
    filled: list[str] = field(default_factory=list)
    unanswered: list[str] = field(default_factory=list)
    stop: bool = False   # you asked to stop the whole session


class Keys:
    """Lines typed in the terminal, read on a background thread so the agent
    can watch the browser and the keyboard at the same time."""

    def __init__(self):
        self.q: _queue.Queue[str] = _queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in sys.stdin:
            self.q.put(line.strip().lower())
        self.q.put("eof")

    def drain(self):
        while not self.q.empty():
            self.q.get_nowait()

    def get(self) -> str | None:
        try:
            return self.q.get_nowait()
        except _queue.Empty:
            return None


def _fields(page) -> tuple[list[FormField], dict[str, list[str]], bool]:
    raw = page.evaluate(COLLECT_JS)
    sign_in = any(r["kind"] == "password" for r in raw)
    ids = {r["idx"]: r.get("ids") or [] for r in raw}
    fields = [FormField(idx=r["idx"], kind=r["kind"], label=r["label"], name=r["name"], required=r["required"],
                        filled=r["filled"], options=r["options"]) for r in raw if r["kind"] != "password"]
    return fields, ids, sign_in


def _has_form(fields: list[FormField]) -> bool:
    kinds = {f.kind for f in fields}
    return "file" in kinds or ("email" in kinds) or sum(1 for f in fields if f.kind in ("text", "email", "tel")) >= 2


def _body(page) -> str:
    try:
        return page.inner_text("body", timeout=3000)
    except Exception:  # noqa: BLE001
        return ""


class ApplySession:
    """One Edge window for the whole session; one tab per job."""

    def __init__(self, profile: Profile, say, wait_minutes: int = 20, headless: bool = False, keys: Keys | None = None):
        from playwright.sync_api import sync_playwright

        self.profile = profile
        self.say = say
        self.wait_s = wait_minutes * 60
        self._pw = sync_playwright().start()
        self.browser = self._pw.chromium.launch(channel="msedge", headless=headless, args=["--start-maximized"])
        self.context = self.browser.new_context(no_viewport=True)
        self.keys = keys if keys is not None else Keys()

    def close(self):
        for fn in (self.context.close, self.browser.close, self._pw.stop):
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass

    @property
    def alive(self) -> bool:
        return self.browser.is_connected()

    # -- one job ---------------------------------------------------------------

    def run(self, job: Job, resume_pdf: str, cover_note: str) -> Attempt:
        site = site_of(job.job_url)
        before = set(self.context.pages)
        page = self.context.new_page()
        try:
            return self._run(page, job, site, resume_pdf, cover_note)
        finally:
            for p in self.context.pages:  # this job's tabs, including any the site opened
                if p not in before:
                    try:
                        p.close()
                    except Exception:  # noqa: BLE001
                        pass

    def _open(self, page, job: Job, site: str):
        """Open the form page. Returns (page holding the form, reason it cannot be applied to)."""
        url = form_url(job.job_url, site)
        resp = page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2500)
        why = closed_reason(resp.status if resp else 0, _body(page))
        if why or site != "smartrecruiters":
            return page, why
        btn = page.get_by_role("link", name=APPLY_BUTTON).or_(page.get_by_role("button", name=APPLY_BUTTON))
        if btn.count() == 0:
            company, pid = smartrecruiters_ids(job.job_url)
            return page, f"no apply button found on the SmartRecruiters page ({company} {pid})"
        before = set(self.context.pages)
        href = btn.first.get_attribute("href") or ""
        if href.startswith("http"):
            resp = page.goto(href, wait_until="domcontentloaded", timeout=60000)
        else:
            resp = None
            btn.first.click()  # opens the application form; this is not Submit
        page.wait_for_timeout(3000)
        opened = [p for p in self.context.pages if p not in before]
        if opened:
            page = opened[-1]
            page.wait_for_load_state("domcontentloaded", timeout=60000)
        return page, closed_reason(resp.status if resp else 0, _body(page))

    def _wait_for_form(self, page) -> tuple[list[FormField], dict, bool]:
        """Fields on the page. Gives you up to 90 seconds to clear a check the
        site shows before the form appears (the agent does not touch it)."""
        deadline = time.monotonic() + 90
        told = False
        while True:
            fields, ids, sign_in = _fields(page)
            if sign_in or _has_form(fields) or time.monotonic() > deadline or page.is_closed():
                return fields, ids, sign_in
            if not told:
                self.say("  No form yet. If the window shows a check, complete it there; waiting up to 90 seconds.")
                told = True
            page.wait_for_timeout(2000)

    def _fill(self, page, plan: Plan, ids: dict) -> tuple[list[str], list[str]]:
        """Type the planned answers. Returns (filled labels, labels that failed)."""
        done, failed = [], []
        for f, path in plan.upload:
            try:
                page.locator(f"[data-jh='{f.idx}']").set_input_files(path)
                done.append(short_label(f.label or "resume"))
            except Exception:  # noqa: BLE001
                failed.append(short_label(f.label or "resume"))
        if plan.upload:
            page.wait_for_timeout(3000)  # some sites read the resume and fill fields themselves
        for f, value in plan.fill:
            loc = page.locator(f"[data-jh='{f.idx}']")
            try:
                if f.kind == "select":
                    loc.select_option(label=value)
                elif f.kind in ("radio", "checkbox"):
                    opt_ids = ids.get(f.idx) or []
                    i = f.options.index(value)
                    page.locator(f"[data-jh='{opt_ids[i]}']").check()
                elif f.kind == "combobox":
                    if not self._combobox(page, loc, plan.alts.get(f.idx) or [value]):
                        failed.append(short_label(f.label))
                        continue
                else:
                    if (loc.input_value() or "").strip():
                        continue  # filled meanwhile (for example from the resume); keep it
                    loc.fill(value)
                done.append(short_label(f.label or f.name))
            except Exception:  # noqa: BLE001
                failed.append(short_label(f.label or f.name))
        return done, failed

    def _combobox(self, page, loc, values: list[str]) -> bool:
        """Type into a search-as-you-type list and click the option that matches.
        Never presses Enter, so the form cannot be sent by accident."""
        for value in values:
            loc.click()
            loc.fill(value)
            page.wait_for_timeout(1500)
            opts = page.locator("[role=option]:visible")
            texts = [t.strip() for t in opts.all_inner_texts()]
            choice = pick_option(texts, value)
            if choice:
                opts.nth(texts.index(choice)).click()
                return True
            loc.fill("")
        page.keyboard.press("Escape")
        return False

    def _run(self, page, job: Job, site: str, resume_pdf: str, cover_note: str) -> Attempt:
        try:
            page, why = self._open(page, job, site)
        except Exception as exc:  # noqa: BLE001
            return Attempt(COULDNT, f"page did not open: {type(exc).__name__}: {str(exc)[:120]}")
        if why:
            return Attempt(COULDNT, why)
        if ACCOUNT.search(_body(page)):
            return Attempt(COULDNT, "the form asks you to sign in or create an account")

        fields, ids, sign_in = self._wait_for_form(page)
        if page.is_closed():
            return Attempt(NOT_FINISHED, "window closed before the form loaded")
        if sign_in:
            return Attempt(COULDNT, "the form asks you to sign in or create an account")
        if not _has_form(fields):
            return Attempt(COULDNT, "no application form found on the page")

        # Resume first (some sites fill fields from it), then read the form again.
        first = plan_form(fields, self.profile, resume_pdf, cover_note, job)
        up_done, up_failed = self._fill(page, Plan(upload=first.upload), ids)
        fields, ids, _ = _fields(page)
        plan = plan_form(fields, self.profile, "", cover_note, job)
        done, failed = self._fill(page, Plan(fill=plan.fill, alts=plan.alts), ids)
        done, failed = up_done + done, up_failed + failed
        fields, ids, _ = _fields(page)
        left = [short_label(f.label or f.name) for f in plan_form(fields, self.profile, "", "", job).left
                if not f.filled]
        if not first.upload:
            left.insert(0, "Resume upload (no resume field recognised; attach it yourself)")
        left += [x for x in failed if x not in left]

        self.say(f"  Filled {len(done)}: {', '.join(done) or 'nothing'}")
        if left:
            self.say(f"  [yellow]Needs you ({len(left)}):[/yellow] " + "; ".join(left))
        self.say("  Check the whole form in the Edge window, answer anything left, then click Submit there.")
        self.say("  The agent never clicks Submit. Press Enter here to skip this job, or type q and Enter to stop.")
        baseline = _body(page)
        return self._watch(page, done, left, baseline)

    def _watch(self, page, done: list[str], left: list[str], baseline: str) -> Attempt:
        self.keys.drain()
        deadline = time.monotonic() + self.wait_s
        unfinished = NEEDS_YOU if left else NOT_FINISHED
        while True:
            if page.is_closed() or not self.alive:
                return Attempt(unfinished, "window closed before Submit", done, left, stop=not self.alive)
            try:
                if confirmed(page.url, _body(page), baseline):
                    return Attempt(APPLIED, "", done, left)
            except Exception:  # noqa: BLE001
                pass  # page navigating; look again
            key = self.keys.get()
            if key is not None:
                stop = key in ("q", "quit", "stop", "eof")
                return Attempt(unfinished, "you stopped the session" if stop else "you skipped it", done, left,
                               stop=stop)
            if time.monotonic() > deadline:
                return Attempt(unfinished, f"no Submit within {self.wait_s // 60} minutes", done, left)
            try:
                page.wait_for_timeout(1000)
            except Exception:  # noqa: BLE001
                time.sleep(1)
