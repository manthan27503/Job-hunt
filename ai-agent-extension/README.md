# Autopilot AI - Personal Tab Agent, Chat & Job Apply

A Chrome Side Panel AI assistant (like Claude in Chrome) for **any opened tab**, powered by **Dual AI Routing (NVIDIA NIM + Google Gemini Free Key)** with merged personal memory, Profile Vault, and automatic job-specific resume attachment from your Jobhunt database (`tools/sync_server.py`).

---

## ⚡ Key Capabilities

### 1. 💬 AI Chat & General Tab Autopilot (`tab-chat`, Default Tab)
- **Conversational Side Panel on Any Website:** Ask questions, summarize articles, extract tables/links, inspect screenshots, draft replies/emails directly into rich editors (`contenteditable`), or tell the agent to fill any form / survey / registration page step-by-step.
- **Safety Gate:** Automatically pauses and asks for confirmation in chat before clicking final Submit, Send, Post, Publish, Purchase, or Delete (unless your prompt explicitly instructs it to submit). Each approval authorizes only the confirmed action.
- **Dual-Engine AI Router (NVIDIA NIM + Google Gemini Free):**
  * **Auto Smart-Route + Cross-Provider Failover:** Routes screenshots/long pages to Gemini Vision or NVIDIA VL, deep reasoning to NVIDIA/Gemini, and automatically fails over between Gemini ↔ NVIDIA if either hits rate limits (`429`/`503`).

### 2. ⚡ Auto-Fill Tab & Direct Feed Runner (`tab-apply`)
- **Auto-Fill Tab:** Reads the active job tab (including embedded Greenhouse/Lever/Ashby/Workday iframes), fills fields using Custom Instructions + Profile Vault + Q&A Memory, and automatically fetches the **job-specific tailored PDF** from the Jobhunt database (`127.0.0.1:8765/api/resume`) by `job_id`, URL, or Company + Role.
- **Run Direct Feed:** Works through queued direct no-login ATS jobs from `data/jobs.csv` via the local sync server (`start_sync_server.bat`). **Skip Job** leaves the current application open and advances to the next job; **Stop Agent** stops the entire queue.
- **Resume Selector:** Keep **Auto-Match Best PDF** selected to attach each job's tailored PDF from the database automatically, or search and pin a specific PDF from your library.

### 3. ✍️ Cover Letter Generator (`tab-cover`)
- Automatically extracts Job Title, Company Name, and Job Description from your active browser tab.
- Generates a customized cover letter from your Profile Vault and custom instructions.
- **"📄 Download as PDF"** opens a print-ready executive letterhead using your Profile Vault contact details.

### 4. 🧠 Q&A Memory & Self-Improvement (`tab-qa`)
- **Real-Time Auto-Learning:** Automatically saves answers you type or edit on job portals, while filtering out sensitive credentials (OTPs, 2FA codes, PINs, Passwords, Bank Accounts, CVV, Card numbers, Govt IDs).
- **Import / Export & Workspace Sync:** Transfer backups in JSON or sync preset rules from `data/apply_answers.json`.

### 5. 🗄️ Profile Vault & ⚙️ Settings (`tab-vault`, `tab-settings`)
- Manage your personal facts, experience (`0.5 years / 6 months`), notice period, expected CTC, global custom instructions, API keys, and safety confirmation toggle.

---

## 🛠️ Installation & Reload in Google Chrome

1. Start the local Jobhunt bridge server so job-specific resumes from the database can be attached:
   ```
   start_sync_server.bat
   ```
2. Open **Google Chrome** and visit `chrome://extensions`.
3. Enable **Developer mode** in the top-right corner.
4. Click **Load unpacked** (or **🔄 Reload**) for `ai-agent-extension`.
5. Click the **Autopilot AI** extension icon in your Chrome toolbar to open the Side Panel.
