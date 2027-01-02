# Administering HMFin

These tasks are for the person who administers the app. All of them are done in HMC, under
**Apps › HMFin**, not in HMFin itself. Settings are pulled by the app within moments and held in
memory only. Until the first copy arrives every value is its default.

## Choose the models that read documents

1. In HMC's Models section, leave each purpose HMFin uses on **Automatic**, the cheapest model that passed a
   test on bank, card and depot statements, or choose a model. One purpose reads PDFs that
   have a text layer; the other reads scans and pictures.
2. To choose one, use a local model, or OpenAI, Claude or Gemini with the household's key for that provider.

Without a model, documents are stored and their readings are filled in by hand. When a reading
fails its checks, the next model HMC has for the purpose reads it, until it checks out or there is
none left.

## Let an agent read a large import

1. Open **Apps › HMFin › App settings** and set **Who reads new documents** to the agent. Do this
   before uploading.
2. Upload the documents. They wait; the bar under the toolbar says so. **Read by** on each
   document then names the reader as `agent/<model>`.
3. Connect an agent to HMC's MCP server and ask it to read what waits in this app (steps and the
   token are in [operations.md](operations.md)).
4. Set the setting back when the list is empty. Whatever still waits then goes to the AI models.

## Name an account

Accounts are named by one rule ([reference.md](reference.md)). To call one differently:

1. Open **Apps › HMFin › Accounts**.
2. Write its **short name** and save. It holds for everyone.

A short name has at most 24 characters and must differ from the other accounts' names. Save it empty
to return to the rule.

## Say what an account is for

1. Open **Apps › HMFin › Accounts**. It lists every account with its bank, owner, IBAN and bookings.
2. Under **What it is for**, choose spending, credit or investment.

Until someone sets it, HMFin guesses; the guess rules are in [reference.md](reference.md).
**Remove** is offered for an account that holds no booking and no document, the trace of a
misread.

## Close an account

1. Open **Apps › HMFin › Accounts**.
2. Write the day in **Closed on**.

No statement is expected after that day. The line under the account's title counts the months
missing.

## Allow a gap between statements

Open **Apps › HMFin › Permitted gap between statements** and set the days. It is 5 at first; 0 to 31 is allowed, and 0 permits none. A
gap counts as covered only when the closing balance of one statement is exactly the opening balance
of the next; a difference in the balance never is.

## Confirm a share's ISIN

1. Open **Apps › HMFin › Shares and ISINs**.
2. Confirm HMFin's guess, or enter the ISIN. You can also rename the share.

Exchange prices are fetched once the ISIN is set.

## Choose the reminder window

Open **Apps › HMFin › Remind before (days)** and set how many days before a due date or a
contract's last day to cancel it counts as waiting. It is 14 at first; 1 to 90 is allowed.

## Choose the tax country

Open **Apps › HMFin › Tax country**. It decides whose categories and tax tags the model proposes.
Germany is the only country shipped.
