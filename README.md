# QuantEdge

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

Only qualified MKD revisions available at each cutoff are eligible. Missing execution sessions abort. The backtest also rejects a manifest that skips an intervening session visible in a later snapshot, but cannot detect an omitted session absent from the source; use a complete exchange calendar. Historical signals are simulated at the next recorded open. The strategy needs 253 observations and uses positive 12-1 momentum. The report is research-only, with no broker integration. Real PostgreSQL acceptance, calendar completeness, and provenance coverage must be verified before operational use.

History, PAPER execution quotes, and FX conversion reject duplicate rows tied at the latest visible revision for the selected session or FX pair. Older revisions do not break a tie at the latest revision. FX selects the newest effective date and the latest visible revision for each direction; if both EUR/USD and USD/EUR are present on that date, conversion fails as ambiguous. These checks do not certify the data or establish that revision numbers reflect publication order.

The strategy and benchmark share one history load per session, so each comparison uses the same cutoff snapshots and execution prices. This does not certify the source or replace an immutable point-in-time data archive.

Historical replay cutoffs may fall after midnight when publication is delayed, provided each cutoff is at or after its session close and strictly before the next session opens. The exchange-calendar helper also permits a publication delay that crosses midnight; the replay checks it against the next opening. The PAPER fill path currently requires the signal timestamp to precede the execution date, so overnight-cutoff research results do not imply that a PAPER cycle can use that timing.

The recorded opening price is taken from the revision available at that session's cutoff, so it is a retrospective execution-price assumption; later corrections to the open can affect the simulated fill. It is not evidence that the price was observable at the opening time. The qualified scanner also requires the actual signal session close and rejects a latest bar published before it; PAPER cycles require that close in each scanner row. The PAPER qualification path accepts reports from the qualified-history scanner only, and rejects mixed or unspecified research sources even when universe membership is verified. This source label is an internal workflow guard, not independent certification: callers must use trusted scanner output and independently verify membership and data provenance.

The research CLI fixes buy quantities using the close visible at the signal cutoff, including the fee. If the next opening price makes the fixed order unaffordable, the simulated buy is skipped; it is not resized with knowledge of the opening price. Programmatic callers also use this behavior by default. The explicit `sizing="execution_open"` mode sizes using the next open and is a retrospective assumption; existing programmatic callers that require the old behavior must opt in. Neither mode certifies execution or makes the results PAPER eligible.

Programmatic backtest callers can instead pass `opening_evidence`, a mapping from every execution-session date (all sessions after the first) to `OpeningEvidence(price, observed_at, available_at)`. Both timestamps must equal the session open, so a later-published opening price is rejected before history is read. The supplied price is used for simulated fills while signal histories retain their own cutoff snapshots. This is a strict, optimistic zero-latency execution assumption, not proof of an executable price or of source provenance. The evidence is caller-supplied; this repository does not provide a certified historical opening feed, and results remain research-only. Without this argument the retrospective assumption above remains in effect.

PAPER currency conversion accepts only qualified EUR/USD FX records available by the conversion cutoff; the execution quote currency must match the qualified scanner report. These checks rely on the supplied data and do not certify its source.

A PAPER cycle requires all ranked instruments to share the same signal session and cutoff, including when qualified scanner reports are merged. Each candidate's eligibility flag must agree with the sign of its momentum. These guards prevent a mixed-time ranking or inconsistent candidate flag from reaching the simulated ledger; they do not establish source certification, calendar completeness, or actual execution at the modeled close.

PAPER cycles and fill loading reject future cutoffs, and batch execution rejects fill evidence whose availability is in the future. Order quantities use the signal-session close and FX available at the signal cutoff, before execution-day prices are loaded. Fills at the next session close remain retrospective simulations: the final close is only available after the close and cannot establish an executable live price. If fixed quantities are unaffordable at the simulated fills, the entire cycle rolls back. These time checks do not certify the supplied evidence.

Direct PAPER-cycle callers must supply each instrument's exchange calendar name as `calendar`, plus its actual `session_close`. The cycle verifies the signal and execution closes, requires consecutive sessions on that calendar, and requires the signal cutoff to be strictly before the execution session opens, all before accessing either database. Calendar identity and membership still require independent verification; exchange calendar data is not source certification.

PAPER cycles must be recorded in chronological execution-session order. A new backdated cycle is rejected atomically because the current account already includes later activity. A replay is a no-op only when its report, expected universe, sessions, cutoff, FX provider, and fee match the recorded input fingerprint; changed inputs fail closed. Fingerprints compare the supplied representations, so even equivalent values expressed differently can be rejected. Cycle records created before fingerprints were introduced cannot be verified and also fail closed on replay. A fresh isolated PAPER ledger is needed to replay an earlier history. This fingerprint binds the request, not the underlying market data or its provenance.

