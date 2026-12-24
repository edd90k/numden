# NumDen Known Issues

**Last updated:** 2026-12-24 (after release `0.2.6`)  
**Current test baseline:** 100 tests passing, no expected failures.

This file separates **remaining defects/limitations** from **resolved
defects** and **unverified concerns**. Every remaining item cites evidence or
a clear product limitation. Resolved items are recorded so future maintainers
do not re-open them by accident.

---

## 1. Remaining confirmed issues and limitations

### D-16 — Payment fees can double-count manually logged expenses

**Severity:** Medium (product semantics)  
**File/function:** `app.py::compute_summary`

**Evidence:** Only order-level fees are subtracted from payment-derived fees.
Platform-bill expenses are not considered.

```text
Order fee = £0
Payment fee = £2
Logged platform-bill expense = £2
```

Current total expenses = £4. If they are the same fee, expected total = £2.

**Reason still open:** NumDen cannot know whether a manually logged platform
bill already represents an imported payment fee. Automatically subtracting
could hide real costs.

**Guidance:** Users should not separately log fees that are already present
in imported payment/payout rows. A future reconciliation option could mark
specific expense rows as covered by payment fees.

---

### D-18 — Legacy mixed-currency rows are still summed without conversion

**Severity:** Medium for affected ledgers  
**Files/functions:**

- `csv_import.py::mark_duplicates`
- `app.py::compute_payment_summary`
- `templates/dashboard.html`

**What changed in 0.2.6:**

- New imported payment rows whose non-empty currency differs from the
  ledger's existing currency are rejected with an error.
- If a legacy ledger already contains multiple currencies, the dashboard and
  tax-pack notes display a warning and list the currencies.

**Remaining limitation:** Legacy mixed rows are still added together using
the shop currency symbol. There is no exchange-rate source or per-currency
totals view. Currency blank values are also allowed.

**Recommended future fix:** Add per-currency grouping or an explicit exchange
rate entry step; never silently invent a rate.

---

### L-01 — `parse_money` accepts malformed text

**Severity:** Low  
**Evidence:**

```text
parse_money("1e3")     -> £13.00
parse_money("12abc34") -> £1,234.00
```

`parse_money` strips unknown characters before parsing. Import parsing has the
same character-stripping behaviour for currency symbols.

**Recommendation:** Reject letters other than known currency codes/symbols,
while retaining accepted formats in `CALCULATIONS_REFERENCE.md`.

---

### L-02 — Accounting parentheses are lost in non-payment money parsing

**Severity:** Low  
**Evidence:**

```text
parse_import_money("(10.00)") -> +1000
```

`parse_payment_money` treats parentheses as negative; `parse_import_money`
and `parse_money` do not. Non-payment inputs are meant to be non-negative, so
the safest fix is to reject parentheses there rather than accept a positive
value silently.

---

### L-05 — UK `taxable_profit` is mislabelled for base-rate 0%

**Severity:** Low (display wording)  
**Evidence:** For the UK `0%` band calculation the tax itself now applies the
personal allowance and taper correctly, but the returned/displayed
`taxable_profit` is profit after carried-forward losses before personal
allowance. The visible label “Taxable profit” can therefore overstate the
amount actually taxed in the bands.

**Recommendation:** Either compute a display-only `taxable_profit` after
allowance for the UK band estimate or relabel the field as “Profit after
losses before allowance”.

---

### L-07 — Custom annual allowance is applied to arbitrary ranges

**Severity:** Low (product limitation)  
**Evidence:** `build_tax_export_data()` uses the full custom annual allowance
for custom date ranges and all-time exports, even though the allowance is
described as annual.

**Recommendation:** Apply the allowance only to a full calendar tax year, or
explicitly label it as “allowance for this export” and explain the proration
rule.

---

### Historic tax years use current rate thresholds

**Severity:** Low-medium for historic comparisons  
**Evidence:** `estimate_uk_tax()` uses one frozen set of thresholds/rates
(England/Wales/NI from 2024/25 onwards). Selecting an older tax year does not
load that year's historical rate set.

**Guidance:** Treat the estimate as indicative for historic years. A future
rate-table abstraction would be needed for full historical accuracy.

---

### Backup/restore concurrency is coordinated only inside one process

**Severity:** Low-medium residual risk  
**Files/functions:** `backup.py::data_lock`, `app.py::_restore_archive`

