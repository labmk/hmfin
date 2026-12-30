# HMFin architecture

## Context

- **HMC** installs and runs it, issues the sign-in token, holds its settings and model purposes,
  delivers documents through `ingest`, backs it up and shows its badge. Statements from HMArchive
  arrive through HMC's routing as ordinary ingests.
- **Ollama** or **OpenAI** through HMC's purposes: `text.extract` for PDFs with a text layer,
  `vision.extract` for scans and pictures.
- **Deutsche Börse** delayed post-trade files for exchange prices: the whole venue's day is
  downloaded, so the provider never learns what is held.
- **HMCrunchy** reads the `month` view through HMC's relay.

## Building blocks

| Module | Does |
|---|---|
| `main.py` | HTTP surface, JSON API, `ingest`, `views`, `search`, `badge`, `events`, backup, the contract document |
| `web.py` | Server-rendered pages: Accounts, Invest, Plan, Papers with a tax year; a document, a booking, a loan, what is missing, Search, About |
| `bars.py` | hmkit's header and bottom bars, copied with `static/bars.css` and `static/bars.js`; never edited here |
| `worker.py`, `reader.py`, `models.py` | The reading queue, what a model is shown, model calls through purposes |
| `readings.py` | Documents an outside agent reads in place of a model |
| `statements.py`, `layouts.py` | CAMT.053, MT940, CSV and the PDF statements of known banks, parsed without a model |
| `proposal.py`, `store.py` | Readings, the checks, acceptance, dedup of transactions, rules |
| `budget.py` | Recurring payments, the month: actual, planned, projected, due; `span` adds months up for the time range picker |
| `series.py` | The chart series for Accounts and Investments |
| `loans.py` | Amortisation schedule, fixed-rate end, reminders |
| `portfolio.py`, `prices.py` | Trades, holdings, gains; exchange prices |
| `tax.py`, `jurisdictions/de.py` | Return sections and derived amounts; Germany's categories, tax tags and model hints |
| `news.py` | The watch list: routed `hm-news/1` topics filed as notes |
| `views.py` | The `month` entity for other apps |
| `widgets.py` | This month's cards for HMC's widget feed, `private` |
| `mount.py` | The name this install goes by: its base path, `hmfin` standalone |
| `sso.py`, `hmstate.py`, `runtime.py`, `settings.py` | Token verification; settings pulled from HMC |
| `snapshots.py`, `db.py` | Backup snapshot; SQLite in WAL with numbered migrations |

## Data model

| Table | Holds |
|---|---|
| `fin_account` | bank, card, depot, loan, mortgage, cash; holder, institution, currency; `role` spending, credit or investment, null while `store.guess_role` decides |
| `account_view` | per person and account, whether Accounts counts it, where that differs from the role's default (only spending is counted) |
| `invest_hidden` | per person, the investment accounts left out of Investments |
| `document` | sha256, kind, period, state, `checks`, upload batch; a payslip's gross, tax, social and `txn_id` |
| `proposal` | a document's reading; proposed, accepted (by a person or `auto`) or discarded |
| `txn` | account, booking and value date, signed amount in cents, counterparty, reference, category, `booked` or `planned`, dedup key |
| `category`, `item_tag` | categories in budget groups, from the jurisdiction plugin; tax tags |
| `rule` | counterparty to category, made by a correction |
| `contract`, `reminder` | dates that fall due; a badge item inside `remind_days` |
| `recurring` | the plan: detected recurring payments, editable; `ended_on` is the due date one stayed away on for good, judged by the booked history |
| `watch_note` | one note per routed news topic: headline, summary, source links, `published`, whether a model wrote it |
| `loan`, `loan_extra` | a mortgage's terms and special repayments |
| `sync_log`, `sync_cursor` | the carried copy: a revision per item, a tombstone per deleted one; each cursor handed out |
| `reading_lease` | documents an agent is reading, each until its lease ends |
| `stage`, `idempotent_op` | files a phone sent ahead of New document; the answers kept for its repeated actions |
| `security`, `security_name` | A share: its name, its ISIN once printed or confirmed, a model's guess until then; every name a paper used for it |
| `award` | Units a plan has promised and not handed over, per depot statement: no holding, in no value |
| `trade`, `position`, `price` | Trades, positions from depot statements, a price per day and source |

- Flows are signed transactions on accounts: in positive, out negative. Growth of an investment is
  a price, not a flow. Every chart is a sum over these rows.
- A sum is per currency, never converted.
- A transaction is keyed by account, booking date, amount and bank reference, so overlapping
  statements, or a PDF and later its CAMT export, store it once.
- A statement that proves itself complete (a period, both balances, rows that make up the difference) is the
  truth for its days (`store._held_rows`): a booking only pictures or exports without balances showed becomes the
  statement's row of its amount, on its day or up to `NEAR` days off, or is removed. A picture later adds nothing
  in those days. The same period and balances in a second file are the same bookings.
- The originals live under `/data/files`.

## Reading and acceptance

HMFin tries a deterministic parser for bank exports and known layouts. For other
documents it uses HMC's `text.extract` or `vision.extract` purpose. The reader can
retry an empty text statement as images. All model calls go through HMC, using the
document hash as the gateway job ID.

