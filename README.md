# QuantEdge

## Point-in-time universe series for portfolio research

`POST /portfolio-backtest` does not infer a past universe from today's active MKD
listings. It accepts dated constituent snapshots only from an operator-provisioned
registry, configured with `QE_UNIVERSE_SNAPSHOT_DIR` and `QE_UNIVERSE_APPROVALS`.
For each exchange session, the snapshot file is
`<snapshot-dir>/<MIC>/<YYYY-MM-DD>.json`; the approvals file maps each MIC and
session date to the SHA-256 of those exact file bytes plus approver and approval
timestamp. A snapshot contains
`schema_version: 1`, `as_of`, `mic`, source provenance (either HTTPS export metadata
or MKD capture metadata and its canonical row digest), and a non-empty `members` array of
`instrument_id`, `symbol`, `mic`, and `currency` (EUR or USD). Every requested
exchange session must have a pinned snapshot. The approval registry must be
maintained outside the application release with write access restricted to the
review/approval process; a JSON self-assertion is not approval.

New MKD universe observations can be captured with
`python -m quantedge.universe_capture capture --mic XNAS` (repeat per MIC), using
`MKD_DSN`, `QE_UNIVERSE_SNAPSHOT_DIR`, and `QE_UNIVERSE_APPROVALS`. The command
opens MKD in a read-only repeatable-read transaction and accepts only the latest
session whose exchange close and 120-minute publication cutoff have passed on the
current local exchange date. It has no historical-date argument, so missed past
sessions cannot be backfilled. The first snapshot for a session is immutable;
repeats with the same member set return its original hash, while a changed set
fails without replacing it. The capture records the observed timestamp, session
close/cutoff, MKD relations and a digest of the canonical result rows.

An operator approves a capture separately with
`python -m quantedge.universe_capture approve --mic XNAS --day YYYY-MM-DD --sha256 <captured-hash> --approver <reviewer>`.
The explicit registry record stores that exact digest, approver and approval time;
the approval cannot predate the captured session cutoff. No capture automatically
approves its result or writes to the PAPER ledger.

For prospective collection, `scripts/install_universe_capture.sh <release-sha>`
installs two persistent user timers: Europe after the Helsinki local close plus
the 120-minute publication delay, and US after the New York close plus the same
delay. Each run first verifies the same-UTC-day successful MKD report, takes a
shared lock against the daily collector, and opens PostgreSQL in a read-only,
repeatable-read transaction. It captures only markets whose same-local-day cutoff
has passed. Weekend/holiday or not-yet-published markets are reported as skipped;
past sessions are never backfilled. The service writes immutable snapshots under
`~/trading-factory-closure/quantedge/universe-snapshots` with mode `0600`; every
snapshot remains pending operator approval. This only begins prospective
evidence collection; it does not unblock historical backtests or enable PAPER.

MKD captures represent `MKD_ACTIVE_LISTINGS` observed for a MIC and EUR/USD at each
future daily capture. They do not certify index constituents, and they contain no
pre-capture history. Even after enough daily snapshots accrue, the backtest remains
NO GO until as-known MKD bars/FX and historical signal replay are connected and
validated for the same sessions.

These snapshots are a required input, not a certificate of complete exchange
history. The operator must independently verify provider coverage and constituent
changes, preserve the original exports, and pin the snapshot hashes. Even with a
complete approved series, the API currently returns `NO_GO` with
`point_in_time_signal_replay_unavailable`: the historical scanner has not yet been
joined to as-known MKD bars and EUR/USD revisions at every historical signal
cutoff. Missing or unapproved files also return `NO_GO` with a specific reason.
No signals, trades, metrics, PAPER eligibility, or live execution are produced by
this route until that replay path is implemented and recetté.

Research-only daily momentum backtest using MarketDataHub PostgreSQL.

## Run

Install the free PostgreSQL driver psycopg (version 3) in the project environment.
Set MKD_DSN to a dedicated read-only MKD connection using local configuration.
Provide an exchange-calendar session manifest (JSON array). Each session must include the actual exchange close in `closes_at`; the cutoff must be at or after that close. Existing manifests must add this field. The backtest rejects a session bar published before its close. For example:

```json
[{"day":"2026-11-16","opens_at":"2026-11-16T09:00:00+01:00","cutoff":"2026-11-16T19:00:00+01:00","closes_at":"2026-11-16T17:30:00+01:00"}]
```

Use actual exchange sessions and explicit timezone-aware timestamps; the example is illustrative, not a complete calendar.

```bash
python -m quantedge.research_cli --instrument-id "$INSTRUMENT_ID" --provider "$PROVIDER" --currency EUR --history-start 2024-01-01 --sessions sessions.json
python -m unittest discover -s tests
```

Only qualified MKD revisions available at each cutoff are eligible. Missing execution sessions abort. The backtest also rejects a manifest that skips an intervening session visible in any later snapshot, even if its bar is published several sessions late, but cannot detect an omitted session absent from the source; use a complete exchange calendar. Historical signals are simulated at the next recorded open. The strategy needs 253 observations and uses positive 12-1 momentum. The report is research-only, with no broker integration. Real PostgreSQL acceptance, calendar completeness, and provenance coverage must be verified before operational use.

