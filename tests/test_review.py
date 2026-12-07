"""Offline tests for the post-run review and the pytest-gated self-heal."""

import difflib
from datetime import date, timedelta

from intelligence import review as review_mod
from intelligence.review import (
    Snapshot,
    apply_patch,
    build_snapshot,
    diagnose,
    link_review,
    propose_patch,
    review,
)


class FakeLLM:
    def __init__(self, available=True, text="## Root cause\n\nA mocked diagnosis.",
                 json_response=None):
        self._available = available
        self.text = text
        self.json_response = json_response
        self.prompts = []
        self.kwargs = []

    def available(self):
        return self._available

    def generate(self, prompt, **kwargs):
        self.prompts.append(prompt)
        self.kwargs.append(kwargs)
        return self.text

    def generate_json(self, prompt, **kwargs):
        self.prompts.append(prompt)
        self.kwargs.append(kwargs)
        return self.json_response


def _snap(tracebacks=None, warnings=None):
    return Snapshot(
        generated_at="2026-11-30 15:00",
        tracebacks=tracebacks or [],
        warnings=warnings or [],
        source_notes=["workday: 1 run(s), collected 0, relevant 0, failed 1"],
        unhealthy=["workday|acme: fail_days=4"],
        report_excerpt="# Job report",
        external_only=not tracebacks,
    )


def test_snapshot_collects_tracebacks_drops_and_health(settings):
    traceback = (
        'Traceback (most recent call last):\n'
        '  File "C:\\repo\\collectors\\workday.py", line 12, in fetch\n'
        "    raise RuntimeError('boom')\n"
        "RuntimeError: boom"
    )
    (settings.log_dir / "errors.log").write_text(traceback, encoding="utf-8")
    (settings.log_dir / "jobhunt.log").write_text(
        "2026-11-30 14:44:14,497 WARNING workday failed: HTTP 429 challenge\n",
        encoding="utf-8",
    )
    (settings.data_dir / "source_stats.json").write_text(
        '{"rows": ['
        f'{{"date": "{(date.today() - timedelta(days=4)).isoformat()}", "source": "workday", "collected": 100, "relevant": 5, "status": "ok"}},'
        f'{{"date": "{(date.today() - timedelta(days=3)).isoformat()}", "source": "workday", "collected": 100, "relevant": 5, "status": "ok"}},'
        f'{{"date": "{date.today().isoformat()}", "source": "workday", "collected": 3, "relevant": 0, "status": "fail"}}'
        "]}",
        encoding="utf-8",
    )
    (settings.data_dir / "source_health.json").write_text(
        '{"targets": {"workday|acme": {"fail_days": 4, "gone_days": 0, '
        '"last_problem": "HTTP 429"}}}',
        encoding="utf-8",
    )
    (settings.draft_dir / "REPORT-latest.md").write_text("# Job report\n\nAt a glance", encoding="utf-8")

    snapshot = build_snapshot(settings)

    assert snapshot.tracebacks and "RuntimeError: boom" in snapshot.tracebacks[0]
    assert snapshot.has_code_bug()
    assert any("DROP" in note for note in snapshot.source_notes)
    assert any("workday|acme" in row for row in snapshot.unhealthy)
    assert "Job report" in snapshot.report_excerpt
    assert "Repeated warnings" in snapshot.to_text()
    assert "collectors\\workday.py" in snapshot.to_text()


def test_snapshot_marks_pure_rate_limits_as_external(settings):
    (settings.log_dir / "jobhunt.log").write_text(
        "2026-11-30 14:44:14,497 WARNING workday failed: HTTP 429 cf-mitigated challenge\n",
        encoding="utf-8",
    )
    snapshot = build_snapshot(settings)
    assert snapshot.tracebacks == []
    assert snapshot.external_only is True
    assert snapshot.has_code_bug() is False


def test_stale_tracebacks_are_ignored(settings):
    old = (date.today() - timedelta(days=30)).isoformat()
    today = date.today().isoformat()
    (settings.log_dir / "errors.log").write_text(
        f"{old} 10:00:00,000 ERROR old failure\n"
        "Traceback (most recent call last):\n"
        "  File \"C:\\repo\\old.py\", line 1, in old\n"
        "ValueError: old bug\n"
        f"{today} 10:00:00,000 ERROR new failure\n"
        "Traceback (most recent call last):\n"
        "  File \"C:\\repo\\new.py\", line 1, in new\n"
        "ValueError: new bug\n",
        encoding="utf-8",
    )
    snapshot = build_snapshot(settings)
    assert len(snapshot.tracebacks) == 1
    assert "new bug" in snapshot.tracebacks[0]


def test_plain_429_is_still_recognised_as_external(settings):
    (settings.log_dir / "jobhunt.log").write_text(
        "2026-11-30 14:44:14,497 WARNING workday unavailable (HTTP 429), trying next model\n",
        encoding="utf-8",
    )
    snapshot = build_snapshot(settings)
    assert any("429" in warning for warning in snapshot.warnings)
    assert snapshot.external_only is True


def test_warning_patterns_keep_model_names(settings):
    (settings.log_dir / "jobhunt.log").write_text(
        "2026-11-30 14:44:14,497 WARNING jobhunt NVIDIA "
        "nvidia/nemotron-3.5-lightning-30b-a3b request failed: The read operation timed out\n",
        encoding="utf-8",
    )
    snapshot = build_snapshot(settings)
    assert any("nemotron-3.5-lightning-30b-a3b" in w for w in snapshot.warnings)


