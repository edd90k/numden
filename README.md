# NumDen

**Sole traders book.** A lightweight, local bookkeeping app for UK sole traders,
packaged as a Flatpak desktop app.

Everything is stored in SQLite and files on your own computer — no account,
cloud service, telemetry or subscription.

> **UK focus & responsibility notice:** NumDen is mainly designed for UK sole
> traders. Orders, imports, totals and tax estimates are provided for guidance
> only — you are responsible for checking all figures and calculations (and
> getting professional advice where needed) before submitting anything to a
> tax authority. This is not tax or accounting advice.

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
- **Tax estimate & markets** — UK sole-trader estimate by default (6 April–5
  April, loss carry-forward, income tax bands and Class 4 NIC); a custom
  flat-rate calculator with optional annual allowance; or profit & loss only
  for Generic, United States, Canada, European Union, Australia and New
  Zealand. All estimates are guidance only — check them yourself.
- **Tax pack** — export a ZIP containing a summary PDF, Excel workbook and
  copies of the period's invoices and receipts.
- **Updates** — checks the GitHub releases API on startup and at most once a
  day, with a Settings box to check manually and to turn automatic checks /
  reminders on or off; when a newer version is available it offers an update
  pop-up and can download, SHA-256 verify and install the Flatpak update from
  inside the app.
- **Backups & restore** — manual and monthly-reminder backups, automatic safety
  backups, archive download/restore and selective data reset.
- **Themes, fonts & currency** — six themes, six bundled open-source fonts
  (Inter, Roboto, Open Sans, Lato, Montserrat, Poppins), custom currency
  symbol and first-run setup.

### Screenshots

More sample screens (all with demo data):

- [Search & Ledger](docs/screenshots/ledger.png)
- [Backups & restore](docs/screenshots/backups.png)
- [CSV import](docs/screenshots/csv-import.png)
- [Add a payout](docs/screenshots/payout-form.png)
- [Update dialog](docs/screenshots/update-dialog.png)
- [Update settings](docs/screenshots/updates.png)

## Install

