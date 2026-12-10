# Affiliate Conversion Pipeline

[![tests](https://github.com/7livia/affiliate-conversion-pipeline/actions/workflows/tests.yml/badge.svg)](https://github.com/7livia/affiliate-conversion-pipeline/actions/workflows/tests.yml)

Affiliate networks all report conversions differently: different portals, different
column names, different timezones, different rules for what counts as paid. This
system collects conversions automatically from four kinds of source (a simple web
portal, a JavaScript-heavy portal, a REST API and emailed reports), turns them into
one consistent, auditable dataset using per-brand rules written in plain YAML, sends
them back to the click tracker as postbacks, reconciles clicks against conversions,
forecasts the month, flags unusual days, emails a morning digest, and shows it all on a
dashboard written for the account managers who use it.

Everything runs locally with one command. The affiliate networks are mock services
included in the repo, built to misbehave the way real ones do: slow pages, outages,
expiring sessions, rate limits, corrected reports and layout changes. **All brands,
networks and data are fictional.**

![Daily report](docs/dashboard-report.png)

## What it does

- **Collects on its own.** A scheduler runs each source on its own interval:
  Playwright logs into two web portals like a person would, an HTTP client pages
  through an API, and an IMAP client reads the reports inbox once a day.
- **Interprets with rules, not code.** Each brand has a short YAML file saying which
  events count, what they pay, which timezone its day is in and how to spot
  duplicates. Adding a brand doesn't touch Python.
- **Explains every decision.** Each conversion records the rule that produced it, the
  untouched source data it came from, and its earlier versions if it changed. The
  dashboard turns all of that into plain sentences.
- **Survives a bad day.** Temporary problems are retried with backoff; permanent ones
  (a rejected login, a portal redesign) fail immediately with a clear reason.
- **Never double-counts.** Every step is idempotent: re-running a collection, a day's
  corrected report or a full reprocess gives the same result.
- **Closes the loop with the tracker.** Paid conversions are sent back to the click
  tracker as postbacks (and reversals when they're cancelled), with retries through
  outages. Clicks are reconciled against conversions, catching click IDs a network
  cut short and brands converting far below their usual rate.
- **Looks ahead and speaks up.** A month-end forecast with an honest range, the share of
  pending revenue likely to be reversed, alerts for days that are rarer than 1 in 200,
  and a morning digest email for the account managers.
- **Checks the networks' monthly statements.** Each network emails last month's
  statement on the 1st. It's read from the same inbox and compared conversion by
  conversion with what we counted, so missing payments can be raised before payday.
- **Lets a rule change be previewed.** One command shows what an edited set of rules
  files would change in the numbers already collected, without saving anything.
- **Answers questions, if switched on.** An optional assistant on the Daily report
  answers questions about the numbers using the Claude API. It's off unless an API
  key is set.

## Architecture

```mermaid
flowchart LR
    subgraph mocks["Mock outside world"]
        PH["Partnerhive<br/>simple portal"]
        RF["Referra<br/>JavaScript portal"]
        CW["Clickwell<br/>REST API"]
        MS["Mail server<br/>daily reports"]
        TL["Trackline<br/>click tracker"]
    end
    subgraph system["The pipeline"]
        SC["Scheduler +<br/>collectors"] --> RAW[("Raw reports<br/>as received")]
        RAW --> AD["Adapters"] --> EN["Rules engine<br/>rules/*.yaml"] --> CV[("Conversions<br/>+ history")]
        CV --> DB["Dashboard"]
        CV --> PB["Postbacks"]
    end
    PH -- Playwright --> SC
    RF -- Playwright --> SC
    CW -- HTTP --> SC
    MS -- IMAP --> SC
    TL -- clicks --> SC
    PB -- HTTP --> TL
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
| Trackline tracker (mock): watch postbacks arrive | http://localhost:8004 |
| Mailpit: the inbox where the morning digest lands | http://localhost:8025 |

The worker starts collecting straight away. Follow it with
`docker compose logs -f worker`.

## The sources and brands

Three verticals, chosen because each pays in a fundamentally different way.

| Source | Kind | What makes it hard |
|---|---|---|
| Partnerhive | Server-rendered portal with CSV export | Slow pages, temporary 503s, reports in UTC |
| Referra | JavaScript single-page app, no export | Data loads late, paginated table to scrape, no stable IDs, account timezone setting, sessions that expire mid-read, formatted money |
| Clickwell | REST API | API key, pagination, rate limiting with `Retry-After`, server errors, timestamps with offsets |
| Email | One report a day to a shared reports inbox | Excel attachments most days, sometimes a CSV or the report typed into the email; corrected resends; other mail in the same inbox, some from the same address |

| Brand | Vertical | Source | Pays for | The tricky part |
|---|---|---|---|---|
| SunForge Solar | solar | Partnerhive | $180 per lead | Homeowners only; one paid lead per phone number; Arizona time |
| Brightroof | solar | Referra | $150 per lead | Leads disqualified after the fact |
| Helio Homes | solar | Clickwell | $120 per lead + $400 per install | Two paid events per customer |
| Kestrel Energy | solar | Email | $200 per kept appointment | Corrected reports replace earlier ones |
| Lingola | language | Clickwell | €20 or €60 by plan | Refunds within 14 days; EUR |
| Parlo | language | Partnerhive | 30% of first payment | Free trials first; the network doesn't calculate the 30% |
| Forkful | meal kits | Referra | £35 per first order | Repeat orders reported too |
| Greenbasket | meal kits | Referra | £30 per first order | Only orders of £25 or more |
| Hearth & Ladle | meal kits | Partnerhive | £40 per first order | Some rows have no click ID |

If a network reports a brand that has no rules file, its conversions aren't counted,
and the dashboard's *System status* says so by name, so a new brand can't go missing
silently.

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

## The dashboard

It's built for account managers, not engineers, so it talks in their terms: *paid
lead*, *paid sale*, *reversed*, *not counted*, and never a database column name.

Account managers usually look after one vertical or a handful of brands, so the
sidebar has a **Viewing** filter (all brands, one vertical, or one brand). It's chosen
once and every page follows it, including the alerts and the "is this data fresh"
banners, which only mention the networks behind the brands in view.

- **Daily report** opens on yesterday, compares every number with the period before,
  and lists every brand with a totals row and a download for Excel. A banner says
  whether the numbers can be trusted right now, and names the brands affected if a
  network is behind.
- **Forecast** projects the month-end with a likely range in total and for every
  brand, with one small chart per brand grouped by vertical (each on its own scale, so
  a small brand's month is as readable as a big one's), and shows how much pending
  revenue each brand's history says will still be reversed.
- **Alerts** lists unusual days (a brand going quiet, an unusually good day, a burst of
  reversals) and networks that need attention, and previews or sends the morning digest.
- **Brands** shows one brand's days and conversions, and explains in sentences how
  that brand is counted, generated straight from its rules file so it can't drift
  out of date. A collapsed panel compares last month with the network's statement:
  conversions we counted that the network left off (money to chase) and ones the
  network paid that our rules don't count (likely to be clawed back).
- **Find a conversion** takes a click ID (or part of one) and tells its whole story:
  the result, why, what the network reported, the click it came from, the postbacks
  sent for it, and anything that changed since.
- **Tracking** reconciles clicks with conversions: conversions the tracker has never
  seen (with the likely full click ID when one was cut short), postbacks that failed,
  brands converting far below their usual rate, revenue by traffic source, and
  offline-conversion files ready to upload to Google Ads and Microsoft Advertising.
- **System status** says whether each network is being collected and, when one
  isn't, what that means and what to do about it, with a *Run now* button.
- **Run & recalculate** runs a network immediately (the last day, 7, 31 or 90 days,
  or *since a date* you pick) or re-applies the current rules to everything collected,
  without waiting for the schedule. Every request is recorded with its outcome.

![Forecast](docs/dashboard-forecast.png)

![A brand, and how it's counted](docs/dashboard-brand.png)

![Collecting further back](docs/dashboard-runs.png)

![One conversion, explained](docs/dashboard-find.png)

![Last month against the network's statement](docs/dashboard-statement.png)

## Things to try

**Collect further back.** Every scheduled check collects the last 7 days (enough to
catch late changes like reversals), and a network's first collection takes 31. On
*Run & recalculate*, choose *Last 90 days*, or *Since a date…* for any start date in
the last 90 days: the networks only give 31 days per report, so it's fetched in parts. Afterwards, *Find a conversion* reaches the older
conversions too, and when something still isn't found it says exactly which period
each network has been collected for.

**See what was read from the reports inbox.** Kestrel Energy has no portal: someone
there emails yesterday's appointments to our reports inbox around 06:00 Chicago time,
and the pipeline reads the inbox once a day at 07:00 (and once at start-up). A report
is recognised by two things that don't change, the sender address and the subject
(*Kestrel Energy daily report – 02/12/2026*, with *CORRECTED:* in front of a resend),
and the data is read from whatever the person sent: an Excel file most days, a CSV
now and then, or the appointments typed into the email. *System status* lists every
email in the inbox and what was done with it: used as the report for which day and how
many appointments, replaced by a correction, or left alone (another sender, or mail
from Kestrel's address that isn't a report, like a holiday notice). Press *Run now* on
Email reports to read the inbox again.

![The reports inbox, as read](docs/dashboard-inbox.png)

**Change a rule.** Every raw report is kept, so a rule change can be applied to all
past data without contacting any network. Lower Greenbasket's minimum to 20 in
`rules/greenbasket.yaml` and save. Within a minute the worker notices the rules
changed and recalculates everything (*Run & recalculate* lists it as *Automatic: a
rules file changed*). The affected orders become sales, and each one's history in the
dashboard shows what it was before. A rules file with a mistake in it is never
applied: the last good rules stay in use.

**Preview a rule change first.** Copy `rules/` somewhere, edit the copy, and ask what
it would do before it goes live:

```bash
docker compose exec worker cp -r /app/rules /tmp/new-rules
docker compose exec worker sed -i 's/sale_amount_below: 25/sale_amount_below: 15/' /tmp/new-rules/greenbasket.yaml
docker compose exec worker python -m pipeline.cli preview-rules /tmp/new-rules
```

It prints how many conversions would change per brand, the revenue difference and a
few examples. Nothing is saved.

**Ask about the numbers.** Put an Anthropic API key in `.env` as `ANTHROPIC_API_KEY`
and run `docker compose up -d dashboard`. The Daily report gets an *Ask about these
numbers* panel: questions are answered from the last 30 days of the brands in view and
the recent alerts. Each question is a paid API call, so it stays off by default.

**Read the morning digest.** On the dashboard's *Alerts* page, press *Send it now*,
then open http://localhost:8025. The history includes two planted events, a two-day
Greenbasket outage and a SunForge Solar spike, so the Alerts page has something to show
from the first run.

**Make a portal redesign its table.** Set `REFERRA_LAYOUT=v2` in `.env`, then run
`docker compose up -d referra` and
`docker compose exec worker python -m pipeline.cli run referra`. The run fails on the
first attempt, marked permanent, naming the missing columns, instead of saving wrong
numbers. Set it back to `v1` to recover.

**Change the account's timezone.** In the Referra portal, Settings → Europe/London.
The times on screen change, but the conversions don't, because the scraper reads the
timezone from the page every run.

**Turn up the chaos.** `CHAOS=high` in `.env` (then `docker compose up -d`) makes the
mocks fail far more often. Watch the retries in the worker log and on the *System
status* page.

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

**Statistics an account manager can check.** Forecasts replay each remaining day from a
random recent day thousands of times; the middle result is the forecast and the
spread is the range. Expected reversals come from each brand's own reversal rate and
timing. Unusual days are judged with a Poisson model and only reported when rarer than
1 in 200; empty days are judged as a streak, because one quiet day is normal for a
small brand but several in a row are not. Every page explains its method in a sentence.
(The mock data is generated, so these show the method working rather than predicting
anything real.)

**The morning digest.** At a set local time the worker refreshes alerts and emails
yesterday's numbers, what needs attention and the month's outlook to the account
managers, as email-safe HTML with a plain-text alternative. Every send is recorded,
including failures, and it can be sent on demand from the dashboard. Locally it lands
in Mailpit, an inbox you can open in the browser.

![The morning digest](docs/digest-email.png)

**Clicks are shared without shared state.** The mock tracker and the mock networks
run in separate containers, yet have to agree on which clicks exist. Click number *n*
for a brand has a fixed time and ID derived from a hash, so every mock computes the
same clicks independently, and networks report conversions on real clicks (apart
from a deliberate few cut short, for reconciliation to catch).

**Postbacks can be late, never lost or doubled.** Postbacks are planned from the
conversions table, so nothing depends on catching a conversion at the moment it
changes. Each is sent with growing waits through tracker outages, and the tracker
de-duplicates by transaction ID, so a resend is harmless. A conversion reversed after
its postback went out gets a reversal postback; one reversed before it went out is
simply never sent. Each brand's rules file can switch postbacks off.

**The dashboard reads; the worker works.** The dashboard's database connection is
read-only at the session level, so a dashboard bug can't change the data. Its one
exception is asking for a run: it writes a row to `run_requests`, and the worker picks
it up within seconds and runs it through the same per-source lock as scheduled runs,
so manual and scheduled runs never overlap, a double click doesn't queue twice, and a
worker restart retries anything unfinished.

**The dashboard speaks plainly.** All of its wording lives in one module
(`dashboard/wording.py`), which turns recorded decisions like
`first_order: duplicate of RF-4 (same customer)` into "Repeat from the same customer
(the first one was RF-4). Only the first one is paid."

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
4. **A backfill that could never finish.** The tracker's first collection reads 45
   days of clicks across dozens of pages, and the tracker occasionally answers a page
   with a temporary error. The first collector restarted the whole collection on any
   such error, so with enough pages it almost never got through. Each page is now
   retried on its own, and a test fails a third of all requests to prove it.
5. **Repeat customers outside the window.** A customer's first order only counts once,
   but with 31 days of history, a repeat order whose first order was older looked like
   a first order. Collecting 90 days found 25 of these for Forkful and corrected them,
   each keeping a record of what it was before. The longer the history, the more
   accurate the de-duplication.

## Project layout

```
docker-compose.yml     every service, one command
pipeline/              the system
  collectors/          fetch raw data: browser, HTTP, IMAP
  adapters/            raw data -> common rows
  engine/              rules loader and rules engine
  ingest.py            one run end to end; reprocessing
  scheduler.py         per-source schedules
  manual.py            runs requested from the dashboard
  tracker.py           click collection and postbacks
  insights.py          forecasts, reversal outlook, unusual days
  alerts.py            storing alerts
  digest.py            the morning digest email
  statements.py        networks' monthly statements, read from the inbox
  cli.py               run / reprocess / sources / preview-rules
dashboard/             Streamlit dashboard
  app.py               navigation
  views/               one file per page
  wording.py           everything it says, in plain language
  assistant.py         the optional Claude API assistant
rules/                 one YAML file per brand, plus demo exchange rates
mocks/                 the fake outside world: portals, API, mailer, tracker, data
tests/                 142 tests, no Docker or browser needed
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
- Daily exchange rates from a rates API instead of the fixed demo rates in rules/_fx.yaml.
- Alerts in Slack or Teams as they happen, alongside the morning digest.
- Sign-in on the dashboard, with each account manager seeing their own brands by default.
- Rule changes through pull requests, with the rule preview run automatically and posted on the PR.
