# HMFin

**Plan your household budget and prepare tax figures for Germany.**

Import bank statements, invoices, payslips and contracts into a searchable record.
HMFin checks statement balances and flags discrepancies in **Papers** for review.
Recurring payments help you forecast how much you’ll have left at the end of the month.

![The Accounts screen: balances, money in and out, and spending per group over twelve months](docs/images/main.png)

## Review your finances

- Compare planned and actual spending by category. Search for a payment and correct its category for future imports.
- Import PDFs, scans and bank exports in CAMT.053, MT940 or CSV format. HMFin checks for overlapping transactions.
- Track invoice deadlines, contract cancellation dates and mortgage balances at the end of a fixed term.
- Review holdings, gains, dividends and tax withheld by year.
- Trace each tax figure to its original document and print a PDF for the year. You file the return yourself.

## Install

In the [HMC](https://github.com/labmk/HMC) **App Store**, select **HMFin** and press **Install**.
Configure document processing under **Models**. Without a model, you can store documents and enter their details manually.

## Limits

- Categories and tax tags follow German conventions.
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
