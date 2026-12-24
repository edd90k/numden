# NumDen AI Handover — Master Context

**Last updated:** 2026-12-24 (after release `0.2.6`)  
**Initial audit base:** `f3f598b` (`v0.2.4` tree labelled `0.2.5` during audit)  
**Primary language:** Python 3.12  
**Primary UI:** Flask + Jinja2 + vanilla JavaScript  
**Packaging:** Flatpak (`org.gnome.Platform//50`)

This document is the entry point for future AI developers working on NumDen.
Read it before touching `app.py`, `csv_import.py`, `tax_export.py`, or any
calculation. The project is small enough to read end to end, but its business
logic is dense and several defects are intentional-but-known. Do not “clean up”
calculation code without first reading `CALCULATIONS_REFERENCE.md` and
`KNOWN_ISSUES.md`.

---

## 1. Application purpose

NumDen is a local, single-user bookkeeping application for small online
sellers, primarily UK sole traders. It provides:

- Order and expense tracking.
- Refund and cancellation handling.
- Recurring expenses.
- Payment and payout tracking for Shopify and Etsy.
- UK sole-trader tax estimates.
- Custom flat-rate tax estimates.
- CSV import for Shopify/Etsy exports.
- PDF/XLSX/ZIP tax packs.
- Local backup/restore.
- A built-in GitHub update checker and Flatpak installer.

It is explicitly a **personal finance estimate tool**, not an accounting system.
Every user-visible tax figure is labelled as an estimate.

---

## 2. Technology stack

| Layer | Technology |
|---|---|
| Backend | Python 3.12, Flask 3.1 |
| Database | SQLite (`ledger.db`) |
| Frontend | Jinja2 templates, vanilla JavaScript (`static/app.js`) |
| Styling | Hand-written CSS (`static/style.css`) |
| PDF/XLSX | Standard library + custom XML writer in `tax_export.py` |
| Packaging | Flatpak, GNOME 50 runtime |
| Desktop wrapper | `desktop_launcher.py` + Gunicorn |
| Updater | GitHub REST API + `flatpak-spawn --host flatpak install` |
| Tests | Python `unittest` |

No ORM is used. SQL is written directly and executed through `sqlite3`.

---

## 3. Important directories and files

```text
numden/
├── app.py                  # Flask app, routes, schema, validation, totals, tax
├── csv_import.py           # Shopify/Etsy/NumDen CSV parsing and dedupe
├── tax_export.py           # PDF, XLSX, ZIP tax pack generation
├── backup.py               # Backup creation, retention, scheduling
├── updater.py              # GitHub release checking and Flatpak install
├── desktop_launcher.py     # Desktop server launcher and port locking
├── version.py              # Single source of truth for version
├── wsgi.py                 # WSGI entry point
├── static/
│   ├── app.js              # Client-side interactions
│   └── style.css           # Complete UI stylesheet
├── templates/              # Jinja templates for every page
├── tests/
│   ├── test_app.py         # Main application tests
│   ├── test_updater.py     # Updater tests
│   ├── test_launcher.py    # Launcher/packaging tests
│   ├── test_audit_calculations.py
│   ├── test_audit_fixes.py
│   └── test_audit_remaining_fixes.py
├── flatpak/                # Desktop entry, metainfo, icon, manifest
├── docs/ai-handover/       # This handover
└── dist/                   # Built Flatpak bundles
```

`app.py` is very large (about 5,900 lines). It contains both routing and
business logic. Future maintainers should not split it casually; several
functions are used by both HTTP routes and internal calculations.

---

## 4. Database schema

The live database is `<data-dir>/ledger.db`.

| Table | Purpose |
|---|---|
| `settings` | Key/value application settings |
| `orders` | One row per sale |
| `expenses` | One row per expense |
| `recurring_expenses` | Templates for monthly costs |
| `payments` | Imported or manually entered payment/payout rows |
| `expense_categories` | User-editable category metadata |
| `attachments` | Uploaded files linked to orders/expenses |
| `notes` | Dashboard notes |

All monetary columns are integer cents, e.g. `total_cents`, `fee_cents`.
No currency conversion is performed.

Important columns:

- `orders.total_cents` — platform-reported seller turnover after exclusions.
- `orders.gross_total_cents` — original gross customer total.
- `orders.refund_cents` — refunded amount.
- `payments.fee_cents` — signed fee; negative means a cost.
- `payments.net_cents` — signed net amount.
- `recurring_expenses.day_of_month` — 1–28 so every month is valid.

---

## 5. Main execution flows

### 5.1 Application startup

1. `create_app()` resolves `DATA_DIR`.
2. `_init_storage()` creates directories and SQLite tables.
3. Automatic backup may run if data changed and the newest backup is stale.
4. Request lifecycle installs CSRF checks and security headers.
5. `desktop_launcher.py` starts Gunicorn and opens a native window.

