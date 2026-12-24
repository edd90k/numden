# NumDen Testing Reference

## 1. How to run tests

From the repository root inside the development container:

```bash
python -m unittest discover -s tests
```

Individual modules:

```bash
python -m unittest tests.test_app
python -m unittest tests.test_updater
python -m unittest tests.test_launcher
python -m unittest tests.test_audit_calculations
python -m unittest tests.test_audit_fixes
python -m unittest tests.test_audit_remaining_fixes
```

Syntax-only check:

```bash
python -m compileall -q .
```

Current expected result:

```text
Ran 100 tests
OK
```

There are no expected-failure tests in the current suite. `test_audit_fixes.py`
and `test_audit_remaining_fixes.py` are normal regression tests for the defects
fixed in `0.2.5` and `0.2.6`.

---

## 2. Test modules

### `tests/test_app.py`

Main application coverage:

- Setup flow.
- Dashboard and health.
- CSRF protection.
- Orders CRUD.
- Refunds and cancellations.
- Expenses CRUD.
- Attachments.
- Notes.
- Categories.
- Backups and restore.
- Tax export.
- UK tax years.
- Custom tax.
- Market profiles.
- CSV imports.
- Payments and payouts.
- Reset data.
- Updater settings.

### `tests/test_updater.py`

Updater coverage:

- Version comparison.
- Release detection.
- Caching.
- Checksum matching.
- Checksum mismatch.
- Source-run fallback.
- Flatpak install command.
- Host-safe working directory.

### `tests/test_launcher.py`

Launcher coverage:

- Data directory resolution.
- Busy-port handling.
- Flatpak module packaging.
- Runtime file round-trip.

### `tests/test_audit_calculations.py`

Independent audit tests added during this review. Expected values were derived
by hand rather than copied from the implementation.

Coverage:

- Money parsing.
- Signed payment parsing.
- Percentage rounding.
- UK tax bands.
- Custom tax.
- Dashboard summary with refunds, pending payouts, and platform fees.
- Loss carry-forward.
- Tax year boundaries.
- Backup manifest and archive round-trip.
- Path-traversal rejection.

### `tests/test_audit_fixes.py`

Regression tests for defects fixed in `0.2.5`:

1. Same-batch new order + Shopify financial update.
2. Pending Etsy payout not treated as inferred fees.
3. UK personal-allowance taper.
4. Missing updater checksum rejection.
5. Custom currency containing `"` in XLSX XML.
6. Invalid custom export dates rejected.
7. Payment-only years in loss carry-forward.
8. NumDen payment CSV positive fee credit preservation.
9. Etsy blank Order Value fallback.
10. Etsy Shipping Discount reduction.
11. Case-insensitive order-fee accumulation.
12. Unrecognized Shopify status warning.
13. Launcher invalid-port handling.

All pass; there are no expected-failure markers.

### `tests/test_audit_remaining_fixes.py`

Regression tests for defects fixed in `0.2.6`:

1. Etsy Direct Checkout + statement sale deduplication.
2. Pending-to-completed payout status update without duplicate.
3. Manual payout matched to an imported CSV deposit.
4. Mixed-currency payment import rejection and legacy summary warning.
5. Etsy Payments Sales adjusted columns.
6. Backup manifest mismatch rejection.
7. Failed restore rollback of live database/uploads.
8. Profile-aware tax-year dashboard/ledger period.
9. Updater architecture and size mismatch rejection.

---

## 3. Independently verified calculation examples

### 3.1 Summary fixture

Orders:

```text
Shopify A      £6,000.00
Shopify B      £3,500.00
Etsy C           £45.00, shipping £2.50, fees £2.50
Cancelled        £90.00, shipping £1.00, fees £0.50
Refunded         £70.00, fully refunded
Part refunded    £120.00, refund £20.00, fees £6.50
```

Expenses:

```text
Materials     £1,200.00
Equipment     £1,500.00
Packaging       £500.00
Other           £400.00
Platform bill   £150.00
```

Payments:

```text
Etsy sale       gross £45.00, fee -£2.50, net £42.50
Etsy payout     net £40.00, deposited
Shopify payout  net £582.00, deposited
Shopify payout  net £12.00, pending
PayPal payout   net -£5.00
```

Expected summary:

```text
order_count          = 5
turnover             = £9,645.00
order_shipping       = £3.50
order_fees           = £9.50
order_costs          = £13.00
materials            = £1,200.00
equipment            = £1,500.00
packaging            = £500.00
platform_total       = £150.00
other                = £400.00
logged_expenses      = £3,750.00
platform_extra_fees  = £8.00
total_expenses       = £3,771.00
left_over            = £5,874.00
avg_order            = £1,929.00
payment_turnover    = £45.00
payment_fees        = -£2.50
payment_net_after_fees = £40.00
payout_total         = £617.00
payout_pending       = £12.00
```

Verified in:

```text
tests/test_audit_calculations.py::test_summary_refunds_payments_and_platform_fees
```

---

### 3.2 UK tax example

Data:

```text
2025 turnover = £3,500.00
2025 expenses = £3,600.00
2026 turnover = £6,000.00
2026 expenses = £3,400.00
Base rate = 40%
```

Expected:

```text
2025 profit before loss = -£100.00
2025 loss carried forward = £100.00
2025 tax = £0.00

2026 profit before loss = £2,600.00
2026 loss brought forward = £100.00
2026 loss used = £100.00
2026 taxable profit = £2,500.00
2026 income tax = £1,000.00
2026 Class 4 NIC = £0.00
2026 profit after tax = £1,600.00
```