**What changed in 0.2.6:**

- Backup snapshots and upload writes/deletes share an in-process re-entrant
  lock.
- Restore moves live database/uploads into a rollback directory and restores
  them automatically if the staged swap fails.
- Manifests are checked for file-list and count mismatches, and restored
  databases must reference attachment files present in the archive.
- Safety archives are retained alongside the post-restore archive.

**Remaining limitation:** A hard process/power crash during the short
multi-file swap can still leave a `.restore-rollback-*` directory in the data
folder; the pre-restore safety archive remains available for recovery. A
second operating-system process writing concurrently is not blocked by the
in-process lock.

---

### Updater checksum text is not bound to the asset filename

**Severity:** Low  
**File/function:** `updater.py::fetch_sha256`

The updater now requires a checksum URL and validates architecture tokens,
declared asset size and downloaded size. It extracts the first 64-hex digest
from the `.sha256` response. If a checksum file contains multiple entries, or
names a different file, the digest is not explicitly matched to the selected
asset name.

**Recommendation:** Parse optional `hash  filename` entries and require the
filename to match the downloaded asset when present.

---

### Launcher free-port selection retains a TOCTOU window

**Severity:** Low  
**File/function:** `desktop_launcher.py::pick_port`

Invalid ports (`0`, negative, >65535) are handled and a free port is returned,
but binding a probe socket closes it before Gunicorn binds. Another process in
a different data directory could claim the same port in that gap.

**Recommendation:** Pass a bound socket to Gunicorn or retry server startup on
bind failure.

---

### Etsy adjusted/overlap support is validated with synthetic CSV only

**Severity:** Low (verification gap)  
**Files/functions:**

- `csv_import.py::_parse_etsy_sales`
- `csv_import.py::payment_identity_keys`

Etsy adjusted sales columns and cross-export sale deduplication now have
regression tests using synthetic fixtures. No real Etsy export with populated
adjusted columns is in the repository. Payout status matching also includes
the payment date, so a status transition that moves the date could still
create a second row.

**Recommendation:** Add anonymised real-format fixtures when available and
adjust aliases/keys only with evidence.

---

### Backup manifest validation allows orphan upload files

**Severity:** Low  
A backup manifest is rejected if its listed files differ from the archive's
uploads, its DB counts differ, or the DB references an attachment file that
is missing. Extra unreferenced files in `uploads/` are allowed because they
are harmless and can exist after a failed attachment operation.

---

## 2. Architectural risks and unverified concerns

These are not confirmed calculation defects, but are real maintenance risks.

### A-01 — `app.py` is very large

`app.py` contains routing, validation, SQL, calculations, migrations, and
security in one file. Future refactors should be behaviour-preserving and
covered by tests.

### A-02 — No type checker or linter is configured

There is no MyPy, Ruff, or ESLint configuration. Static analysis is not part
of the release workflow.

### A-03 — No database migration framework

Schema changes are hand-written in `_prepare_database()`. Any new column needs
a migration path for old backups.

### A-04 — No integration test for the real Flatpak updater portal

The host command is mocked in tests. CI installs the bundle directly, not
through a real `flatpak-spawn --host` portal.

### A-05 — Limited concurrency stress testing

Locking behaviour is covered by targeted code paths, but there is no high-load
or multi-process stress test of backup, restore, tax export and CSV
confirmation running simultaneously.

### A-06 — No real multi-currency fixture

Mixed-currency import rejection and warnings are tested synthetically; there
is no real Shopify/Etsy multi-currency export fixture.

### A-07 — No real Etsy adjusted-refund fixture

Adjusted fields are tested with hand-written values only.

---

## 3. Resolved defects register

### Fixed in `0.2.5`

