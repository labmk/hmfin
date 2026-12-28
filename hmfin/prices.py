"""Exchange prices (hmfin#2, docs/architecture.md, "Prices"): the last trade of each held security on Xetra, else
Börse Frankfurt, from Deutsche Börse's free delayed post-trade files.

Each venue publishes one consolidated file per trading day (gz, one JSON trade per line, ISIN in
`instrumentIdentificationCode`). The whole file is downloaded and only the held ISINs are kept, so
no provider learns what the household holds; that is why this source was chosen over a keyed API.
A price in another currency than the security's is dropped, never converted. The result is stored
as source `exchange`, which a statement, a trade or a typed-in price of the same day outranks.

`Fetcher` runs it once a day in a thread of its own; the Portfolio page and the API start it now.
"""
from __future__ import annotations

import gzip
import json
import logging
import re
import threading
import time
import urllib.request
from typing import IO, Callable

from . import budget, db, portfolio

log = logging.getLogger("hmfin.prices")
BASE = "https://mfs.deutsche-boerse.com/api/"
VENUES = (("DETR", "Xetra"), ("DFRA", "Börse Frankfurt"))   # first wins for a security on both
DAILY = re.compile(r"^(D[A-Z]{3})-posttrade-daily-(\d{4}-\d{2}-\d{2})\.json\.gz$")
TIMEOUT = 120
EVERY = 6 * 3600       # s between automatic runs; a run is cheap and idempotent
ISIN_AT = re.compile(rb'"instrumentIdentificationCode"\s*:\s*"([A-Z0-9]{12})"')


def _get(url: str) -> IO[bytes]:
    # The download answers with a redirect to a signed storage URL that expires in seconds, so the
    # redirect is followed at once (urllib does) and never stored.
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "HMFin"}), timeout=TIMEOUT)


def latest_daily(venue: str, get: Callable[[str], IO[bytes]] = _get) -> tuple[str, str] | None:
    """(file name, trading day) of the venue's newest daily file, or None when there is none."""
    with get(BASE + venue + "-posttrade") as r:
        files = json.load(r).get("CurrentFiles") or []
    days = sorted((m.group(2), f) for f in files if (m := DAILY.match(f)) and m.group(1) == venue)
    return (days[-1][1], days[-1][0]) if days else None


def last_trades(stream: IO[bytes], wanted: dict[str, str]) -> dict[str, tuple[str, int]]:
    """The last trade per wanted ISIN as {isin: (trading day, price_e4)}. `wanted` maps ISIN to the
    security's currency. A line is parsed only when its ISIN is wanted: the file is ~190 MB."""
    out: dict[str, tuple[str, str, int]] = {}
    for line in stream:
        m = ISIN_AT.search(line)
        if not m or m.group(1).decode() not in wanted:
            continue
        try:
            t = json.loads(line)
            isin, at = t["instrumentIdentificationCode"], t["tradingDateAndTime"]
            if t.get("priceNotation") != "MONE" or t.get("priceCurrency") != wanted[isin]:
                continue   # a percentage (bond) or another currency is not a price per unit here
            p = portfolio.e4(t["price"])
        except (ValueError, KeyError, TypeError):
            continue
        if p is not None and p > 0 and (isin not in out or at > out[isin][0]):
            out[isin] = (at, at[:10], p)
    return {k: (d, p) for k, (_, d, p) in out.items()}


def held(conn) -> dict[str, str]:
    """ISIN -> currency of every security some depot holds today; one still without an ISIN is not looked up."""
    return {h["isin"]: h["currency"] or "EUR" for h in portfolio.holdings(conn, budget.today())
            if h["quantity_micro"] and h["isin"]}


def fetch(conn, get: Callable[[str], IO[bytes]] = _get) -> dict:
    """Fetch and store today's exchange prices; a report of what was found, never an exception for
    a venue that is down (the other one may still answer)."""
    wanted = held(conn)
    report = {"at": int(time.time()), "held": len(wanted), "priced": [], "missing": [], "venues": []}
    found: dict[str, tuple[str, int, str]] = {}
    for venue, name in VENUES:
        todo = {k: v for k, v in wanted.items() if k not in found}
        if not todo:
            break
        try:
            latest = latest_daily(venue, get)
            if not latest:
                report["venues"].append({"venue": name, "error": "no daily file"})
                continue
            with get(BASE + "download/" + latest[0]) as r, gzip.GzipFile(fileobj=r) as g:
                got = last_trades(g, todo)
            report["venues"].append({"venue": name, "day": latest[1], "priced": len(got)})
            found.update({k: (d, p, name) for k, (d, p) in got.items()})
        except (OSError, ValueError, EOFError) as e:
            log.warning("prices %s: %s", venue, e)
            report["venues"].append({"venue": name, "error": type(e).__name__})
    with db.tx(conn):
        for isin, (day, p, name) in found.items():
            sec = conn.execute("SELECT id FROM security WHERE isin = ?", (isin,)).fetchone()
            if sec:   # a person may have changed the ISIN while the file came in
                portfolio.set_price(conn, sec[0], day, p, "exchange")
    report["priced"] = [{"isin": k, "on_date": d, "price_e4": p, "venue": n} for k, (d, p, n) in sorted(found.items())]
    report["missing"] = sorted(set(wanted) - set(found))
    return report


class Fetcher:
    """Once every EVERY seconds, and at once on `wake()`; the last report is kept for the page."""

    def __init__(self, path, get: Callable[[str], IO[bytes]] = _get):
        self.path, self.get = path, get
        self.last: dict | None = None
        self.running = False
        self._stop, self._wake = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="hmfin-prices", daemon=True)
        self._thread.start()

    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=10)

    def run_once(self) -> dict:
        conn = db.connect(self.path)
        self.running = True
        try:
            self.last = fetch(conn, self.get)
        finally:
            self.running = False
            conn.close()
        return self.last

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception:   # a bug here must not stop the next day's run
                log.exception("prices")
            self._wake.wait(EVERY)
            self._wake.clear()
