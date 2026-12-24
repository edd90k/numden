# NumDen Architecture

## 1. High-level architecture

NumDen is a single-process Flask application packaged as a Flatpak desktop
app. There is no background service, queue, or external database. All state is
local to the user’s machine.

```text
┌────────────────────┐
│ desktop_launcher.py │
│  - port selection    │
│  - process lock      │
│  - Gunicorn start    │
└──────────┬─────────┘
           │
┌──────────▼─────────┐
│ app.py (Flask)      │
│  - routes            │
│  - validation        │
│  - calculations      │
│  - SQLite access     │
└──────────┬─────────┘
           │
┌──────────▼─────────┐
│ ledger.db (SQLite)  │
└──────────┬─────────┘
           │
┌──────────▼─────────┐
│ templates + app.js │
└────────────────────┘
```

The browser UI runs inside the native desktop window. Closing the window stops
the local server.

---

## 2. Module responsibilities

### `app.py`

The main application module. Contains:

- Flask app factory.
- SQLite schema and migrations.
- CSRF protection.
- Security headers.
- All HTTP routes.
- Order/expense/payment validation.
- Dashboard and ledger calculations.
- UK/custom tax calculations.
- Backup restore routes.
- Update API routes.
- Upload handling.
- Data reset.

Important internal functions:

| Function | Responsibility |
|---|---|
| `create_app()` | Build Flask app and initialize storage |
| `_init_storage()` | Create database schema and directories |
| `compute_summary()` | Calculate dashboard totals |
| `compute_payment_summary()` | Reconcile payments and payouts |
| `compute_tax_for_profile()` | Calculate tax for selected profile/year |
| `build_tax_export_data()` | Assemble tax export data |
| `extract_import_archive()` | Safely extract backup archives |
| `_remember_ready_rows()` | Track staged CSV rows across files |
| `_prepare_database()` | Migrate imported databases |

---

### `csv_import.py`

Pure CSV parsing and reconciliation logic. No Flask or SQL writes.

Important functions:

| Function | Responsibility |
|---|---|
| `parse_csv_table()` | Normalize CSV bytes into headers and rows |
| `detect_source()` | Auto-detect Shopify/Etsy/NumDen source |
| `parse_import_money()` | Parse non-negative money |
| `parse_payment_money()` | Parse signed money |
| `parse_import_date()` | Normalize many date formats |
| `_parse_order_rows()` | Convert order CSV rows |
| `_parse_payment_rows()` | Convert payment CSV rows |
| `_parse_shipping_rows()` | Convert shipping-cost rows |
| `_parse_financial_rows()` | Convert Shopify financial report rows |
| `mark_duplicates()` | Annotate duplicate orders/expenses/payments |
| `mark_shipping_matches()` | Match shipping rows to existing orders |
| `mark_financial_matches()` | Match financial rows to existing orders |

---

### `tax_export.py`

Generates a tax pack from data assembled by `app.py`.

Outputs:

- PDF
- XLSX
- `invoices/` folder
- ZIP archive

Important functions:

| Function | Responsibility |
|---|---|
| `write_tax_pdf()` | Generate PDF |
| `write_xlsx()` | Generate XLSX |
| `_build_sheets()` | Build spreadsheet rows |
| `generate_tax_pack()` | Write folder and ZIP |

---

### `backup.py`

Creates and prunes local backup archives.

A backup is a `.tar.gz` containing:

```text
ledger.db
manifest.json
uploads/
```

Important functions:

| Function | Responsibility |
|---|---|
| `create_backup()` | Create one archive under the backup lock and shared data lock |
| `data_lock()` | Coordinate snapshot/restore with upload file writes and deletes |
| `maybe_backup()` | Create backup only if due |
| `backup_due()` | Check reminder interval |
| `list_backups()` | List archives newest-first |
| `BackupScheduler` | Optional background reminder thread |

---

### `updater.py`

Checks GitHub for a newer release and installs the Flatpak bundle.

Important functions:

| Function | Responsibility |
|---|---|
| `check_for_update()` | Query GitHub and cache state |
| `download_and_install_update()` | Download, validate checksum/architecture/size, install |
| `UpdateChecker` | Daily background checker |

State is stored in:

```text
<data-dir>/update_state.json
```

---

### `desktop_launcher.py`

Starts the local server and opens the native window.

Responsibilities:

- Resolve data directory.
- Choose a free port.
- Lock one launcher per data directory.
- Start Gunicorn.
- Wait for `/healthz`.
- Open the webview window.
- Write `runtime.json`.

---

## 3. Request lifecycle

1. `before_request`
   - Resolves default period.
   - Redirects to setup if incomplete.
   - Validates CSRF for POST requests.