1. Download **NumDen-0.2.6-x86_64.flatpak** (version in the filename) from the
   [latest GitHub release](https://github.com/edd90k/numden/releases/latest).
2. Install it:

   ```bash
   flatpak install --user --reinstall --bundle NumDen-0.2.6-x86_64.flatpak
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

## Markets & tax estimates

Choose a **Market / tax profile** during first-run setup or in **Settings →
Market & tax estimate**:

- **United Kingdom (default)** — the existing UK sole-trader estimate using
  UK tax years (6 April–5 April), carried-forward losses, UK income tax bands
  and Class 4 NIC.
- **Custom tax rate estimate** — your own flat percentage rate, optional
  annual tax-free allowance and custom label. Uses the calendar year and
  carried-forward losses.
- **Profit & loss only** — Generic, United States, Canada, European Union,
  Australia (1 July–30 June) and New Zealand (1 April–31 March). NumDen
  calculates turnover, expenses and profit/loss, but no tax.

All figures, imports, totals and tax calculations are estimates and your
responsibility to verify. Always check with an accountant or the relevant tax
authority before submitting anything. NumDen is mainly focused on UK users.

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

Output: `dist/NumDen-<version>-x86_64.flatpak` (version read from `version.py`).

Requirements: Linux x86_64 with `flatpak`, the
`org.gnome.Platform//50` runtime, Python 3 with pip and access to PyPI.
An equivalent `flatpak-builder` manifest is available at
`flatpak/com.edd90k.NumDen.yml`.

### Automated releases

Pushing a version tag such as `v0.2.6` runs
[`.github/workflows/release.yml`](.github/workflows/release.yml):

1. run the test suite;
2. build `dist/NumDen-<version>-x86_64.flatpak` on Ubuntu with the GNOME 50 runtime;
3. verify every root Python module is packaged and smoke-test the assembled
   app's `/healthz` endpoint;
4. verify the bundle by installing it and generate its SHA-256 checksum;
5. publish a GitHub Release with generated notes and attach the versioned
   `NumDen-<version>-x86_64.flatpak` and `.sha256` as release assets.

The build script and workflow fail if any root Python module is missing from
the assembled Flatpak, and the workflow starts the assembled app and checks
`/healthz` before publishing a release.

The workflow also uploads the bundle and checksum as a workflow artifact.
Release binaries are kept on GitHub Releases, not committed to git.

## Automatic updates

On startup (and no more than once every 24 hours), NumDen checks the latest
release from `https://api.github.com/repos/edd90k/numden/releases/latest`.
No personal or ledger data is sent. When a newer version is available, a
pop-up shows the new version and release notes with **Update now**, **View
release** and **Later** actions.

**Update now** downloads the versioned Flatpak asset, verifies its SHA-256
checksum against the release `.sha256` asset, and installs it for the current
user with `flatpak-spawn --host flatpak install --user --reinstall --bundle`.
Restart NumDen to use the new version. If installation fails, the downloaded
bundle is kept under `updates/` in the NumDen data folder with a fallback
install command.

**Settings → Updates** shows the installed version, last check time and latest
release, with:

- **Check for updates automatically** — disable this to stop the startup/daily
  checks and pop-up reminders; manual checks remain available.
- **Check for updates now** — runs an immediate check against GitHub and shows
  the result or the update prompt.

The update checker can also be disabled globally with
`DISABLE_UPDATE_CHECK=1`. `v0.2.0` introduced the in-app updater; modern
releases install future updates from inside the app.

## Tests

The suite uses synthetic/dummy data in temporary folders and does not touch
`./data`:

```bash
python3 -m unittest discover -s tests -v
```

All 100 tests should pass. They cover setup, totals, periods, font selection,
Flatpak module packaging and build validation, UK tax-year boundaries, tax
estimates, loss carry-forward, market profiles, custom tax calculations,
profit & loss-only markets, disclaimers, update checking/caching/checksum/
install flow, auto-update toggle and manual update checks, attachments, notes,
settings, themes, backups/restores, CSV import and reconciliation, platform
turnover totals, outstanding balances, Etsy duty exclusions, Shopify financial
exports, manual payouts, data reset, CSRF protection and launcher helpers.

The independent calculation audit and AI handover are in
[`docs/ai-handover/`](docs/ai-handover/). Future contributors should read
`MASTER_CONTEXT.md` and `CALCULATIONS_REFERENCE.md` before changing any
totals, tax, CSV import, backup, or export logic.

## Versioning

`version.py` is the single source of truth for the app version (currently
`0.2.6`). It appears in **Settings → About NumDen**, the footer, the Flatpak
subject, the Flatpak filename and AppStream metainfo. Releases are tagged
`vX.Y.Z`.

## Project layout

```text
numden/
├── app.py                  Flask app: routes, validation, totals, uploads
├── backup.py               backups, restore helpers and reminder logic
├── csv_import.py           Shopify/Etsy/NumDen CSV parsing and duplicate checks
├── tax_export.py           tax pack PDF, Excel workbook, invoices and ZIP
├── desktop_launcher.py     local server + native-window launcher
├── version.py              app version
├── updater.py              GitHub release checker + in-app Flatpak updater
├── build-flatpak.sh        build dist/NumDen-<version>-x86_64.flatpak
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
- NumDen is mainly designed for UK sole traders. Other markets are profit &
  loss only unless you choose the custom rate calculator.
- Orders, imports, totals and tax figures are estimates only. You are
  responsible for checking every value and calculation before submitting
  anything to a tax authority. This is not tax or accounting advice.

## Developer & license

Developed by **edd90k** — <https://github.com/edd90k>.

Licensed under the **Apache License 2.0**; see [`LICENSE`](LICENSE) and
[`NOTICE`](NOTICE). Bundled fonts and runtime dependencies are credited in
[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
