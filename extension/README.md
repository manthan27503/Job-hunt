# Jobhunt LinkedIn Recommended Openings extension

Manifest V3 extension for Chrome / Edge. It reads the LinkedIn Recommended job
list you are already logged into, clicks each card, extracts the visible job
details, and posts the batch to the local jobhunt receiver.

## Load it

1. `chrome://extensions` → **Developer mode** → **Load unpacked**.
2. Choose this `extension/` folder.
3. Start the receiver first: `start_sync_server.bat` in the jobhunt root.

## Use it

1. Open <https://www.linkedin.com/jobs/collections/recommended/>.
2. Click the extension icon → **Scan this tab**.
3. Watch **Scanned / Easy Apply / Added / Duplicates / Filtered / Kept**.
4. Open the report from the popup footer or `http://127.0.0.1:8765/report`.

The full setup, filtering rules, trust list, free LLM fallback chain and
troubleshooting are in [`../updater/README.md`](../updater/README.md).

## Files

| File | Purpose |
|---|---|
| `manifest.json` | MV3 manifest, LinkedIn + localhost host permissions |
| `background.js` | Service worker; the only code that fetches the receiver |
| `content.js` | LinkedIn list scrolling, card clicks, detail-pane parsing, Easy Apply detection |
| `popup.html` / `popup.js` | Counters, scan/stop/sync controls, settings, provider status, results |

The content script does **not** apply to jobs. It only reads the detail pane.
Filtering, deduplication, backups and HTML injection happen in
`updater/sync_jobs.py` on this computer.
