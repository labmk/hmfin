# Security policy

## Report a vulnerability

Use GitHub's private **Report a vulnerability** form on the repository's Security tab. Do not
open a public issue for a vulnerability.

## Which version gets fixes

The newest release. Update to it before reporting.

## What HMFin protects

HMFin holds a household's statements, payslips, invoices and tax papers, so the data is sensitive.

- Every route checks HMC's sign-in token itself, locally, and the app refuses to start without the
  keys to do so. A token without an entry for HMFin gets 403, no token gets 401.
- HMC's own token alone reaches backup and events. A person's token never does.
- No bank credential or consent token is ever stored: there is no live bank connection.
- Money figures are never exposed to Prometheus or Grafana.
- A price request never names a holding. Exchange prices come from a whole venue's day file.
- Forms refuse a cross-site post, and pages use no inline script or style.
- Real statements are never in tests or in the repository.

## What is accepted

- Everyone HMC enables for HMFin sees the same records. There is no per-person privacy inside the
  household.
- Documents are sent to the AI model HMC chooses for a purpose. With a cloud model, the text or
  picture of a document leaves the server. Choose a local model to avoid it.
- HMC's account page, sign-in and passwords are HMC's, not HMFin's.
- Nothing recalls a copy already taken, such as a downloaded CSV or PDF.