History, PAPER execution quotes, and FX conversion reject duplicate rows tied at the latest visible revision for the selected session or FX pair. Older revisions do not break a tie at the latest revision. FX selects the newest effective date and the latest visible revision for each direction; if both EUR/USD and USD/EUR are present on that date, conversion fails as ambiguous. These checks do not certify the data or establish that revision numbers reflect publication order.

The strategy and benchmark share one history load per session, so each comparison uses the same cutoff snapshots and execution prices. This does not certify the source or replace an immutable point-in-time data archive.

Historical replay cutoffs may fall after midnight when publication is delayed, provided each cutoff is at or after its session close and strictly before the next session opens. The exchange-calendar helper also permits a publication delay that crosses midnight; the replay checks it against the next opening. The PAPER fill path currently requires the signal timestamp to precede the execution date, so overnight-cutoff research results do not imply that a PAPER cycle can use that timing.

The recorded opening price is taken from the revision available at that session's cutoff, so it is a retrospective execution-price assumption; later corrections to the open can affect the simulated fill. It is not evidence that the price was observable at the opening time. The qualified scanner also requires the actual signal session close and rejects a latest bar published before it; PAPER cycles require that close in each scanner row. The PAPER qualification path accepts reports from the qualified-history scanner only, and rejects mixed or unspecified research sources even when universe membership is verified. This source label is an internal workflow guard, not independent certification: callers must use trusted scanner output and independently verify membership and data provenance.

The research CLI fixes buy quantities using the close visible at the signal cutoff, including the fee. If the next opening price makes the fixed order unaffordable, the simulated buy is skipped; it is not resized with knowledge of the opening price. Programmatic callers also use this behavior by default. The explicit `sizing="execution_open"` mode sizes using the next open and is a retrospective assumption; existing programmatic callers that require the old behavior must opt in. Neither mode certifies execution or makes the results PAPER eligible.

Programmatic backtest callers can instead pass `opening_evidence`, a mapping from every execution-session date (all sessions after the first) to `OpeningEvidence(price, observed_at, available_at)`. Both timestamps must equal the session open, so a later-published opening price is rejected before history is read. The supplied price is used for simulated fills while signal histories retain their own cutoff snapshots. This is a strict, optimistic zero-latency execution assumption, not proof of an executable price or of source provenance. The evidence is caller-supplied; this repository does not provide a certified historical opening feed, and results remain research-only. Without this argument the retrospective assumption above remains in effect.

PAPER currency conversion accepts only qualified EUR/USD FX records available by the conversion cutoff; the execution quote currency must match the qualified scanner report. These checks rely on the supplied data and do not certify its source.

A PAPER cycle requires all ranked instruments to share the same signal session and cutoff, including when qualified scanner reports are merged. Each candidate's eligibility flag must agree with the sign of its momentum. These guards prevent a mixed-time ranking or inconsistent candidate flag from reaching the simulated ledger; they do not establish source certification, calendar completeness, or actual execution at the modeled close.

PAPER cycles and fill loading reject future cutoffs, and batch execution rejects fill evidence whose availability is in the future. Order quantities use the signal-session close and FX available at the signal cutoff, before execution-day prices are loaded. Fills at the next session close remain retrospective simulations: the final close is only available after the close and cannot establish an executable live price. If fixed quantities are unaffordable at the simulated fills, the entire cycle rolls back. These time checks do not certify the supplied evidence.

Direct PAPER batches require one signal cutoff and execution session and at most one intent per instrument. Fills are applied in chronological order across exchanges, with sales before purchases when their execution timestamps are equal. A sale at a later close cannot fund a purchase at an earlier close; insufficient cash causes the batch transaction to roll back.

Direct PAPER-cycle callers must supply each instrument's exchange calendar name as `calendar`, plus its actual `session_close`. The cycle verifies the signal and execution closes, requires consecutive sessions on that calendar, and requires the signal cutoff to be strictly before the execution session opens, all before accessing either database. Calendar identity and membership still require independent verification; exchange calendar data is not source certification.

PAPER cycles reject an account containing any trade at or after the signal cutoff, including trades without a cycle marker: sizing must use holdings available before the decision, and equal timestamps cannot establish ordering. PAPER cycles must be recorded in chronological execution-session order. A new backdated cycle is rejected atomically because the current account already includes later activity. A replay is a no-op only when its report, expected universe, sessions, cutoff, FX provider, and fee match the recorded input fingerprint; changed inputs fail closed. Fingerprints compare the supplied representations, so even equivalent values expressed differently can be rejected. Cycle records created before fingerprints were introduced cannot be verified and also fail closed on replay. A fresh isolated PAPER ledger is needed to replay an earlier history. This fingerprint binds the request, not the underlying market data or its provenance.

New simulated trades record the modeled execution timestamp from the validated fill, and duplicate event IDs must also match that timestamp. Direct ledger callers must supply an aware, nonfuture `executed_at`. Older ledger rows used their insertion time; that timestamp cannot establish their simulated execution time and is not automatically corrected. This change does not certify the fill or imply that a real trade occurred.

