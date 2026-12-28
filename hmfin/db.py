"""SQLite store: WAL, numbered migrations, nothing else.

Ids that become `hm://hmfin/<kind>/<id>` uris use AUTOINCREMENT: a plain INTEGER PRIMARY KEY
hands a deleted top row's id to the next row, and a uri must never name a second item (hmkit
contract/spec.md §11, HMC#10).

The tables are docs/architecture.md's data model. Two names are not the obvious ones: the money
accounts are `fin_account` (a table of the people who sign in was `accounts` until 1.00.0; HMC
holds the people now, hmfin#32); and a transaction is `txn`, since `transaction` is an SQL keyword.
Amounts are integer cents, signed: incoming positive, outgoing negative (docs/architecture.md, "Data model").
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from . import snapshots

MIGRATIONS = [
    # 1: the MVP
    """
    CREATE TABLE settings (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        owner TEXT NOT NULL DEFAULT 'app',
        ref   TEXT
    );
    CREATE TABLE accounts (
        username            TEXT PRIMARY KEY,
        handle              TEXT UNIQUE,
        display             TEXT NOT NULL,
        email               TEXT,
        level               TEXT NOT NULL CHECK (level IN ('admin', 'user', 'off')),
        active              INTEGER NOT NULL DEFAULT 1,
        pw_hash             TEXT,
        governance_disabled INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE fin_account (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        name        TEXT NOT NULL,
        kind        TEXT NOT NULL DEFAULT 'bank'
                    CHECK (kind IN ('bank', 'card', 'depot', 'loan', 'mortgage', 'cash')),
        institution TEXT NOT NULL DEFAULT '',
        iban        TEXT,
        holder      TEXT NOT NULL DEFAULT '',
        currency    TEXT NOT NULL DEFAULT 'EUR',
        created_at  INTEGER NOT NULL
    );
    CREATE UNIQUE INDEX fin_account_iban ON fin_account(iban) WHERE iban IS NOT NULL;
    CREATE TABLE document (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        sha256       TEXT NOT NULL UNIQUE,
        filename     TEXT NOT NULL,
        mime         TEXT NOT NULL,
        size         INTEGER NOT NULL,
        hint         TEXT,
        kind         TEXT NOT NULL DEFAULT 'other'
                     CHECK (kind IN ('statement', 'invoice', 'contract', 'payslip', 'tax_notice',
                                     'broker_statement', 'other')),
        state        TEXT NOT NULL DEFAULT 'waiting'
                     CHECK (state IN ('waiting', 'reading', 'proposed', 'accepted', 'discarded', 'failed')),
        error        TEXT,
        batch        INTEGER NOT NULL,
        added_by     TEXT NOT NULL,
        via          TEXT NOT NULL CHECK (via IN ('ingest', 'ui')),
        added_at     INTEGER NOT NULL,
        updated_at   INTEGER NOT NULL,
        period_from  TEXT,
        period_to    TEXT,
        doc_date     TEXT,
        amount_cents INTEGER,
        currency     TEXT,
        counterparty TEXT,
        category     TEXT,
        due_on       TEXT,
        accepted_by  TEXT,
        accepted_at  INTEGER
    );
    CREATE INDEX document_state ON document(state, id);
    CREATE INDEX document_batch ON document(batch);
    CREATE TABLE proposal (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        document_id INTEGER NOT NULL UNIQUE REFERENCES document(id) ON DELETE CASCADE,
        data        TEXT NOT NULL,
        model       TEXT,
        state       TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'accepted', 'discarded')),
        created_at  INTEGER NOT NULL,
        decided_by  TEXT,
        decided_at  INTEGER
    );
    CREATE TABLE txn (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id   INTEGER NOT NULL REFERENCES fin_account(id),
        booking_date TEXT NOT NULL,
        value_date   TEXT,
        amount_cents INTEGER NOT NULL,
        currency     TEXT NOT NULL DEFAULT 'EUR',
        counterparty TEXT NOT NULL DEFAULT '',
        purpose      TEXT NOT NULL DEFAULT '',
        reference    TEXT NOT NULL DEFAULT '',
        category     TEXT,
        status       TEXT NOT NULL DEFAULT 'booked' CHECK (status IN ('booked', 'planned')),
        dedup_key    TEXT NOT NULL UNIQUE,
        accepted_by  TEXT NOT NULL,
        created_at   INTEGER NOT NULL
    );
    CREATE INDEX txn_date ON txn(booking_date);
    -- Every document a transaction was read from: two overlapping statements both name it, and
    -- undoing one keeps the transaction while the other still holds it.
    CREATE TABLE txn_source (
        txn_id      INTEGER NOT NULL REFERENCES txn(id) ON DELETE CASCADE,
        document_id INTEGER NOT NULL REFERENCES document(id) ON DELETE CASCADE,
        PRIMARY KEY (txn_id, document_id)
    );
    CREATE TABLE category (
        id     INTEGER PRIMARY KEY AUTOINCREMENT,
        slug   TEXT NOT NULL UNIQUE,
        name   TEXT NOT NULL,
        parent TEXT,
        source TEXT NOT NULL CHECK (source IN ('plugin', 'household'))
    );
    CREATE TABLE tag (
        id     INTEGER PRIMARY KEY AUTOINCREMENT,
        slug   TEXT NOT NULL UNIQUE,
        name   TEXT NOT NULL,
        source TEXT NOT NULL CHECK (source IN ('plugin', 'household'))
    );
    CREATE TABLE item_tag (
        tag_id     INTEGER NOT NULL REFERENCES tag(id) ON DELETE CASCADE,
        item_kind  TEXT NOT NULL CHECK (item_kind IN ('document', 'txn')),
        item_id    INTEGER NOT NULL,
        set_by     TEXT NOT NULL,
        by_model   INTEGER NOT NULL DEFAULT 0,
        confidence REAL,
        PRIMARY KEY (tag_id, item_kind, item_id)
    );
    CREATE TABLE contract (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        counterparty TEXT NOT NULL,
        kind         TEXT NOT NULL DEFAULT 'other'
                     CHECK (kind IN ('subscription', 'insurance', 'loan', 'mortgage', 'utility', 'other')),
        start_on     TEXT,
        end_on       TEXT,
        notice_days  INTEGER,
        document_id  INTEGER REFERENCES document(id) ON DELETE CASCADE,
        added_by     TEXT NOT NULL,
        created_at   INTEGER NOT NULL
    );
    CREATE TABLE reminder (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        kind        TEXT NOT NULL CHECK (kind IN ('due', 'notice', 'contract_end')),
        on_date     TEXT NOT NULL,
        text        TEXT NOT NULL,
        document_id INTEGER REFERENCES document(id) ON DELETE CASCADE,
        contract_id INTEGER REFERENCES contract(id) ON DELETE CASCADE,
        done_by     TEXT,
        done_at     INTEGER,
        created_at  INTEGER NOT NULL
    );
    CREATE INDEX reminder_open ON reminder(done_at, on_date);
    CREATE TABLE events (
        id     INTEGER PRIMARY KEY AUTOINCREMENT,
        at     INTEGER NOT NULL,
        type   TEXT NOT NULL CHECK (type IN ('added', 'removed')),
        sha256 TEXT,
        uri    TEXT NOT NULL,
        label  TEXT NOT NULL,
        person TEXT NOT NULL,
        via    TEXT NOT NULL CHECK (via IN ('ui', 'bot', 'ingest'))
    );
    """,
    # 2: engine for design C (docs/architecture.md, "Reading and acceptance"). No semicolon inside a comment or a
    # string here: `migrate` splits the script on it.
    """
    -- What auto-accept found: [{name, ok, detail}], null until a proposal was checked.
    ALTER TABLE proposal ADD COLUMN checks TEXT;
    -- A statement knows its account and its balances once accepted, so the next one can be
    -- checked against it.
    ALTER TABLE document ADD COLUMN account_id INTEGER REFERENCES fin_account(id);
    ALTER TABLE document ADD COLUMN opening_cents INTEGER;
    ALTER TABLE document ADD COLUMN closing_cents INTEGER;
    -- The budget group of a category, from the jurisdiction plugin.
    ALTER TABLE category ADD COLUMN grp TEXT;
    -- A counterparty rule: a correction made once, applied to every later row of that counterparty.
    -- `key` is the normalised counterparty (proposal.counterparty_key).
    CREATE TABLE rule (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        key        TEXT NOT NULL UNIQUE,
        category   TEXT NOT NULL,
        source     TEXT NOT NULL DEFAULT 'learned' CHECK (source IN ('learned')),
        hits       INTEGER NOT NULL DEFAULT 0,
        active     INTEGER NOT NULL DEFAULT 1,
        created_by TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL
    );
    -- A payment that came back on a schedule, detected from history (budget.py). `edited` rows are
    -- a person's plan and recomputation leaves their amount, cadence and active flag alone.
    CREATE TABLE recurring (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id   INTEGER NOT NULL REFERENCES fin_account(id),
        key          TEXT NOT NULL,
        sign         INTEGER NOT NULL CHECK (sign IN (-1, 1)),
        counterparty TEXT NOT NULL,
        grp          TEXT NOT NULL DEFAULT 'other',
        cadence      TEXT NOT NULL CHECK (cadence IN ('monthly', 'quarterly', 'yearly')),
        amount_cents INTEGER NOT NULL,
        first_on     TEXT NOT NULL,
        last_on      TEXT NOT NULL,
        next_on      TEXT NOT NULL,
        active       INTEGER NOT NULL DEFAULT 1,
        edited       INTEGER NOT NULL DEFAULT 0,
        created_at   INTEGER NOT NULL,
        UNIQUE (account_id, key, sign)
    );
    """,
    # 3: loans and mortgages (hmfin#3, loans.py). The rate is thousandths of a percent.
    """
    CREATE TABLE loan (
        id               INTEGER PRIMARY KEY AUTOINCREMENT,
        name             TEXT NOT NULL,
        lender           TEXT NOT NULL,
        kind             TEXT NOT NULL DEFAULT 'mortgage' CHECK (kind IN ('mortgage', 'loan')),
        principal_cents  INTEGER NOT NULL CHECK (principal_cents > 0),
        rate_milli       INTEGER NOT NULL CHECK (rate_milli >= 0),
        instalment_cents INTEGER NOT NULL CHECK (instalment_cents > 0),
        first_on         TEXT NOT NULL,
        fixed_until      TEXT,
        account_id       INTEGER REFERENCES fin_account(id) ON DELETE SET NULL,
        created_by       TEXT NOT NULL,
        created_at       INTEGER NOT NULL
    );
    CREATE TABLE loan_extra (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        loan_id      INTEGER NOT NULL REFERENCES loan(id) ON DELETE CASCADE,
        on_date      TEXT NOT NULL,
        amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
        added_by     TEXT NOT NULL,
        created_at   INTEGER NOT NULL
    );
    """,
    # 4: the investment tracker (hmfin#2, portfolio.py). A quantity is millionths of a unit, a
    # price ten-thousandths of the currency per unit, amounts cents. `exchange` is the fetched one (prices.py); it was reserved for a
    # price source the operator has not chosen yet (docs/architecture.md, "Prices").
    """
    CREATE TABLE security (
        isin     TEXT PRIMARY KEY,
        name     TEXT NOT NULL,
        currency TEXT NOT NULL DEFAULT 'EUR'
    );
    CREATE TABLE trade (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id     INTEGER NOT NULL REFERENCES fin_account(id),
        isin           TEXT NOT NULL REFERENCES security(isin),
        on_date        TEXT NOT NULL,
        kind           TEXT NOT NULL CHECK (kind IN ('buy', 'sell', 'dividend', 'interest', 'fee')),
        quantity_micro INTEGER NOT NULL DEFAULT 0 CHECK (quantity_micro >= 0),
        amount_cents   INTEGER NOT NULL CHECK (amount_cents >= 0),
        fee_cents      INTEGER NOT NULL DEFAULT 0 CHECK (fee_cents >= 0),
        tax_cents      INTEGER NOT NULL DEFAULT 0,
        document_id    INTEGER REFERENCES document(id) ON DELETE CASCADE,
        dedup_key      TEXT NOT NULL UNIQUE,
        added_by       TEXT NOT NULL,
        created_at     INTEGER NOT NULL
    );
    CREATE INDEX trade_isin ON trade(isin, on_date);
    CREATE TABLE price (
        isin        TEXT NOT NULL REFERENCES security(isin),
        on_date     TEXT NOT NULL,
        price_e4    INTEGER NOT NULL CHECK (price_e4 >= 0),
        source      TEXT NOT NULL CHECK (source IN ('statement', 'trade', 'manual', 'exchange')),
        document_id INTEGER REFERENCES document(id) ON DELETE CASCADE,
        PRIMARY KEY (isin, on_date, source)
    );
    CREATE TABLE position (
        document_id    INTEGER NOT NULL REFERENCES document(id) ON DELETE CASCADE,
        account_id     INTEGER NOT NULL REFERENCES fin_account(id),
        isin           TEXT NOT NULL REFERENCES security(isin),
        on_date        TEXT NOT NULL,
        quantity_micro INTEGER NOT NULL,
        PRIMARY KEY (document_id, isin)
    );
    """,
    # 5: managed only (hmfin#32). The people who sign in, with their passphrase hashes and the
    # `hmadmin` account, are HMC's now; nothing references the table (rows are owned by the token's
    # `sub` text, not by a key into it). The `settings` table is NOT dropped here: its values go to
    # HMC at the first copy (hmfin/runtime.py hand_over) and the table goes after that, so a refused
    # hand-over loses nothing. Migrations run before HMC is reachable, so they cannot do it.
    """
    DROP TABLE accounts;
    """,
    # 6: the watch list (hmfin#49, news.py). One note per news topic HMC routes here, keyed on the
    # topic's uri; `sources` is the carrier's links as JSON. Never an article's text, and not a
    # document: no proposal, no reading, no model.
    """
    CREATE TABLE watch_note (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        topic           TEXT NOT NULL UNIQUE,
        kind            TEXT NOT NULL,
        headline        TEXT NOT NULL,
        summary         TEXT NOT NULL,
        language        TEXT NOT NULL,
        machine_written INTEGER NOT NULL CHECK (machine_written IN (0, 1)),
        published       INTEGER NOT NULL,
        sources         TEXT NOT NULL,
        added_by        TEXT NOT NULL,
        created_at      INTEGER NOT NULL,
        updated_at      INTEGER NOT NULL
    );
    CREATE INDEX watch_note_new ON watch_note(published);
    """,
    # 7: a payslip is a record of the salary credit, never money of its own (docs/architecture.md,
    # "Payslips"). `amount_cents` is the net pay, these are kept to read, and `txn_id` is the bank
    # credit it explains, null until that statement is in.
    """
    ALTER TABLE document ADD COLUMN gross_cents INTEGER;
    ALTER TABLE document ADD COLUMN tax_cents INTEGER;
    ALTER TABLE document ADD COLUMN social_cents INTEGER;
    ALTER TABLE document ADD COLUMN txn_id INTEGER REFERENCES txn(id);
    """,
    # 8: what an account is for (store.ROLES), null while the bookings decide (store.guess_role); and
    # per person the accounts Trends leaves out, a choice that differs from the role's default.
    """
    ALTER TABLE fin_account ADD COLUMN role TEXT CHECK (role IN ('spending', 'credit', 'investment'));
    CREATE TABLE account_view (
        sub        TEXT NOT NULL,
        account_id INTEGER NOT NULL REFERENCES fin_account(id) ON DELETE CASCADE,
        shown      INTEGER NOT NULL,
        PRIMARY KEY (sub, account_id)
    );
    """,
    # 9: the carried copy (carried.py): a revision per item, `hash` only a month's, whose content no
    # trigger can follow. The triggers are made by carried.install, since `migrate` splits on semicolons.
    # `sync_cursor` holds every `as_of` a walk handed out: one it does not hold is from before a restore.
    # The answers kept for a phone's outbox (idempotency.py) and its staged files (stage.py).
    """
    CREATE TABLE sync_log (
        rev     INTEGER PRIMARY KEY AUTOINCREMENT,
        uri     TEXT NOT NULL UNIQUE,
        deleted INTEGER NOT NULL,
        at      INTEGER NOT NULL,
        hash    TEXT
    );
    CREATE TABLE sync_cursor (
        as_of INTEGER PRIMARY KEY
    );
    CREATE INDEX txn_category ON txn(category);
    CREATE INDEX txn_account ON txn(account_id);
    CREATE TABLE idempotent_op (
        sub     TEXT NOT NULL,
        op      TEXT NOT NULL,
        asked   TEXT NOT NULL,
        status  INTEGER NOT NULL,
        headers TEXT NOT NULL,
        body    BLOB NOT NULL,
        at      INTEGER NOT NULL,
        PRIMARY KEY (sub, op)
    );
    CREATE TABLE stage (
        sub      TEXT NOT NULL,
        id       TEXT NOT NULL,
        sha256   TEXT NOT NULL,
        bytes    INTEGER NOT NULL,
        mime     TEXT NOT NULL,
        name     TEXT NOT NULL,
        put_at   INTEGER NOT NULL,
        attached TEXT,
        PRIMARY KEY (sub, id)
    );
    """,
    # 10: writes to the tables a month's sums read, counted by triggers of carried.install: the months
    # are computed again only when it moved (views.months).
    """
    CREATE TABLE month_moves (n INTEGER NOT NULL);
    INSERT INTO month_moves (n) VALUES (0);
    """,
    # 11: a share is stored by the name its paper prints, with or without an ISIN (docs/architecture.md,
    # "Shares and ISINs"): `isin` is a printed or confirmed one, `guess` a model's until a person confirms
    # it. `security_name` holds every name a paper used for it, so a renamed share is still found.
    """
    CREATE TABLE security_new (
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        isin     TEXT UNIQUE,
        guess    TEXT,
        name     TEXT NOT NULL,
        currency TEXT NOT NULL DEFAULT 'EUR'
    );
    INSERT INTO security_new (isin, name, currency) SELECT isin, name, currency FROM security ORDER BY isin;
    CREATE TABLE trade_new (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id     INTEGER NOT NULL REFERENCES fin_account(id),
        security_id    INTEGER NOT NULL REFERENCES security_new(id),
        on_date        TEXT NOT NULL,
        kind           TEXT NOT NULL CHECK (kind IN ('buy', 'sell', 'dividend', 'interest', 'fee')),
        quantity_micro INTEGER NOT NULL DEFAULT 0 CHECK (quantity_micro >= 0),
        amount_cents   INTEGER NOT NULL CHECK (amount_cents >= 0),
        fee_cents      INTEGER NOT NULL DEFAULT 0 CHECK (fee_cents >= 0),
        tax_cents      INTEGER NOT NULL DEFAULT 0,
        document_id    INTEGER REFERENCES document(id) ON DELETE CASCADE,
        dedup_key      TEXT NOT NULL UNIQUE,
        added_by       TEXT NOT NULL,
        created_at     INTEGER NOT NULL
    );
    INSERT INTO trade_new SELECT t.id, t.account_id, s.id, t.on_date, t.kind, t.quantity_micro, t.amount_cents,
        t.fee_cents, t.tax_cents, t.document_id, t.account_id || '|' || s.id || '|' || t.on_date || '|' || t.kind
        || '|' || t.quantity_micro || '|' || t.amount_cents, t.added_by, t.created_at
        FROM trade t JOIN security_new s ON s.isin = t.isin;
    CREATE TABLE price_new (
        security_id INTEGER NOT NULL REFERENCES security_new(id),
        on_date     TEXT NOT NULL,
        price_e4    INTEGER NOT NULL CHECK (price_e4 >= 0),
        source      TEXT NOT NULL CHECK (source IN ('statement', 'trade', 'manual', 'exchange')),
        document_id INTEGER REFERENCES document(id) ON DELETE CASCADE,
        PRIMARY KEY (security_id, on_date, source)
    );
    INSERT INTO price_new SELECT s.id, p.on_date, p.price_e4, p.source, p.document_id
        FROM price p JOIN security_new s ON s.isin = p.isin;
    CREATE TABLE position_new (
        document_id    INTEGER NOT NULL REFERENCES document(id) ON DELETE CASCADE,
        account_id     INTEGER NOT NULL REFERENCES fin_account(id),
        security_id    INTEGER NOT NULL REFERENCES security_new(id),
        on_date        TEXT NOT NULL,
        quantity_micro INTEGER NOT NULL,
        PRIMARY KEY (document_id, security_id)
    );
    INSERT INTO position_new SELECT p.document_id, p.account_id, s.id, p.on_date, p.quantity_micro
        FROM position p JOIN security_new s ON s.isin = p.isin;
    DROP TABLE trade;
    DROP TABLE price;
    DROP TABLE position;
    DROP TABLE security;
    ALTER TABLE security_new RENAME TO security;
    ALTER TABLE trade_new RENAME TO trade;
    ALTER TABLE price_new RENAME TO price;
    ALTER TABLE position_new RENAME TO position;
    CREATE INDEX trade_security ON trade(security_id, on_date);
    CREATE TABLE security_name (
        key         TEXT PRIMARY KEY,
        security_id INTEGER NOT NULL REFERENCES security(id) ON DELETE CASCADE
    );
    INSERT OR IGNORE INTO security_name (key, security_id) SELECT lower(trim(name)), id FROM security ORDER BY id;
    """,
    # 12: per person, the investment accounts left out of the Investments page.
    """
    CREATE TABLE invest_hidden (
        sub        TEXT NOT NULL,
        account_id INTEGER NOT NULL REFERENCES fin_account(id) ON DELETE CASCADE,
        PRIMARY KEY (sub, account_id)
    );
    """,
    # 13: a document an outside agent is reading (readings.py); `form` is how it was last taken.
    """
    CREATE TABLE reading_lease (
        document_id INTEGER PRIMARY KEY REFERENCES document(id) ON DELETE CASCADE,
        lease       TEXT NOT NULL,
        until       INTEGER NOT NULL,
        form        TEXT
    );
    """,
    # 14: handed in by an agent (readings.hand): the app's own models never read it.
    "ALTER TABLE document ADD COLUMN by_agent INTEGER NOT NULL DEFAULT 0;",
    # 15: whether code reads this PDF (layouts.py), null until looked at; and the units a plan has promised
    # but not handed over, per depot statement: no holding, no trade, no part of any value.
    """
    ALTER TABLE document ADD COLUMN by_code INTEGER;
    CREATE TABLE award (
        document_id    INTEGER NOT NULL REFERENCES document(id) ON DELETE CASCADE,
        account_id     INTEGER NOT NULL REFERENCES fin_account(id),
        security_id    INTEGER NOT NULL REFERENCES security(id),
        on_date        TEXT NOT NULL,
        granted_on     TEXT,
        vests_on       TEXT,
        quantity_micro INTEGER NOT NULL
    );
    CREATE INDEX award_account ON award(account_id, on_date);
    """,
    # 16: an account without an IBAN has a new name (store.account_label): the copies phones carry of its
    # bookings and documents move once.
    """
    CREATE TEMP TABLE renamed AS SELECT 'txn/' || t.id AS uri FROM txn t JOIN fin_account a ON a.id = t.account_id WHERE a.iban IS NULL
        UNION ALL SELECT 'document/' || d.id FROM document d JOIN fin_account a ON a.id = d.account_id WHERE a.iban IS NULL;
    DELETE FROM renamed WHERE uri NOT IN (SELECT uri FROM sync_log);
    DELETE FROM sync_log WHERE uri IN (SELECT uri FROM renamed);
    INSERT INTO sync_log (uri, deleted, at) SELECT uri, 0, CAST(strftime('%s', 'now') AS INTEGER) FROM renamed;
    DROP TABLE renamed
    """,
    # 17: the short name a person gave the account; null follows the rule (store.account_short).
    "ALTER TABLE fin_account ADD COLUMN short_name TEXT;",
    # The due date a detected payment first stayed away on for good (budget._ended).
    "ALTER TABLE recurring ADD COLUMN ended_on TEXT;",
    # The day a person says the account was closed; null is open. No statement is expected after it.
    "ALTER TABLE fin_account ADD COLUMN closed_on TEXT;",
]


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    if pending(conn):
        # The rollback for one upgrade (hmkit blocks/backup.md), outside the retention count. Only
        # a database that already holds a schema: a fresh one has nothing to roll back to.
        snapshots.before_migration(conn, path)
    migrate(conn)
    return conn


def pending(conn: sqlite3.Connection) -> bool:
    """A database that has run some migrations and is missing others."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'migrations'").fetchone():
        return False
    done = {r[0] for r in conn.execute("SELECT n FROM migrations")}
    return bool(done) and any(n not in done for n in range(1, len(MIGRATIONS) + 1))


def migrate(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS migrations (n INTEGER PRIMARY KEY)")
    done = {r[0] for r in conn.execute("SELECT n FROM migrations")}
    for n, sql in enumerate(MIGRATIONS, start=1):
        if n in done:
            continue
        conn.execute("BEGIN")
        try:
            for stmt in sql.split(";"):
                if stmt.strip():
                    conn.execute(stmt)
            conn.execute("INSERT INTO migrations (n) VALUES (?)", (n,))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise


class PerThread:
    """The app's connection, one per thread that uses it. FastAPI runs its routes on a pool of threads,
    and two of them on one sqlite3 connection step on each other's rows ("tuple index out of range")."""

    def __init__(self, path: str | Path):
        self._path, self._own = path, threading.local()
        self._own.conn = connect(path)   # migrates

    def __getattr__(self, name):
        if not hasattr(self._own, "conn"):
            self._own.conn = connect(self._path)
        return getattr(self._own.conn, name)


class tx:
    """`with tx(conn):` one write transaction, rolled back on any error."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type, *_):
        self.conn.execute("ROLLBACK" if exc_type else "COMMIT")
        return False
