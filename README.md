# Basketball Film Room (CourtIQ)

AI basketball film analysis platform for **Hudl MP4** game and practice footage. Uses a deterministic multi-agent **Gemini** swarm (`gemini-2.5-flash` native video+audio watchers → Film Coordinator Jersey/Confidence Gate → `gemini-2.5-pro` specialist graders & Head Coach synthesizer) to generate calibrated **A–F Player Report Cards** and a **Head Coach Team Summary** published directly to Google Drive as native editable Google Docs.

## Key Capabilities
- **Hudl MP4 Ingestion (Tier 1, Zero GPU):** FFmpeg time-slices practices & games into overlapping windows while preserving audio (whistles, coach corrections, defensive talk) and supporting optional `left_half` / `right_half` 2x jersey-zoom crops. Clean `PerceptionPipeline` seam for adding Tier-2 Serverless CV later.
- **Practice & Scrimmage Mode:** Define timestamp blocks (e.g., `01:30–15:30`), pick a saved drill or **Scrimmage (Game Simulation)**, refine what to grade, and automatically save/version prompts in the reusable **Drill Library**.
- **Game Mode + Official Stats Grounding:** Upload multi-game `GameStats.csv` (or connect a Google Sheet) to select the matching `(Date, Opponent)` game, compute season averages/deltas, flag scorebook anomalies, and seed Film Investigation Leads.
- **Context-Aware Roster:** Separate **Game `#`** and **Practice `#`** per player (e.g., `#45` in practice, `#24` in games) plus one-click roster import from `GameStats.csv`.
- **Google Drive Routing & Coach-First Workflow:**
  - **Games** → `Basketball / Game Film Reports / <YYYY-MM-DD - Game vs Opponent>/`
  - **Practices** → `Basketball / Practice Film Reports / <YYYY-MM-DD - Practice Title>/`
  - Creates `00 - Head Coach Team Summary` + 1 editable Google Doc per player (with a shaded **Coach's Notes** box) and emails the coach digest.

---

## Quick Start with Docker (Recommended — Local & DigitalOcean)

### 1. Configure `.env`
```bash
cp .env.example .env
```
- Add your `GEMINI_API_KEY` for live native video+audio grading (leave blank to try everything immediately in **Demo Mode**).
- Add `GOOGLE_CLIENT_ID` & `GOOGLE_CLIENT_SECRET` (Google Cloud Console OAuth Web Client with Drive, Docs, Sheets, and Gmail APIs enabled) to publish native Google Docs directly into your Drive folders.

### 2. Run with Docker Compose
```bash
docker compose up -d --build
```
Open `http://localhost:8080`. All persistent data (SQLite DB, uploaded Hudl MP4s, OAuth token, local report mirrors) lives in `./data`.

### 3. Deploying to a DigitalOcean Droplet
1. Provision a **2 vCPU / 4 GB RAM** Ubuntu droplet (no GPU needed for Tier 1) with Docker installed.
2. Clone the repo and create `.env` with your production domain:
   ```bash
   FRONTEND_URL=https://film.yourdomain.com
   GOOGLE_REDIRECT_URI=https://film.yourdomain.com/api/settings/google/callback
   CORS_ORIGINS=https://film.yourdomain.com
   APP_PORT=8080
   ```
3. Run `docker compose up -d --build` and place your HTTPS reverse proxy (Caddy / Nginx / Traefik) in front of port `8080` (make sure your outer proxy also allows large MP4 uploads, e.g., `client_max_body_size 4G`).
4. Add `https://film.yourdomain.com/api/settings/google/callback` to **Authorized redirect URIs** in Google Cloud Console.

---

## Local Development (Without Docker)

**Backend (Python 3.12 + FFmpeg):**
```bash
cd backend
uv venv .venv && uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/uvicorn app.main:app --reload --port 8000
```

**Frontend (Node 22):**
```bash
cd frontend
npm install
npm run dev
```

**Run Tests:**
```bash
cd backend
.venv/bin/pytest -v
```
