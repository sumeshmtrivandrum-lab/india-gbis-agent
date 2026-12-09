# india-tender-agent

A free daily tracker that scrapes Indian central and state government procurement portals, keeps only AI and software development tenders, and publishes them as a web page every morning at 06:30 IST.

**Daily page:** https://sumeshmtrivandrum-lab.github.io/india-tender-agent/

It costs nothing to run: GitHub Actions and GitHub Pages are free for public repositories, and the default scoring uses keyword rules, so no API key is needed.

What it does on each run:

1. **Scrapes** about 50 portals concurrently (async httpx and headless Chromium).
2. **Deduplicates** everything in SQLite (`tenders.db`) by `(portal_id, tender_ref_no)`. A state tender mirrored on CPPP (same GePNIC Tender ID) is counted once.
3. **Pre-filters** new tenders with a keyword filter (`tender_agent/keywords.py`), so civil works and supplies are dropped early.
4. **Scores** candidates from 1 to 10 with free keyword rules (`tender_agent/scorer.py`). It drops hardware supply, manpower and civil tenders, and fills in the department, reference number, estimated value, EMD, deadline, scope and EMD exemption from the portal's own detail page.
5. **Publishes** a web page with all open tenders from the last 30 days, newest first. It has search and filters for type (High-Priority AI 8 to 10, Custom Software 6 to 7), state and "new today", plus a portal health table. The same data is published as `tenders.json`.

Optional paid extras, both off by default:

* **Claude screening** (`USE_CLAUDE=true` plus `ANTHROPIC_API_KEY`). Claude reads each candidate with Structured Outputs and gives better scores, scope summaries and eligibility notes. The model is set by `CLAUDE_MODEL` (default `claude-sonnet-4-6`).
* **Email digest** (`EMAIL_ENABLED=true` plus SMTP or Resend settings). Sends the same results as an HTML email.

## Coverage

| Group | Portals | Scraper |
|---|---|---|
| Central | CPPP (`eprocure.gov.in/cppp`), CPSE e-Tenders (`etenders.gov.in`), Defence (`defproc.gov.in`) | `cppp`, `gepnic` |
| GeM | `bidplus.gem.gov.in` keyword search, falling back to CPPP's GeM mirror | `gem` |
| NIC GePNIC states/UTs | Kerala, Maharashtra, Tamil Nadu, Uttar Pradesh, West Bengal, Rajasthan, Madhya Pradesh, Odisha, Punjab, Haryana, Himachal, Uttarakhand, Jharkhand, Assam, Arunachal, Manipur, Meghalaya, Mizoram, Nagaland, Sikkim, Tripura, Goa, Delhi, J&K, Ladakh, Chandigarh, Puducherry, Andaman & Nicobar, Lakshadweep, DNH, Daman & Diu | `gepnic` (one shared parser) |
| Custom state portals | Karnataka KPPP, Telangana, Andhra Pradesh, Gujarat nProcure, Bihar eProc2 | Playwright (`kppp`, `telangana`, `andhra`, `nprocure`, `bihar`) |
| State IT nodal corporations | Keltron, KSIDC, ELCOT, Keonics, MahaIT, Webel/WTL, GIL, UPDESCO, RISL | `static` |

All portals live in [`portals.yaml`](portals.yaml). You can add, disable or retune a portal there without touching code.

### How each scraper works

* **GePNIC** (`tender_agent/scrapers/gepnic.py`): reads the public *Latest Active Tenders* list (no CAPTCHA), follows `Next` pages, and for keyword candidates opens the detail page in the same session to collect tender value, EMD, work description and pre-qualification. If that list is empty or gated, it walks *Tenders by Organisation*, IT and e-governance departments first.
* **CPPP**: the same table parser on `latestactivetendersnew/cpppdata?page=N`.
* **GeM**: gets the CSRF token from *All Bids*, then POSTs one full-text search per term (AI, chatbot, software development, and so on) to `/all-bids-data`.
* **Playwright portals** (`tender_agent/scrapers/browser.py`): opens the portal, clicks to the tender list, and reads tenders from both the JSON the page loads and the rendered tables. It pages through with `Next`.
* **IT corporations** (`tender_agent/scrapers/static_listing.py`): parses tender tables or tender/RFP/EOI links (usually PDFs) on each corporation's tenders page.

### Graceful failure

* **TLS quirks**: legacy renegotiation and weak ciphers are allowed. If a certificate chain is broken, the scraper retries once without verification and notes it in the health footer.
* **Timeouts**: each request is retried with backoff, and each portal has an overall time limit (`PORTAL_TIMEOUT`). Pages already scraped are kept.
* **CAPTCHA, login walls, maintenance and firewall pages** are detected and reported as `captcha`, `login_required`, `maintenance` or `blocked`. CAPTCHAs are never bypassed.
* **One failing portal never stops the run.** Every portal's status, tender count and message appear in the email footer.
* **Claude batches that fail** (only when Claude is enabled) stay unscored in the database and are retried on the next run.

## Important limits

