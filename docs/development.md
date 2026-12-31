# Developing HMFin

## Setup

```
pip install -r requirements.txt -r requirements-dev.txt
python3 -m pytest -q
```

`tests/serve.py` runs the app against the vendored `mock-hmc` for a look in a browser.

## Tests

- Models and HMC are stand-ins (`tests/fake.py`, `tests/hmc.py`); every document is invented.
- A real-statement run happens in a dev deployment outside the repo; only the numbers and the
  fixes come back, each reproduced with invented data in `tests/`.
- Tax figures are checked against hand-worked German cases (`tests/test_tax_de.py`).

## Languages

One JSON per language in `hmfin/i18n/`; `en.json` is the key list. German says du, Russian says
вы. A missing key falls back to English. `tests/test_i18n.py` refuses a missing key, an invented key
or a dropped placeholder. The JSON API, form values, category and group keys, bank-file columns and
logs stay English. Dates and amounts keep one European format in every language.

The About help (`web.help_html`) and `docs/user.md` describe the same app; change them together.

## A second country

A jurisdiction is a plugin in `hmfin/jurisdictions/`: categories, tax tags, return `SECTIONS`, what
the model is told about the country's documents.

## CI

`.github/workflows/ci.yml` runs on a pull request and on a push to main: version-check, the suite
in `python:3.13-slim`, deploy-check, locale-check, then contract-check and mount-check, standalone
and mounted, against the vendored `mock-hmc`. On main it publishes the image to the project's registry as `hmfin:v<VERSION without dots>`, never overwriting a tag.

## Release

Move `VERSION` on every change (`vendor/hmkit/tools/version-check`), add one line to
`CHANGELOG.md`. The image tag is the version without dots.

## README screenshot

In the app's test environment, install Playwright and its Chromium. With HMKit checked out beside
this repository, run `python3 ../hmkit/tools/readme_shot.py docs/fixtures/readme.py` to replace
`docs/images/main.png` using the local English fixture.

## Finance interfaces

### Contract and action views

- Contract level: `CONTRACT` in `hmfin/main.py`. Declares `settings`, `admin.backup`, `views`,
  `ingest` (hints statement, invoice, contract, payslip, tax; with `scan`; also the news carrier), `resolve`, `search`,
  `events`, `badge`, `widgets`, `menu`, and `profile: ["birth_date"]`: HMC then puts each household member's
  `birth_date` into the pulled app state; nothing reads it yet.
- `menu` holds two `resource` nodes. See [shares and ISINs](architecture.md#shares-and-isins). Accounts: each account with its role (marked guessed until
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
  Native forms translate built-in category labels, while requests keep the stored names.
  The document title and Papers use the same statement label with the linked account or known sender.
- `sync` carries every entity of `views`; see [the carried copy](architecture.md#the-carried-copy).

### Web and native navigation

- Accounts is the root page (also at `/trends`), Invest is `/portfolio`, Papers `/papers` and a tax year `/tax`. No page shows a single month; its numbers stay in
  `api/months` and `views`. Accounts takes `?r=<preset>` (relative to today), `?from=YYYY-MM&to=YYYY-MM` or `?m=YYYY-MM`
  (`web.pick_range`), or `fm`, `fy`, `tm`, `ty` from the picker's lists; a range is at most `store.SPAN_MAX` months.
- A chart's drawing carries its values in `data-tip` (`web.plot`), and `app.js` draws the crosshair and the box
  from it. Bars are months up to 24, quarters up to 60, years beyond (`web.bins`); a line's labels are
  `web.month_marks`. A finger's tap on a bar shows the box, whose In and Out are the links; a mouse click follows them.
- Account names come from `store.short_names` and `store.account_label`. See [account naming](reference.md#how-accounts-are-named).
  `fin_account.short_name` is the one a person set (`POST api/menu/accounts/<id>/short`); null follows the rule. A
  client shows the `short` it is sent and never builds one.
- An Accounts bar is a link to `/search` with `from`, `to`, `way` (in or out), `group` and `acct`
  (`web.drill_of`); Search counts only booked money once one of them is set, as the chart does.
  A group is matched as `group_bars` builds it: a category without a group is `other`.
- **A native client draws the rows from `txn`**; the web drill-down stays for a client without it,
  the same Search route opened in its web view under the mount: `search?from=YYYY-MM&to=YYYY-MM` for a month, plus `way=in` or `way=out`, plus
  `group=<group>` for a spending group of the `month` entity's `out_<group>` fields. The filters
  are `web.drill_of`'s; a malformed one is dropped, not refused. A booking is `transactions/{id}`,
  which lands on the Search that shows it. Both need the person's HMFin sign-in.

### Account and investment data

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

### Booking and plan calculations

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

## Statement parser checks

Bank fixture tests cover overlapping exports, duplicate transactions, balances, gaps and
statements that supersede partial readings. Keep fixtures fictional and preserve a run's
original model job ID across retries.

`reader.pdf_text` can fall back to PDFium when a glyph mapping or layout produces unusable
text. `reader.parts` divides long text on page boundaries and joins statement rows in order.
The first printed opening balance and last printed closing balance survive the merge.
`worker.printed_balances` and `worker.printed_isins` drop claims that the extracted text
cannot support. `worker.empty_statement` retries a statement as page images when its text
contains neither transactions nor balances.

Known PDF layouts enter through `layouts.parse`. They must reconcile the printed
balances before accepting any rows. The payslip parser requires gross pay less
withholdings to match printed net pay. A German bank code and account number can supply
an IBAN if one is missing on the statement. Validate the resulting check digits.
