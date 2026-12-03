# Affiliate Conversion Pipeline

[![tests](https://github.com/7livia/affiliate-conversion-pipeline/actions/workflows/tests.yml/badge.svg)](https://github.com/7livia/affiliate-conversion-pipeline/actions/workflows/tests.yml)

Affiliate networks all report conversions differently: different portals, different
column names, different timezones, different rules for what counts as paid. This
system collects conversions automatically from four kinds of source (a simple web
portal, a JavaScript-heavy portal, a REST API and emailed reports), turns them into
one consistent, auditable dataset using per-brand rules written in plain YAML, and
shows the result on a dashboard.

Everything runs locally with one command. The affiliate networks are mock services
included in the repo, built to misbehave the way real ones do: slow pages, outages,
expiring sessions, rate limits, corrected reports and layout changes. **All brands,
networks and data are fictional.**

![Dashboard overview](docs/dashboard-overview.png)

## What it does

- **Collects on its own.** A scheduler runs each source on its own interval:
  Playwright logs into two web portals like a person would, an HTTP client pages
  through an API, and an IMAP client reads emailed reports.
- **Interprets with rules, not code.** Each brand has a short YAML file saying which
  events count, what they pay, which timezone its day is in and how to spot
  duplicates. Adding a brand doesn't touch Python.
- **Explains every decision.** Each conversion records the rule that produced it, the
  untouched source data it came from, and its earlier versions if it changed.
- **Survives a bad day.** Temporary problems are retried with backoff; permanent ones
  (a rejected login, a portal redesign) fail immediately with a clear reason.
- **Never double-counts.** Every step is idempotent: re-running a collection, a day's
  corrected report or a full reprocess gives the same result.

## Architecture

```mermaid
flowchart LR
    subgraph mocks["Mock outside world"]
        PH["Partnerhive<br/>simple portal"]
        RF["Referra<br/>JavaScript portal"]
        CW["Clickwell<br/>REST API"]
        MS["Mail server<br/>daily reports"]
    end
    subgraph system["The pipeline"]
        SC["Scheduler +<br/>collectors"] --> RAW[("Raw reports<br/>as received")]
        RAW --> AD["Adapters"] --> EN["Rules engine<br/>rules/*.yaml"] --> CV[("Conversions<br/>+ history")]
        CV --> DB["Dashboard"]
    end
    PH -- Playwright --> SC
    RF -- Playwright --> SC
    CW -- HTTP --> SC
    MS -- IMAP --> SC
```

The two halves only talk the way they would in real life: over HTTP, a browser and
IMAP. The pipeline never imports mock code, so pointing it at real networks would mean
new adapters, selectors and settings, not a redesign.

A run goes: **record the run → collect (with retries) → fingerprint it and skip if
identical to last time → store the raw content, compressed → adapt it to a common
row format → apply the brand's rules → save idempotently**, recording any change in
the conversion's history.

## Quick start

You need Docker Desktop.

```bash
cp .env.example .env          # Windows PowerShell: Copy-Item .env.example .env
docker compose up -d --build  # first build takes a few minutes (it downloads Chromium)
```

Then open:

| What | Where |
|---|---|
| Dashboard | http://localhost:8501 |
| Partnerhive portal (mock) | http://localhost:8001, login `demo` / `demo` |
| Referra portal (mock) | http://localhost:8002, login `demo@example.com` / `demo` |
| Clickwell API explorer (mock) | http://localhost:8003/docs, API key `cw_demo_key` |

The worker starts collecting straight away. Follow it with
`docker compose logs -f worker`.

## The sources and brands

Three verticals, chosen because each pays in a fundamentally different way.

| Source | Kind | What makes it hard |
|---|---|---|
| Partnerhive | Server-rendered portal with CSV export | Slow pages, temporary 503s, reports in UTC |
| Referra | JavaScript single-page app, no export | Data loads late, paginated table to scrape, no stable IDs, account timezone setting, sessions that expire mid-read, formatted money |
| Clickwell | REST API | API key, pagination, rate limiting with `Retry-After`, server errors, timestamps with offsets |
| Email | Daily reports to a mailbox | CSV attachments *or* HTML tables, inconsistent subjects without years, corrected resends, unrelated mail |

| Brand | Vertical | Source | Pays for | The tricky part |
|---|---|---|---|---|
| SunForge Solar | solar | Partnerhive | $180 per lead | Homeowners only; one paid lead per phone number; Arizona time |
| Brightroof | solar | Referra | $150 per lead | Leads disqualified after the fact |
| Helio Homes | solar | Clickwell | $120 per lead + $400 per install | Two paid events per customer |
| Kestrel Energy | solar | Email | $200 per kept appointment | Corrected reports replace earlier ones |
| Lingola | language | Clickwell | €20 or €60 by plan | Refunds within 14 days; EUR |
| Parlo | language | Partnerhive | 30% of first payment | Free trials first *(no rules file yet, see below)* |
| Forkful | meal kits | Referra | £35 per first order | Repeat orders reported too |
| Greenbasket | meal kits | Referra | £30 per first order | Only orders of £25 or more |
| Hearth & Ladle | meal kits | Partnerhive | £40 per first order | Some rows have no click ID *(no rules file yet)* |

Parlo and Hearth & Ladle are deliberately left without rules files. The worker logs
their rows as skipped, and adding them is the quickest way to try the rules format.

A rules file reads like this:

```yaml
brand: Greenbasket
source: referra
vertical: meal-kits
timezone: Europe/London

click_ids:
  ours_prefix: "7f"          # other affiliates' traffic is ignored
  missing: count_and_flag    # paid but no click ID: count it, flag it

rules:                       # first match wins
  - name: cancelled
    when: { status: cancelled }
    then: reversed

  - name: under_minimum
    when: { event: Sale, sale_amount_below: 25 }
    then: ignored
    reason: order under the £25 minimum

  - name: first_order
    when: { event: Sale }
    then: sale
    revenue: { fixed: 30, currency: GBP }
```

Rules are validated when loaded, so a typo like `stauts:` is rejected with the file
name instead of silently miscounting.

## Things to try

**Look up any conversion.** On the dashboard's *Conversion lookup*, every conversion
shows why it was classified the way it was and exactly what the network reported.

![Conversion lookup](docs/dashboard-lookup.png)

**Change a rule and reprocess.** Every raw report is kept, so a rule change can be
applied to all past data without contacting any network. Lower Greenbasket's minimum
to 20 in `rules/greenbasket.yaml`, then:

```bash
docker compose exec worker python -m pipeline.cli reprocess referra
```

The affected orders become sales, and each one's history in the dashboard shows what
it was before.

**Make a portal redesign its table.** Set `REFERRA_LAYOUT=v2` in `.env`, then run
`docker compose up -d referra` and
`docker compose exec worker python -m pipeline.cli run referra`. The run fails on the
first attempt, marked permanent, naming the missing columns, instead of saving wrong
numbers. Set it back to `v1` to recover.

**Change the account's timezone.** In the Referra portal, Settings → Europe/London.
The times on screen change, but the conversions don't, because the scraper reads the
timezone from the page every run.

**Turn up the chaos.** `CHAOS=high` in `.env` (then `docker compose up -d`) makes the
mocks fail far more often. Watch the retries in the worker log and on the *Source
health* page.

![Source health](docs/dashboard-health.png)

**Speed up time.** `WORLD_SPEED=20` makes new conversions arrive twenty times faster
than the realistic default.

Other commands:

```bash
docker compose exec worker python -m pipeline.cli sources          # schedules
docker compose exec worker python -m pipeline.cli run clickwell    # run one source now
docker compose exec worker python -m pipeline.cli reprocess all
```

## Design decisions

**Raw first.** The untouched export, API response or mailbox content is stored before
anything is interpreted. When a number looks wrong, you can always see what the source
actually said, and a fixed rule can be re-applied to history. Identical pulls are
detected by fingerprint and not stored twice, so storage grows with real changes, not
with how often the system checks.

**Adapters at the boundary.** Each source has an adapter that turns its format into
one common row shape. Adapters find columns by name rather than position, so a
reordered table still parses, and they fail loudly when an expected column is
missing, because a portal change should never quietly produce zero conversions.

**Two kinds of failure.** `TemporaryError` (timeouts, outages, rate limits) is retried
with exponential backoff and jitter. `PermanentError` (bad credentials, a layout
change) fails at once, because retrying would only delay the alert. Anything else is a
bug in this code and is recorded as such. Three failed runs in a row raise an alert.

**Time is stored in UTC, days belong to the brand.** A lead at 02:30 UTC is still the
previous day in Arizona. Every conversion stores its UTC moment plus the date in its
brand's own timezone, which is what reports are counted by.

**Idempotent everywhere.** Conversions are keyed by source, brand and the network's own
ID. Re-running anything updates in place and records a change only when something
actually changed. For emailed reports, the latest version of a day replaces the earlier
one, and rows dropped by a correction are marked as removed rather than deleted.

**The dashboard can't write.** Its database connection is read-only at the session
level, so a dashboard bug can never change the data.

## Problems the system caught

Three issues found while building this, each now covered by a test:

1. **A race in the JavaScript portal.** Referra starts loading a default report by
   itself. The first scraper clicked *Apply* while that load was still in flight; the
   slow response then overwrote the requested results. The scraper's page-number check
   noticed it was on page 1 when it expected page 3 and failed the run instead of
   saving mixed data. The fix: wait for the page's own first load before acting.
2. **Timezones lost in storage.** Running against misbehaving mocks surfaced a crash
   when a repeat order was checked against one already stored: some databases return
   stored times without their timezone. Times are now normalized to UTC on the way in
   and out, so the code doesn't depend on the database's behavior.
3. **An unrealistic simulation.** The first live data generator added in an hour what
   the history held in a week, so today dwarfed every earlier day in the charts.
   Arrival rates are now derived from the same per-day volumes as the history.

## Project layout

```
docker-compose.yml     every service, one command
pipeline/              the system
  collectors/          fetch raw data: browser, HTTP, IMAP
  adapters/            raw data -> common rows
  engine/              rules loader and rules engine
  ingest.py            one run end to end; reprocessing
  scheduler.py         per-source schedules
  cli.py               run / reprocess / sources
dashboard/             read-only Streamlit dashboard
rules/                 one YAML file per brand, plus demo exchange rates
mocks/                 the fake outside world: portals, API, mailer, data
tests/                 69 tests, no Docker or browser needed
```

## Running the tests

```bash
python -m venv .venv
source .venv/bin/activate      # Windows: .\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
pytest
```

The tests run against small hand-written fixtures and an in-memory database, and every
planted edge case has its own readably named test, for example
`test_early_utc_hours_fall_on_previous_day_in_arizona`. They also run on every push
with GitHub Actions.

## What I'd do next

- Database migrations with Alembic instead of the small add-missing-columns step.
- Daily exchange rates instead of the fixed demo rates in `rules/_fx.yaml`.
- Sending the alerts somewhere (email or Slack) rather than only logging them.
- Authentication on the dashboard before running it anywhere but locally.
- Postbacks: sending confirmed conversions back to a tracking platform.
