# NumDen Known Issues

This file separates **confirmed defects** from **limitations** and
**unverified concerns**. Nothing here was invented. Each entry cites source
evidence. Items marked “Confirmed” were either reproduced directly, proven by
code inspection, or covered by an expected-failure regression test.

---

## 1. Confirmed defects

### D-01 — Pending Etsy payouts are converted into fictitious fees

**Severity:** High  
**Files/functions:** `app.py::compute_payment_summary`  
**Evidence:**

- `payout_count` includes pending payouts.
- `payout_net` excludes pending payouts.
- Inferred fee pool is `global_non_net - global_payout_net`.

**Reproduced example:**

```text
Etsy sale net = £98.00
Pending payout = £98.00
Executed payout = £0.00
```

Current result:

```text
payment_other_fees = £98.00
platform_balance = £0.00
payout_pending = £98.00
```

Expected result:

```text
payment_other_fees = £0.00
platform_balance = £98.00
payout_pending = £98.00
```

**Impact:** Profit is understated by the entire pending payout amount. A
pending deposit is treated as a selling fee.

**Regression test:**

```text
tests/test_audit_fixes.py::test_pending_etsy_payout_is_not_treated_as_other_fees
```

**Recommended fix:** Require at least one **executed** payout before inferring
Etsy other fees, and do not count failed/cancelled payouts as evidence.

---

### D-02 — Same-batch new order plus financial/shipping update is lost

**Severity:** High  
**Files/functions:**

- `app.py::_remember_ready_rows`
- `app.py::confirm_csv_import`
- `csv_import.py::mark_financial_matches`
- `csv_import.py::mark_shipping_matches`

**Evidence:**

- New staged orders are remembered with placeholder `id=0`.
- Financial and shipping matchers treat `0` as a real order ID.
- Confirmation either inserts again or updates `WHERE id=0`.

**Reproduced example:**

```text
orders.csv:     #9001, total £100.00
financial.csv:  #9001, total_sales £80.00
```

Actual result:

```text
one order, total £100.00
financial update ignored
```

Expected result:

```text
one order, total £80.00
```

Shipping behaves the same way: the shipping update is silently lost.

**Regression test:**

```text
tests/test_audit_fixes.py::test_new_order_and_financial_update_in_one_csv_batch
```

**Recommended fix:** Stage a temporary batch-local identifier or defer
matching until the order has a real database ID. Do not use `0` as a match ID.

---

### D-03 — Automatic update proceeds without a checksum

**Severity:** High  
**File/function:** `updater.py::download_and_install_update`

**Evidence:**

- Missing `.sha256` assets are allowed.
- Checksum comparison is skipped when `expected_sha` is empty.
- Installation still proceeds.

**Impact:** A malformed or tampered release bundle can be installed without
verification.

**Regression test:**

```text
tests/test_audit_fixes.py::test_updater_rejects_missing_checksum
```

**Recommended fix:** Require a checksum URL and valid 64-hex digest before
automatic installation. Manual download could remain checksum-optional.

---

### D-04 — UK base-rate 0% omits the personal-allowance taper

**Severity:** High for affected users  
**File/function:** `app.py::estimate_uk_tax`

**Evidence:** The code always subtracts the full £12,570 allowance. It does
not reduce the allowance above £100,000.

**Example at £110,000 profit:**

```text
Current income tax = £31,432
Correct income tax = £33,432
Understatement = £2,000
```

**Regression test:**

```text
tests/test_audit_fixes.py::test_uk_base_rate_zero_applies_personal_allowance_taper
```

**Recommended fix:** Implement the £1-for-£2 allowance reduction above
£100,000, or explicitly limit the 0% estimate to profits below £100,000.

---

### D-05 — Payment-only years are omitted from loss carry-forward

**Severity:** Medium-high  
**File/function:** `app.py::compute_tax_for_profile`

**Evidence:**

- Earliest-year discovery queries only orders and expenses.
- Payment-derived fees nevertheless affect `left_over`.

**Example:**

```text
2025 payment fee loss = £1.00
2026 order profit = £100.00
```

Current result:

```text
loss_brought_forward = £0
taxable_profit = £100
```

Expected result:

```text
loss_brought_forward = £1
taxable_profit = £99
```

**Regression test:**

```text
tests/test_audit_fixes.py::test_payment_only_years_are_discovered_for_loss_carry_forward
```

**Recommended fix:** Include `payments.payment_date` in year discovery and
loss-carry logic.

