# Changes

One section per release, newest first; majors 1 and 0 are in the `the archive` repo.

## Tested on statements (2.41.0)

- HMFin tells HMC that it reads finance papers, so **Automatic** takes the model that passed the test on statements.

## Native forms (2.40.3)

- Show document upload labels and built-in category names in the household language.

## Documentation (2.40.2)

- Summarize how HMFin validates records and move API and parser details to the developer guide.

## Documentation (2.40.1)

- Check how statement validation, manual review and tax preparation work.

## Invented accounts in the README (2.40.0)

- The README uses fictional accounts and transactions. The English search prompt fits its field.

## Finance amounts, dates and statements (2.39.9)

- Web amounts use European separators. Plan shows the next scheduled date, and statement titles name the linked account when known.
- Invest explains how recorded prices determine the shape of the value chart.

## What others can do (2.39.8)

- `CONTRIBUTING.md` says what anyone can do with the project and how a change gets in.

## Neutral documentation (2.39.7)

- The documentation says in neutral words what the app is and does.

## The AI declaration (2.39.6)

- `AI-DECLARATION.md` says what a human does and what AI does: requirements, development, testing.

## Third-party notices (2.39.5)

- `THIRD-PARTY.md` lists every package, program, font, model and data set of others, with its licence; the image carries it.

## The guide is split by task (2.39.4)

- The user guide is one task per heading. Settings for administrators are in a guide of their own, and the words and rules in a reference.
- The README has a picture, the install steps and the limits. Added a security policy and a contributing guide.
- Documents name no private server any more.

## More words narrow a search (2.39.3)

- The line over a long search result says that more words narrow it, not fewer.

## A loan's account is not spending (2.39.2)

- Nothing on a loan's account counts as in or out. What it paid a developer was counted once then and again as it was repaid.
- Mortgage is the instalments and special repayments from your own accounts. What you pay a developer yourself stays in Housing.
- The loan's balance and its bookings show as before.
- For clients: the same fields; months in which a loan paid a bill show less under its group.

## An instalment counts once (2.39.1)

- Interest and instalments on a loan's own statement no longer count as money in or out. The payment from your account does.
- What a loan pays to somebody else, a developer for instance, still counts, in its own group.
- The plan no longer expects a loan's instalment as money coming in.
- For clients: the months view, the charts and the bookings narrowed by a way or a group follow; the list without them shows every booking.

## Mortgage is a line of its own (2.39.0)

- Mortgage is a budget group beside Housing: in the spending list, the plan, Search and the months, past ones included.
- Instalments and special repayments count there. Rent, energy, services and other home costs stay in Housing.
- For clients: the group `mortgage` wherever groups are listed, and `out_mortgage` on the months view.

## Four sections and papers in one place (2.38.0)

- Accounts, Invest, Plan and Papers, with the header and bars the other HM apps have.
- Papers: what needs a look on top, then every document by month, by kind or by sender. A tax year is a view of it.
- The time range stands under the name; sideways on it goes to the months before or after.
- Search finds payments and papers. A payment opens on its own page, where its category is changed.
- Plan adds up what comes and goes each month. Ended and paused payments are hidden until asked for.
- Tools: upload, add a payment, a loan or a trade, and data completeness.
- Empty sections say what to upload. A wide window shows the charts side by side.

## Short gaps between statements, and closed accounts (2.37.0)

- Data completeness accepts a few days between two statements when their balances meet to the cent.
- A setting says how many days: Permitted gap between statements, 5 at first. Amounts have no tolerance.
- Settings, Accounts: Closed on. After that day no statement is expected and no month counts as missing.
- The balance line is no longer dotted over a permitted gap or after the closing date.
- For clients: `closed_on` per account on `api/trends/completeness`; its `years` and `months` end there.

## Needs a look judges only a plan that means something (2.36.1)

- A group whose recurring payments cover less than half of its usual month is no longer called overspent.

## Groups that say what they hold, and a plan without dead payments (2.36.0)

- Taxes and fees and Work are budget groups of their own. What has no group is Everything else, and Search marks the chip as a group.
- Needs a look no longer names Everything else: what lands there has no plan to exceed.
- A recurring payment that stopped is shown as ended and no longer counts in the plan or the forecast.
- More shops, airlines and authorities are recognised, and bank charges are filed under Taxes and fees.
- What was bought through PayPal or a card terminal company no longer decides what the next purchase through it is.
- For clients: `ended_on` on `api/plan`, and the groups `taxes` and `work` wherever groups are listed.