New ledger trades cannot be inserted before an existing trade, and a new cycle rejects a portfolio containing a trade after the earliest execution close in that cycle. Batch fills are applied in execution-time order, preserving input order for equal timestamps; an earlier buy cannot use proceeds from a later sale. Exact duplicate trades and cycles remain idempotent. These checks use recorded timestamps, so older rows with insertion-time timestamps may require a fresh isolated ledger. Direct ledger entries are not checked against empty cycle markers, and direct callers remain responsible for their ordering relative to such cycles.

For an existing manifest, add `--verify-calendar XNYS` (using the appropriate exchange calendar name) to verify every session between its first and last dates, including opening and closing times, before reading history. The optional `calendar_name` argument provides the same check to backtest callers. The free `exchange_calendars` package must be installed. Calendar verification covers the entire interval from history start through the last simulated session. Every returned bar, including warm-up history, must belong to that calendar and be published at or after its session close. The caller must still choose the correct exchange and endpoints. Every calendar session from history start through each signal session must have a qualified bar at that signal cutoff; missing warm-up bars abort the run. Choose history start no earlier than the instrument’s first eligible session. Data provenance remains independently unverified. Without this option, omitted sessions absent from the data cannot be detected.

PAPER scanner histories must also be checked against the instrument's exchange calendar. Pass `calendar_name` to `scan`; it rejects missing sessions, non-session bars, and warm-up bars published before their exchange close. A PAPER cycle requires each row's history calendar to match its execution calendar. The cycle CLI supplies the calendar and checks the preceding 550 calendar days, so an instrument with a shorter or incomplete history is rejected. An unchecked scanner report remains research-only. Calendar names in reports are internal workflow evidence, not independent certification; callers must use trusted scanner output and verify the instrument's exchange and provenance.

For offline research, `quantedge.offline_backtest.run_offline_backtests` accepts a sequence of `Revision` records for a single instrument and source, together with the same sessions and signal callbacks used by the MKD backtest. It selects the highest revision visible at each cutoff and rejects ties and unqualified selected data through the existing history checks. No database or network is accessed. Revision timestamps, prices, and source identity are caller assertions; this replay is research-only and cannot certify data or authorize a PAPER cycle. Calendar verification and opening evidence remain optional with the same limitations described above.

Direct `execute_batch` callers must provide `calendar` and `signal_session` on each intent. Before opening a ledger transaction, the adapter checks that the signal follows the signal session close, that the execution session is the next exchange session, and that the simulated execution timestamp is its actual close. The cycle supplies these fields automatically. This validates timing only; caller-supplied quotes and calendar identity still require independent provenance verification, and uncertified data remains research-only.

Offline momentum and buy-and-hold research can also run without a database or network:

```bash
python -m quantedge.offline_cli --revisions revisions.json --sessions sessions.json --currency EUR --history-start 2024-01-01 --verify-calendar XPAR
```

The revisions file is a JSON array with `day`, integer `revision`, `open`, `close`, `currency`, `quality_status`, `published_at`, and `first_available_at` fields. Dates and timestamps use ISO 8601; timestamps must include an offset. Include each revision as it became available, including corrections and invalid revisions. The session manifest uses the format above. The command prints both simulations and their metrics to standard output, sizes at the signal close, and assumes the retrospectively recorded next open. Calendar verification is optional but recommended. A free data download alone does not establish historical availability: fabricated or current-only timestamps cause look-ahead bias. Input provenance and calendar selection are caller responsibilities. The explicitly research-only output cannot qualify a PAPER cycle, and USD results and metrics are in USD.

Optionally add `--opening-evidence openings.json` to use caller-supplied opening observations for fills. The file is a JSON array containing `day`, `price`, `observed_at`, and `available_at`, with exactly one entry for each session after the first. Both timestamps must equal that session's opening time. Duplicate, missing, extra, or late observations fail the replay. The output identifies this assumption as `caller_supplied_opening_evidence`; it remains an optimistic zero-latency simulation and does not certify the source or make the output PAPER-eligible.

Add `--audit-history` to include the selected revisions and their publication and availability timestamps at each signal cutoff in the offline JSON report. Programmatic callers can use `run_offline_backtests_with_audit`, which returns `(results, audit)`. The audit can be large because it includes the complete visible history for every session. It records the caller's assertions, including corrections visible at later cutoffs; it does not prove that the input archive is complete or authentic and does not qualify the data for PAPER. Failed replays return no audit.

The CLI also includes an `execution_audit` entry for every possible execution session when `--audit-history` is enabled. It identifies the simulated opening price and its source, the opening observation when supplied, and the session revision selected at the later history cutoff. This distinction makes a retrospective open visible even on days without trades; neither kind of caller-supplied evidence certifies an executable price or makes the replay PAPER-eligible.

