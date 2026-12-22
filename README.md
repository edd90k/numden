# NumDen

**Sole traders book.** A lightweight, local bookkeeping app for UK sole traders,
packaged as a Flatpak desktop app.

Everything is stored in SQLite and files on your own computer — no account,
cloud service, telemetry or subscription.

[![Latest release](https://img.shields.io/github/v/release/edd90k/numden?style=flat-square&cacheSeconds=300)](https://github.com/edd90k/numden/releases/latest)
[![License](https://img.shields.io/badge/license-Apache--2.0-orange?style=flat-square)](LICENSE)
[![Release workflow](https://img.shields.io/github/actions/workflow/status/edd90k/numden/release.yml?style=flat-square&label=flatpak)](https://github.com/edd90k/numden/actions/workflows/release.yml)

![NumDen dashboard with sample data](docs/screenshots/dashboard.png)

## Features

- **Orders** — customer/reference, platform, total, postage cost, platform
  fees, notes, receipt attachments, statuses, refunds, copying and duplicate
  checks.
- **Expenses** — materials, equipment, packaging, platform + shipping,
  marketing and other costs, editable categories, vendors, notes and invoice
  attachments.
- **Dashboard & Ledger** — turnover, expenses, left over and payment summary;
  search and filter everything, with CSV export and custom date ranges.
- **Payments & payouts** — import Shopify/Etsy payment and payout rows, or
  record money received in your bank with **+ Add payout**. Only bank payouts
  count as received cash.
- **CSV import** — multi-file Shopify/Etsy orders, payments, deposits,
  statements, financial exports, historical shipping costs and NumDen exports,
  with preview, duplicate handling and safety backups.
- **UK tax estimate** — 6 April–5 April tax years, loss carry-forward, income
  tax bands and Class 4 NIC.
- **Tax pack** — export a ZIP containing a summary PDF, Excel workbook and
  copies of the period's invoices and receipts.
- **Backups & restore** — manual and monthly-reminder backups, automatic safety
  backups, archive download/restore and selective data reset.
- **Themes & currency** — six themes, custom currency symbol and first-run
  setup.

### Screenshots

More sample screens (all with demo data):

- [Search & Ledger](docs/screenshots/ledger.png)
- [Backups & restore](docs/screenshots/backups.png)
- [CSV import](docs/screenshots/csv-import.png)
- [Add a payout](docs/screenshots/payout-form.png)

## Install

1. Download **NumDen-x86_64.flatpak** from the
   [latest GitHub release](https://github.com/edd90k/numden/releases/latest).
2. Install it:

   ```bash
   flatpak install --user --reinstall --bundle NumDen-x86_64.flatpak
   ```

3. Launch **NumDen** from your app list, or run:

   ```bash
   flatpak run com.edd90k.NumDen
   ```

NumDen targets x86_64 Linux with Flatpak and the `org.gnome.Platform//50`
runtime. Each release includes the Flatpak bundle and a SHA-256 checksum.

To uninstall:

```bash
flatpak uninstall --user com.edd90k.NumDen
```

### First run

Enter your store name, choose a currency symbol, pick your base income tax
rate and select a theme. All settings can be changed later.

## Data & backups

In the Flatpak app, your data lives at:

```text
~/.var/app/com.edd90k.NumDen/data/numden/
├── ledger.db
├── uploads/
├── backups/
├── exports/
└── secret_key
```

- **Take backup** in Settings creates a `.tar.gz` containing a consistent
  database copy, uploads and a manifest.
- A monthly reminder appears when the latest backup is 30 days old; an
  automatic safety backup is made on launch when data is present and the
  latest backup is over 24 hours old.
- Backups can be restored from `.tar.gz`, `.tgz` or `.zip` files or from the
  saved archive list. A safety backup is created first.
- **Reset data** clears selected records while keeping settings, categories,
  exports and backups.
- Backups stay on your computer — copy them to another drive or cloud folder
  occasionally.

## CSV import & turnover

Bring in data from **Settings → CSV import** (or the dashboard/Ledger import
buttons). CSV import never replaces a full backup, previews every row and
saves an automatic backup before applying changes.

- **Turnover matches platform reports.** Shopify uses order Total (including
  shipping, taxes and duties) minus any positive Outstanding Balance and
  refunds. Etsy uses Order Value − Discount + Shipping, excluding buyer-paid
  duties, fees and taxes remitted by Etsy.
- Re-importing Shopify or Etsy orders CSVs updates changed existing orders in
  place — no duplicates and shipping costs, fees, notes and attachments are
  preserved. Shopify financial exports can also refresh matched order totals
  from Shopify's per-order `total_sales`.
- **Order payments** are platform sales activity held in the platform account;
  **Payout to bank** / deposits are the only cash received. Payouts are not
  added on top of order turnover.
- **Other platform fees** is a calculated expense line: uncovered fees from
  payment/payout rows (or manual payouts) not already counted on orders, added
  once to Expenses.
- Imported payment formats include Shopify transactions/payouts, Etsy monthly
  statements, Payments Sales, Deposits and Sold Orders, plus historical
  shipping-cost sheets.
- Use **+ Add payout** on the dashboard or Ledger to record a bank payout
  manually, with optional fee deducted and status.

## Run from source

Requirements: Python 3.10+ and pip.

```bash
git clone https://github.com/edd90k/numden.git
cd numden
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python desktop_launcher.py --server-only --port 8787 --data-dir ./data
```

Open <http://127.0.0.1:8787/>. The server binds only to `127.0.0.1`. For the
native desktop window instead of `--server-only`, install
`pywebview==6.2.1` and the GTK3/WebKitGTK libraries for your distribution.

## Build the Flatpak

The canonical build script assembles the app and runs Flatpak's
`build-finish`, `build-export` and `build-bundle` commands directly:

```bash
./build-flatpak.sh
```

Output: `dist/NumDen-x86_64.flatpak` (version read from `version.py`).

Requirements: Linux x86_64 with `flatpak`, the
`org.gnome.Platform//50` runtime, Python 3 with pip and access to PyPI.
An equivalent `flatpak-builder` manifest is available at
`flatpak/com.edd90k.NumDen.yml`.

### Automated releases

Pushing a version tag such as `v0.1.5` runs
[`.github/workflows/release.yml`](.github/workflows/release.yml):

1. run the test suite;
2. build `dist/NumDen-x86_64.flatpak` on Ubuntu with the GNOME 50 runtime;
3. verify the bundle by installing it and generate its SHA-256 checksum;
4. publish a GitHub Release with generated notes and attach
   `NumDen-x86_64.flatpak` and `NumDen-x86_64.flatpak.sha256` as release assets.

The workflow also uploads the bundle and checksum as a workflow artifact.
Release binaries are kept on GitHub Releases, not committed to git.

## Tests

The suite uses synthetic/dummy data in temporary folders and does not touch
`./data`:

```bash
python3 -m unittest discover -s tests -v
```

All 58 tests should pass. They cover setup, totals, periods, UK tax-year
boundaries, tax estimates, loss carry-forward, attachments, notes, settings,
themes, backups/restores, CSV import and reconciliation, platform turnover
totals, outstanding balances, Etsy duty exclusions, Shopify financial exports,
manual payouts, data reset, CSRF protection and launcher helpers.

## Versioning

`version.py` is the single source of truth for the app version (currently
`0.1.5`). It appears in **Settings → About NumDen**, the footer, the Flatpak
subject and AppStream metainfo. Releases are tagged `vX.Y.Z`.

## Project layout

```text
numden/
├── app.py                  Flask app: routes, validation, totals, uploads
├── backup.py               backups, restore helpers and reminder logic
├── csv_import.py           Shopify/Etsy/NumDen CSV parsing and duplicate checks
├── tax_export.py           tax pack PDF, Excel workbook, invoices and ZIP
├── desktop_launcher.py     local server + native-window launcher
├── version.py              app version
├── build-flatpak.sh        build dist/NumDen-x86_64.flatpak
├── .github/workflows/      release workflow
├── flatpak/                desktop entry, metainfo, icon and Flatpak manifest
├── templates/              Jinja templates
├── static/                 CSS, JS, bundled fonts, favicon
├── tests/                  tests (dummy data only)
├── docs/screenshots/       sample screenshots (demo data)
├── LICENSE                 Apache License 2.0
└── NOTICE                  attribution notice
```

## Scope

- Local, single-user app bound to `127.0.0.1` with no login; do not expose it
  directly to the internet.
- No live Shopify/Etsy API sync — use CSV import or manual payout entry.
- Tax figures are estimates, not tax advice. Check with HMRC or an accountant
  before filing.

## Developer & license

Developed by **edd90k** — <https://github.com/edd90k>.

Licensed under the **Apache License 2.0**; see [`LICENSE`](LICENSE) and
[`NOTICE`](NOTICE). Bundled fonts and runtime dependencies are credited in
[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
