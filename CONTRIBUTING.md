# Contributing

Thank you for helping. Setup, tests and CI are in [docs/development.md](docs/development.md).

## What you can do

- **Use it**: run, change, share and sell it under the [MIT licence](LICENSE). Keep the licence text with it.
- **Report a problem or ask for a feature**: open an issue. Remove names, addresses and keys from logs first.
- **Send a change**: fork the repository and open a pull request. For a larger change open an issue first.
- **Report a security problem**: privately, as [SECURITY.md](SECURITY.md) describes, never in an issue.

Only the maintainers merge. The checks of a first pull request start after a maintainer allows them; a pull
request is merged when they are green and the change fits the project, or closed with the reason. What you
send is published under the same licence.

## Run the tests

    pip install -r requirements.txt -r requirements-dev.txt
    python3 -m pytest -q

## Rules for a change

- Move `VERSION` by one position (`x.yy.z`: technology, feature, fix; the middle always two digits)
  and reset the ones after it.
- Add one line to `CHANGELOG.md`, in plain words.
- Use invented data only. Never a real statement, name, address or account number, in a test, a
  fixture, a screenshot or an issue.
- Keep the user guide in `docs/user.md` and the About help (`web.help_html`) in step.

## Translations

One JSON file per language in `hmfin/i18n/`; `en.json` is the key list. A missing key falls back to
English. `tests/test_i18n.py` refuses a missing key, an invented key or a dropped placeholder.
