# Using HMFin

## Check your finances

Open **Accounts** for balances and spending by category, **Invest** for holdings and gains,
or **Plan** for a monthly forecast. **Papers** lists documents that need review first,
followed by your records by month. Select a tax year there to prepare your figures.

Use **Tools** to add documents, payments, loans or trades and check for missing statements.
The account menu at the top right includes **Account**, **About**, **Reload** and **Sign out**.
See [administration](admin.md) for HMC settings and the [reference](reference.md) for terms and limits.

## Choose the months to look at

1. Press the button right of the line under the name. A dot on it says an account is left out.
2. Choose a range: This month, Last month, the last 3, 6 or 12 months, This year, Last year, the
   last 3, 5 or 10 years, or From and To.
3. Press **Earlier** or **Later** to move the range by its own length.

A finger drawn sideways over the name steps to the months before or after. At first the range is
the last twelve months. A preset moves with the calendar when you bookmark it; a From/To range
stays put.

## Upload a statement or document

1. Open **Tools** in **Accounts**, **Invest** or **Plan** and select **Upload a document**.
   In **Papers**, use the plus button.
2. Select a PDF, JPEG or PNG up to 50 MB, a bank export (CAMT.053, MT940 or CSV) or plain text.
3. Check the progress bar below the toolbar. Open **Papers** to review the results.

Upload each monthly statement separately. HMFin ignores duplicate files. You can also use HMC
uploads, **Send to HMFin** or **Scan for HMFin** on your phone, or route files from HMArchive.
An agent can file and read documents directly without sending them to AI models.

## How statement validation works

HMFin automatically imports a statement when the following checks pass.

- HMFin recognises the account.
- The opening balance plus the transactions equals the closing balance.
- For consecutive or overlapping statements, the opening balance matches the previous record on that date.

After a gap, HMFin checks the statement’s own balances. A CSV without balances must continue
from a previous balance. **Papers** shows the account or sender and lists failed checks for review.

## Check other documents

- Invoices and contracts need a date and amount. Review invoices classified as incoming payments manually.
- Payslips need a date and net pay. You can check gross pay, taxes and social insurance and see the matching salary deposit after importing the statement.
- HMFin deletes unrelated files such as passports and school letters and skips them if uploaded again.
- Without a configured model, HMFin stores documents for manual entry.

## Review a failed import

1. Open **Papers**. Documents awaiting review appear first. The HMC tile shows the count.
2. Open the document. Its page shows the first page and the failed check; **Open the file**
   shows all of it.
3. Choose **Accept anyway** as it stands, edit and accept, **Read again** after the model or its
   settings changed, or **Discard**.
4. Press **Next**, right of the name, for the next document that needs a look, or the next older one.

While a document is waiting or being read, the page refreshes by itself; **Refresh** does it at once.
**Read by** on the page names the models that read it, in order, and why each earlier one was set
aside. A screenshot of an account's bookings that shows no balance waits for your look after one
reading.

## How a statement and its screenshots fit

- A statement replaces what screenshots of the account showed for its days: rows read twice or
  never booked go, the categories you set stay.
- A screenshot of days a statement covers adds nothing.
- Salary counts once, as the bank credit: a payslip adds nothing to the figures, Plan or a tax year.
- An invoice and a tax notice show the booking that paid them, once that statement is in. The
  reminder of a paid bill is done with it.
- PDF statements of Deutsche Bank and ING, and payslips of Siemens companies, are read by the app
  itself, without AI.

## Read your accounts

Accounts is the first section. On top are the account chips and what needs a look. Then come the
charts: balances, in and out, and out per budget group.

1. Press a chip to leave that account out of the charts; press again to bring it back. Each person
   keeps their own choice. At first only spending accounts are pressed.
2. Tap a chart, slide a finger along it or move the mouse over it. A line marks the day, month,
   quarter or year, and a box lists each value there. Tap elsewhere to close the box.
3. Click a bar, or tap it and then In or Out in the box, to see its bookings in Search. A group's
   row opens them too.

Balances: each statement's balances set the line; days no statement covers are dotted, and "No
statement" beside a balance says the same. In and out keeps one scale, the largest month there has
been, so a month's bars are the same height in every range. Over more than two years a pair of bars
is a quarter, over more than five a year. A refund counts as money in and does not lower its group.
Below the charts stands Watch.

## Check that no statement is missing

1. Open **Data completeness** in Tools.
2. Read the row of twelve months for each account: green where statements cover the whole month,
   red where a day is missing.
3. Swipe the row, or use ‹ and ›, for the year before or after.