---

### D-06 — Custom currency containing `"` breaks XLSX XML

**Severity:** Medium  
**File/function:** `tax_export.py::_styles_xml`

**Evidence:** The currency is inserted into a quoted XML attribute without
escaping.

**Example:**

```text
currency = '"'
```

Current result:

```text
xml.etree.ElementTree.ParseError
```

**Regression test:**

```text
tests/test_audit_fixes.py::test_custom_currency_quote_produces_valid_xlsx_xml
```

**Recommended fix:** XML-escape the currency or reject characters that cannot
be represented safely.

---

### D-07 — Invalid custom tax-export dates silently select a year

**Severity:** Medium  
**File/function:** `app.py::resolve_export_period`

**Evidence:** A `ValueError` while parsing custom dates recursively resolves to
`year:<current>` instead of returning an error.

**Example:**

```text
term = custom
from = 2026-02-30
to   = 2026-03-31
```

Current result: current tax year is exported.  
Expected result: validation error.

**Regression test:**

```text
tests/test_audit_fixes.py::test_invalid_custom_export_dates_are_rejected
```

**Recommended fix:** Return a validation error for impossible dates.

---

### D-08 — Legacy migration reintroduces Etsy taxes/duties

**Severity:** Medium  
**File/function:** `app.py::_prepare_database`

**Evidence:** Current Etsy import deliberately subtracts buyer-remitted
tax/duty from turnover, but the one-time migration promotes
`gross_total_cents` for all platforms.

**Example:**

```text
Etsy total = £34.00
Etsy gross = £36.40
Tax/duty = £2.40
```

Migration result: `total_cents` becomes £36.40.  
Expected result: £34.00.

**Recommended fix:** Exclude Etsy rows from the gross-total promotion or
subtract known tax/duty columns during migration.

---

### D-09 — Etsy Direct Checkout adjusted refunds and fees are ignored

**Severity:** Medium  
**File/function:** `csv_import.py::_parse_etsy_sales`

**Evidence:** Only base Gross/Fees/Net columns are read. Adjusted Gross,
Adjusted Fees, Adjusted Net, and Refund Amount are ignored.

**Example:**

```text
Gross = £30.00
Fees = £1.40
Net = £28.60
Adjusted Gross = £15.00
Adjusted Fees = £0.70
Adjusted Net = £14.30
Refund = £15.00
```

Current parsed row remains the unadjusted £30.00 sale.

**Recommended fix:** Read adjusted fields and produce either an adjusted sale
or a separate refund row. Validate against a real Etsy export.

---

### D-10 — Overlapping Etsy exports double-count sales

**Severity:** Medium  
**Files/functions:**

- `csv_import.py::payment_fingerprint`
- `app.py::compute_payment_summary`

**Evidence:** Fingerprints include normalized text fields but do not reconcile
the same Etsy order across Direct Checkout and monthly statement files.

**Example:**

```text
Direct Checkout sale gross £30.00
Statement sale gross £30.00
Executed deposit £28.60
```

Current result:

```text
payment_turnover = £60.00
inferred other fees = £30.00
```

Expected result:

```text
payment_turnover = £30.00
no inferred other fee
```

**Recommended fix:** Deduplicate by order/payment reference across Etsy export
types.

---

### D-11 — Payout status changes and manual payouts defeat deduplication

**Severity:** Medium  
**File/function:** `csv_import.py::payment_fingerprint`

**Evidence:**

- `status` and `description` are part of the fingerprint.
- Manual payouts intentionally use an empty fingerprint.

**Impact:**

- Pending -> completed payout is inserted twice.
- A manual payout followed by the matching CSV deposit is inserted twice.

**Recommended fix:** Deduplicate payouts by platform/reference/date/net and
update status rather than inserting a new row.

---

### D-12 — NumDen payment CSV round-trip flips positive fee credits

**Severity:** Medium  
**File/function:** `csv_import.py::_parse_numden_payments`

**Evidence:** Every fee is forced to `-abs(fee)`.

**Example:**

```text
Refund amount = -£20.00
Fee = +£1.10
Net = -£18.90
```

Round-trip result:

```text
fee = -£1.10
amount + fee != net
```

**Recommended fix:** Preserve signed fee values from NumDen exports.

---

### D-13 — Unrecognized Shopify statuses become paid

**Severity:** Medium  
**File/function:** `csv_import.py::_parse_order_rows`

**Evidence:** Unknown non-empty financial statuses do not produce an error or
warning and remain the default `paid`.

