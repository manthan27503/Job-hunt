"""Integration tests for the LinkedIn routes added to tools/sync_server.py.

The server is started on an ephemeral port and every data/report path points at
pytest's tmp_path, so the real jobs.csv and drafts are never touched.
"""

from __future__ import annotations

import threading
from pathlib import Path

import httpx
import pytest

from updater import sync_jobs as sj
from tools import sync_server as ts


@pytest.fixture()
def receiver(monkeypatch, tmp_path: Path):
    data = tmp_path / "data"
    drafts = tmp_path / "drafts"
    data.mkdir()
    drafts.mkdir()
    for module in (sj, ts):
        monkeypatch.setattr(module, "DATA_DIR", data)
        monkeypatch.setattr(module, "DRAFTS_DIR", drafts)
    monkeypatch.setattr(sj, "JOBS_CSV", data / "jobs.csv")
    monkeypatch.setattr(sj, "STORE_FILE", data / "linkedin_recommended.json")
    monkeypatch.setattr(sj, "BACKUP_DIR", tmp_path / "backups" / "linkedin-opening")
    (drafts / "REPORT-latest.html").write_text(
        "<!doctype html><html><head></head><body>"
        "<section class='tab' id='tab-jobs'><h2>New today: verified open</h2></section>"
        "</body></html>",
        encoding="utf-8",
    )
    cfg = sj.load_config()
    cfg["settings"] = {**cfg["settings"], "llm_verify_ambiguous": False}
    monkeypatch.setattr(sj, "load_config", lambda: cfg)

    ts._WARMUP_DONE.set()
    server = ts._SyncHTTPServer(("127.0.0.1", 0), ts.SyncHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield base, data, drafts
    finally:
        server.shutdown()
        server.server_close()
        ts._WARMUP_DONE.clear()


def _job(**overrides):
    payload = {
        "jobId": "1234567890",
        "title": "Data Analyst",
        "company": "Google",
        "location": "Bengaluru, Karnataka, India",
        "work_mode": "Hybrid",
        "posted": "2 hours ago",
        "easy_apply": True,
        "company_verified": True,
        "employee_count": "10,001+ employees",
        "followers": "5M followers",
        "industry": "Software Development",
        "description": "SQL, Python, Power BI. 0-2 years.",
    }
    payload.update(overrides)
    return payload


def test_health_and_settings_routes(receiver):
    base, _, _ = receiver
    with httpx.Client(timeout=10) as client:
        health = client.get(f"{base}/health")
        assert health.status_code == 200
        assert health.json()["status"] == "online"

        settings = client.get(f"{base}/api/linkedin/settings")
        assert settings.status_code == 200
        assert "settings" in settings.json()

        providers = client.get(f"{base}/api/linkedin/providers")
        assert providers.status_code == 200
        assert isinstance(providers.json()["providers"], list)


def test_check_route_returns_verdict(receiver):
    base, _, _ = receiver
    with httpx.Client(timeout=20) as client:
        response = client.post(f"{base}/api/linkedin/check", json={"job": _job()})
    assert response.status_code == 200
    job = response.json()["job"]
    assert job["verdict"] == "keep"
    assert job["trust"] == "Verified MNC"


def test_recommended_route_injects_and_dedupes(receiver):
    base, data, drafts = receiver
    with httpx.Client(timeout=30) as client:
        first = client.post(f"{base}/api/linkedin/recommended", json={"jobs": [_job()]})
        assert first.status_code == 200
        assert first.json()["added"] == 1

        second = client.post(f"{base}/api/linkedin/recommended", json={"jobs": [_job()]})
        assert second.status_code == 200
        assert second.json()["duplicates"] == 1

        report = client.get(f"{base}/report")
        assert report.status_code == 200
        assert "LinkedIn Opening" in report.text

    assert (data / "jobs.csv").exists()
    assert (data / "linkedin_recommended.json").exists()
    assert "LinkedIn Opening" in (drafts / "REPORT-latest.html").read_text(encoding="utf-8")


def test_dry_run_route_does_not_persist(receiver):
    base, data, _ = receiver
    with httpx.Client(timeout=30) as client:
        response = client.post(
            f"{base}/api/linkedin/recommended",
            json={"jobs": [_job(company="Microsoft", jobId="2234567890")], "dry_run": True},
        )
    assert response.status_code == 200
    body = response.json()
    assert body["dry_run"] is True
    assert body["added"] == 1
    assert not (data / "linkedin_recommended.json").exists()