A few days between two statements count as covered when the closing balance of one is exactly the
opening balance of the next. An administrator sets how many days are allowed and which accounts are
closed ([admin.md](admin.md)). A row under **Needs a look** opens what it is about: a document, a
loan, Invest, or a group's payments of the month.

## Compare the budget forecast with actual spending

Plan shows on top what comes in and goes out each month and what is left; quarterly and yearly
payments count with their share. Below are the recurring payments found in the history.
The next date is the next scheduled occurrence from today onward.

1. Change an amount or cadence, or switch a payment off. You edit the plan, never the transactions.
2. Open the options to show ended and paused payments, which are hidden at first, and to order the
   list by amount or next date.

A payment that stayed away while its account went on booking has ended and no longer counts; one
you edited stays until you switch it off.

## Add a loan

1. In Plan, add a loan (Tools has it too).
2. Enter its terms. They give the schedule, the balance at the fixed-rate end and a reminder six
   months before it.
3. Put special repayments on the loan's page.

## Find a payment or a paper

1. Press the round button at the bottom right.
2. Type words, in any order. Payments are found by name, purpose, reference or category; papers by
   sender, file name, kind or date.
3. Narrow payments with **Amount, in or out**: two sliders (at least, at most), whichever way the
   money went.
4. Open a payment. Its page shows the paper it paid.
5. To correct its category, change it there. That makes a rule for every later payment to the
   same counterparty and leads back to the list as it was.

A bar tapped on Accounts opens Search with what the bar stands for: its months, in or out, the
budget group and the accounts counted. Each is a chip above the list with its own ×; the list then
says how many bookings it holds and their sum. What counts as in, out and a group is in
[reference.md](reference.md).

## Work with investments

1. Send broker documents: trade confirmations, dividend notices, depot statements. They are read
   into trades and holdings.
2. Press **Fetch exchange prices** to get the last Xetra or Frankfurt trade now. It also runs a few
   times a day. Type a price for anything not traded there.
3. Open Invest. On top are the chips and what each account is worth over that time. A chip leaves
   its account out of the whole page; at first all are pressed. Depot values use the latest prices
   on record at each month-end and at the end of the range. With no newer price, a value can stay
   flat until an updated price becomes available.
4. Then read the shares held and those not yours yet. The rest is in folds: **Shares** with value,
   cost and exchange prices, each depot statement with its start, in, out and end, the figures per
   year, and the trades.

Figures per year are average cost, realised gains, dividends, interest and tax withheld, and the
value at the latest price. A depot statement the trades do not explain needs a look. The accounts
set as investment are depots, savings and company pensions alike.

## Add an employee share plan

Send the plan's statements. Purchases, dividends and holdings are read as for any depot.
**Depot statements** shows what was held at the start, what came in and went out, and the end.
**Not yours yet** lists shares the plan has promised and when they become yours; no total counts
them. Send the statements of the other years, and the sale papers, to fill the history.

## Fix a share without an ISIN

A share needs no ISIN to be stored. When its paper prints none, HMFin guesses it and Needs a look
links to HMC → Apps → HMFin → **Shares and ISINs**. Confirm the guess, or enter the ISIN. Both the
ISIN and the name can be changed there later. Exchange prices are fetched once the ISIN is set.

## Prepare a tax year

1. In Papers, open the options and choose **For a tax year**.
2. Read one section per form of the German return. Each line links to its document.
3. Press **Details** to see how a figure is made.
4. Download the year as CSV or print it as PDF.

An invoice and its payment are one line. Household services and childcare are derived with their
caps; the capital income form adds the depots' year. Untagged payments that may belong are offered
once a year. A payslip cannot be put into a section; the yearly income-tax certificate is the
source for wages. Nothing is sent to the tax office.

## Read the Watch list

When HMC routes a news topic of the kind `regulation` to HMFin, Accounts lists it under **Watch**:
headline, a short summary and the links to the sources, newest first. A text a model wrote says so.
A later digest of the same topic replaces the note; the articles stay with their publishers.
Nothing is read from it into the budget, and it is no document: it needs no accepting.

## Use it without a connection

The HMC app can keep the months, bookings, documents with their originals, and Watch on the phone.
Without a connection you can still read them, change a booking's category, delete a document or a
note, and add a document. The changes are sent when the connection returns.

## See it on the home screen

The HMC widget shows what this month has cost so far, with the last twelve months behind it, and
the same figure against the plan. On a lock screen the amounts are hidden, and no TV or other
shared screen gets them.
