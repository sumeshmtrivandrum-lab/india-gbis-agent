# india-tender-agent

A daily agent that scrapes Indian central and state government procurement portals, keeps only AI and software development tenders, and emails a digest at 06:30 IST.

What it does on each run:

1. **Scrapes** about 50 portals concurrently (async httpx and headless Chromium).
2. **Deduplicates** everything in SQLite (`tenders.db`) by `(portal_id, tender_ref_no)`. A state tender mirrored on CPPP (same GePNIC Tender ID) is counted once.
3. **Pre-filters** new tenders with a cheap keyword filter (`tender_agent/keywords.py`), so civil works and supplies never reach the API.
4. **Screens** the remaining candidates with Claude (`claude-sonnet-4-6` by default) using Structured Outputs. Claude drops hardware, manpower and civil tenders, scores relevance from 1 to 10, and extracts the state, department, title, reference number, estimated value, EMD, deadline, technical scope, eligibility and MSME/Startup exemptions.
5. **Emails** a responsive HTML digest (SMTP or Resend) with two sections, High-Priority AI (8 to 10) and Custom Software (6 to 7), and a portal health footer.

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
* **Claude batches that fail** (rate limit or outage) stay unclassified in the database and are retried on the next run.

## Important limits

* **Indian IP address.** Many `.gov.in` portals and GeM block foreign and cloud IP ranges, and GitHub-hosted runners are in the US. For reliable results, run the job from India: use a self-hosted runner (see below), an Indian VPS with cron, or set `SCRAPER_PROXY` to an Indian proxy.
* **Login gating.** Since early December 2026, third-party trackers report that many NIC GePNIC portals show tenders only to logged-in bidders. The agent detects this and reports `login_required`; the portals that still publish openly keep working. Check the health footer after your first run.
* **Selectors not yet tested live.** The build environment could not reach any `.gov.in` site, so the parsers are built from the portals' known page layouts and tested against saved sample pages (`tests/fixtures`). The Playwright scrapers for Karnataka, Telangana, Andhra Pradesh, Gujarat and Bihar, and the IT corporation URLs, are the most likely to need tuning in `portals.yaml` after the first real run.
* **Session-bound links.** GePNIC detail links expire with the session. The email shows the Tender ID and a link to the portal's search page so you can always find the tender.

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
python main.py --test-email                                        # check SMTP/Resend settings
python main.py --only kerala cppp --no-classify --no-email         # scrape only, see portal health
python main.py --no-email --preview digest.html                    # full run, open digest.html in a browser
python main.py                                                     # full daily run
```

## Configuration

All settings are environment variables (see [`.env.example`](.env.example)). The essentials:

| Variable | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | Claude API key, from the [Claude Console](https://platform.claude.com/) |
| `CLAUDE_MODEL` | Default `claude-sonnet-4-6`. Newer models also work, for example `claude-sonnet-5-5` (cheaper per token than Sonnet 4.6) or `claude-opus-5-5`. |
| `EMAIL_PROVIDER` | `smtp` or `resend` |
| `EMAIL_FROM`, `EMAIL_TO` | Sender and comma-separated recipients |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY`, `SMTP_USER`, `SMTP_PASSWORD` | SMTP settings. For Gmail use `smtp.gmail.com`, `587`, `starttls` and an [App Password](https://myaccount.google.com/apppasswords). |
| `RESEND_API_KEY` | Resend key, when `EMAIL_PROVIDER=resend` (the `EMAIL_FROM` domain must be verified in Resend) |
| `MIN_RELEVANCE_SCORE`, `HIGH_PRIORITY_SCORE` | Score thresholds for the two digest sections (default 6 and 8) |
| `MAX_CANDIDATES_PER_RUN` | Cost guard on tenders sent to Claude per run (default 400) |

**Cost.** With Sonnet 4.6 ($3 / $15 per million input/output tokens) a candidate tender costs roughly 600 to 1,000 input tokens and 150 output tokens. A busy day of 400 candidates costs about $1 to $2; a typical day costs less, because the keyword pre-filter removes most tenders.

## Daily schedule with GitHub Actions

The workflow [`.github/workflows/daily-digest.yml`](.github/workflows/daily-digest.yml) runs at `0 1 * * *` UTC, which is **06:30 IST**, and can also be started by hand from the Actions tab (optionally for a few portals, or without email).

1. Push this project to a GitHub repository.
2. Under **Settings → Secrets and variables → Actions**, add these **secrets**: `ANTHROPIC_API_KEY`, `EMAIL_FROM`, `EMAIL_TO`, plus either `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` or `RESEND_API_KEY`. Optionally add `SCRAPER_PROXY` (an Indian HTTP proxy URL).
3. Optionally add **variables**: `CLAUDE_MODEL`, `EMAIL_PROVIDER` (`resend` to use Resend), `SMTP_SECURITY`, `MIN_RELEVANCE_SCORE`, `HIGH_PRIORITY_SCORE`, and `RUNNER_LABEL`.
4. Run the workflow once by hand and check the email's portal health footer.

`tenders.db` is carried between runs with the Actions cache, and each run also uploads the database and an HTML preview as an artifact (kept 14 days).

**Running from India.** Install a [self-hosted runner](https://docs.github.com/en/actions/hosting-your-own-runners) on a machine in India (an office PC or an Indian VPS) and set the repository variable `RUNNER_LABEL` to its label, for example `self-hosted`. The same workflow then runs there.

Notes: GitHub can start scheduled runs a few minutes late, and it pauses schedules in repositories with no activity for 60 days.

## Without GitHub Actions

On any Linux machine in India, add a cron entry (times in the machine's timezone):

```cron
30 6 * * * cd /opt/india-tender-agent && .venv/bin/python main.py >> run.log 2>&1
```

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
  classifier.py              Claude Structured Outputs screening
  emailer.py                 digest rendering, SMTP and Resend
  pipeline.py                daily run orchestration
  scrapers/                  gepnic/cppp, gem, browser (Playwright), static_listing
  templates/digest.html.j2   email template
tests/                       offline tests with saved sample pages
```

## Tuning a portal

If a portal shows `empty` in the health footer, its layout probably differs. Run it alone with debug logging:

```bash
LOG_LEVEL=DEBUG python main.py --only telangana --no-classify --no-email
```

Then adjust its entry in `portals.yaml`: `start_urls`, `click_texts` or `table_selector` for Playwright portals, `urls` for IT corporations, or `mode: by_organisation` for GePNIC portals whose latest-tenders list is hidden.