def test_diagnose_uses_deep_tier_with_grounded_context(settings):
    fake = FakeLLM(text="## Root cause\n\nA real diagnosis.")
    snapshot = _snap(tracebacks=["Traceback... ValueError: boom"])
    text, used = diagnose(snapshot, settings, fake, brain=None)
    assert used is True
    assert text.startswith("## Root cause")
    assert fake.kwargs[0]["task"] == "deep"
    assert fake.kwargs[0]["prompt_version"] == "review.v1"
    assert "Diagnostic snapshot" in fake.prompts[0]


def test_diagnose_falls_back_when_model_is_unavailable(settings):
    text, used = diagnose(_snap(tracebacks=["Traceback..."]), settings, FakeLLM(available=False))
    assert used is False
    assert "## Root cause" in text
    assert "## Code leads" in text


def test_review_writes_file_and_links_report(settings):
    (settings.draft_dir / "REPORT-latest.md").write_text("# Job report\n", encoding="utf-8")
    fake = FakeLLM()
    result = review(settings, llm=fake, brain=None)
    assert result.path.exists()

    body = result.path.read_text(encoding="utf-8")
    assert "## Root cause" in body
    assert "## Appendix: diagnostic snapshot" in body

    report_text = (settings.draft_dir / "REPORT-latest.md").read_text(encoding="utf-8")
    assert "jobhunt-review" in report_text
    assert "REVIEW-latest.md" in report_text
    assert report_text.count("## Post-run review") == 1
    assert link_review(settings) is True
    # Linking twice must not duplicate the section.
    assert (settings.draft_dir / "REPORT-latest.md").read_text(
        encoding="utf-8"
    ).count("## Post-run review") == 1


def test_propose_patch_writes_unified_diff(settings, tmp_path, monkeypatch):
    monkeypatch.setattr(review_mod, "ROOT", tmp_path)
    bug = tmp_path / "pkg" / "bug.py"
    bug.parent.mkdir(parents=True)
    bug.write_text("def f():\n    return 1\n", encoding="utf-8")

    snapshot = _snap(tracebacks=[
        f'Traceback (most recent call last):\n  File "{bug}", line 2, in f\n    return 1\n'
    ])
    fake = FakeLLM(json_response={
        "file": "pkg/bug.py",
        "reason": "handle the empty case",
        "content": "def f():\n    return 2\n",
    })
    patch, reason, error = propose_patch(snapshot, fake, settings)

    assert error == ""
    assert reason == "handle the empty case"
    assert patch is not None and patch.exists()
    assert patch.parent == settings.draft_dir / "patches"
    diff = patch.read_text(encoding="utf-8")
    assert "--- a/pkg/bug.py" in diff
    assert "+    return 2" in diff
    assert bug.read_text(encoding="utf-8") == "def f():\n    return 1\n"


def test_propose_patch_refuses_without_a_code_traceback(settings):
    fake = FakeLLM()
    patch, _reason, error = propose_patch(_snap(), fake, settings)
    assert patch is None
    assert "no Python traceback" in error


def test_apply_patch_reverts_when_tests_fail(settings, tmp_path, monkeypatch):
    monkeypatch.setattr(review_mod, "ROOT", tmp_path)
    bug = tmp_path / "pkg" / "bug.py"
    bug.parent.mkdir(parents=True)
    original = "def f():\n    return 1\n"
    bug.write_text(original, encoding="utf-8")
    patch = tmp_path / "change.patch"
    patch.write_text("".join(difflib.unified_diff(
        original.splitlines(keepends=True),
        "def f():\n    return 2\n".splitlines(keepends=True),
        fromfile="a/pkg/bug.py",
        tofile="b/pkg/bug.py",
    )), encoding="utf-8")

    applied, reverted, summary = apply_patch(
        patch, settings, pytest_runner=lambda: (1, "3 passed, 1 failed, 0 errors")
    )
    assert applied is False
    assert reverted is True
    assert "1 failed" in summary
    assert bug.read_text(encoding="utf-8") == original


def test_apply_patch_keeps_change_when_tests_pass(settings, tmp_path, monkeypatch):
    monkeypatch.setattr(review_mod, "ROOT", tmp_path)
    bug = tmp_path / "pkg" / "bug.py"
    bug.parent.mkdir(parents=True)
    original = "def f():\n    return 1\n"
    fixed = "def f():\n    return 2\n"
    bug.write_text(original, encoding="utf-8")
    patch = tmp_path / "change.patch"
    patch.write_text("".join(difflib.unified_diff(
        original.splitlines(keepends=True),
        fixed.splitlines(keepends=True),
        fromfile="a/pkg/bug.py",
        tofile="b/pkg/bug.py",
    )), encoding="utf-8")

    applied, reverted, summary = apply_patch(
        patch, settings, pytest_runner=lambda: (0, "12 passed in 3.4s")
    )
    assert applied is True
    assert reverted is False
    assert "12 passed" in summary
    assert bug.read_text(encoding="utf-8") == fixed
    assert any((settings.data_dir.parent / "backups").rglob("bug.py"))