Checks verify the account, printed opening and closing balances, and any overlap
with an accepted statement. A complete statement supersedes partial transaction
readings for its period. In a gap, each statement keeps its own balance. Charts mark
uncovered days. A failed extraction can advance the model ladder, while a continuity
problem is kept for review. The Document page shows the reading trail.

A passing proposal is accepted automatically. A person can accept one proposal or a
batch, and a category correction trains a counterparty rule. A document classified
as unrelated to finance loses its file bytes while retaining its duplicate marker.
[Import criteria](reference.md#automatic-import-criteria) explain when automatic
acceptance applies. See [parser checks](development.md#statement-parser-checks).

## Reading by an agent

HMC can lease a waiting document to an external reader. The agent submits a reading
through the same normalization, validation and acceptance path as a model. Leases
survive restarts and prevent concurrent readers taking the same document. When
`read_by` is set to `agent`, the worker continues to parse bank exports and leaves
model-dependent documents waiting. A document the agent hands in stays reserved from
model processing until a person selects **Read again**.

## Papers read by code

Known bank layouts reconcile printed balances before producing a reading. The worker
records that source and bypasses the agent queue. Known payslips must reconcile
withholdings with printed net pay. See [parser checks](development.md#statement-parser-checks).

## Shares and ISINs

A share's name or confirmed ISIN identifies it in the ledger. HMFin keeps a model's
suggested ISIN separately. Only a printed or confirmed code can drive price lookup.
Lots must reconcile with the statement position, and overlapping statements add only
the units that the known purchases do not already cover. Promised awards stay outside
holdings until the units are delivered. Portfolio values use recorded quantities and prices.

## Payslips

A payslip links to the booked salary credit with matching net pay. Charts sum the
transaction once. The annual income tax certificate supplies wage figures for tax
preparation.

## Paid bills

Invoices and tax notices link to bookings that match the amount and payment window.
An invoice requires a matching name word. A matched booking closes the reminder and
provides the booking association for tax tags.

## Prices

HMFin reads public end-of-day exchange files and retains observations for held
securities. A typed, statement or trade price outranks an exchange observation for
the same day. Valuation carries the latest price forward. The provider receives
a file request for the entire venue and sees no household holding.

## Watch list

- `ingest` also accepts `application/vnd.hm.news+json` (the news carrier, contract 2.6): one
  routed news topic. It is checked as hmkit's `news_errors` checks it (`news.py` carries the same
  rules, the image has no kit); an invalid file is a 400 and nothing is stored.
- The note is keyed on the carrier's `topic`: a newer `published` replaces the note, an equal or
  older one changes nothing and answers `duplicate`. The answer's uri is `hm://hmfin/watch/<id>`,
  which `resolve` knows and `DELETE` on it removes.
- It is no `document`: no proposal, no reading, no model call, no `events` row. Only the headline,
  summary, language, source links and the machine-written flag are kept, never an article's text.
- Accounts shows the notes under Watch, newest first; a machine-written one is marked.

## Interfaces

HMC delivers documents and routes events, search, backup and widgets through the app
contract. Native clients use the same month totals and transaction detail as the web
interface. The app exposes the filters and calculations behind those views in
[finance interfaces](development.md#finance-interfaces).

Every request verifies the HMC token and its app grant. HMC's governor alone reaches
backup and events. Enabled members share the household record. Widget data is private.

## The carried copy

A phone keeps the household's record and works on it without a connection (`hmfin/carried.py`).

- `GET api/hm/sync` walks one revision log. Triggers on the columns an item reads move bookings,
  documents and notes; a renamed category or account moves the items that name it.
- A month is a sum no trigger can follow: a walk's first page moves the months whose content hash
  changed. They are computed again only after a write to a table they read (`carried.MONTH_READS`,
  counted by triggers in `month_moves`) or on a new day; `api/hm/months` answers from the same result.
- A document's original is a resource and never optional. Everyone enabled sees one record, so
  `scope` is constant.
- Tombstones are kept for good. A cursor this database never handed out is 410, and each start moves
  the counter to the clock. For: a restore puts files back with the app stopped, and nothing tells it.
- `PUT api/hm/stage/<uuid>` keeps a person's file up to 7 days from its last PUT, under
  `/data/stages`; New document takes it over in the write that records the document.
- `Idempotency-Key` answers are kept 30 days per person (`hmfin/idempotency.py`); `If-Match` is
  checked after the item is found.

## Quality rules

- Nobody sorts: acceptance, categories and the plan need no screen. For: the primary function is
  budget planning, not categorising.
- No live bank connection, so no bank credential or consent token is ever stored. For: a bank PIN
  is the strongest secret the household has.
- Money series are never exposed to Prometheus or Grafana. For: their viewers would become
  finance readers, and Prometheus keeps what it scraped.
- A price request never names a holding.
- Forms post and answer 303; `Sec-Fetch-Site` refuses a cross-site form; no inline script or style.
- Check results and reminder texts are stored in English when they run; pages show catalogue words.
- Real statements are tested only in a dev deployment outside the repo; tests use invented data.