The audited CLI report also includes `run_parameters` (including the session manifest, currency, fees, sizing, and calendar selection) and `decision_audit`, with the actual momentum and buy-and-hold target returned at each cutoff. A `null` target means no new decision; the final session's decision has no subsequent execution in the replay. Decisions are recorded during the original simulation, so requesting an audit does not run the strategies a second time. These records describe the supplied inputs and simulation, not source certification or PAPER authorization.

Each backtest result also records `execution_decisions`: the signal date, next execution date, target, requested quantity, sizing and execution prices, and outcome. Outcomes distinguish fills, an opening gap that makes a fixed buy unaffordable, insufficient cash to size even one share, and an exposure already at its target. A final-session signal has no execution decision because there is no later session in the replay. These are simulation records, not evidence of real orders or certified execution prices.

Backtest sizing and simulated cash accounting interpret the decimal string representation of input prices, cash, and fees exactly, avoiding binary floating-point rounding when an order is exactly affordable. Reported snapshot cash and equity remain floating-point values; this accounting convention does not certify prices or execution.

For optional research-only EUR equity marks, supply `--fx-revisions fx.json`. The JSON array contains `day`, integer `revision`, `base`, `quote`, `rate`, `quality_status`, `published_at`, and `first_available_at`. Only EUR/USD and USD/EUR are accepted; EUR/USD is USD per EUR. At each session cutoff the latest effective day and latest visible revision per pair are selected; stale rates (over four calendar days), invalid corrections, duplicate revisions, and both directions on the same latest day fail closed. The report includes the rate and revision used for each strategy and benchmark mark. EUR inputs use a rate of one. These marks do not simulate FX conversion or EUR-funded trades, and the original metrics remain in the instrument currency. Caller-supplied timestamps and rates are uncertified and cannot authorize PAPER.

The optional EUR valuation also reports strategy and benchmark return, drawdown, and zero-risk-free Sharpe using the first session cutoff mark as the baseline and subsequent cutoff marks as the return series. The reported dates identify that interval; a single mark has zero return and no Sharpe. This is a valuation of native-currency simulated equity, including cash, not a EUR-funded trading simulation. No initial FX conversion is assumed. The marks and metrics remain research-only.

## Read-only automatic scanner

The optional `scripts.scheduled_scanner` process calls only `GET /health`,
`GET /scan-markets`, and the read-only `POST /scan` and `POST /research-scan`
routes; it never opens the PAPER DSN or calls a portfolio, ledger, or order
route. `GET /scan-markets` reads MKD's active Yahoo
equity/stock identities in EUR/USD and returns the current MIC set, so every
scheduled run follows the full active market universe instead of a fixed list.
Unsupported, duplicate, or inconsistent MIC/count responses fail closed before
any scan. XATH maps to the ASEX calendar alias provided by
`exchange_calendars`. The user systemd templates in
`systemd/quantedge-research-scan@.service`
and `.timer` schedule it for Tue–Sat at 13:05 UTC, five minutes after the current
MKD timer's 13:00 UTC trigger. The scanner waits up to 90 minutes for MKD's
same-day timer trigger and service completion, then requires `Result=success`, a
same-day report generated after 13:00 UTC, `success=true`, all expected IDs
processed, and an empty failure list. If any condition fails, it writes a
`failed_closed` state record and makes no API scan calls. The default MKD daily
cycle can take up to 90 minutes; the service timeout is 100 minutes. If the cycle
exceeds that limit, no scan occurs for that day.

Before scanning, the process takes a nonblocking shared lock on MKD's existing
`daily-eod.lock`; this closes the race where a new collection begins after the
status check. A private per-day claim and global lock prevent duplicate or
concurrent scans. A failed or interrupted claim is not retried automatically that
day; it remains visible for review. Each successful state record contains the MKD
report hash, both scanner responses with digests, session per market,
ranked/rejected counts, quality/exclusion reasons, and explicit zero PAPER
calls/ledger writes. The qualified scanner excludes unverified bars. The separate
research scanner may rank legacy/staged bars only when every expected exchange
session exists and the observed endpoint's source and quality flags match. Its
derived scores retain per-instrument provenance hashes and explicit
`certified=false`, `backtest_eligible=false`, and `paper_eligible=false` flags;
no raw OHLC rows are copied into scheduler state and the report cannot enter the
qualified backtest or PAPER routes. It never certifies or promotes data.
`QE_ENABLE_PAPER=0` is fixed in the unit.

The scanner UI exposes the same distinction: “Scanner les données qualifiées”
uses only MKD-qualified history; “Recherche non certifiée” is current research
only and displays the data-quality mix and provenance SHA-256. The latter is not
an input to the backtest or PAPER portfolio.

After deploying a validated release, copy both unit templates to
`~/.config/systemd/user/`, verify them with `systemd-analyze --user verify`, and
enable only the instance for that release SHA, for example
`systemctl --user enable --now quantedge-research-scan@<release-sha>.timer`.
Rollback is `systemctl --user disable --now quantedge-research-scan@<release-sha>.timer`;
the API, Web, DB unit, and PAPER ledger are untouched by this scanner timer.
This template is not enabled by this PR.

## Pending-open PAPER mode (separate simulation-only route)

