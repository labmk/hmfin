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
