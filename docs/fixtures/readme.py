"""A fictional household's balances, cash flow and spending groups."""
import calendar
import datetime as dt
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests import hmc

AS_OF = dt.date(2026, 12, 31)
ACCOUNTS = ((1, "Clover Cash", "bank"), (2, "Kite Card", "card"))


def seed(conn):
    conn.executemany("INSERT INTO fin_account (id, name, kind, currency, created_at) VALUES (?, ?, ?, 'EUR', 0)",
                     ACCOUNTS)
    balance = 268000
    for month in range(1, 13):
        opening = balance
        for account, day, category, amount in (
            (1, 1, "income.salary", 348000 + 9000 * (month % 5)),
            (1, 3, "housing.rent", -132000),
            (1, 7, "housing.utilities", -12200 - 930 * (month % 5)),
            (2, 14, "living.groceries", -33000 - 1900 * (month % 4)),
            (2, 23, "transport", -9600 - 1650 * (month % 3)),
        ):
            if account == 1:
                balance += amount
            booked = f"2026-{month:02d}-{day:02d}"
            conn.execute(
                "INSERT INTO txn (account_id, booking_date, amount_cents, category, status, dedup_key, "
                "accepted_by, created_at) VALUES (?, ?, ?, ?, 'booked', ?, 'auto', 0)",
                (account, booked, amount, category, booked),
            )
        last_day = calendar.monthrange(2026, month)[1]
        conn.execute(
            "INSERT INTO document (sha256, filename, mime, size, state, batch, added_by, via, added_at, updated_at, "
            "account_id, period_from, period_to, opening_cents, closing_cents) VALUES "
            "(?, ?, 'application/pdf', 1, 'accepted', 1, 'boss', 'ui', 0, 0, 1, ?, ?, ?, ?)",
            (f"readme-{month}", f"Statement {month}.pdf", f"2026-{month:02d}-01", f"2026-{month:02d}-{last_day}",
             opening, balance),
        )


@contextmanager
def scenario(scratch):
    hmc.install_env()
    from hmfin import budget, runtime

    runtime.use({})
    from hmfin.main import create_app

    app = create_app(scratch, base_path="", worker=False)
    seed(app.state.conn)

    def check(page):
        page.get_by_text("Clover Cash", exact=True).first.wait_for(state="visible")
        page.get_by_text("Kite Card", exact=True).first.wait_for(state="visible")
        assert page.locator("figure.chart").count() >= 2

    with patch.object(budget, "today", return_value=AS_OF):
        with TestClient(app, base_url="http://readme.test", cookies={"hm_access": hmc.token()}) as client:
            yield client, "/trends?r=12m", (1180, 710), check
