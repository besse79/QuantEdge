"""Diagnostic for a missing Xetra benchmark session. No data or ledger writes."""

from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from uuid import UUID
from zoneinfo import ZoneInfo

from quantedge.calendar import exchange_sessions
from quantedge.factors import Observation, momentum_score
from .admission import validate
from .registry import require, stamp
from .replay import unique

FIELDS = ("open", "high", "low", "close", "volume")
FT = "Financial Times"


def close_match(left, right):
    validate(left)
    validate(right)
    return all(
        abs(Decimal(str(left[k])) - Decimal(str(right[k]))) <
        (Decimal("0.00001") if k != "volume" else 1)
        for k in FIELDS
    )


class Table(HTMLParser):
    """Read the long date and integer volume, ignoring compact mobile variants."""

    def __init__(self):
        super().__init__()
        self.rows = {}
        self.cells = None
        self.compact = False

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            require(self.cells is None, "nested row")
            self.cells = []
        if tag == "td":
            self.cells.append("")
        if tag == "span":
            self.compact = dict(attrs).get("class") == "mod-ui-hide-medium-above"

    def handle_data(self, data):
        if self.cells and not self.compact:
            self.cells[-1] += data

    def handle_endtag(self, tag):
        if tag == "span":
            self.compact = False
        if tag == "tr":
            day, o, h, low, c, volume = (v.strip() for v in self.cells)
            key = datetime.strptime(day, "%A, %B %d, %Y").date().isoformat()
            require(key not in self.rows, "duplicate secondary bar")
            require(re.fullmatch(r"[0-9]{1,3}(?:,[0-9]{3})*|[0-9]+", volume), "volume")
            row = dict(zip(FIELDS, (o, h, low, c, int(volume.replace(",", "")))))
            validate(row)
            self.rows[key] = row
            self.cells = None


def check_window(primary, secondary, target):
    """Require two adjacent exchange sessions on each side and a single gap."""
    days = sorted(secondary)
    require(len(days) == 5 and target == days[2], "unbracketed gap")
    sessions = exchange_sessions("XETR", date.fromisoformat(days[0]), date.fromisoformat(days[-1]))
    require([str(s.day) for s in sessions] == days, "calendar")
    require(target not in primary, "replacement forbidden")
    validate(secondary[target])
    for day in days:
        if day != target:
            require(day in primary and close_match(primary[day], secondary[day]), "anchors")


def verify_missing(raw, target):
    result, = raw["chart"]["result"]
    meta = result["meta"]
    require((meta["symbol"], meta["exchangeName"], meta["currency"],
             meta["exchangeTimezoneName"]) == ("EXSA.DE", "GER", "EUR", "Europe/Berlin"), "listing")
    dates = [str(datetime.fromtimestamp(t, ZoneInfo("Europe/Berlin")).date())
             for t in result["timestamp"]]
    require(dates == sorted(set(dates)) and target in dates, "primary calendar")
    quote, = result["indicators"]["quote"]
    require(all(len(quote[k]) == len(dates) and quote[k][dates.index(target)] is None
                for k in FIELDS), "nonempty primary bar")
    return {d: {k: quote[k][i] for k in FIELDS} for i, d in enumerate(dates) if d != target}


def review(folder: Path, now=None):
    """Verify a locally pinned archive and recompute the research-only diagnostic."""
    now = now or datetime.now(timezone.utc)

    def read(digest):
        require(re.fullmatch("[0-9a-f]{64}", digest), "checksum")
        with (folder / digest).open("rb") as stream:
            body = stream.read(4 * 1024 * 1024)
        require(len(body) < 4 * 1024 * 1024 and sha256(body).hexdigest() == digest, "archive")
        return json.loads(body, object_pairs_hook=unique)

    digest = (folder / "current.sha256").read_text("ascii").strip()
    doc = read(digest)
    receipt = doc["receipt"]
    checked = stamp(receipt["checked"])
    require(checked <= now and receipt["execution_authorized"] is False, "cutoff")
    data = read(receipt["sha"])
    bridge = receipt["bridge"]
    target = bridge["day"]
    require(
        bridge["provider"] == FT and bridge["source_symbol"] == "EXSA:GER:EUR"
        and bridge["isin"] == "DE0002635307" and bridge["mic"] == "XETR"
        and bridge["currency"] == "EUR" and bridge["quality"] == "staged_unverified"
        and bridge["published_at"] is None and bridge["transformation"] == "none"
        and bridge["paper_eligible"] is False and bridge["certified"] is False
        and bridge["identity_scope"] == "current cross-reference only"
        and re.fullmatch(r"https://markets[.]ft[.]com/data/equities/ajax/get-historical-prices[?][^#]+&symbol=261526", bridge["source"]),
        "secondary identity",
    )
    UUID(bridge["instrument_id_candidate"])
    calendar = exchange_sessions("XETR", date.fromisoformat(receipt["start"]),
                                 date.fromisoformat(receipt["end"]))
    require([str(x.day) for x in calendar] == [x["day"] for x in data], "history")
    require([x for x in data if x["provider"] != "yahoo"] == [bridge], "attribution")
    primary = {}
    for session, bar in zip(calendar, data, strict=True):
        validate(bar)
        if bar["day"] == target:
            require(session.closes_at <= stamp(bar["observed_at"]) <= checked, "FT clock")
            continue
        require(bar["currency"] == "EUR" and bar["quality_status"] == "staged_unverified"
                and session.closes_at <= stamp(bar["published_at"]) <= stamp(bar["first_available_at"])
                <= stamp(bar["ingested_at"]) <= checked, "primary clock")
        primary[bar["day"]] = bar
    table = Table()
    table.feed(read(bridge["digest"])["html"])
    table.close()
    check_window(primary, table.rows, target)
    require(all(Decimal(str(bridge[k])) == Decimal(str(table.rows[target][k]))
                for k in FIELDS), "FT values")
    require(len(doc["probes"]) == 2, "probes")
    for probe, host in zip(doc["probes"], ("query1", "query2"), strict=True):
        require(probe["url"].startswith(f"https://{host}.finance.yahoo.com/v8/finance/chart/EXSA.DE?")
                and calendar[-1].closes_at <= stamp(probe["observed"]) <= checked, "probe")
        check_window(verify_missing(read(probe["sha"]), target), table.rows, target)

    def score(bars):
        return momentum_score([Observation(b["day"], float(b["close"])) for b in bars],
                              receipt["end"])

    require(score(data) == score(primary.values()) == receipt["score"], "momentum changed")
    require(len(primary) == receipt["yahoo"] and len(data) == receipt["research_bars"], "counts")
    return dict(symbol="EXSA.DE", mic="XETR", currency="EUR", as_of=receipt["end"],
                checked_at=receipt["checked"], sha256=digest, sessions=len(data),
                primary="yahoo", primary_bars=len(primary), supplement=FT,
                day=target, close=bridge["close"], observed_at=bridge["observed_at"],
                published_at=None, matched_anchors=4, unchanged_momentum=True,
                point_in_time=False, certified=False, execution_authorized=False)