For an existing manifest, add `--verify-calendar XNYS` (using the appropriate exchange calendar name) to verify every session between its first and last dates, including opening and closing times, before reading history. The optional `calendar_name` argument provides the same check to backtest callers. The free `exchange_calendars` package must be installed. Calendar verification covers the entire interval from history start through the last simulated session. Every returned bar, including warm-up history, must belong to that calendar and be published at or after its session close. The caller must still choose the correct exchange and endpoints. Every calendar session from history start through each signal session must have a qualified bar at that signal cutoff; missing warm-up bars abort the run. Choose history start no earlier than the instrument’s first eligible session. Data provenance remains independently unverified. Without this option, omitted sessions absent from the data cannot be detected.

PAPER scanner histories must also be checked against the instrument's exchange calendar. Pass `calendar_name` to `scan`; it rejects missing sessions, non-session bars, and warm-up bars published before their exchange close. A PAPER cycle requires each row's history calendar to match its execution calendar. The cycle CLI supplies the calendar and checks the preceding 550 calendar days, so an instrument with a shorter or incomplete history is rejected. An unchecked scanner report remains research-only. Calendar names in reports are internal workflow evidence, not independent certification; callers must use trusted scanner output and verify the instrument's exchange and provenance.

For offline research, `quantedge.offline_backtest.run_offline_backtests` accepts a sequence of `Revision` records for a single instrument and source, together with the same sessions and signal callbacks used by the MKD backtest. It selects the highest revision visible at each cutoff and rejects ties and unqualified selected data through the existing history checks. No database or network is accessed. Revision timestamps, prices, and source identity are caller assertions; this replay is research-only and cannot certify data or authorize a PAPER cycle. Calendar verification and opening evidence remain optional with the same limitations described above.

Direct `execute_batch` callers must provide `calendar` and `signal_session` on each intent. Before opening a ledger transaction, the adapter checks that the signal follows the signal session close, that the execution session is the next exchange session, and that the simulated execution timestamp is its actual close. The cycle supplies these fields automatically. This validates timing only; caller-supplied quotes and calendar identity still require independent provenance verification, and uncertified data remains research-only.

Offline momentum and buy-and-hold research can also run without a database or network:

```bash
python -m quantedge.offline_cli --revisions revisions.json --sessions sessions.json --currency EUR --history-start 2024-01-01 --verify-calendar XPAR
```

The revisions file is a JSON array with `day`, integer `revision`, `open`, `close`, `currency`, `quality_status`, `published_at`, and `first_available_at` fields. Dates and timestamps use ISO 8601; timestamps must include an offset. Include each revision as it became available, including corrections and invalid revisions. The session manifest uses the format above. The command prints both simulations and their metrics to standard output, sizes at the signal close, and assumes the retrospectively recorded next open. Calendar verification is optional but recommended. A free data download alone does not establish historical availability: fabricated or current-only timestamps cause look-ahead bias. Input provenance and calendar selection are caller responsibilities. The explicitly research-only output cannot qualify a PAPER cycle, and neither USD results nor metrics are converted to EUR.

Optionally add `--opening-evidence openings.json` to use caller-supplied opening observations for fills. The file is a JSON array containing `day`, `price`, `observed_at`, and `available_at`, with exactly one entry for each session after the first. Both timestamps must equal that session's opening time. Duplicate, missing, extra, or late observations fail the replay. The output identifies this assumption as `caller_supplied_opening_evidence`; it remains an optimistic zero-latency simulation and does not certify the source or make the output PAPER-eligible.

Add `--audit-history` to include the selected revisions and their publication and availability timestamps at each signal cutoff in the offline JSON report. Programmatic callers can use `run_offline_backtests_with_audit`, which returns `(results, audit)`. The audit can be large because it includes the complete visible history for every session. It records the caller's assertions, including corrections visible at later cutoffs; it does not prove that the input archive is complete or authentic and does not qualify the data for PAPER. Failed replays return no audit.

The CLI also includes an `execution_audit` entry for every possible execution session when `--audit-history` is enabled. It identifies the simulated opening price and its source, the opening observation when supplied, and the session revision selected at the later history cutoff. This distinction makes a retrospective open visible even on days without trades; neither kind of caller-supplied evidence certifies an executable price or makes the replay PAPER-eligible.

The audited CLI report also includes `run_parameters` (including the session manifest, currency, fees, sizing, and calendar selection) and `decision_audit`, with the actual momentum and buy-and-hold target returned at each cutoff. A `null` target means no new decision; the final session's decision has no subsequent execution in the replay. Decisions are recorded during the original simulation, so requesting an audit does not run the strategies a second time. These records describe the supplied inputs and simulation, not source certification or PAPER authorization.
