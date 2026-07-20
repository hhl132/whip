# Whip

Civic-engagement web app. Self-contained — clone it, add a `.env`, and run. Two processes:

- **Web server** (Node/Express, port 3000) — serves the pages and proxies the Congress.gov API.
- **Extractor service** (Python/FastAPI, port 8000) — three jobs over Anthropic: (1) `/extract` turns a user's free-text description of what they care about into congressional policy areas with a for/against stance; (2) `/classify` maps a single bill onto its policy area **and** sub-issue; (3) `/summarize` writes a plain-language bill summary framed through a policy area and stance. Carries its own copy of the policy-area taxonomy (`extractor_service/data/`), so it needs nothing outside this folder.

## Prerequisites

- Node + npm
- Python 3.10+

## Setup

1. Copy the env template and add your two API keys:
   ```bash
   cp .env.example .env
   ```
   - `CONGRESS_API_KEY` — from https://api.congress.gov/sign-up/
   - `ANTHROPIC_API_KEY` — from https://console.anthropic.com/

   `.env` is gitignored; everyone uses their own keys.

2. Download `model.joblib` from the shared Google Drive and place it at `data/model.joblib`. `data/member_features.json` and `data/model_meta.json` are committed and don't need to be downloaded separately.

## Running

```bash
./run-dev.sh
```

First run installs Node deps (`npm install`), creates a local Python virtualenv at `.venv`, and installs the Python deps from `extractor_service/requirements.txt` — no manual setup. It then starts both servers. Open http://localhost:3000. Ctrl-C stops both.

To run them separately in two terminals:

```bash
.venv/bin/python extractor_service/server.py   # extractor, :8000
npm run dev                                     # web server, :3000
```

## Notes

- The user profile (age, ZIP, race, gender, interests) lives only in the browser's `localStorage` — there's no server-side profile store or database, and nothing profile-related is sent anywhere except the one-off `/api/extract` call used to detect interests from free text.
- Onboarding (`index.html`) collects a **ZIP code** and a free-text description, and runs the extractor on the description. Once a profile exists, the page opens read-only with an **Edit** button.
- **Reps by ZIP:** the dashboard turns the user's ZIP into their two senators (by state) via `GET /api/members/by-zip?zip=`. This is a senators-only MVP — House representatives are intentionally not looked up or shown. The ZIP→state crosswalk and the portrait index are committed as static artifacts under `reference/` — no extra keys needed. See [`reference/README.md`](reference/README.md) for column formats and provenance. Photos come from Congress.gov, falling back to [voteview/member_photos](https://github.com/voteview/member_photos).
- **Upcoming bills are placeholder data (demo only).** The dashboard's "Upcoming Bills" come from a hardcoded `MOCK_BILLS` array in `dashboard.html` — the bill IDs, titles, summaries, and dates are all invented (dated in the near future so they read as upcoming). Any overlap with a real bill number is coincidental. Everything *around* the bills is real: reps are live from Congress.gov, and each mock bill is genuinely run through the extractor's `/classify` and `/summarize` (real model calls) and matched against the user's interests. To go live, swap `MOCK_BILLS` for `fetchFloorBills()` (`app.js`), which calls `GET /api/bills/floor` — bills already at the Calendars/Floor stage — then feed those through the same classify → sub-issue filter → summarize flow the dashboard already uses.
- **Vote predictions are a stand-in.** The "who will vote against your interest" banner is driven by `buildPredictions()` in `dashboard.html`, a deterministic dummy keyed to the real reps. Its shape — `{ bill, legislator, position }` — is the contract for the real per-representative prediction model; swap that one function and nothing downstream changes.
- **Reset easter egg:** click the "Whip" logo 5× to wipe the saved profile from `localStorage` and return to onboarding — handy for testing different policy-area extractions. Bill classifications are cached separately in `localStorage` and are *not* cleared by the reset.

## Deployment

See [`deploy/DEPLOY.md`](deploy/DEPLOY.md) for the full EC2 walkthrough (instance + security group, bootstrap script, systemd services, nginx, HTTPS).