`scripts.scheduled_paper` can also run the separate `--observed-paper` route.
It requires the isolated QuantEdge database, `QE_ENABLE_PAPER=1`, and the
explicit `QE_PAPER_OBSERVED_MODE=1` gate. This route accepts only a complete
dated market-membership report and records new orders as pending before their
next exchange open. Order quantities are fixed at the signal cutoff. A later
MKD cycle may confirm a fill only when the EOD bar for that exact next session
has been published and its `first_available_at` is no earlier than the
simulated open. The ledger keeps source `published_at`, `first_available_at`,
and `ingested_at` separate from `submitted_at`, simulated `execution_at`, and
ledger `recorded_at`. It does not infer a provider observation time from
ingestion. An EOD close is never
used as if it were an intraday/open observation.

The EOD bar must have complete exchange-calendar and point-in-time provenance.
For `staged_unverified` signals, the PAPER reader also validates OHLC
consistency, provider-required volume presence, the complete expected session
series, and the ordering of publication, first availability, ingestion, and the
signal cutoff. It retains OHLCV, revision, instrument, currency, and all source
timestamps in the hashed signal provenance. The approved membership identity is
rechecked against the active MKD instrument and identifier records at the signal
cutoff. The reader also requires the documented corporate-action relation and
its point-in-time columns; an unavailable or incomplete action history blocks
all candidate signals, and any visible action in the history or next-open window
blocks that instrument. An incomplete universe, an unavailable next-session bar, an ambiguous
first observation, a stale or incomplete history, an inactive or changed
identity, an unqualified quality status, or unavailable qualified FX creates no
fill. The order stays pending while its execution session is open and is
cancelled with a reason if that session closes without complete observation.
`staged_unverified` is accepted only
when `QE_PAPER_ALLOW_STAGED_SIMULATION=1` is explicitly supplied; MKD's quality
status is never changed. It remains staged in the signal, pending order, fill,
mark, and trade ledger, with the simulation warning surfaced by the account API,
PAPER screen, cycle result, and scheduled state record. It is never eligible for
live execution. This does not certify data or change the qualified-history
scanner. The separate scheduled research scanner remains read-only and does not
write to the PAPER ledger. The route has no broker call and refuses a
configuration that declares broker/live execution enabled.
USD signal sizing, pending-open confirmation, and marks use point-in-time
qualified ECB FX (`QE_PAPER_FX_PROVIDER=ecb`); the equity bar provider is never
used as the FX provider.

Every observed PAPER cycle also requires a private JSON policy named by
`QE_PAPER_BENCHMARKS_FILE` (regular file, mode 0600). It must explicitly map
each source market MIC and currency to a Yahoo/MKD benchmark identity, with
`schema_version: 1`, `source: "operator_approved_quantedge_paper_benchmarks"`,
`approved_by`, and timezone-aware `approved_at`. The cycle resolves each pinned
instrument ID, symbol, MIC, provider, currency, active status, and validity
interval against MKD at the same cutoff, then requires complete calendar history
and provenance for at least 253 sessions in the same currency. There is no
default or inferred MIC-to-benchmark mapping. An absent mapping, stale or
incomplete benchmark series, or changed identity rejects candidate signals and
prevents the observed PAPER cycle from submitting pending simulated orders.
Benchmark quality is retained; any staged benchmark keeps the signal and its
permanent staged-data warning in simulation-only status.

The release template is `systemd/quantedge-paper-cycle@.service` with timer
`systemd/quantedge-paper-cycle@.timer`. The timer is **not enabled by this
change**. A protected
`~/.config/quantedge/paper.env` must provide separate `MKD_DSN` and
`QE_PAPER_DSN` (the latter must name `quantedge_paper`), the approved dated
manifest directory, and MKD report/shared-lock paths. Keep staged simulation
disabled unless explicitly accepted for the isolated PAPER route. Install the
templates and enable the exact validated release only after a recent approved
manifest and the target PAPER database are verified. Rollback disables only
`quantedge-paper-cycle@<release-sha>.timer`; it does not touch MKD or the
ledger.

Before enabling this route on any database, stop its PAPER timer and take a
verified PostgreSQL custom-format backup, for example with
`pg_dump --format=custom --file=/path/to/quantedge-paper.dump "$QE_PAPER_DSN"`.
Apply the additive schema setup explicitly with
`QE_PAPER_DSN=... python scripts/migrate_observed_paper.py --backup /path/to/quantedge-paper.dump`.
The cycle runner never executes DDL; it fails closed until pending-order,
cycle-claim, mark, and trade-provenance schema is present. For rollback, stop
the release timer and restore the pre-migration backup into the isolated PAPER
database; do not delete or rewrite existing trade history.

### Optional six-decimal simulation

Integer sizing remains the default. Pass a boolean `fractional=True` to the Python
allocation, rebalance or backtest functions to request six-decimal sizing.
The ledger returns whole units as integers and fractional quantities as decimal
strings. Pending and confirmed quantities must both support six decimal places.

