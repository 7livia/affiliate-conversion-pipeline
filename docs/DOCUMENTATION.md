# Technical documentation

The README covers what the project is and how to try it. This is the reference
for working on it: every service, setting, table and module, how data moves, and
how to extend or troubleshoot it.

## Contents

1. [Services](#1-services)
2. [Configuration](#2-configuration)
3. [How a collection runs](#3-how-a-collection-runs)
4. [Sources](#4-sources)
5. [Rules files](#5-rules-files)
6. [Scheduling and manual runs](#6-scheduling-and-manual-runs)
7. [Click tracker, postbacks and reconciliation](#7-click-tracker-postbacks-and-reconciliation)
8. [Insights, alerts and the digest](#8-insights-alerts-and-the-digest)
9. [Monthly statements](#9-monthly-statements)
10. [Previewing a rule change](#10-previewing-a-rule-change)
11. [The assistant](#11-the-assistant)
12. [Database](#12-database)
13. [Dashboard](#13-dashboard)
14. [Command line](#14-command-line)
15. [Operations and troubleshooting](#15-operations-and-troubleshooting)
16. [Extending it](#16-extending-it)
17. [Tests](#17-tests)

---

## 1. Services

Everything runs with `docker compose up -d`. Services talk to each other by name
on Compose's network. Ports are what your computer sees.

| Service | What it is | Port |
|---|---|---|
| `db` | PostgreSQL 16, the only state | 5433 |
| `worker` | The pipeline: scheduler, collectors, rules engine, postbacks, alerts, digest | none |
| `dashboard` | Streamlit app for account managers (read-only database user) | 8501 |
| `partnerhive` | Mock network: classic server-rendered portal with a login and CSV export | 8001 |
| `referra` | Mock network: JavaScript portal, table rendered in the browser, paginated | 8002 |
| `clickwell` | Mock network: REST API with an API key, cursor pagination, rate limits | 8003 |
| `tracker` | Mock click tracker "Trackline": clicks API and postback endpoint | 8004 |
| `mailserver` | GreenMail: the reports inbox (IMAP 3143, SMTP 3025 inside Docker) | none |
| `brand-mailer` | Plays Kestrel Energy, which emails a daily report | none |
| `mailpit` | Catches the outgoing morning digest; browser inbox | 8025 |

The pipeline never imports anything from `mocks/`. Pointing it at real networks
is a matter of configuration and, for a new portal, a collector and an adapter.

## 2. Configuration

Settings come from environment variables, set in `.env` (copied from
`.env.example`) and passed through in `docker-compose.yml`.

**Demo world (mocks)**

| Variable | Default | Effect |
|---|---|---|
| `CHAOS` | `normal` | `off`, `normal`, `high`: how often mocks time out, return 503s or rate-limit |
| `REFERRA_LAYOUT` | `v1` | `v2` renames Referra's columns, to show a portal redesign failing loudly |
| `WORLD_TICK_SECONDS` | `120` | Seconds between new conversions appearing; `0` freezes the world |
| `WORLD_SPEED` | `1` | Multiplies daily volumes, e.g. `20` for a lively demo |

**Pipeline**

| Variable | Default | Effect |
|---|---|---|
| `INTERVAL_<SOURCE>` | 15 / 20 / 10 / 15 | Minutes between checks for `PARTNERHIVE`, `REFERRA`, `CLICKWELL`, `TRACKER` |
| `EMAIL_CHECK_TIME` | `07:00` | When the reports inbox is read each day |
| `EMAIL_CHECK_TIMEZONE` | `America/Chicago` | Timezone of that time |
| `STATEMENT_SENDER_<NETWORK>` | `billing@<network>.example` | Address each network's statements come from |
| `RULES_DIR` | `/app/rules` | Folder of rules files |
| `IMAP_HOST`, `IMAP_PORT`, `IMAP_USERNAME`, `IMAP_PASSWORD`, `IMAP_SSL` | mailserver | The reports inbox |
| `TRACKER_URL`, `TRACKER_API_KEY` | tracker | The click tracker |
| `DIGEST_TO`, `DIGEST_FROM`, `DIGEST_TIME`, `DIGEST_TIMEZONE` | see `.env.example` | Morning digest |
| `DIGEST_SMTP_HOST`, `DIGEST_SMTP_PORT` | mailpit, 1025 | Where the digest is sent |

**Dashboard**

| Variable | Default | Effect |
|---|---|---|
| `DATABASE_URL` | set by Compose | Read-only connection |
| `ANTHROPIC_API_KEY` | empty | Switches the assistant on when set |
| `ASSISTANT_MODEL` | `claude-sonnet-5-5` | Model the assistant uses |

Fixed windows live in `pipeline/settings.py`: every check collects the last 7
days, a source's first collection takes 31, and manual runs go back up to 90.

## 3. How a collection runs

`pipeline/ingest.py:run_source` does one run, start to finish:

1. **Record the run** in `runs` with status `running`.
2. **Fetch** with retries (`pipeline/retry.py`). `TemporaryError` (timeouts, 5xx,
   rate limits) is retried with exponential backoff and jitter, 3 attempts.
   `PermanentError` (login rejected, a changed layout) fails at once.
3. **Fingerprint.** If the bytes are identical to the last raw report for that
   source, the run ends as `unchanged`.
4. **Store the raw report**, gzipped, in `raw_reports`.
5. **Adapt.** The source's adapter turns the raw format into `SourceRow`s, a
   shared shape: brand, conversion ID, time, event, status, click ID, amounts,
   extra fields.
6. **Apply rules** (`pipeline/engine/engine.py`): first matching rule wins; then
   revenue, currency conversion, the brand's local date, deduplication and the
   click ownership check.
7. **Save** (`_save`). New conversions are inserted. A changed one keeps its
   previous version in `history`. Unchanged ones are left alone, so a run can be
   repeated safely.
8. **Finish the run** as `succeeded`, or `failed` with `error_kind` (`temporary`,
   `permanent`, `unexpected`) and the message. Three failures in a row log an alert.

**Reprocessing** (`reprocess_source`) re-applies the current rules to every stored
raw report without contacting the network. Each conversion is taken from the
newest raw report that has it. For the email source, a day is taken entirely from
the newest report covering it.

## 4. Sources

Defined in `pipeline/sources.py`. Each has a collector (fetches bytes) and an
adapter (bytes to rows).

| Source | Collector | Adapter | Quirks handled |
|---|---|---|---|
| `partnerhive` | Playwright: log in, fill a date form, download the CSV | `adapters/partnerhive.py` | Session login, date form, chunked exports of 31 days |
| `referra` | Playwright: log in, wait for the JS table, page through | `adapters/referra.py` | Rows render after load, pagination, account timezone, layout change detection |
| `clickwell` | httpx against the REST API | `adapters/clickwell.py` | API key, cursor pagination, 429 with Retry-After, nested JSON |
| `email` | IMAP, read-only, last 14 days | `adapters/kestrel_email.py` | See below |

**The reports inbox.** A brand's report is recognised by sender
(`reports@kestrel-energy.example`) and subject
(`Kestrel Energy daily report – DD/MM/YYYY`, with `CORRECTED:` for a resend).
Other mail is left alone. The data can be an Excel attachment (header found below
any title rows), a CSV attachment, an HTML table, or appointments typed into the
email as `Field: value` blocks. A corrected resend replaces that day's report, and
appointments missing from the newer report are retired with history kept.
`read_inbox` returns what was done with each email, shown on System status.

## 5. Rules files

One YAML file per brand in `rules/`, validated with pydantic on load. A broken
file is never applied: the last good rules stay in use and the error is reported.

```yaml
brand: SunForge Solar          # must match the name the network uses
source: partnerhive            # partnerhive | referra | clickwell | email
vertical: solar                # groups brands in the dashboard
timezone: America/Phoenix      # the brand's day is counted in this timezone
postbacks: true                # send paid conversions back to the tracker

click_ids:
  ours_prefix: "7f"            # click IDs our tracker issues start with this
  missing: count_and_flag      # or: ignore

rules:                         # checked top to bottom, first match wins
  - name: rejected
    when: { status: rejected }
    then: reversed             # lead | sale | reversed | ignored
    reason: rejected by the advertiser

  - name: lead
    when: { event: New Lead }
    then: lead
    revenue: { fixed: 180, currency: USD }
    dedupe: { field: sub2 }    # one paid lead per value of this field
```

**`when`** keys, all optional, all must match: `event` (one or a list), `status`
(one or a list), `fields` (extra fields equal to values, e.g. `{ sub1: "no" }`),
`sale_amount_below`.

**`revenue`**: `fixed` with `currency`, `percent_of_sale`, or `from_payout: true`
(use the network's payout). Converted to USD with the rates in `rules/_fx.yaml`.

A conversion whose click ID doesn't start with `ours_prefix` is `ignored` as
another affiliate's. A brand with no rules file is skipped, and the run says so.

Saving a change to any rules file makes the worker recalculate everything within
a minute (`pipeline/manual.py:watch_rules`, comparing a fingerprint of the folder).

## 6. Scheduling and manual runs

`pipeline/scheduler.py` runs an APScheduler `BlockingScheduler` with a thread pool.

| Job | When |
|---|---|
| Each network | Every `INTERVAL_<SOURCE>` minutes, first run at start-up |
| Reports inbox (`email`) | Daily at `EMAIL_CHECK_TIME`, and at start-up |
| Statements | Daily at the same time, and 90 seconds after start-up |
| Tracker clicks | Every 15 minutes |
| Postbacks | Every 60 seconds |
| Alerts | Every 60 minutes |
| Morning digest | Daily at `DIGEST_TIME` in `DIGEST_TIMEZONE` |
| Dashboard requests | Polled every 5 seconds |
| Rules watcher | Every 60 seconds |

A per-source lock means a scheduled and a manual run of the same source never
overlap. The dashboard's only write is to `run_requests` (run, reprocess, or send
the digest, with an optional number of days). The worker picks them up, records
the run they produced, and recovers requests left open by a restart. Manual ranges
over 31 days are fetched in 31-day parts.

## 7. Click tracker, postbacks and reconciliation

`pipeline/tracker.py`.

- **Clicks** are collected from Trackline's API for the last 3 days (45 on first
  run), page by page, each page retried on its own so one 503 doesn't restart the
  whole collection.
- **Postbacks.** Every paid conversion of a brand with `postbacks: true` gets a
  postback; a later reversal gets a reversal postback. They're planned from the
  conversions table, sent with retries at 1, 5, 15, 60 and 180 minutes, and the
  tracker deduplicates by transaction ID, so they can be late but never lost or
  doubled. A conversion reversed before its postback went out gets none.
- **Reconciliation** (Tracking page): conversions whose click ID the tracker has
  never seen, with the likely full ID when one was cut short; postbacks that
  failed; brands converting far below their usual click-to-conversion rate;
  revenue by traffic source; offline-conversion CSVs for Google Ads and
  Microsoft Advertising.

## 8. Insights, alerts and the digest

`pipeline/insights.py`, `pipeline/alerts.py`, `pipeline/digest.py`.

- **Month-end forecast.** Each remaining day of the month is drawn from the last
  28 days of that brand's actual days (bootstrap), 4,000 times. The middle is the
  likely figure, the 10th to 90th percentiles the range. Needs 14 days of history.
- **Reversal outlook.** From each brand's history: the share of paid conversions
  reversed within the window in which 90% of its reversals happen (14 days if
  there isn't enough history), applied to what's still inside that window.
- **Unusual days.** Each brand's daily count is compared with a Poisson model of
  its usual rate. A day rarer than 1 in 200 is flagged (too quiet or too busy). An
  empty streak of k days counts as rare when e^(−λk) is below that.
- **Alerts** are stored once per kind, subject and day; network alerts fire when a
  source has had no good update for 3 checks (26 hours for the daily inbox).
- **The digest** is HTML with a plain-text alternative: yesterday's numbers, what
  needs attention, the month's outlook. Every send is recorded in `digests`.

## 9. Monthly statements

`pipeline/statements.py`, mock side in `mocks/statements.py`.

Each network emails last month's statement on the 1st from its billing address:
`<Network> statement – <Month YYYY>`, with a CSV of every conversion it will pay
(conversion ID, brand, UTC time, payout, currency). The worker reads the inbox for
those senders, keeps the newest statement per network and month, and replaces
that statement's lines in `statement_lines`. Statements are by UTC month.

`dashboard/data.py:statement_check` compares one brand's statement with what we
counted, only over days we have collected:

- **Counted by us, missing from the statement**: money to raise with the network.
- **On the statement, not counted by us**: the network paid something our rules
  say isn't payable (a duplicate, a non-homeowner, under the minimum), so it may
  be clawed back; or we never collected it.

The mock leaves about 1 in 60 approved conversions off the statement, so there is
always something to find. Brands that report by email have no network statement.

## 10. Previewing a rule change

```bash
docker compose exec worker cp -r /app/rules /tmp/new-rules
# edit /tmp/new-rules/<brand>.yaml
docker compose exec worker python -m pipeline.cli preview-rules /tmp/new-rules
```

Every source is reprocessed with the edited rules inside a transaction that is
rolled back (`reprocess_source(..., preview=list)`). It prints the number of
conversions that would change per brand, the revenue difference and examples.
Nothing is saved. To apply, copy the files into `rules/`.

## 11. The assistant

`dashboard/assistant.py`, shown on the Daily report only when `ANTHROPIC_API_KEY`
is set. The model receives a compact CSV of the last 30 days per brand in view
(paid, revenue, reversed) plus recent alerts, never the database. The system prompt
tells it to use only that data and to point to the right page when the answer isn't
there. The `anthropic` package is imported only when a question is asked. Errors
are shown as a one-line message.

## 12. Database

PostgreSQL in Docker; SQLite in tests. Tables are created by
`pipeline/db.py:init_db`, which also adds columns introduced later
(`ADDED_COLUMNS`).

| Table | Holds |
|---|---|
| `runs` | Every collection: source, status, error kind and message, attempts, rows, note |
| `raw_reports` | Every distinct raw report, gzipped, with its hash |
| `conversions` | One row per source, brand and conversion ID: type, rule, UTC time, local date, revenue in USD, original amount, click ID, dedupe key, history |
| `clicks` | Clicks from the tracker |
| `postbacks` | Each postback: kind, attempts, next try, status |
| `alerts` | Unusual days and network problems |
| `digests` | Each digest sent or failed |
| `statement_lines` | Networks' monthly statements |
| `run_requests` | Requests from the dashboard and the rules watcher |
| `app_state` | Small facts kept between restarts (the rules fingerprint) |

The dashboard connects as a read-only user, except for inserting `run_requests`.

## 13. Dashboard

`dashboard/app.py` sets up navigation; each page is a file in `dashboard/views/`.
`dashboard/data.py` holds every query, `dashboard/ui.py` shared pieces and
caching, `dashboard/wording.py` every sentence the dashboard shows. The dashboard
image never imports Playwright, APScheduler or httpx (a test checks this).

| Page | File |
|---|---|
| Daily report (and the assistant) | `views/report.py` |
| Brands (and the statement check) | `views/brands.py` |
| Forecast | `views/forecast.py` |
| Alerts | `views/alerts.py` |
| Find a conversion | `views/find.py` |
| Tracking | `views/tracking.py` |
| System status (and the reports inbox) | `views/status.py` |
| Run & recalculate | `views/runs.py` |

The sidebar's **Viewing** filter (all, one vertical, one brand) is kept in
session state and every page follows it.

## 14. Command line

Run inside the worker: `docker compose exec worker python -m pipeline.cli <command>`.

| Command | Does |
|---|---|
| `sources` | Lists sources and their schedules |
| `run <source>` | Collects from one source now |
| `reprocess <source or all>` | Re-applies the current rules to stored raw reports |
| `preview-rules <folder>` | Shows what edited rules would change; saves nothing |

## 15. Operations and troubleshooting

| Command | Does |
|---|---|
| `docker compose up -d --build` | Builds and starts everything (after code changes) |
| `docker compose ps` | Shows each service and whether it's healthy |
| `docker compose logs -f worker` | Follows the pipeline's log |
| `docker compose restart worker` | Restarts the pipeline only |
| `docker compose down` | Stops everything, keeps the data |
| `docker compose down -v` | Stops everything and deletes the database |

| Symptom | Likely cause | Fix |
|---|---|---|
| A network shows *Needs attention* with "login rejected" | Credentials in `.env` don't match the mock's | Correct `.env`, `docker compose up -d` |
| Referra fails with a layout error | `REFERRA_LAYOUT=v2` | Set `v1`, `docker compose up -d referra` |
| A brand is missing from the numbers | No rules file for it | Add one in `rules/`; the worker recalculates |
| Old conversions not found | Collected only 31 days so far | Run & recalculate, *Since a date…* |
| Email reports never update | Mailserver not up, or wrong IMAP settings | `docker compose ps`, check `IMAP_*` |
| "Docker Desktop is unable to start" / API not found | Docker Desktop isn't running | Start Docker Desktop, wait for "Engine running" |

## 16. Extending it

**Add a brand on an existing network.** Add `rules/<brand>.yaml`. Nothing else.

**Add a network.** Write a collector in `pipeline/collectors/` that returns raw
bytes and raises `TemporaryError` or `PermanentError`; an adapter in
`pipeline/adapters/` returning `SourceRow`s; register both as a `Source` in
`pipeline/sources.py`; add its interval to `pipeline/settings.py` and its display
name to `dashboard/wording.py`; add tests with a small fixture.

**Add another emailing brand.** Copy `adapters/kestrel_email.py`, change the
sender and subject pattern and the columns, and register it as a source.

## 17. Tests

```bash
pip install -r requirements-dev.txt
pytest
```

142 tests, no Docker or browser needed: SQLite, fixtures and fakes stand in.
They cover every planted edge case (timezones, duplicates, corrected reports,
cut-short click IDs, layout changes, outages), the scheduler, manual runs, the
inbox, statements, the rule preview, the assistant (with a fake client), and a
smoke test that renders every dashboard page. GitHub Actions runs them on push.