### 5.2 Dashboard

1. `resolve_period()` turns query parameters into a date range.
2. `compute_summary()` calculates turnover, expenses, fees, and profit.
3. `compute_payment_summary()` reconciles payment/payout rows.
4. `compute_tax_for_profile()` calculates the selected tax year.
5. Jinja renders the dashboard.

### 5.3 Ledger

1. Query parameters select type, period, platform, status, category, etc.
2. SQL filters orders/expenses/payments.
3. Totals are recalculated for the filtered subset.
4. CSV export uses the same filtered rows.

### 5.4 CSV import

1. Upload files are read into memory.
2. `parse_import_data()` detects source and parses rows.
3. `mark_duplicates()` or matching functions annotate rows.
4. A preview is rendered.
5. Confirmation re-parses staged files and writes to SQLite in one batch.
6. A safety backup is created before writing.

### 5.5 Backup

1. `backup.create_backup()` copies a consistent SQLite snapshot.
2. Upload files are copied.
3. A manifest records counts and filenames.
4. Retention keeps the newest `BACKUP_KEEP` archives.

### 5.6 Tax export

1. `resolve_export_period()` chooses year/all/custom.
2. `build_tax_export_data()` gathers summary, orders, expenses, payments,
   and attachments.
3. `generate_tax_pack()` writes PDF, XLSX, invoices, and ZIP.

### 5.7 Updater

1. `check_for_update()` queries GitHub.
2. The UI offers the latest release.
3. `download_and_install_update()` downloads the Flatpak bundle.
4. A SHA-256 checksum URL is required; architecture and asset/download size
   are validated before installation.
5. Installation uses `flatpak-spawn --host flatpak install`.

---

## 6. Critical calculation dependencies

These functions must not be changed casually:

- `app.parse_money`
- `app.parse_payment` helpers in `csv_import.py`
- `app.compute_summary`
- `app.compute_payment_summary`
- `app.estimate_uk_tax`
- `app.estimate_custom_tax`
- `app.compute_tax_for_profile`
- `app.tax_profile_year_bounds`
- `csv_import.parse_import_data`
- `csv_import.mark_duplicates`
- `csv_import.mark_shipping_matches`
- `csv_import.mark_financial_matches`
- `tax_export._build_sheets`
- `backup.create_backup`

If any of these change, run the full suite and review the audit regression
tests in `tests/test_audit_fixes.py` and `tests/test_audit_remaining_fixes.py`.

---

## 7. Development commands

Inside the packaged development container:

```bash
# Full test suite
python -m unittest discover -s tests

# One module
python -m unittest tests.test_app
python -m unittest tests.test_updater
python -m unittest tests.test_launcher
python -m unittest tests.test_audit_calculations
python -m unittest tests.test_audit_fixes
python -m unittest tests.test_audit_remaining_fixes

# Syntax check
python -m compileall -q .
```

Build the Flatpak bundle:

```bash
./build-flatpak.sh
```

The bundle is written to:

```text
dist/NumDen-<version>-x86_64.flatpak
```

---

## 8. Known limitations

1. **Single-currency assumption.** New mismatched-currency payment rows are
   rejected, but legacy mixed rows are summed with a warning and no conversion.
2. **Historic tax years use current rate sets.**
3. **Payment fees can double-count manually logged platform expenses.**
4. **Backup/restore locking is in-process.** A hard crash during restore can
   leave a recovery directory; the safety archive remains available.
5. **Custom annual allowance is applied to custom/all-time ranges.**
6. **Low-severity parser/display issues remain:** malformed letters in
   `parse_money`, non-payment parentheses, and the UK 0% taxable-profit label.
7. **Updater checksum text is not bound to the asset filename.**
8. **Etsy adjusted-field and overlap handling is verified with synthetic
   fixtures only.**

The `0.2.5` and `0.2.6` fixes resolved the higher-impact audited defects.
See `KNOWN_ISSUES.md` for the full remaining list, resolved register, and
evidence.

---

## 9. Rules that must not be violated

1. Do not convert cents to floats in stored calculations.
2. Do not silently change tax formulas.
3. Do not remove the explicit “estimate only” disclaimers.
4. Do not alter CSV fingerprints without understanding duplicate detection.
5. Do not modify backup archive layout without updating restore and tests.
6. Do not weaken CSRF or security headers.
7. Do not change the SQLite schema without a migration path.
8. Do not push a release without running the full suite.
9. Do not remove audit regression tests; keep fixed defects covered.
10. Do not add mixed-currency conversion or change tax semantics without an
    explicit product decision and independent tests.
