# HMFin architecture

## Context

- **HMC** installs and runs it, issues the sign-in token, holds its settings and model purposes,
  delivers documents through `ingest`, backs it up and shows its badge. HMArchivist's statements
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

1. A bank export is parsed by `statements.py`, any backend. A PDF with a text layer goes to
   `text.extract`, a scan to `vision.extract`. `reader.pdf_text` forgets a font's ToUnicode map keyed by glyph
   number (Deutsche Bank: the text comes out as a cipher) and takes pdfium's text when it holds
   twice the digits pypdf's does (VR-Bank), or when pypdf set one glyph a line (Equatex). Ordinary UTF-8 text (`reader.plain_text`) is stored
   as `text/plain`, MT940's type, and goes to `text.extract`; the worker parses a `text/plain`
   document as MT940 only when its bytes are one (`statements.detect`); with backend `none` the proposal stays empty.
   Text longer than one call holds goes in runs of whole pages (`reader.parts`); the first run
   says the kind, and only a statement's later runs are read and merged: rows appended, the
   opening from the first page printing one, the closing from the last. A cloud backend
   (`openai`, `anthropic`, `gemini`) reads runs of `PART_CLOUD` characters, a whole statement in
   one call. Every call goes through HMC's AI gateway (`hmai.py`, `models._through_hmc`) with the
   document's hash as the job: HMC picks the model, holds the key, meters the call and treats an
   answer cut at the window's end as unusable. HMFin holds no provider key and no provider code
   (contract 2.21); without the gateway nothing is read and the proposal stays empty.
   The gateway has a model ladder per purpose (`basic`, `advanced`, `best`, contract 2.20).
   `models.extract` starts at `basic`, and every further run of one document starts at the rung
   the first answered from (`use["rung"]`), so one reading is one model. `worker.read_one` runs
   the checks of step 2 without accepting (`worker.misread`: `account`, `rows`, `balance`,
   `trades`, `positions`, `lots`, `date`, `amount`, the last two not for kind `other`, which
   may carry neither; an invoice's `amount` also fails when it is positive, since an invoice is
   money out; `continuity` depends on other documents (a `card` statement may open at zero), so a better
   reading cannot mend it; nor `balance` for an uploaded picture read as bookings with neither
   balance, a screenshot of an account's list, which shows none). While one fails and HMC names a `next` rung, the document is read
   again with `rung: "next"` and the same job, until the checks pass or the ladder ends; a rung
   that cannot read it leaves the reading so far for a person. The proposal's `model` is that
   trail (`worker.trail`: `<rung> <model>: read` or the reason it was set aside, the accepted one
   last), and the Document page shows it as **Read by**.
   The page draws `api/documents/{id}/first-page` (`reader.first_page`, a JPEG made on request, nothing
   stored; pdfium runs under one lock with the queue) and polls the document's state while it is read.
   A reading of kind `not_finance` (an ID, a certificate, a medical or school letter) is
   `store.refuse`d: the document is discarded with nothing read kept, its bytes deleted, its row
   kept so the same file is a duplicate.
   A text reading that says statement and holds neither a row nor a balance is read again from the
   page images (`worker.empty_statement`): a bank may draw its bookings under a text layer of only
   letterhead and small print. The account is its IBAN; an IBAN failing its check digits is a
   misread, and a German one is derived from the printed bank code and account number
   (`proposal.german_iban`), so a statement printed without one still finds its account.
2. A text reading's opening or closing the text does not print is dropped as not read
   (`worker.printed_balances`): a model that skips rows can report a closing that fits the rest.
   Checks: known account (an IBAN failing its check digits fails this), opening plus rows equals closing, and the opening equals the previous
   statement's balance on that day when the two meet or overlap. After a gap nothing is compared:
   a statement's balances are the truth, and `series.balance` sets the line from each one, the
   uncovered days returned as `gaps` and drawn dotted. Open proposals are checked again at start. Passed, the proposal accepts itself as `auto`; failed, it stays proposed and is a
   badge item. A CSV without balances is accepted only when it continues the previous balance.
3. The model's category is a guess, never asked about; a correction becomes a counterparty rule.
   Tax tags are collected once a year, not at accept.
4. Accepted by hand: one proposal or a whole upload batch.

## Reading by an agent

`readings.py` serves contract 2.32 `readings` to HMC, governor's token only; HMC offers it as MCP tools.
An agent lists what waits, takes a document (its whole text in parts, or its pages as pictures) and
submits the JSON a model would answer. `submit` runs the same steps as `worker.read_one`:
normalise, drop what the text does not print, the checks, `auto_accept`. The proposal's `model` is
`agent/<name>`.

- `reading_lease` holds one row per taken document, for two hours. The document keeps its state, so a
  restart changes nothing. `readings.next_waiting` is the queue's only way to a document and
  skips a leased one.
- The setting `read_by` = `agent` holds everything that needs a model; bank exports are parsed as ever.
  The queue holds the same way until HMC's settings arrive after a start.
- `hand` stores a file an agent was given and takes it in one write. `document.by_agent` keeps it from
  the app's models for good, an ended lease included; **Read again** by a person clears it.
- A submitted reading never climbs the ladder. One that fails a check of `worker.MISREAD` keeps its
  lease, so the agent may correct it; then it waits for a person like any other.
  Until a person decides, an agent may take a document an agent read once more (`TAKE`), for instance as pages.
- `not_finance` deletes the bytes, so it is taken only as a document's first reading.

## Papers read by code

- `layouts.parse` knows Deutsche Bank's PDF statement (German and English) and ING's by their first lines. It
  returns nothing unless the rows lead from the printed opening balance to the closing one, so a changed
  layout costs a model's reading and never a wrong booking. The proposal's model is `file:pdf`.
- `document.by_code` keeps the answer per document, as the queue asks on every turn. Such a document takes no
  lease. Read again sets it to 0 and gives the document to a model.
- Deutsche Bank prints the value date before the booking date.
- Siemens' payslip is read when gross pay less tax and social insurance is the net pay it prints. Earlier months
  settled again on the same paper count in its sums. Its date is the month's last day.
- `store.categorise` gives rows read by code a category: what most earlier bookings of the payee carry, with the
  tags over half of them have, else the country's `WORDS`. A person's rule outranks both.

## Shares and ISINs

- A broker's row names its share by ISIN or by name; one with neither fails its check. `portfolio.security`
  finds a share by ISIN, else by any name a paper used for it, else stores it.
- Only a printed or confirmed ISIN is one. The model answers what it knows apart (`isin_guess`), and an
  ISIN the text does not print becomes a guess (`worker.printed_isins`). No price is fetched by a guess.
- HMC's menu node `securities` confirms, enters or changes the ISIN and renames. An ISIN another share
  already has joins the two. Until it has one, a share in use is a badge item.
- A statement's `lots` (purchases still held, with their cost) must add up to its position
  (check `lots`), then become buys. The next statement lists them again, a partly sold one smaller, so
  `portfolio.add_lots` stores per share and day only what the buys held do not cover, in any order of arrival.
- A depot is found by the number in its name, whatever the bank behind it is called (`store.depot_number`).
  A guessed ISIN a person confirmed before names that share. Holdings must be worth the statement's
  printed total, within a hundredth (`store._total_check`), with or without the statement's awards.
- `awards` are promised units: `portfolio.awards` lists those of each depot's latest statement.
- A sell-to-cover is a buy and a sell of the units sold, at that day's cost basis and price. The tax it pays is
  wage tax, so the trade's `tax` is 0 and a tax year does not count it.
- `portfolio.statements` puts each position as opening, in, out and closing units over the statement's
  period, from the trades known. A sale no paper told shows as a statement that does not add up.

## Payslips

A payslip explains the salary credit and is never money of its own. Its amount is the net pay,
unsigned; gross pay, tax and the employee's social insurance are kept to read. On accept, and on
every statement accepted later, `store.link_payments` points each unlinked payslip at a booked
credit of its net pay within `PAYSLIP_DAYS` of its date that no other payslip holds; removing that
transaction clears the link. Month, Plan and series sum transactions only, so the salary counts
once. A payslip takes no tax tag (`tax.set_tag` refuses it, `_tagged_docs` skips it): the yearly
income-tax certificate carries the wage figures the return needs.

## Paid bills

`store.link_payments` does the same for an invoice and a tax notice: a booking of the same amount from
`BILL_DAYS` before its date to `BILL_DAYS` after its due day; an invoice's booking must share a name word
with the paper, a tax office's need not. The link closes the bill's reminder, names the booking on the
paper's page and the paper on the booking, and is where `tax._attach` puts a tagged bill. A bill that fell
due more than `BILL_DAYS` ago makes no reminder.

## Prices

- Every six hours and on demand, the newest daily file of Xetra, then Börse Frankfurt for what
  Xetra lacks. The download's signed redirect expires within seconds, so it is followed at once
  and never stored. Only lines with a held ISIN are parsed; nothing is fetched when nothing is held.
- The last trade in the security's currency is kept; a percentage-quoted price or another currency
  is dropped.
- On one day a typed price, a statement price and a trade all outrank the exchange price.
- An ISIN must pass its check digit.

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

- Contract level: `CONTRACT` in `hmfin/main.py`. Declares `settings`, `admin.backup`, `views`,
  `ingest` (hints statement, invoice, contract, payslip, tax; with `scan`; also the news carrier), `resolve`, `search`,
  `events`, `badge`, `widgets`, `menu`, and `profile: ["birth_date"]`: HMC then puts each household member's
  `birth_date` into the pulled app state; nothing reads it yet.
- `menu` holds two `resource` nodes. Shares and ISINs is described above. Accounts: each account with its role (marked guessed until
  set), a role action, and Remove for an account no booking, document, trade or position names.
- `views` serves a `month` entity (in, out, left, out per budget group and net worth at month
  end, in euro) and a `txn` entity, the bookings behind those totals (`api/hm/bookings`). Its
  field filters `month` (a ref of `month`), `way` and `group` select exactly what `budget.month`
  adds up, every status included, so a month's bookings of a way and group sum to its field.
  `budget.COUNTED` is the one rule that leaves a loan account's bookings out of in and out; the plan's detection, the month, the
  charts (tags apart) and the bookings narrowed by a way or a group use it. The list without either shows all.
  Paged by the last id seen, newest first; a malformed month 404, a bad way, group or cursor 400.
  An item is title, purpose, date, signed euro amount, currency, account label, category, group,
  way, status and month; no IBAN, tag or document id.
- `views` also serves `document` (`api/hm/documents`, filters `state` and `type`, the original as a
  `file` while it is held) and `watch` (`api/hm/watch`). Actions, under `api/hm/items`: New
  document, Change category on a booking (by the category's name), Delete on a document or a note.
  The document title and Papers use the same statement label with the linked account or known sender.
- `sync` carries every entity of `views`; see "The carried copy".
- Accounts is the root page (also at `/trends`), Invest is `/portfolio`, Papers `/papers` and a tax year `/tax`. No page shows a single month; its numbers stay in
  `api/months` and `views`. Accounts takes `?r=<preset>` (relative to today), `?from=YYYY-MM&to=YYYY-MM` or `?m=YYYY-MM`
  (`web.pick_range`), or `fm`, `fy`, `tm`, `ty` from the picker's lists; a range is at most `store.SPAN_MAX` months.
- A chart's drawing carries its values in `data-tip` (`web.plot`), and `app.js` draws the crosshair and the box
  from it. Bars are months up to 24, quarters up to 60, years beyond (`web.bins`); a line's labels are
  `web.month_marks`. A finger's tap on a bar shows the box, whose In and Out are the links; a mouse click follows them.
- Account names come from `store.short_names` and `store.account_label` only (docs/user.md, "How accounts are named").
  `fin_account.short_name` is the one a person set (`POST api/menu/accounts/<id>/short`); null follows the rule. A
  client shows the `short` it is sent and never builds one.
- A Accounts bar is a link to `/search` with `from`, `to`, `way` (in or out), `group` and `acct`
  (`web.drill_of`); Search counts only booked money once one of them is set, as the chart does.
  A group is matched as `group_bars` builds it: a category without a group is `other`.
- **A native client draws the rows from `txn`**; the web drill-down stays for a client without it,
  the same Search route opened in its web view under the mount: `search?from=YYYY-MM&to=YYYY-MM` for a month, plus `way=in` or `way=out`, plus
  `group=<group>` for a spending group of the `month` entity's `out_<group>` fields. The filters
  are `web.drill_of`'s; a malformed one is dropped, not refused. A booking is `transactions/{id}`,
  which lands on the Search that shows it. Both need the person's HMFin sign-in.
- Data completeness (`store.completeness`): a month is complete when the account's accepted
  statements cover each of its days up to today, or up to `fin_account.closed_on` (`series.counted_to`).
  `series.covered` adds the permitted gaps: at most `gap_days` long, closing equal to the next opening to the
  cent. The balance line's `gaps` come from the same two functions. `GET api/trends/completeness` answers
  `missing` and `accounts`, each with `id`, `short`, `label`, `role`, `closed_on`, `years` and `months`: `{"YYYY-MM": "ok" | "gap"}`
  from its first month to this one, or to the one it was closed in.
- `GET api/attention` answers what needs a look: `id`, `text` in the reader's language and `url`, the page it is about,
  relative to the app's root, with a leading `/` for a page of HMC's, or null.
- `GET api/hm/work` answers the work strip; its bar links to `/_hmc/routing/activity`.
- `GET api/series/<name>` serves the charts behind the person's own sign-in: one series per
  request, a line per key and currency, in cents, never converted. `accounts=1,3` narrows
  `cashflow`, `category`, `group`, `tag`, `balance` and `value` to a set (empty: no account); the other
  series, `networth` among them, are the whole household's and ignore it. `group` is money out per
  budget group, each line with the group's `name` in the reader's language, as a `balance` line has its chip's; a refund is money in
  and lowers no group. `balance` carries `gaps`, and an account without a statement has no line.
- `GET api/trends/accounts` lists every account with `short`, `name`, `role`, `currency`,
  `bookings` (whether it has any) and `shown` for this person; `PUT api/trends/accounts/<id>` with
  `{"shown": true}` sets it. The web's chips write the same choice. A 404 here is an HMFin without
  these routes, whose web page is a client's fallback.
- `GET api/invest/accounts` and `PUT api/invest/accounts/<id>` are the same for Investments' chips. Both lists carry
  `since`, the first year with data, where the range picker's years start.
- `GET api/series/value?accounts=` is Investments' chart: `balance` lines plus one per depot, its worth at each month's
  end and at the end of the selected range. Depot values use recorded quantities and the latest price
  on or before each valuation day. A price is carried forward between observations.
  `GET api/portfolio?accounts=` is the page below it: holdings, sums, years, `awards` (not yours yet) and
  `statements`; `GET api/portfolio/trades?accounts=` the trades.
  `GET api/portfolio/securities` lists every share, to type a price for.
- `GET api/hm/bookings` also takes `from` and `to` (months, both included) and `accounts`,
  combined with `way` and `group`: the bookings of a Accounts bar or group, which add up to it. With
  one of these three only booked money counts; `month` keeps every status. They are not among the
  entity's declared filters, which name its fields.
- `GET api/plan` and the Plan page project the next occurrence from the original schedule anchor
  and the current date. Ended payments have no next occurrence. Stored dates from detection remain
  available to the planning calculations.
- An account chip posts its form and redraws `#charts` from the page
  that answers; without a script the form loads the page.
- Access: the `apps` claim of HMC's token on every request; no entry is 403, no token 401. HMC's
  own token (`sub: "hmc"`) alone reaches the backup and `events`. Rows are owned by the token's
  `sub`; everyone enabled for hmfin sees the household's one record.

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