Examples:

```text
pending
authorized
partially_paid
```

**Impact:** Unpaid or partially paid orders can be counted as turnover.

**Recommended fix:** Warn or reject unsupported statuses, or explicitly
document the accepted mapping.

---

### D-14 — Blank Etsy Order Value produces a near-zero order

**Severity:** Medium  
**File/function:** `csv_import.py::_parse_order_rows`

**Evidence:** When an `Order Value` column exists, blank is treated as `0`.

**Example:**

```text
Order Total = £36.40
Shipping = £4.00
Order Value = blank
```

Current turnover becomes £4.00.

**Recommended fix:** Fall back to `Order Total - Sales Tax` or reject the row.

---

### D-15 — Etsy Shipping Discount is ignored

**Severity:** Medium  
**File/function:** `csv_import.py::_parse_order_rows`

**Evidence:** No alias for `Shipping Discount` exists.

**Example:**

```text
Order Value = £30.00
Discount = £2.00
Shipping = £5.00
Shipping Discount = £1.00
```

Current turnover = £33.00.  
Expected turnover = £32.00 if Etsy treats shipping discount as a separate
reduction.

**Recommended fix:** Validate against a real Etsy export and include shipping
discount if appropriate.

---

### D-16 — Payment fees can double-count manually logged expenses

**Severity:** Medium  
**File/function:** `app.py::compute_summary`

**Evidence:** Only order-level fees are subtracted from payment-derived fees.
Platform-bill expenses are not considered.

**Example:**

```text
Order fee = £0
Payment fee = £2
Logged platform-bill expense = £2
```

Current total expenses = £4.  
If they represent the same fee, expected total = £2.

**Recommended fix:** Either document that users must not log imported fees as
expenses, or add a reconciliation option.

---

### D-17 — Held payout fees still affect expenses

**Severity:** Medium  
**File/function:** `app.py::compute_payment_summary`

**Evidence:** All payout fees are included, including pending, failed, and
cancelled payouts.

**Impact:** A failed payout’s fee can reduce profit even though no money
moved.

**Recommended fix:** Exclude failed/cancelled payout fees. Pending fees need a
product decision.

---

### D-18 — Payment currencies are ignored

**Severity:** Medium-high  
**Files/functions:**

- `app.py::compute_payment_summary`
- `tax_export.py::_build_sheets`

**Evidence:** Amounts are summed across currencies. Exports format all values
with the shop currency.

**Example:**

```text
GBP £30.00 + USD $30.00
```

Displayed as £60.00.

**Recommended fix:** Reject mixed currencies, group by currency, or perform
explicit conversion.

---

### D-19 — Backup DB and uploads are not one consistent snapshot

**Severity:** Medium-high  
**File/function:** `backup.py::_create_backup_locked`

**Evidence:** SQLite snapshot is taken before uploads are copied. The backup
lock does not block attachment writes/deletes.

**Impact:** An archive can contain an attachment row without the file.

**Recommended fix:** Use a transaction/read lock or snapshot uploads and DB in
a coordinated manner.

---

### D-20 — Restore is not atomic

**Severity:** Medium-high  
**File/function:** `app.py::restore_backup`

**Evidence:** Restore replaces DB, deletes uploads, then moves restored
uploads.

**Impact:** A failure mid-restore can leave mixed or missing live data.

**Recommended fix:** Stage a complete replacement directory and atomically
swap, with rollback.

---

### D-21 — Nested ZIP bypasses the size check before extraction

**Severity:** Medium  
**File/function:** `app.py::extract_import_archive`

**Evidence:** A ZIP containing a `.tar.gz` is copied to disk before recursive
size validation.

**Impact:** Disk exhaustion from a small outer ZIP.

**Recommended fix:** Check inner archive size before copying.

---

### D-22 — Missing attachment files are skipped but reported as copied

**Severity:** Medium  
**File/function:** `tax_export.py::generate_tax_pack`

**Evidence:** Missing files are skipped, but the PDF heading counts all
indexed attachment rows.

**Impact:** An incomplete tax pack can appear complete.

**Recommended fix:** Report indexed versus copied counts separately and mark
missing files.

---

### D-23 — Same-period tax exports are not synchronized

**Severity:** Medium  
**File/function:** `tax_export.py::generate_tax_pack`

**Evidence:** The deterministic folder/ZIP is deleted and recreated without a
lock.

**Impact:** Concurrent requests can corrupt each other’s export.