## Give an account your own short name (2.35.0)

- Settings, Accounts: each account's short name can be changed. Leave it empty to return to the automatic one.
- Data completeness and Not yours yet call an account by the same short name as the chips.
- For clients: `api/trends/completeness`, `api/portfolio/securities`, `url` on `api/attention`, whose words now
  follow the reader's language, `short` on `api/accounts`, `account_id` on the depot statements.

## Investments built like Accounts, and charts that tell their values (2.34.0)

- Investments has its value chart on top, then what is held and what is not yours yet. The rest is in folds.
- Investments no longer draws in and out.
- Tap, slide or hover over a chart: a line shows the day and each value there. In and Out in the box open the bookings.
- The time range has the last 3, 5 and 10 years, and From and To are short month and year lists that stay inside the menu.
- Over long ranges the time axis shows years, and in and out draws a pair of bars per quarter or per year.
- An account without an IBAN is named by its card or depot number, or by its plan and holder, so two pensions no longer share a name.
- For clients: `api/invest/accounts`, the series `value`, and `accounts` on `api/portfolio` and its trades.

## A bill shows when it was paid (2.33.0)

- An invoice or a tax notice is linked to the booking that paid it, and its reminder is done with it.
- Two bills of the same amount no longer count as one in the year's taxes.
- A payment whose bill stands in the taxes already is not offered there again.
- A bill due long ago makes no reminder.
- An ISIN a paper prints confirms the same guessed one, so nobody has to.

- A document an agent read and that still waits for a person can be taken once more, for instance as page pictures.
- A card statement that opens at zero follows any statement before it: the bank account settled that one.

## Payslips read by code (2.32.0)

- Payslips in Siemens' layout are read by the app itself, without AI: net and gross pay, tax and social insurance.
- One is taken only when gross pay less the deductions is the net pay it prints. Others are read as before.

## Bank statements read by code (2.31.0)

- Statements of Deutsche Bank and ING are read by the app itself: no AI call, no agent, and every row must add up.
- A full statement replaces what screenshots of the account showed: doubled and never booked rows go, categories stay.
- A screenshot of days a statement already covers adds nothing, and one statement sent as two files is booked once.
- Rows read by code get a category: your rules first, then what the same payee had before, then common shop and office names.
- Investments lists stock awards a plan has promised under Not yours yet. They are in no total.
- Shares sold to cover the tax of a vesting are read as a purchase and a sale, without the wage tax.
- The holder printed on a statement is kept with the account.

## Documents can be given to an agent (2.30.0)

- A person can hand files to an agent instead of uploading them: the agent files and reads each one.
- The AI models never read such a document, whatever App settings says. No setting has to be changed first.
- The same file handed in or uploaded again is a duplicate and is not read again.
- Read again on the document's page gives it to the AI models, as a person asked for it.

## An agent can read the documents (2.29.0)

- An agent, such as Claude Code on a subscription, reads documents over HMC's MCP server instead of the metered AI models.
- App settings has Who reads new documents. Set to the agent, new documents wait for it and no AI call is made.
- No document is read twice: one an agent took stays away from the AI models, and an agent's reading is never sent to them.
- The agent's reading passes the same checks and accepts itself the same way. Bank exports are still parsed at once.
- After a restart nothing is read until the settings have arrived from HMC.

## Accounts, Investments and Taxes (2.28.0)

- Trends is now Accounts. Investments and Taxes are tabs of their own, no longer links at the bottom.
- Investments draws value, in and out over a time range, with a chip per investment account. The chips narrow the whole page.
- The balance chart's legend names an account as its chip does. Deutsche Bank is DE.
- A statement whose text came out one letter a line is read properly: a sixth of the tokens, and fewer misreadings.
- A depot is its number: a bank that changed its name no longer makes a second depot holding the same shares.
- A share printed under a plan's name joins the share whose ISIN was confirmed, when the model guesses that ISIN.
- Units bought and sold within one statement no longer hide other purchases of the same day.
- Holdings must be worth the total the statement prints, so a plan left out is noticed.
- The link to Shares and ISINs in Needs a look opens the page.
- Two requests at once no longer fail with an internal error: each thread has its own database connection.

