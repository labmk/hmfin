# HMFin

Household budget planning and tax assist, Germany first. Statements, invoices and contracts go in
through HMC; HMFin reads them, keeps one searchable record of money in and out, plans the month by
itself and reminds you before something falls due.

It is for a household that runs HMC. Payments need no manual sorting: a statement whose balances add up accepts itself, recurring payments are found from the history, and
only a failed check asks for a look.

![The Accounts screen: balances, money in and out, and spending per group over twelve months](docs/images/main.png)

## What you get

- **The month at a glance**: in, out, left, the projected end, planned against actual per group,
  and what falls due in the next two weeks.
- **Statements without typing**: PDFs, scans and bank exports (CAMT.053, MT940, CSV) are read and
  checked against their balances; overlapping statements are stored once.
- **A plan that builds itself**: rent, salary, childcare and insurance detected and projected.
- **Reminders**: invoice due dates, a contract's last day to cancel, a fixed-rate mortgage's end.
- **Loans**: a mortgage's schedule and its balance at the fixed-rate end.
- **Portfolio**: holdings, gains, dividends and tax withheld per year, valued at exchange prices.
- **Tax return figures**: one section per form, each line linked to its document, printable as
  the year's PDF. Nothing is sent to the tax office.
- **Accounts**: balances, cash flow and spending per group over time.
- **Investments**: what depots and savings are worth, and what went in and out.
- **Search** finds any payment; correcting a category there teaches it for later rows.
- English, German and Russian.

## Install

HMFin runs under [HMC](https://github.com/labmk/HMC), a control panel for a small home server that
installs, updates and backs up apps like this one. In HMC open the **App Store**, choose HMFin and
press **Install**. Then choose models for its purposes in HMC's Models section; without one,
documents are stored and read by hand.

## Limits

- Germany first: categories and tax tags are German.
- No live bank connection: statements come as files.
- Nothing is sent to the tax office.
- It runs only under HMC.

## Documentation

- [Using it](docs/user.md)
- [Administering it](docs/admin.md)
- [Words and rules](docs/reference.md)
- [How it is built](docs/architecture.md)
- [Running it](docs/operations.md)
- [Development](docs/development.md)
- [Changes](CHANGELOG.md)
- [Security](SECURITY.md) and [Contributing](CONTRIBUTING.md)

Licence: MIT, see `LICENSE`. Others' work: [third-party notices](THIRD-PARTY.md).

Made with AI, directed by a human: [AI declaration](AI-DECLARATION.md).