2. Route handler executes.
3. `teardown_appcontext` closes the SQLite connection.
4. `after_request` adds:
   - `X-Content-Type-Options: nosniff`
   - `X-Frame-Options: DENY`
   - `Referrer-Policy: no-referrer`
   - Content Security Policy for HTML responses

---

## 4. Data flow

### 4.1 Dashboard

```text
HTTP GET /
  -> resolve_period()
  -> compute_summary()
       -> compute_payment_summary()
  -> compute_tax_for_profile()
  -> render dashboard.html
```

### 4.2 Ledger

```text
HTTP GET /ledger
  -> filters from query string
  -> SQL SELECT orders/expenses/payments
  -> compute summary for filtered rows
  -> render ledger.html
```

### 4.3 CSV import

```text
POST /import/csv
  -> read uploaded files
  -> parse_import_data()
  -> mark_duplicates() / mark_*_matches()
  -> render preview

POST /import/csv/confirm
  -> reload staged files
  -> create safety backup
  -> insert/update SQLite rows
  -> delete staged files
```

### 4.4 Tax export

```text
POST /tax-export
  -> resolve_export_period()
  -> build_tax_export_data()
  -> generate_tax_pack()
  -> open exports folder
```

### 4.5 Backup/restore

```text
POST /backup-now
  -> backup.create_backup()
  -> prune old archives

POST /restore-backup
  -> extract_import_archive()
  -> validate manifest, SQLite integrity, counts and attachment files
  -> create safety archive
  -> move live database/uploads to rollback directory and swap staged data
  -> roll back live data automatically if the swap fails
  -> create post-restore backup
```

### 4.6 Updater

```text
GET /api/update
  -> check_for_update()

POST /api/update/install
  -> download_and_install_update()
```

---

## 5. Storage layout

Default data directory:

```text
~/.var/app/com.edd90k.NumDen/data/numden/
```

Contents:

```text
ledger.db
uploads/
backups/
exports/
imports/
runtime.json
update_state.json
```

---

## 6. External integrations

### GitHub Releases

Used by the updater:

```text
https://api.github.com/repos/edd90k/numden/releases/latest
```

Expected assets:

```text
NumDen-<version>-x86_64.flatpak
NumDen-<version>-x86_64.flatpak.sha256
```

### Host Flatpak

The updater uses:

```text
flatpak-spawn --host flatpak install --user --reinstall --bundle <path>
```

The host command runs with `cwd="/"`, avoiding the sandbox-only
`/app/share/numden` directory.

---

## 7. Security boundaries

Strengths:

- CSRF tokens are required for every POST.
- Security headers are applied to HTML responses.
- Upload filenames are sanitized.
- Archive extraction rejects path traversal, absolute paths, symlinks, and
  non-regular files.
- Backup download/restore routes validate archive names and prefixes.
- Tax-pack attachment copying stays within the resolved upload root.

Current controls:

- Nested ZIP size is checked before copying.
- Updater requires a checksum URL, validates architecture tokens and asset /
  download size, and uses host-safe `cwd="/"`.
- Custom currency values are XML-escaped.
- Same-period tax exports are serialized with an export lock.
- Backup skips upload symlinks and validates manifest counts/files on restore.
- Restore has staged rollback and retains a safety archive.

Remaining concerns documented in `KNOWN_ISSUES.md`:

- Updater checksum text is not bound to the asset filename when multiple
  entries exist.
- Archive size checks rely on declared member metadata.
- Mixed-currency legacy data is warned about rather than converted.

---

## 8. Concurrency model

- Gunicorn runs with four worker threads in one process.
- SQLite connections are request-scoped.
- A launcher lock prevents two launchers sharing one data directory.
- Backup/restore use a shared in-process `data_lock` also taken by upload file
  writes and deletes, preventing the DB-snapshot vs upload-copy race inside the
  server process.
- SQLite's backup API gives a consistent database snapshot while requests run.
- Tax-pack generation uses an export lock.
- Restore swaps staged database/uploads with a rollback directory and restores
  live data on a failed swap.

Remaining concurrency caveats:

- `data_lock` is process-local; a second OS process is not blocked by it.
- A hard crash/power loss during the multi-file restore swap can leave a
  `.restore-rollback-*` directory; recovery is via that directory or the
  safety archive.

---

## 9. Deployment

Local development:

```bash
python app.py
```

Desktop packaging:

```bash
./build-flatpak.sh
```

Release:

1. Update `version.py`.
2. Update `CHANGELOG.md`.
3. Commit and tag `vX.Y.Z`.
4. Push main and tag.
5. GitHub Actions builds and publishes the release.

The workflow:

- Runs the test suite.
- Builds the Flatpak bundle.
- Verifies all Python modules are packaged.
- Smoke-tests `/healthz`.
- Installs the bundle.
- Publishes the bundle and checksum.