## Recent documents fold away (2.27.1)

- On Trends the recent documents are a fold with their count, above Data completeness.

## Shares without an ISIN, and depot statements as accounts of units (2.27.0)

- A share is stored by the name its paper prints, also without an ISIN. The model's guess waits to be confirmed.
- HMC → Apps → HMFin → Shares and ISINs lists every share: confirm, enter or change its ISIN, rename it.
- A share without an ISIN needs a look, linked to that page.
- A statement listing its holdings purchase by purchase is read whole; the purchases must add up to the holdings.
- The next statement adds only the purchases that are new. Portfolio shows each statement's start, in, out and end.
- A broker document read before this release asks to be read again.

## Trends for the iPhone app (2.26.0)

- `api/series` takes a set of accounts, and a new series is money out per budget group with its name.
- `api/trends/accounts` reads and sets the accounts a person shows, shared with the web.
- `api/hm/bookings` takes a range of months and a set of accounts: the bookings behind a bar.
- A refund no longer lowers a group's bar on Trends, so its bookings in Search add up to it.

## Months are computed once (2.25.3)

- A sync and the month list no longer compute every month on each request.
- The months are computed again after a booking, plan, loan, depot or price changes, and on a new day.

## The icon is a piggy bank (2.25.2)

- HMFin's icon is a sketched piggy bank with a coin slot, on Home, in the bar and in the browser tab.

## Two accounts that end alike (2.25.1)

- Two accounts of one bank with the same last four digits show the digit they differ in.

## Trends: accounts on top, charts that change in place (2.25.0)

- Rows under Needs a look open: a group over its plan shows that month's payments in Search.
- A loan or a depot that needs a look opens the loan or the portfolio.
- Account chips stand under the time range, aligned, with bank and last four IBAN digits.
- Pressing a chip redraws the charts; the page neither loads again nor moves.
- Balances come first, then In and out. The net worth chart is gone.

## Waiting its turn for a local model (2.24.4)

- When the local AI works for another app, this app waits its turn instead of trying a stronger model.

## Screenshots without a balance (2.24.3)

- A screenshot of bookings that shows no balance goes straight to you, without trying stronger models.

## A statement's balances must be printed in it (2.24.2)

- A balance a model reports but the statement does not print counts as not read, so nothing is accepted on it.

## Statements whose text came out as a cipher (2.24.1)

- Deutsche Bank statements are read from their exact text: one short call, no stronger model.
- VR-Bank loan statements are read with their digits, which one PDF reader lost.

## The document on its page (2.24.0)

- A document's page shows its first page, with a button to open the whole file.
- Next, right of the name, goes to the next document that needs a look.
- The page refreshes by itself while the document is being read; Refresh does it by hand.

## This month on the home screen (2.23.0)

- Two widget cards for HMC: spent this month with a year's trend, and the month against its plan.
- Both are `private`: hidden on a lock screen, never sent to a TV.

## Work without a connection (2.22.0)

- `sync` (contract 2.25): a phone carries months, bookings, documents with originals, and Watch.
- `views` gains `document` and `watch` entities, each with a list and a delete.
- New document takes a staged file, so one added offline is sent on reconnect.
- A booking's category can be changed from the phone, rule included.
- Every action takes `Idempotency-Key` and `If-Match`, so a repeat runs once.
- A cursor from before a restore is refused, and the phone reads everything again.

## Several installs of one image (2.21.1)

- HMFin names itself from its base path, so a second install is its own app to HMC.
- Page titles and the phone's Scan action show the name HMC gives this install.

## Bookings for native clients (2.21.0)

- `views` gains a `txn` entity: the bookings behind a month's totals, paged.
- Filters `month`, `way` and `group` sum exactly to the month entity's fields.
- Rows carry no IBAN, tag or document id; the person's HMFin access is needed.

## Native month drill-down is Search (2.20.2)

- The phone's month detail opens the mounted Search with month, way and group.
- A booking opens through its own link, landing on the Search that shows it.

## An invoice is money out (2.20.1)

- An invoice read with a positive amount is read again by the next model.
- At the top of the ladder it waits for a person, who can accept it by hand.
- The reading instructions say an invoice's amount is negative.