Verified in:

```text
tests/test_audit_calculations.py::test_tax_loss_carry_forward_and_custom_profile
```

---

### 3.3 Custom tax example

Same data as above with:

```text
profile = custom
custom rate = 20.5%
annual allowance = £200.00
```

Expected:

```text
profit after losses = £2,500.00
allowance applied   = £200.00
taxable profit      = £2,300.00
tax                 = £471.50
profit after tax    = £2,128.50
```

Verified in the same test.

---

### 3.4 UK band boundaries

For base rate `0%`:

```text
Profit £60,000:
    income tax = £11,432.00
    Class 4    = £2,456.60

Profit £125,700:
    income tax = £37,740.00
    Class 4    = £3,770.60
```

Verified in:

```text
tests/test_audit_calculations.py::test_uk_tax_bands_independently_derived
```

---

### 3.5 Payment parsing

```text
parse_payment_money("(£1,234.56)") = -123456
parse_payment_money("1,234")       = 123400
parse_payment_money("—")           = 0
```

More than two decimals are rejected.

Verified in:

```text
tests/test_audit_calculations.py::test_money_parsing_and_signed_rounding
```

---

### 3.6 Backup round-trip

A synthetic backup with one order, one expense, and one attachment must
contain:

```text
ledger.db
manifest.json
uploads/receipt.txt
```

Manifest counts:

```text
orders = 1
expenses = 1
attachments = 1
```

Restore must reproduce the database and upload. A malicious tar entry named
`../outside.txt` must be rejected.

Verified in:

```text
tests/test_audit_calculations.py::test_backup_manifest_roundtrip_and_path_traversal_rejection
```

---

## 4. Edge cases covered

- Fully refunded orders.
- Partially refunded orders.
- Cancelled orders.
- Negative payment fees.
- Pending payouts.
- Multiple platforms with different fees.
- Zero turnover.
- Zero profit.
- Loss year followed by profit year.
- Multiple consecutive years.
- Custom allowance larger than profit.
- More than two decimal places in money input.
- Negative user money input.
- Path traversal in backup archives.
- Invalid custom currency.
- Invalid custom export date.
- Missing checksum URL.
- Payment-only year.
- Mixed-currency import rejection and legacy mixed-currency warning.
- Overlapping Etsy Direct Checkout/statement sales.
- Pending payout reimported as deposited.
- Manual payout followed by matching CSV deposit.
- Etsy adjusted gross/fee/net columns.
- Tampered backup manifest.
- Failed restore rollback.
- Profile-aware Australian/US tax-year periods.
- Updater architecture and size mismatch.

---

## 5. Regression requirements

Before changing any calculation:

1. Read `docs/ai-handover/CALCULATIONS_REFERENCE.md`.
2. Read the relevant function and its callers.
3. Identify all UI/export paths affected.
4. Run the full suite.
5. Add or update an independent expected-value test.
6. Do not copy the implementation to generate the expected value.

Before changing CSV import:

1. Test unrelated files.
2. Test the same order across multiple files.
3. Test orders + financial report.
4. Test orders + shipping report.
5. Test pending and completed payouts.
6. Test duplicate and error rows.

Before changing tax:

1. Test UK 20%, 40%, 45%, and 0%.
2. Test loss carry-forward.
3. Test custom rate and allowance.
4. Test each market profile.
5. Test year boundaries.
6. Run tax export and inspect the generated PDF/XLSX/ZIP.

Before changing backup/restore:

1. Create a backup.
2. Restore it into a clean data directory.
3. Verify database, uploads, and manifest.
4. Test a corrupt archive.
5. Test path traversal.
6. Test retention.

Before changing the updater:

1. Mock GitHub responses.
2. Test available and unavailable releases.
3. Test matching and mismatching checksums.
4. Test missing checksum.
5. Verify host command uses `cwd="/"`.
6. Do not perform a real update in tests.

---

## 6. Known test gaps

The following behaviours still lack direct automated coverage or use
synthetic-only fixtures:

- High-load/multi-thread concurrent backup and attachment mutation.
- Multi-process backup/restore interleaving and hard-crash recovery.
- Real Etsy exports with populated adjusted columns or varying formats.
- Real multi-currency exports.
- Real `flatpak-spawn --host` updater portal integration.
- Historical tax-rate sets.
- Full PDF/XLSX numeric reconciliation beyond selected values.
- Very large ledger performance.

These are documented in `KNOWN_ISSUES.md`.

---

## 7. Running the application for manual testing

Headless server:

```bash
python desktop_launcher.py --server-only --data-dir /tmp/numden-test --port 8797
curl http://127.0.0.1:8797/healthz
```

Expected response:

```json
{"status":"ok"}
```

Packaged app:

```bash
./build-flatpak.sh
flatpak install --user --reinstall --bundle dist/NumDen-<version>-x86_64.flatpak
flatpak run com.edd90k.NumDen
```

---

## 8. Test result record for the final follow-up

Executed on 2026-12-24 after the `0.2.6` fixes:

```text
python -m unittest discover -s tests
Ran 100 tests in 4.455s
OK
```

Additional checks:

```text
python -m compileall -q .
# passed

./build-flatpak.sh
# built NumDen-0.2.6-x86_64.flatpak successfully

desktop_launcher.py --server-only
# /healthz returned {"status":"ok"}
```

The original audit of `0.2.5` recorded 91 passing tests and no production code
modified during the audit itself. The follow-up fixes added the regression
suite and bumped the suite to 100 tests.
