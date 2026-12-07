"""Import LinkedIn jobs and applications from the Chrome Extension export into Jobhunt automation.

Usage:
    python tools/import_linkedin.py [path_to_exported_file.jsonl]
"""

from __future__ import annotations

import glob
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path


def find_latest_export() -> Path | None:
    # 1. Check data/ directory
    candidates = glob.glob("data/jobhunt_linkedin_applications*.jsonl")
    
    # 2. Check user's Downloads folder
    user_home = Path.home()
    downloads_candidates = glob.glob(str(user_home / "Downloads" / "jobhunt_linkedin_applications*.jsonl"))
    candidates.extend(downloads_candidates)

    if not candidates:
        return None

    # Pick the most recently modified file
    candidates.sort(key=os.path.getmtime, reverse=True)
    return Path(candidates[0])


def main() -> None:
    export_file = None
    if len(sys.argv) > 1:
        export_file = Path(sys.argv[1])
    else:
        export_file = find_latest_export()

    if not export_file or not export_file.exists():
        print("❌ No LinkedIn export file found.")
        print("Tip: Click '📥 Export to Jobhunt' on the LinkedIn tab in the Autopilot extension.")
        print("Then run: python tools/import_linkedin.py <path_to_exported_file.jsonl>")
        return

    print(f"📂 Reading LinkedIn export from: {export_file}")

    # Read existing applications.jsonl
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from tools.sync_server import _sync_to_workspace

    imported_applied = 0
    imported_opps = 0

    with open(export_file, "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            try:
                item = json.loads(line)
                opp = {
                    "company": item.get("company", ""),
                    "title": item.get("role") or item.get("title") or "",
                    "url": item.get("url", ""),
                    "location": item.get("location", "India"),
                    "status": "APPLIED" if item.get("result") == "applied" else "OPPORTUNITY",
                    "easyApply": "easy apply" in (item.get("reason") or "").lower(),
                    "specialMention": bool(item.get("special_mention", False)),
                    "matchScore": item.get("match_score", ""),
                    "matchedSkills": item.get("matched_skills", []),
                    "experienceVerdict": item.get("experienceVerdict", "0-1 yrs / Entry Level"),
                }
                res = _sync_to_workspace(opp)
                if res.get("applied"):
                    imported_applied += 1
                else:
                    imported_opps += 1
            except Exception as e:
                print(f"⚠️ Error parsing line: {e}")

    print("✅ Sync complete!")
    print(f"   • Applied jobs synced: {imported_applied}")
    print(f"   • Saved opportunities synced to data/jobs.csv & data/jobs.db: {imported_opps}")


if __name__ == "__main__":
    main()