## Plain text is a document (2.20.0)

- Readable UTF-8 text sent as text/plain is a document, read by text.extract.
- Selected text shared from the phone through HMC reaches Review like any upload.
- An MT940 file is still parsed as a statement, told apart by its bytes.
- Binary or control-character bytes declared as text are still refused.

## No provider keys or provider code (2.19.2)

- Every reading goes through HMC's gateway; the direct provider path is gone.
- The OpenAI, Anthropic and Google key settings are removed (contract 2.21).

## Declares contract 2.20 (2.19.1)

- hmfin declares contract 2.20, the ladder it already uses; the vendored kit is re-pinned to match.

## Reading climbs the model ladder (2.19.0)

- A reading whose balance, account, rows, trades or amount cannot be right is read again by the next model.
- It repeats with no one asked, until the checks pass or HMC has no model left.
- The Document page shows **Read by**: every model that read it, in order.

## Readings go through HMC's AI gateway (2.18.0)

- Every model call goes through HMC, which holds the key and meters it.
- HMC's Settings › AI tokens shows what hmfin's reading cost per month.
- An HMC without the gateway is called around, straight to the provider.

## Trends bars open Search, data completeness (2.17.0)

- A month's bar or a group's row on Trends opens its bookings in Search.
- Search shows those filters as chips, each removable, with count and sum.
- Trends puts the charts first, the account chips below them.
- Account chips read bank and account number.
- A Data completeness fold marks each month per account green or red.

## Accounts by what they are for, Trends first (2.16.0)

- Each account is spending, credit or investment, guessed until set in HMC.
- HMC → Apps → HMFin → Accounts sets it and removes an empty account.
- Trends is the home screen; the Month screen is gone, its API stays.
- An account chip on Trends leaves its account out, per person.
- Only spending accounts are counted until a person picks otherwise.

## Statements without a text to read, amounts in Search (2.15.0)

- A statement whose text holds no bookings is read again from its pages.
- An account number and bank code give the German IBAN when none is printed.
- An IBAN failing its check digits is a misread: no account is made from it.
- Search matches every word in any order, with amount sliders.
- Trends' In and out keeps the largest month ever as its scale.

## A statement's balances are the truth (2.14.0)

- A gap between statements passes continuity; only touching statements must match.
- Balance line: each statement's opening and closing set it; uncovered days are dotted.
- Waiting proposals are checked again once at start.

## The reading bar opens HMC's Activity (2.13.1)

- Tapping the reading bar opens Routing's Activity view in HMC.

## A time range picker on Month and Trends (2.13.0)

- Month's title opens presets: this or last month, 3, 6, 12 months, years.
- From and To pick any range of whole months; ‹ › move by its length.
- Month adds the months up; Trends draws the chosen range.
- The reading bar links to HMC's Routing page (hmkit 7.24.0).

## Payslips explain the salary (2.12.0)

- A payslip stores its net pay, with gross pay, income tax and social insurance to read.
- It links to the salary credit of the same net amount; salary counts once.
- A payslip takes no tax tag and is never a line of the tax return.

## Finance documents only (2.11.0)

- A document the reader finds to be about no money is discarded at once: an ID, a permit, a certificate.
- Its file is deleted and nothing it said is kept; the same file sent again is not read.

## Reading with Claude or Gemini (2.10.0)

- Backends `anthropic` and `gemini` beside `ollama` and `openai`.
- Each cloud backend calls with its own household key: `anthropic_key`, `gemini_key`.
- A cloud model reads a statement in one call, not in runs of two pages.
- A cloud answer cut at its ceiling, or declined, is a failed reading with the reason.
- Contract 2.15.

## A run of statement pages may take 30 minutes (2.09.1)

- A model call waits up to 30 minutes, not 10: two pages of bookings on the CPU model took 9.

## Long statements read in full, Read again (2.09.0)

- A PDF statement longer than one model call holds is read in runs of whole pages and merged.
- Ollama is asked for an 8,192-token window on every call; its default cut long prompts silently.
- An answer that ran out of room fails the reading instead of storing a half or empty one.
- **Read again** on a document waiting for a person puts it back in the reading queue.

## Reading progress under the toolbar (2.08.0)