Before upgrading a legacy bigint ledger, stop writers in a maintenance window,
back up and test restore the dedicated quantedge_paper database, then run
`psql -X -v ON_ERROR_STOP=1 -d quantedge_paper -f scripts/migrations/fractional.sql`
on that database's socket. The migration keeps the original columns, is atomic
and skips already migrated tables. New installations use the numeric schema.
Revert code only if no fractional fills or intents exist. Otherwise keep numeric
readers and fix forward. Never truncate or round the portfolio to downgrade.
This option confers no PAPER authorization.

### V2 research and blocked admission

The application accepts no HTTP attestation or order. GET /v2/admission
recomputes the diagnostic from a dated blocked review. Add ?historical=true
to require point-in-time evidence. The response includes the original date,
SHA-256, uncertainty for ranks 5/10/20, exclusions, sector, venue and currency
coverage. It always reports execution_authorized=false. The server reads
current.sha256 and <digest>.json in QE_V2_REVIEW_DIR (default admission-v2
under the working directory). Publish the already reviewed, immutable JSON
first, then atomically replace the digest file. A digest pins a revision.
It cannot establish independent membership or completeness. The reader
rejects missing evidence, unexpected positive permissions and inconsistent
partitions with HTTP 503. It never advances an old review to a new date.

For internal research, pass the trusted decision timestamp, venue schedule
and identity to quantedge.v2.guards.qualify. It requires the latest 253
closed sessions for 12-1 momentum. The 550-day historical audit remains
separate. Use actions.prepare on the complete window before certifying
adjustments. A verified empty manifest is required even for no events.
A caller must authenticate issuers and documents outside this API.
Use guards.rank with the entire dated universe, pending orders and holdings.
Unbounded exclusions and ties across the fifth position block selection.
guards.plan returns simulation intents only, with opt-in fractional sizing.
Recheck opening chronology and budget under the ledger lock before simulation.

registry.init(db) creates the qe_events schema explicitly in quantedge_paper.
Back up and restore-test first. Use registry.register in a transaction for
immutable economic revisions, then visible(db, at) for the as-known view.
Candidates and ambiguous cases confer no rights. The registry experiment
uses its own isolated book. It never posts to the PAPER account. Keep the
book uninitialized for an evidence-only deployment. Roll back by restoring
the previous application and retaining the additive schema. Preserve newer
ledger rows and evidence. No automatic data deletion or cycle replay.

### Two-market economic replay

`quantedge.economics.simulate(panels, start, end, policy, fractional, tariff)`
compares the eleven entries in POLICIES using a single EUR 500 cash balance.
Supply a Panel for each of EUR and USD, with disjoint immutable identities,
venue calendars, scores from completed sessions, EUR quotes translated at
observable exchange rates and ex-date dividends in EUR. The caller must
qualify membership, action adjustments, calendars and publication cutoffs.
Incomplete score sets stop the run. Benchmarks come from Panel.reference.
This is exploratory research. No policy is assigned to the scheduler.

Opening checks process EUR then USD, mark the other group at its last known
price, reserve exit fees and never reuse unconfirmed proceeds. Weekly and
monthly portfolio changes use the first common decision of the period.
Risk reductions and exits on nonpositive momentum remain active. At stress
the per-order fee is EUR 0.50, slippage 10 bp and USD conversion 5 bp.
Pass proportional_bps separately for variable commissions. Returns include
receivable dividends without reinvestment. Gross adds costs back to the same
fills. Win rate and profit factor use realized sale legs excluding dividends.
Holding time covers closed positions in calendar days. Turnover divides gross
notional by initial EUR 500. Sharpe and Sortino use 252 sessions and zero hurdle.

GET /v2/corporate-actions reads the latest dated non-authorizing receipt
from PostgreSQL. Reapply registry.init after backup to add the immutable
diagnostics table. evidence.bind requires the full archive bytes, expected
SHA-256 and evidence cutoff. The receipt is bound to the exact visible
revisions. Identical replay returns the same receipt. Partial archives,
future observations, issuer or amount mismatches and double-credit claims
fail closed. The adjusted-close residual is a price-relative feed diagnostic.
Rounded amounts are never accepted as nominal payment instructions.

### Reviewed point-in-time portfolio replay

The optional API adapter for POST /portfolio-backtest requires an operator
archive in QE_REPLAY_ARCHIVES in addition to the snapshot registry. Keys in
approvals.json are MIC/start/end (ISO dates). Each record pins sha256,
reviewer and reviewed_at. Store the immutable JSON as <sha256>.json.
Protect this directory from the application writer. The operator must verify
the producer, sources and completeness independently. The server never
accepts client-supplied approvals. See tests/test_v2_replay.py for the
wire format and a deterministic request.

Every decision uses the dated OFFICIAL_CONSTITUENTS snapshot and only the
252 preceding sessions plus the signal session. The adapter requires raw,
validated MKD bars and opening FX rates (at most four days old) by the
applicable cutoff. Price and FX vintages are fixed for the replay. Only a
common calendar with uninterrupted histories across the union of members
is supported. A listing change, missing history or any event requiring
adjustment blocks this path. The market panel must include an independently
reviewed empty action window for each listing. Preserve and report all
excluded intervals. A blocked interval has no assigned return.

