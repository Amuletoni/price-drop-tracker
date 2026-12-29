# PriceDropTracker ES (v2 Cloud Edition)

Track product prices across Spanish online stores **automatically in the cloud** using **GitHub Pages + GitHub Actions**. Nothing needs to run on your computer.

## Why It Is Simple
- **No store URLs required:** Just type a product name (for example, `Samsung 990 PRO 2TB SSD`) and an optional target price in euros. It automatically searches Spanish retailers (`Amazon.es`, `Coolmod`, `Neobyte.es`, `Alternate.es`, `MediaMarkt ES`, `PcComponentes`, `Idealo.es`, plus DuckDuckGo ES fallback) and filters out accessories and wrong capacities.
- **Zero-SMTP email alerts:** Just type your email address right in the top bar. Alerts are delivered via [Resend](https://resend.com) HTTP API (`RESEND_API_KEY` secret) with no SMTP host, port, or app password.
- **Runs 24/7 on GitHub:** GitHub Actions checks prices every 30 minutes (and immediately whenever you add a product or click **Check Now**).

## One-Time Cloud Setup (2 Minutes)
1. **Push this repo to GitHub** and enable **GitHub Pages** (`Settings` -> `Pages` -> `Source: Deploy from a branch` -> `main` / `/docs`).
2. **Add your free Resend email key:**
   - Sign up free at [resend.com](https://resend.com) and create an API key.
   - In your GitHub repo, go to **Settings -> Secrets and variables -> Actions -> New repository secret**.
   - Name: `RESEND_API_KEY`, Value: your key.
3. **Open your live dashboard** (`https://<username>.github.io/<repo>/`):
   - Click **Connect GitHub** (paste a classic token with `repo` and `workflow` scopes).
   - Type your email in the top bar and click **Save**, then **Test**.
   - Type `Samsung 990 PRO 2TB SSD` and click **+ Track Everywhere**.

## Project Layout
- `docs/index.html`, `docs/app.js`: Cloud dashboard hosted on GitHub Pages.
- `.github/workflows/price_check.yml`: Scheduled 30-min GitHub Actions runner + on-demand check and test-email triggers.
- `state_runner.py`: JSON state engine (`data/state.json`), 14-day rolling median alerts, 24-hour cooldown, and concurrent-edit safe merging.
- `discovery.py`: Spanish multi-store product search, capacity matching, and anti-accessory filtering.
- `scraper.py`: JSON-LD (`@graph` + out-of-stock filtering), Meta/OpenGraph, store adapters, and EU/US price parser.
- `notifier.py`: Zero-SMTP Resend email API dispatcher.
- `tests/test_price_tracker.py`: Automated `pytest` suite.

## Running Tests
```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