- A bar under the toolbar shows how many documents of the current batch are read while reading runs.
- `api/hm/work` feeds it; it is empty, and the bar hidden, when nothing waits.
- The vendored `hm-bar` is updated to the version that draws the work strip.

## Watch list for routed news (2.07.0)

- `ingest` accepts the news carrier `application/vnd.hm.news+json`; each topic is filed as a note.
- The Month screen lists the notes under Watch: headline, summary, sources, newest first.
- A newer digest of a topic replaces its note; an equal or older one changes nothing.
- A note is never a document: no reading, no model call, no article text.

## Household birth dates (2.06.0)

- The contract document declares contract 2.11 and the `birth_date` profile field.
- HMC then sends each household member's birth date (or none) in the app state.
- The pinned kit and the state client are re-copied to match.

## Documentation in the shared structure (2.05.2)

- README, user, architecture, operations, development and agent files written from the code.
- Plan, build order, metrics, prices and bank connection evaluations moved to `the archive`.
- Test scope and task notes and the changelog of majors 1 and 0 moved there too.

## Finished plans retired (2.05.1)

- Finished plans moved to the `the archive` repo; routing lines no longer cite them.

## Languages (2.05.0)

- Pages in English, German and Russian, chosen per request from Accept-Language.
- Strings live in `hmfin/i18n/*.json`; German and Russian are machine-written.
- Page responses carry `Vary: Accept-Language`; the JSON API stays English.
- Form refusals, group, category and tax-section names follow the reader's language.
- `tests/test_i18n.py` keeps keys, placeholders and the keys the code asks for honest.

## Months as totals for other apps (2.04.0)

- `views` declares a `month` entity: list, detail, resolve `hm://hmfin/month/YYYY-MM`.
- Fields: in, out, left, out per budget group, net worth parts at month end.
- Aggregates only, euro, the household's month; no transaction rows.
- Read by HMCrunchy's finance comparison through HMC's relay (its plan, E2).

## App settings in the account menu, full-screen pages (2.03.0)

- Account menu gains App settings for hmfin's admins, to `/_hmc/registry/hmfin`.
- Admin is read from HMC's people (their level), so no page call changes.
- primitives.css from hmkit 7.04.0.

## Account menu of four, About, contract 2.2 (2.02.0)

Operator, 2026-12-07 (HMC/docs/app-menu-plan.md, "The app's own menu"; hmkit blocks/ui.md): every
app's menu is Account, About, Reload, Sign out, at the far right of the header. HMFin had none, so a
person on an installed copy could not read the version, reload a stale page or leave.

- A `<details>` account menu ends the bar, so it works with JavaScript off; Reload shows only with JS.
- Account links straight to HMC's account: hmfin keeps nothing per person. Tabs and Upload stay.
- New `/about`: version (no-store from `healthz`), installed or browser, how to use it.
- On a phone the tabs take their own row, so the account button stays the far right of the bar.
- Contract 2.2; hmkit 7.03.0 vendored. hmfin has no menu nodes and no plugin setting, so no `place`
  is set (remind before and tax country stay in App specifics).
- VERSION is read once in `web.py`; `main.py` imports it.

## Exchange prices (2.01.0)

hmfin#2: the price source is Deutsche Börse's free delayed files
(docs/prices.md). The whole venue file is downloaded, so no provider learns the holdings.

- `prices.py`: last Xetra trade per held ISIN, Frankfurt for the rest, stored as `exchange`.
- Runs every six hours with the worker; a button and `api/portfolio/prices/fetch` start it now.
- Another currency or a percentage price is dropped, never converted.
- The Portfolio page names the last fetch, its trading day and any venue not reached.

## Labels in sentence case (2.00.1)

hmkit 7.01.0: small-caps labels went after a UI-slop audit.

- `primitives.css` re-vendored: field labels, table headers and `.eg` lose uppercase.
- Section headings (`h2`) are sentence case, one step larger.

## Contract 2.0 (2.00.0)

hmkit 7.00.0 (HMC#527, hmkit docs/contract-2.0-plan.md step 2): HMC speaks one contract major,
and 2.0 removes the 1.x settings push and the one-time `app/import`.

- Declares contract 2.0; vendors hmkit 7.00.0 at 145e7ec.
- The 1.x `settings` table hand-over to HMC is gone.
- Runs only against an HMC on 2.0: a 1.x HMC refuses it at enrol.