The adapter requires EUR 500, at most five positions and at most 20 percent
per position. Fees and slippage are explicit request parameters. Fractional
quantity is optional. Excluded members leave at the next available shared
opening. A successful response is exploratory, without PAPER eligibility.
The existing portfolio reader returns NO_GO when either registry is missing.

### Pending-open simulation

The observed PAPER path accepts QE_PAPER_FRACTIONAL=1 to opt into six-decimal
quantities and QE_PAPER_FEE_EUR for a non-negative fixed fee per execution
(up to eight decimal places). Defaults remain whole units and zero fees.
Use the numeric migration before fractions. Neither setting grants permission.
No slippage is modeled on this route. Do not treat it as an approved cost model.

Outstanding orders suspend new baskets while allowing marking. No sale proceeds
are budgeted for replacements. At confirmation the immutable size is checked
against available funds, the five-position limit and 20% including fees.
Earlier observed fills and prior marks known by the open can collateralize
holdings. Missing prices cannot free a slot. Cancellations retain their reason.

### Benchmark review

GET /v2/benchmark verifies a private EXSA.DE archive in QE_V2_BENCHMARK_DIR
(default benchmark-v2). The manifest digest in current.sha256 selects a JSON
object containing the dated receipt and two Yahoo probes. The history, each
probe response and the Financial Times response are content-addressed. The two
Yahoo endpoints document the same missing session. They count as one provider.
Only a complete five-session secondary window can be checked. The four anchors
must match OHLC and volume and the missing row must retain its FT attribution,
receipt time and unknown publication time. The review fails if the 12-1 score
changes. It does not update MKD, authorize trading or certify historical coverage.

GET /v2/corporate-actions/{instrument_id} displays the latest reviewed partition
for one canonical UUID. It compares all revision IDs and source digests with the
database receipt before returning individual dates, warnings and dispositions.
The private QE_ACTION_HISTORY_DIR (default action-history) stores the reviewed
body under its SHA-256 and a lineage.sha256 pointer to a dated issuer index.
Only documentary observations available by the review cutoff may be used.
A ticker change does not authorize splicing returns. No matching event in this
partition provides no assurance that the instrument had no corporate actions.

### Observed scheduler recovery

Before deploying this worker restore and verify a backup of quantedge_paper.
Apply scripts/migrations/observed_receipt.sql to that database. The additive
columns are nullable for prior cycles. The partial unique index covers only
days recorded by the observed scheduler. Roll back the worker with these
columns in place. Never drop a receipt to retry a session.

Use scripts.preflight as the read-only service condition. The current review
is diagnostic only and cannot authorize PAPER. A nonempty event relation alone
does not certify completeness. The condition requires independent out-of-sample
and PAPER approvals. The timer must stay inactive while these are missing.

The scheduler binds the actual manifest bytes, start, UTC day and MKD report
digest to its private state. Observed postings, mark and receipt commit together.
After a crash with a running or failed local claim, use the same private state
directory and isolated database configuration with
`python -m scripts.reconcile_paper YYYY-MM-DD`. It obtains the scheduler lock,
opens a read-only database transaction and restores the local summary only for
a matching committed receipt. Missing, corrupt or inconsistent evidence requires
operator investigation. Never rerun an earlier production cycle.

### Cost robustness

GET /v2/economics accepts policy (default daily) and fractional (default true).
QE_ECONOMICS_DIR selects an immutable local archive, default economics-v2.
Each of two disjoint research panels and their union is assessed over eight
adjacent quarters, two six-month phases, the following year and two full years.
The initial EUR 500 is reset only in the isolated simulator at the start of
each window. Do not compound these separately initialized quarter returns.
The last year was already observed. The study cannot certify generalization.

The engine now reports entries, additions, partial sales, full closures,
notional and costs below EUR 5, and the mean inverse concentration of invested
weights (zero when flat). Gross return uses identical fills with friction
added back. Open and closed net cash flows include dividend accruals exactly
once. Legacy win rate and profit factor describe disposals. The roundtrip
metrics aggregate all legs and distributions through final disposal.

### Prospective membership evidence

Keep the absolute path in `QE_MEMBERSHIP_APPROVALS` under independent custody,
read-only to the worker, separate from the dated membership input directory.
The JSON contract has `schema_version` 1 and `approvals` keyed by lowercase
SHA-256 of exact manifest bytes. Each decision carries `approved`, `as_of`,
`approved_at`, distinct `reviewer` and `producer`, and `sources` for SP500 and
EURONEXT. Archive each official composition beside the registry under
`sources/<sha256>`. See tests/test_prospective_approval.py for the exact fields.
The reviewer must compare all rows against the primary documents and confirm
coverage, dates and authority. Hash verification cannot authenticate a reviewer
or establish that an arbitrary PDF is official. Never place test fixtures in the
production registry. Each member needs a stable mkd_candidate UUID across the
dated and current provider mappings. Missing evidence blocks PAPER.

### Rolling cost evaluation (research only)