* **Indian IP address.** Many `.gov.in` portals and GeM block foreign and cloud IP ranges, and GitHub-hosted runners are in the US. For reliable results, run the job from India: use a self-hosted runner (see below), an Indian VPS with cron, or set `SCRAPER_PROXY` to an Indian proxy.
* **Login gating.** Since early December 2026, third-party trackers report that many NIC GePNIC portals show tenders only to logged-in bidders. The agent detects this and reports `login_required`; the portals that still publish openly keep working. Check the health footer after your first run.
* **Selectors not yet tested live.** The build environment could not reach any `.gov.in` site, so the parsers are built from the portals' known page layouts and tested against saved sample pages (`tests/fixtures`). The Playwright scrapers for Karnataka, Telangana, Andhra Pradesh, Gujarat and Bihar, and the IT corporation URLs, are the most likely to need tuning in `portals.yaml` after the first real run.
* **Keyword scoring is approximate.** It can miss tenders with vague titles or misjudge mixed scopes. Enable Claude screening later if you want sharper results.
* **Session-bound links.** GePNIC detail links expire with the session. The page shows the Tender ID and a link to the portal's search page so you can always find the tender.

## Setup (local)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install --with-deps chromium
cp .env.example .env        # then fill in the values
python -m pytest -q         # offline tests, no network needed
```

Useful commands:

```bash
python main.py --list-portals
python main.py --open                                  # full run, then open site/index.html in your browser
python main.py --only kerala cppp --open               # just a few portals
python main.py --email                                 # also send the email digest (optional)
python main.py --test-email                            # check SMTP/Resend settings (optional)
```

## Configuration

All settings are environment variables (see [`.env.example`](.env.example)). None are required for the free mode.

| Variable | Purpose |
|---|---|
| `MIN_RELEVANCE_SCORE`, `HIGH_PRIORITY_SCORE` | Score thresholds for the two sections (default 6 and 8) |
| `SITE_DAYS` | Show open tenders first seen within this many days (default 30) |
| `SCRAPER_PROXY` (Actions secret) / `HTTPS_PROXY` | Optional Indian proxy for portals that block foreign IPs |
| `USE_CLAUDE`, `ANTHROPIC_API_KEY`, `CLAUDE_MODEL` | Optional Claude screening. Newer models such as `claude-sonnet-5-5` also work. |
| `EMAIL_ENABLED`, `EMAIL_PROVIDER`, `EMAIL_FROM`, `EMAIL_TO`, `SMTP_*`, `RESEND_API_KEY` | Optional email digest |

## Daily schedule with GitHub Actions

The workflow [`.github/workflows/daily-tenders.yml`](.github/workflows/daily-tenders.yml) runs at `0 1 * * *` UTC, which is **06:30 IST**, on every push to `main`, and by hand from the Actions tab. It scrapes, scores, and publishes the page to GitHub Pages. `tenders.db` is carried between runs with the Actions cache, so "new today" stays accurate.

One-time setup: in **Settings → Pages**, set **Source** to **GitHub Actions**.

**Running from India.** Install a [self-hosted runner](https://docs.github.com/en/actions/hosting-your-own-runners) on a machine in India and set the repository variable `RUNNER_LABEL` to its label (for example `self-hosted`). The same workflow then runs there and still publishes to Pages.

Notes: GitHub can start scheduled runs a few minutes late, and it pauses schedules in repositories with no activity for 60 days. Re-enable the workflow from the Actions tab if that happens.

## Without GitHub Actions

On any Linux machine in India, add a cron entry (times in the machine's timezone):

```cron
30 6 * * * cd /opt/india-tender-agent && .venv/bin/python main.py >> run.log 2>&1
```

Then open `site/index.html` in a browser. On Windows, use Task Scheduler to run `python main.py --open` each morning.

## Project layout

```
main.py                      CLI entry point
portals.yaml                 portal list and per-portal options
tender_agent/
  config.py                  settings from environment
  models.py                  RawTender, PortalStatus, Claude output schema
  http.py                    TLS handling, retries, CAPTCHA/login detection
  keywords.py                keyword pre-filter and GeM search terms
  db.py                      SQLite storage and dedupe
  scorer.py                  free keyword scoring (default)
  classifier.py              optional Claude Structured Outputs screening
  site.py                    daily web page (index.html, tenders.json)
  emailer.py                 optional email digest, SMTP and Resend
  pipeline.py                daily run orchestration
  scrapers/                  gepnic/cppp, gem, browser (Playwright), static_listing
  templates/                 web page and email templates
tests/                       offline tests with saved sample pages
```

## Tuning a portal

If a portal shows `empty` in the health footer, its layout probably differs. Run it alone with debug logging:

```bash
LOG_LEVEL=DEBUG python main.py --only telangana --no-classify
```

Then adjust its entry in `portals.yaml`: `start_urls`, `click_texts` or `table_selector` for Playwright portals, `urls` for IT corporations, or `mode: by_organisation` for GePNIC portals whose latest-tenders list is hidden.