| ID | Defect | Key fix |
|---|---|---|
| D-01 | Pending Etsy payouts became inferred fees | Inferred Etsy fees require an executed payout |
| D-02 | Same-batch new order + financial/shipping update lost | Batch-local staged IDs mapped to inserted row IDs |
| D-03 | Auto-update proceeded without checksum | Checksum URL and digest required |
| D-04 | UK 0% estimate omitted allowance taper | £1-for-£2 taper above £100,000 |
| D-05 | Payment-only years omitted from loss carry-forward | Payment dates included in year discovery |
| D-06 | Currency `"` broke XLSX XML | Currency XML-escaped |
| D-07 | Invalid custom export dates silently selected a year | Validation error raised |
| D-08 | Legacy migration promoted Etsy tax/duty into turnover | Etsy rows excluded from migration |
| D-12 | NumDen CSV imported positive fee credits as charges | Signed fees preserved |
| D-13 | Unknown Shopify statuses silently became paid | Warning emitted |
| D-14 | Blank Etsy `Order Value` became a near-zero sale | Fallback to `Order Total − Sales Tax` |
| D-15 | Etsy `Shipping Discount` ignored | Subtracted from turnover |
| D-17 | Failed/cancelled payout fees counted as expenses | Dead payout fees excluded |
| D-21 | Nested ZIP size check happened after copy | Inner size checked before extraction |
| D-22 | Missing attachments counted as copied | Missing/copied counts reported |
| D-23 | Concurrent tax exports collided | Export generation serialized with lock |
| L-03 | Status case mismatch between row and summary | Summary SQL normalizes status case |
| L-04 | Platform case differences overwrote fees | Fee map accumulates case-insensitive keys |
| L-08 | Backup followed upload symlinks | Symlinks skipped |
| L-09 | Relative `XDG_DATA_HOME` split data paths | Relative values resolved to stable fallback |
| L-10 | Launcher failed on invalid/zero ports | Port validation and ephemeral bind |

Also fixed in `0.2.5`: restore retains at least two archives when
`BACKUP_KEEP=1`, and corrupt newest archives no longer suppress backup
reminders.

### Fixed in `0.2.6`

| Issue | Defect | Key fix | Regression tests |
|---|---|---|---|
| D-09 | Etsy Payments Sales adjusted columns ignored | Adjusted gross/fee/net columns preferred when present | `test_audit_remaining_fixes.py::test_etsy_sales_adjusted_columns_are_used` |
| D-10 | Overlapping Etsy Direct Checkout/statement sales double-counted | Sale identity matches platform + reference across exports | `test_audit_remaining_fixes.py::test_etsy_direct_checkout_and_statement_sale_are_deduplicated` |
| D-11 | Payout status changes and manual payouts duplicated | Payout identity updates existing row; manual payouts match CSV deposits by platform/date/net | `test_audit_remaining_fixes.py::test_pending_payout_reimport_updates_instead_of_duplicating`, `test_manual_payout_matches_csv_deposit_without_reference` |
| D-18 (future imports) | Mixed-currency import corrupted totals silently | Mismatched currency rows rejected; legacy mixed data warned | `test_audit_remaining_fixes.py::test_mixed_currency_payment_import_is_rejected` |
| D-19 | Backup DB/uploads snapshot raced with upload deletes | Shared data lock around snapshot and upload mutations | Covered by code path and restore/backup tests; no stress test |
| D-20 | Restore failure could leave mixed live data | Staged swap with rollback directory and safety archive | `test_audit_remaining_fixes.py::test_failed_restore_rolls_back_live_database_and_uploads` |
| L-06 | Non-UK profiles showed UK tax-year dashboard bounds | Tax-year period uses selected profile bounds/labels | `test_audit_remaining_fixes.py::test_tax_year_dashboard_period_uses_selected_market_profile` |
| — | Backup manifest counts/files not validated | Manifest file list, DB counts and attachment presence checked before restore | `test_audit_remaining_fixes.py::test_backup_manifest_mismatch_is_rejected` |
| — | Updater ignored architecture and asset size | Asset-name architecture, declared size and downloaded size validated | `test_audit_remaining_fixes.py::test_updater_rejects_architecture_and_size_mismatch` |

---

## 4. Items verified as correct

The following were independently checked and match expected values under
their documented assumptions:

- Integer-cent money parsing for ordinary formats.
- Signed payment parsing, including parentheses and fee credits.
- `ROUND_HALF_UP` percentage/tax rounding.
- UK 20/40/45 base-rate calculations and Class 4 NIC.
- UK 0% bands including the £100,000 personal-allowance taper.
- Custom flat-rate tax with allowance.
- Loss carry-forward including payment-only years.
- UK/Australia/New Zealand/calendar year bounds.
- Dashboard summary for the synthetic audit fixture.
- Backup archive manifest and round-trip.
- Archive path-traversal rejection and manifest validation.
- Flatpak updater host working directory, checksum, size and architecture
  checks.
- Scroll-position preservation across same-page form reloads.
