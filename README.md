# ShopTracker-MonthEnd

Month-end check of the Chase card against Amazon's payment history and ShopTracker.
Runs on the household server next to PostgreSQL; FastAPI under uvicorn.

ShopTracker is a git submodule at `shoptracker/`. Its Qt-free modules (`database`,
`export_writer`, `cc_matcher`) are imported from there, never copied, so both apps
share one schema. Update it with `git submodule update --remote shoptracker`, run the
tests, and commit the new pin.

No financial data belongs in this repository. Screenshots, parsed JSON and card exports
live under `data/` (gitignored) or `MONTHEND_DATA_DIR`, one folder per statement month:
`2026-11/amazon/<account>/piece-NN.png` (with its parsed `.json`) and `2026-11/chase/`.

## Setup

    git clone --recurse-submodules https://github.com/MarkHargrove/ShopTracker-MonthEnd.git
    cd ShopTracker-MonthEnd
    python3 -m venv .venv
    .venv/bin/pip install -r requirements-dev.txt
    cp .env.example .env      # then fill in DATABASE_URL, ANTHROPIC_API_KEY, ...

## Status

Built so far: screenshot parser (`monthend/amazon_parse.py`), stitcher
(`monthend/stitch.py`) and capture storage/commit (`monthend/capture.py`), with a CLI
to try them on real screenshots before the web pages exist:

    .venv/bin/python -m monthend.cli add  --period 2026-11 --account NAME shot1.png shot2.png
    .venv/bin/python -m monthend.cli show --period 2026-11 --account NAME
    .venv/bin/python -m monthend.cli commit --period 2026-11 --account NAME [--replace]

Each screenshot is sent to Claude once; the result is cached as JSON beside the image.

## Web app

    .venv/bin/uvicorn monthend.web:app --host 0.0.0.0 --port 8020     # quick test, plain http

Login is off unless `MONTHEND_PASSWORD_HASH` is set (from
`python -m monthend.cli hash-password`). Set `MONTHEND_SECRET_KEY` either way; it signs
the session cookie. For the always-on service with TLS, see
`deploy/shoptracker-monthend.service`; it serves https://shopapps.elms.local:8020.

Pages: **Amazon screenshots**, **Chase statement** (upload the .xlsx as downloaded)
and **Compare**, which ties Chase to the wallet captures (amount + date) and the wallet
to ShopTracker (order number), then lists what needs attention, timing items and what
was set aside. Items can be marked handled; marks carry across months (table
`monthend_handled`, created by this app). Also **Amazon screenshots**: pick the account and month, paste each
screenshot with Ctrl+V (top of the Transactions page first), review the joins and the
rows, then save. Saving over an existing capture for the same dates asks to replace it.

## Tests

    .venv/bin/pytest

Database tests run only when `TEST_DATABASE_URL` points at a scratch database (they
truncate the charge tables). Never point it at the real `shoptracker` database.
