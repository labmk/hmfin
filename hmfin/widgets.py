"""Widgets (contract 2.22, vendor/hmkit/contract/spec.md §11 `widgets`): this month for HMC's feed.
Both cards are `private`, so HMC masks them on a lock screen and never gives them to a device in the
room. Each is left out when it has nothing to say:

- `month-spend`, a `stat`: what the month has cost so far, the year behind it as the trend.
- `month-plan`, a `progress`: the same figure against what the plan says is due this month.

The figures are budget.month's, the ones Month draws. The GET changes nothing.
"""
from __future__ import annotations

import datetime as dt
import sqlite3

from . import budget, i18n, mount, settings

TREND = 12
REFRESH = 3600


def _title(key: str) -> dict:
    return {lang: t[key] for lang, t in i18n.tables().items() if key in t}


def _whole(cents: int) -> str:
    """Whole euros, thousands apart: a glance needs no cents."""
    return f"{round(cents / 100):,}".replace(",", " ")


def cards(conn: sqlite3.Connection, t, today: dt.date | None = None) -> dict:
    today = today or budget.today()
    first = conn.execute("SELECT MIN(booking_date) FROM txn").fetchone()[0]
    if not first:
        return {"cards": []}
    start = today.replace(day=1)
    months = [f"{budget.add_months(start, -n):%Y-%m}" for n in range(TREND - 1, -1, -1)]
    held = [budget.month(conn, ym, settings.value(settings.JURISDICTION), today)
            for ym in months if ym >= first[:7] or ym == months[-1]]
    now = held[-1]
    spent, planned = now["actual"]["out"], now["planned"]["out"]
    card = {"uri": f"hm://{mount.NAME}/month/{months[-1]}", "sensitivity": "private", "refresh": REFRESH}
    data = {"value": _whole(spent), "unit": "€", "note": t("widget.left", left=_whole(now["actual"]["left"]))}
    if len(held) > 1:
        data["trend"] = [round(m["actual"]["out"] / 100) for m in held]
    out = [{"id": "month-spend", "title": _title("widget.spend"), "template": "stat", "data": data, **card}]
    if planned:
        out.append({"id": "month-plan", "title": _title("widget.plan"), "template": "progress",
                    "data": {"value": round(spent / 100), "max": max(1, round(planned / 100)),
                             "label": t("widget.of", spent=_whole(spent), planned=_whole(planned))}, **card})
    return {"cards": out}