GET /v2/economics/walk-forward accepts panel prior, new24, expanded or new48
and fractional true or false. It reads a server-installed, digest-pinned
archive and validates every decision against four earlier, consecutive
quarters. Prior and new24 are disjoint. The long sample reuses the new24
names, so their results are dependent. Input universes are survivors.
Continuous evaluation keeps cash, positions, outstanding orders, holding
periods and costs through every policy change. Only calibration quarters
start independently at EUR 500.

The seven prespecified comparisons combine daily, weekly and monthly clocks
with risk reductions at every venue open. New hurdle policies use an 18%
target and two percentage points of tolerance, a EUR 25 floor for discretionary
orders, rank improvements of two or four places and a hurdle of one or
1.5 times two-sided estimated friction. The benefit proxy extrapolates the
relative 12–1 trend over 21 sessions on matched notional. It is not a
calibrated return forecast. Safety exits bypass retention and order floors.
Exclusions are dated sets on common decision days and must be supplied on
every affected decision. Do not infer exclusion history from today's list.

The trailing criterion adds median and worst quarterly excess over equal
SPY / EXSA, subtracts maximum quarterly drawdown, then prefers less turnover
and uses the label for deterministic ties. The same schedule runs with zero
or ten extra commission basis points, then 25 basis points and twice the
fixed fee, FX and slippage assumptions. Reconciliation checks nominal
turnover, every fee component, open and closed P&L, and gross versus net
for identical fills. Drift between venue opens remains measurable. These
are retrospective out-of-fold diagnostics only. No blind future observations
or certified historical memberships are assumed. No authorization is issued.

### Filing corroboration and coverage limits

Run `python -m scripts.filing_review --cache CACHE --manifest MANIFEST --extras EXTRAS --output NEW_DIRECTORY`
against a read-only PostgreSQL session and the normalized SEC SQLite archive.
Set QE_PAPER_DSN through the protected service environment. The importer
joins exact instrument IDs and CIKs only. Unresolved roster rows are counted
and excluded from identity joins. The command creates a new digest-addressed
research archive. Test it on a restored database before installing as
filings-v2. GET /v2/filing-review returns aggregate counts, optionally with
?symbol=VZ to inspect the separate dated instruments for a ticker.

A clause match requires a declared dividend amount in dollars or cents,
ordinary common shares, and separately labelled record and payment dates.
The match is a text heuristic. A normalized excerpt and the original source
have distinct checksums. The source hash is an archived reference, not a
recomputation from normalized text. SEC acceptance predating the event does
not prove local availability, ex-date, entitlement or settlement. An empty
result does not certify absence of other events.

The observed free feeds cannot supply an independently certified historical
universe, publication history and full adjustment methodology in this dataset.
An alternative implementation should ingest versioned official constituent
snapshots, identifier intervals, exchange notices, vendor basis and dated
revisions through independent adapters. Archive original bytes and receive
times before any normalization. Have a separate custodian compare membership
row by row and attest event partitions including explicit zero-event windows.
A signed dated attestation must cover the exact listing, calendar, currency,
source hashes and price basis. Reject revisions absent at the decision cutoff.
Use either raw prices with verified entitlements or a total return series
without cash additions. Preserve tickers as aliases. Run the existing fixed
rules on uncensored forward arrivals before considering admission. Never use
ETF membership or a static list as a silent replacement for the strategy.

### Paired opening exposure reductions

GET /v2/economics/safety-trims accepts the same panel and fractional parameters
as walk-forward. A safety sale still executes immediately when the conservative
20% opening limit binds. The paired experiment sells down to 18% on that
occasion, using the existing two-point tolerance. A stricter target or a full
exit always wins. No extra purchase or deferral is allowed. Other holdings
remain untouched until a rule actually applies.

Use quantedge.v2.trims.paired with the original EUR and USD input panels and
validated forward document. Each of three fee schedules must reproduce its
original continuous path exactly before comparison. The rule choices are
held fixed, without refitting. The archive is bound to the walk-forward
digest. This is a retrospective sensitivity test on survivor panels.
It neither establishes a superior policy nor grants PAPER permission.

For a declaration split across two sentences, the filing review requires
a board declaration or authorization, a single cash amount per common
share, an immediate dividend reference, and separately labelled record
and payment dates. Conditional wording or an intervening sentence blocks
this match. These clauses corroborate terms only. Keep the two observation
dates separate and never infer publication or adjustment authority.

### Dated listing gaps

GET /v2/listing-gaps returns the denominator and unresolved listing counts for an archived observation. Add ?details=true for individual review. The inventory compares the exact currency, venue and symbol with the MKD identifier at the source retrieval timestamp. A different MIC, an expired identifier or a shared ISIN across listings requires investigation. A missing symbol does not prove a missing issuer. The ETF proxy is only a comparison and never authorizes membership.

The deployment supplies listings-v2/current.sha256 and the corresponding SHA-256 named JSON generated by quantedge.v2.listings.reconcile after source integrity checks. The review identifies the source digest, observation date and calculation time. Calendar coverage and cross-listing counts overlap the reason categories. Neither changes the denominator. This research endpoint has no ledger access.
