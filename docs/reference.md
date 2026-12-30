# HMFin reference

Words and rules of the app, for looking up. The steps are in [user.md](user.md) and
[admin.md](admin.md).

## Words

| Word | Meaning |
|---|---|
| Document | A file you sent: a statement, an invoice, a contract, a payslip, a broker paper |
| Reading | What the app or a model took from a document: rows, dates, amounts |
| Automatic import | HMFin validates the document without requiring manual review |
| Needs a look | A reading failed a check, or something is far over plan; it stands on top of Papers |
| Statement | A bank's list of one account's bookings, with an opening and a closing balance |
| Booking | One payment on an account |
| Group | A budget group: one or more categories counted together |
| Chip | A pressed or unpressed button that counts an account in or leaves it out |
| Read by | The models, or the agent, that read a document, in order |
| Watch | News notes HMC routes to the app |

## Automatic import criteria

- A statement: its account is known, its rows add up to the closing balance and, where it meets or
  overlaps the previous statement, its opening balance follows it.
- An invoice or contract: it has a date and an amount.
- A payslip: it has a date and its net pay.
- An invoice read as money coming in always waits for a person.

## When HMFin retries extraction

A reading whose numbers cannot be right (the rows do not add up to the closing balance, the IBAN is
misread, a date or an amount is missing) is read again by the next model HMC has for the purpose.
No one is asked. It stops when the reading checks out or no model is left.

## Budget groups

- A group holds one or more categories.
- Mortgage, Taxes and fees, and Work are groups of their own.
- Education, Donations, transfers between own accounts, Other and bookings without a category are in
  Everything else.

## What counts as money in and out

- In and out show what your own money did, so nothing on a loan's account counts there.
- What a loan paid for you, a developer's bill for instance, counts as you repay it: each
  instalment and special repayment, interest included, is Mortgage.
- The loan's balance and its bookings still show, and Search finds them.
- A refund counts as money in and does not lower its group.

## When Needs a look names a group

It names a group that spends well past its plan this month. It never names Everything else, nor a
group whose recurring payments are less than half of what it costs in an average month.

## How accounts are named

Chips, legends and lists call an account alike, by one rule:

1. Its bank in one word and the last four digits of its IBAN, or of its depot or card number:
   ING 1234. Deutsche Bank is DE.
2. Two that end alike also show the digit they differ in: VR 1…0123.
3. Without a number, as a company pension: the plan's abbreviation and the holder's first name,
   BSAV Anna. A plan without an abbreviation goes by its bank or company.

A short name set by an administrator replaces the rule ([admin.md](admin.md)).

## What an account is for, when nobody set it

HMFin guesses, in this order:

1. A loan or mortgage is credit.
2. A depot, or an account named like savings (Extra, Tagesgeld, Spar), is an investment.
3. A bank account paying out at least twice a month on average is spending.
4. One that takes in more than it pays out is an investment.
5. The rest is spending.

## Time ranges

| Choice | Months shown |
|---|---|
| This month, Last month | One month |
| Last 3, 6 or 12 months | That many, ending now (12 at first) |
| This year, Last year | A calendar year |
| Last 3, 5 or 10 years | That many years |
| From and To | Your two days; the range stays put |

Over more than two years a pair of bars is a quarter, over more than five a year.

## Files accepted

A PDF, JPEG or PNG up to 50 MB; a bank's export (CAMT.053, MT940, CSV); plain text. PDF statements
of Deutsche Bank and ING, and payslips of Siemens companies, are read without AI.

## Languages

English, German and Russian.