**Recommended fix:** Use a lock or unique temporary directory plus atomic
rename.

---

## 2. Lower-severity confirmed issues

### L-01 — `parse_money` accepts malformed text

**Severity:** Low  
**Evidence:**

```text
parse_money("1e3")     -> £13.00
parse_money("12abc34") -> £1,234.00
```

**Recommendation:** Reject letters other than known currency codes.

---

### L-02 — Accounting parentheses are lost in order money parsing

**Severity:** Low  
**Evidence:**

```text
parse_import_money("(10.00)") -> +1000
```

Payment parsing handles parentheses correctly.

**Recommendation:** Reject parentheses in non-payment parsing or treat them as
negative consistently.

---

### L-03 — Status normalization mismatch

**Severity:** Low  
**Files/functions:**

- `app.py::order_net_cents`
- `app.py::compute_summary`

**Evidence:** Row helper normalizes status case; summary SQL does not.

**Impact:** Legacy inconsistent case data can disagree between row and
summary.

---

### L-04 — Platform case differences can overwrite fee totals

**Severity:** Low  
**File/function:** `app.py::compute_summary`

**Evidence:** SQL groups raw platform names, then stores casefolded keys in a
dict.

**Impact:** `Etsy` and `etsy` can overwrite instead of accumulate.

---

### L-05 — UK `taxable_profit` is mislabelled for base rate 0%

**Severity:** Low  
**Evidence:** The displayed value is profit after losses, not profit after
personal allowance.

---

### L-06 — Non-UK profiles can show a UK-period overview

**Severity:** Low  
**Evidence:** The dashboard `tax_year` display period is hardcoded to UK
bounds.

---

### L-07 — Custom annual allowance is applied to arbitrary ranges

**Severity:** Low  
**Evidence:** Full annual allowance is used for custom date ranges and
all-time exports.

---

### L-08 — Backup follows local symlinks

**Severity:** Low  
**Evidence:** `item.is_file()` and `shutil.copy2()` follow symlinks.

**Recommendation:** Reject symlinks or resolve only within the upload root.

---

### L-09 — Relative `XDG_DATA_HOME` can split launcher/server data

**Severity:** Low  
**File/function:** `desktop_launcher.py::default_data_dir`

**Recommendation:** Ignore or resolve relative XDG paths.

---

### L-10 — Launcher does not handle invalid or zero ports

**Severity:** Low-medium  
**File/function:** `desktop_launcher.py::pick_port`

**Evidence:**

```text
--port -1    -> OverflowError
--port 65536 -> OverflowError
--port 0     -> health check targets port 0
```

**Recommendation:** Validate the preferred port and return the actual bound
ephemeral port when zero is requested.

---

## 3. Architectural risks and unverified concerns

These are not confirmed calculation defects, but they are real risks for future
maintenance.

### A-01 — `app.py` is very large

`app.py` contains routing, validation, SQL, calculations, migrations, and
security in one file. Future refactors should be behaviour-preserving and
covered by tests.

### A-02 — No type checker or linter is configured

There is no MyPy, Ruff, or ESLint configuration. Static analysis was not part
of the release workflow.

### A-03 — No database migration framework

Schema changes are hand-written in `_prepare_database()`. Any new column needs
a migration path for old backups.

### A-04 — No integration test for the in-app Flatpak update

The host command is mocked in tests. CI installs the bundle directly, not
through `flatpak-spawn`.

### A-05 — No concurrency tests

Backup, restore, tax export, and CSV confirmation can run concurrently in the
threaded server but are not stress-tested.

### A-06 — No real multi-currency fixture

All tests use GBP.

### A-07 — No real Etsy adjusted-refund fixture

Adjusted fields are present in test headers but always empty.

---

## 4. Items verified as correct

The following were independently checked and are not defects under their
documented assumptions:

- Integer-cent money parsing for ordinary formats.
- Signed payment parsing.
- `ROUND_HALF_UP` tax rounding.
- UK 20/40/45 base-rate calculations.
- UK 0% band arithmetic below £100,000.
- Class 4 NIC arithmetic.
- Custom flat-rate tax with allowance.
- Loss carry-forward using orders/expenses.
- UK/Australia/New Zealand year bounds.
- Dashboard summary for the audited synthetic fixture.
- Backup archive manifest and round-trip.
- Archive path-traversal rejection.
- Flatpak updater host working directory.
- Scroll-position preservation across same-page form reloads.
