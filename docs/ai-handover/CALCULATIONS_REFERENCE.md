# NumDen Calculations Reference

This document records every important calculation in NumDen, its formula,
units, rounding, limitations, and independent verification status.

**State:** updated after release `0.2.6` (2026-12-24).  
All monetary values are stored as **integer cents**. No floats are used for
ledger arithmetic. Percentages are decimal strings converted through
`decimal.Decimal`. Rounding is `ROUND_HALF_UP` to whole cents.

---

## 1. Money parsing and formatting

### 1.1 `parse_money` — non-negative user input

**Source:** `app.py::parse_money`  
**Purpose:** Convert user-entered money strings to integer cents.

Inputs:

- `raw`: user string.
- `required`: whether blank is an error.

Output:

- Integer cents, always non-negative.

Accepted ordinary formats:

```text
12.50
12,50
1,234.56
1.234,56
£1,000
+12.50
```

Rules:

- Blank -> `0`, or error if `required=True`.
- Negative values are rejected.
- More than two decimal places are rejected.
- Maximum value is `9_999_999_999` cents (£99,999,999.99).
- Currency symbols/letters are stripped before parsing.

Formula:

```text
cents = ROUND_HALF_UP(Decimal(cleaned) * 100)
```

Verification: **VERIFIED for ordinary formats.**

Tests:

- `tests/test_audit_calculations.py::test_money_parsing_and_signed_rounding`
- `tests/test_app.py::test_parse_money`

Known limitations:

- `"1e3"` is accepted as `£13.00` and `"12abc34"` as `£1,234.00` because
  letters are stripped.
- Accounting parentheses are not accepted here; use signed payment parsing.

---

### 1.2 `parse_payment_money` — signed payment input

**Source:** `csv_import.py::parse_payment_money`  
**Purpose:** Parse signed payment/payout/fee values.

Output: signed integer cents.

Rules:

- Parentheses imply negative: `(12.50)` -> `-1250`.
- Leading `-` implies negative.
- Blank/dash/`N/A` -> `0`.
- More than two decimals are rejected.
- Sign and parentheses together negate (double-negate behaviour matches the
  implementation).

Verification: **VERIFIED.**

Tests:

- `tests/test_audit_calculations.py::test_money_parsing_and_signed_rounding`

---

### 1.3 `parse_import_money` — non-negative CSV money

**Source:** `csv_import.py::parse_import_money`

Convert order/expense CSV values to non-negative cents. It strips currency
characters and rejects negative results and more than two decimals.

Limitation: parentheses such as `(10.00)` are stripped and parsed as positive
`1000` instead of being rejected. Non-payment CSV inputs should not use
accounting parentheses.

---

### 1.4 Money formatting

**Source:** `app.py::money_to_input`, `app.py::format_money`

```text
money_to_input(cents) -> "-1234.56"
format_money(cents, symbol) -> "-£1,234.56"
```

Rules:

- Uses `divmod(abs(cents), 100)`.
- Thousands separators are inserted.
- Sign is placed before the currency symbol.

Verification: **VERIFIED.**

Limitation: `¥` is still formatted with two decimals although JPY has none;
all displays use the configured shop symbol.

---

## 2. Order net and dashboard summary

### 2.1 Per-order net

**Source:** `app.py::order_net_cents`

```text
status = lower(trim(status or "paid"))
if status == "cancelled":
    net = 0
elif status == "refunded" and refund <= 0:
    net = 0
else:
    net = max(0, total - refund)
```

Verification: **VERIFIED WITH LIMITATIONS.**

Limitation: legacy inconsistent `refunded` rows with a zero refund are handled
by the row helper; normal form validation prevents creating them.

---

### 2.2 Dashboard summary

**Source:** `app.py::compute_summary`, `app.py::compute_payment_summary`

Inputs:

- `start`, `end`: optional inclusive dates.
- Orders and expenses in the date range.
- Payment/payout rows in the same range.

Outputs include:

```text
order_count
turnover
order_shipping
order_fees
order_costs
logged_expenses
platform_extra_fees
total_expenses
left_over
avg_order
margin
```

Core formulas:

```text
order_count     = count(orders where lower(status) != 'cancelled')
turnover        = sum(max(0, total - refund)) for non-cancelled orders
order_costs     = sum(shipping) + sum(fees)   (including cancelled/refunded)
logged_expenses = sum(expense amounts by category bucket)
total_expenses  = order_costs + logged_expenses + platform_extra_fees
left_over       = turnover - total_expenses
avg_order       = round_half_up(turnover / order_count)
margin          = left_over / turnover * 100 if turnover > 0 else None
```

Verification: **VERIFIED.**

Independent fixture and test:

- `tests/test_audit_calculations.py::test_summary_refunds_payments_and_platform_fees`

Assumption:

- Shipping and fees for cancelled/refunded orders remain expenses. This is
  intentional; product copy should make it clear.

---

## 3. Payment and payout reconciliation

**Source:** `app.py::compute_payment_summary`, `csv_import.py`

### 3.1 Held and dead payouts

A payout is “held” when normalized status contains:

```text
pending
scheduled
in transit
failed
cancel
```

A payout is “dead” when normalized status contains `failed` or `cancel`.

Rules:

- Held payouts are excluded from `payout_total` and included in
  `payout_pending`.
- Failed/cancelled payout fees are excluded from `payout_fees`.
- Pending payout fees are still excluded from `payout_total` but included in
  the payout fee reconciliation unless marked failed/cancelled.

Verification: **VERIFIED WITH LIMITATIONS.**

---

### 3.2 Platform fee totals

For each case-insensitive platform group:

```text
txn_fees    = -sum(non-payout fee_cents)
payout_fees = -sum(dead-excluded payout fee_cents)

effective_fees =
    payout_fees if payout_fees > 0
    else txn_fees
```

Then:

```text
fees_by_platform = max(0, effective_fees + allocated_etsy_other_fees)

platform_extra_fees =
    sum(max(0, fees_by_platform - order_fees_for_same_platform))
```

Order fees by platform are accumulated using case-insensitive keys
(`Etsy` and `etsy` combine).

Verification: **VERIFIED WITH LIMITATIONS.**

Limitations:

1. Transaction and payout fees are never both added.
2. Only order-level fees are subtracted; manually logged platform-bill
   expenses can double-count imported payment fees (D-16).
3. Legacy mixed-currency rows are summed with a warning; new mixed-currency
   imports are rejected.

---

### 3.3 Etsy inferred selling fees

Global pool:

```text
global_non_net    = sum(all Etsy non-payout net_cents)
global_payout_net = sum(non-held Etsy payout net_cents)
payout_executed_count = count(non-held Etsy payouts)

if global_non_net > 0 and payout_executed_count > 0:
    etsy_other_total = max(0, global_non_net - global_payout_net)
else:
    etsy_other_total = 0
```

Period allocation:

```text
period_other =
    (period_non_net * etsy_other_total + global_non_net // 2)
    // global_non_net
```

Verification: **VERIFIED for complete, executed, non-overlapping data.**

Pending Etsy payouts no longer trigger fee inference; regression test:

- `tests/test_audit_fixes.py::test_pending_etsy_payout_is_not_treated_as_other_fees`

Additional limitations:

- Mixed currencies are not converted (warning only for legacy rows).
- Negative net periods can produce negative inferred fees.

---

### 3.4 Payment identity and deduplication

Full stored fingerprint:

```text
SHA256(platform, date, kind, reference, description,
       amount, fee, net, currency, status, occurrence)
```

The full fingerprint remains the exact-duplicate mechanism. Narrower identity
keys handle cross-export/status cases:

```text
sale:   (platform, sale, reference)
payout: (platform, payout, reference, date, net_cents)
manual payout fallback:
        (platform, payout, date, net_cents) for rows with empty fingerprint
```

Rules:

- Same platform/reference sale across Etsy Direct Checkout and monthly
  statement imports is treated as duplicate.
- A payout re-import with the same identity but a new status updates the
  existing row instead of inserting another.
- A manual payout with empty reference can match an imported CSV deposit by
  platform/date/net and is updated with the imported details.
- A non-empty currency that differs from the ledger currency is rejected at
  import. If the ledger already has multiple currencies, another currency not
  already present is still rejected.

Tests:

- `tests/test_audit_remaining_fixes.py::test_etsy_direct_checkout_and_statement_sale_are_deduplicated`
- `tests/test_audit_remaining_fixes.py::test_pending_payout_reimport_updates_instead_of_duplicating`
- `tests/test_audit_remaining_fixes.py::test_manual_payout_matches_csv_deposit_without_reference`
- `tests/test_audit_remaining_fixes.py::test_mixed_currency_payment_import_is_rejected`

Limitations:

- Overlapping sale dedupe is a heuristic based on platform + order reference;
  a platform export that emits multiple legitimate sale rows with the same
  order reference would need a more specific key.
- Payout identity includes date and net; a status change that also changes the
  date or net may still create another row.

---

## 4. UK sole-trader tax estimate

**Source:** `app.py::estimate_uk_tax`, `app.py::compute_tax_for_profile`

### 4.1 Percentage rounding

```text
tax_cents = ROUND_HALF_UP(amount_cents * rate_percent / 100)
```

Examples:

```text
percentage_cents(1001, 20) = 200
percentage_cents(1003, 20) = 201
```

Verification: **VERIFIED.**

---

### 4.2 Base rates 20%, 40%, 45%

If a main job exists, the selected marginal rate is applied to all positive
taxable profit:

```text
income_tax = taxable_profit * selected_rate
```

Class 4 NIC is calculated separately.

Verification: **VERIFIED.**

Independent example at £60,000:

```text
20%: income_tax = £12,000
40%: income_tax = £24,000
45%: income_tax = £27,000
Class 4 NIC = £2,456.60
```

---

### 4.3 Base rate 0% (no main job)

Constants:

```text
Personal allowance       = £12,570
Basic band               = £37,700
Higher-rate threshold   = £50,270
Additional threshold     = £125,140
Class 4 lower limit      = £12,570
Class 4 upper limit      = £50,270
Taper start              = £100,000
```

Personal allowance taper:

```text
taper_excess = max(0, profit - £100,000)
allowance    = max(0, £12,570 - floor(taper_excess / 2))
A            = max(0, profit - allowance)
```

Income tax bands:

```text
basic      = min(A, £37,700)
higher     = min(max(A - £37,700, 0), £74,870)
additional = max(A - £112,570, 0)

income_tax =
    20% * basic +
    40% * higher +
    45% * additional
```

Class 4 NIC:

```text
class4_main  = max(0, min(profit, £50,270) - £12,570)
class4_upper = max(0, profit - £50,270)
class4       = 6% * class4_main + 2% * class4_upper
```

Verification: **VERIFIED.**

Independently verified values:

```text
Profit £60,000:
    income_tax = £11,432.00
    class4     = £2,456.60

Profit £110,000:
    allowance tapers to £7,570
    income_tax = £33,432.00

Profit £125,700:
    income_tax = £37,740.00
    class4     = £3,770.60
```

Tests:

- `tests/test_audit_calculations.py::test_uk_tax_bands_independently_derived`
- `tests/test_audit_fixes.py::test_uk_base_rate_zero_applies_personal_allowance_taper`

Display limitation (L-05): the returned/displayed `taxable_profit` for the UK
band estimate is profit after losses before personal allowance; the tax
calculation itself applies the allowance/taper correctly.

---

### 4.4 Loss carry-forward

**Source:** `app.py::compute_tax_for_profile`

Earliest year discovery includes orders, expenses and payments:

```text
MIN(order_date UNION expense_date UNION payment_date)
```

For every earlier profile year:

```text
if profit < 0:
    loss_pool += -profit
elif profit > 0 and loss_pool > 0:
    loss_pool -= min(loss_pool, profit)
```

Current year:

```text
if profit < 0:
    loss_created = -profit
    loss_used = 0
    loss_carried_forward += loss_created
else:
    loss_used = min(loss_pool, profit)
    taxable_profit = profit - loss_used
```

Verification: **VERIFIED including payment-only years.**

Independent example:

```text
2025 loss = £100
2026 profit = £2,600
base rate = 40%

loss_brought_forward = £100
loss_used            = £100
taxable_profit       = £2,500
income_tax           = £1,000
class4               = £0
profit_after_tax     = £1,600
```

Tests:

- `tests/test_audit_calculations.py::test_tax_loss_carry_forward_and_custom_profile`
- `tests/test_audit_fixes.py::test_payment_only_years_are_discovered_for_loss_carry_forward`

Limitation: historic years use current rate thresholds, not historic rate
sets.

---

## 5. Custom tax estimate

**Source:** `app.py::estimate_custom_tax`

Inputs: profit after losses, custom percentage, optional annual allowance.

```text
allowance_applied = min(max(0, allowance), profit_after_losses)
taxable_profit    = profit_after_losses - allowance_applied
tax               = ROUND_HALF_UP(taxable_profit * rate / 100)
class4            = 0
```

Verification: **VERIFIED.**

Independent example:

```text
profit        = £2,500
loss used     = £100
allowance     = £200
custom rate   = 20.5%

taxable_profit = £2,300
tax            = £471.50
```

Test:

- `tests/test_audit_calculations.py::test_tax_loss_carry_forward_and_custom_profile`

Limitation (L-07): the full annual allowance is applied even to custom date
ranges and “all time” exports.

---

## 6. Tax year and period bounds

**Source:** `app.py::resolve_period`, `app.py::tax_profile_year_bounds`

| Profile | Bounds |
|---|---|
| UK | 6 April – 5 April |
| Calendar (Generic/US/Canada/EU/Custom) | 1 January – 31 December |
| Australia | 1 July – 30 June |
| New Zealand | 1 April – 31 March |

Verification: **VERIFIED.**

The quick “tax year” dashboard/ledger period now follows the selected market
profile:

- UK -> current UK tax year bounds and “UK tax year” label.
- Calendar/custom/annual profiles -> that profile's current-year bounds.
- Australia/New Zealand -> their fiscal-year bounds.

Tests:

- `tests/test_audit_calculations.py::test_tax_year_boundaries`
- `tests/test_audit_remaining_fixes.py::test_tax_year_dashboard_period_uses_selected_market_profile`

Limitations:

- Historic years use current document rate sets.
- The default-period selector label is profile-aware, but “UK tax year” wording
  in generic documentation still describes the default UK profile.

---

## 7. CSV import calculations

### 7.1 Shopify orders

**Source:** `csv_import.py::_parse_order_rows`

```text
gross = Total
total = max(0, gross - max(0, Outstanding Balance))
```

Unrecognized non-empty status values emit a warning and fall back to paid
unless cancellation/refund markers are present.

Verification: **VERIFIED WITH LIMITATIONS.**

Limitations:

- Unrecognized statuses are warned about but still treated as paid; users must
  check preview warnings.
- Fees/shipping are not inferred from customer-paid shipping columns.

---

### 7.2 Etsy orders

With an `Order Value` column:

```text
total = max(0, Order Value - Discount + Shipping - Shipping Discount)
gross = Order Total
```

Blank `Order Value` fallback:

```text
total = max(0, Order Total - Sales Tax)
```

Without `Order Value` but with `Sales Tax`:

```text
total = max(0, Order Total - Sales Tax)
```

Adjusted order totals/fees, when present in an Etsy orders export, adjust
turnover/refund or fee values.

Verification: **VERIFIED WITH LIMITATIONS.**

Tests:

- `tests/test_audit_fixes.py::test_etsy_blank_order_value_falls_back_to_total_minus_tax`
- `tests/test_audit_fixes.py::test_etsy_shipping_discount_reduces_turnover`

Legacy migration excludes Etsy rows from the gross-total promotion so
buyer-remitted tax/duty is not reintroduced.

---

### 7.3 Payment gross/fee/net

Shopify transactions:

```text
amount = Amount
fee    = -abs(Fee)
net    = Net if present, else amount + fee
```

Shopify payouts:

```text
amount = Charges
fee    = -abs(Fees)
net    = Total
```

Etsy statement non-payouts:

```text
amount = signed Amount
fee    = signed Fees & Taxes
net    = Net if present, else amount + fee
```

Etsy Direct Checkout / Payments Sales:

```text
amount = Gross Amount
fee    = -abs(Fees)
net    = Net Amount if present, else amount + fee
```

When Etsy adjusted columns are non-blank:

```text
amount = Adjusted Gross
fee    = -abs(Adjusted Fees)
net    = Adjusted Net
```

Etsy deposits:

```text
amount = 0
fee    = 0
net    = Amount
```

NumDen payment CSV round-trip:

```text
fee = signed Fee (positive credit stays positive)
net = Net if present, else amount + fee
```

Verification: **VERIFIED WITH LIMITATIONS.**

Tests:

- `tests/test_audit_fixes.py::test_numden_payment_csv_preserves_positive_fee_credit`
- `tests/test_audit_remaining_fixes.py::test_etsy_sales_adjusted_columns_are_used`
- `tests/test_audit_remaining_fixes.py::test_mixed_currency_payment_import_is_rejected`

Limitations:

- Mixed currencies are rejected for new imports and warned for legacy data,
  not converted.
- Status changes and manual payouts are deduplicated by the identity rules in
  section 3.4; unusual date/net changes can still create separate rows.
- Etsy adjusted-field handling is verified with synthetic fixtures only.

---

### 7.4 Duplicate detection

Orders:

```text
key = (platform, normalized name, date, total)
```

Expenses:

```text
key = (date, normalized name, amount, vendor)
```

Payments:

- Full exact fingerprint described in section 3.4.
- Narrow identity keys for Etsy sale overlap and payout status/manual matches.

Same-batch orders plus financial/shipping updates:

- Newly staged orders receive negative batch-local IDs.
- Financial/shipping matchers target those IDs.
- Confirmation maps temporary IDs to real database IDs.

Verification: **VERIFIED.**

Test:

- `tests/test_audit_fixes.py::test_new_order_and_financial_update_in_one_csv_batch`

---

## 8. Backup archive calculations and restore

**Source:** `backup.py`, `app.py::extract_import_archive`, `app.py::_restore_archive`

A backup contains:

```text
ledger.db
manifest.json
uploads/
```

Manifest includes:

```text
counts: orders, expenses, notes, attachments, payments
files:  sorted upload filenames
```

Retention:

```text
keep newest BACKUP_KEEP archives
```

Verification: **VERIFIED.**

Tests:

- `tests/test_audit_calculations.py::test_backup_manifest_roundtrip_and_path_traversal_rejection`
- `tests/test_audit_remaining_fixes.py::test_backup_manifest_mismatch_is_rejected`
- `tests/test_audit_remaining_fixes.py::test_failed_restore_rolls_back_live_database_and_uploads`

Rules and hardening:

- SQLite snapshot uses the backup API.
- Backup and upload writes/deletes share `backup.data_lock`.
- Symlinked upload files are skipped.
- Nested ZIP size is checked before copy.
- Restore validates archive members, manifest file list, DB counts and
  attachment presence before swapping.
- Restore keeps a safety archive and a rollback directory; on a staged swap
  failure live DB/uploads are moved back.
- Restore retention keeps at least two archives.
- Corrupt newest archives trigger a fresh backup reminder/creation.

Remaining limitations:

- Locking is in-process (the normal Gunicorn threaded server).
- A hard crash during the multi-file swap can leave a recovery directory;
  the safety archive is still available.
- Extra unreferenced upload files are allowed in a backup.

---

## 9. Tax export calculations

**Source:** `tax_export.py`

XLSX conversion:

```text
pounds = round(cents / 100.0, 2)
```

All source values are integer cents, so this does not introduce a third
decimal. PDF/XLSX summary uses the same `compute_summary()` and
`compute_tax_for_profile()` outputs as the dashboard.

Verification: **VERIFIED for numeric conversion.**

Hardening and limitations:

- Export generation is serialized with `_EXPORT_LOCK`.
- Custom currency symbols are XML-escaped in `styles.xml`.
- Missing attachment files are skipped and reported with separate copied vs
  missing counts in PDF/XLSX/ZIP results.
- Mixed-currency legacy data adds a warning note to the tax pack.
- Non-shop payment currencies are still formatted with the shop currency
  symbol (no conversion).
- Missing custom export dates raise a validation error.

Tests:

- `tests/test_audit_fixes.py::test_custom_currency_quote_produces_valid_xlsx_xml`
- `tests/test_audit_fixes.py::test_invalid_custom_export_dates_are_rejected`

---

## 10. Export period selection

**Source:** `app.py::resolve_export_period`

Supported terms:

```text
year:<year>
all
custom
```

Verification: **VERIFIED for valid dates.**

Rules:

- Custom export requires both `from` and `to`.
- Impossible dates (for example `2026-02-30`) raise `ValueError`.
- `from > to` is normalised by swapping.
- Year discovery includes orders, expenses and payments.

Test:

- `tests/test_audit_fixes.py::test_invalid_custom_export_dates_are_rejected`

---

## 11. Updater checksum, architecture, size and installation

**Source:** `updater.py`

Expected flow:

1. Select versioned `.flatpak` release asset and `.sha256` asset.
2. Require a checksum URL; download the checksum text and extract a 64-hex
   digest.
3. Validate the asset filename declares an architecture token matching this
   machine (`x86_64`/`aarch64` aliases).
4. Validate declared asset size (if provided) and the `1 GiB` maximum.
5. Download to `<data-dir>/updates`.
6. Check actual download size against the asset size and `1 GiB` limit.
7. Compute SHA-256 and compare.
8. Install through `flatpak-spawn --host`.
9. Use host-safe `cwd="/"`.
10. Remove downloaded bundle after install.

Verification:

- Checksum match/mismatch and host cwd: `tests/test_updater.py`.
- Missing checksum, wrong architecture and size mismatch:
  `tests/test_audit_fixes.py::test_updater_rejects_missing_checksum`,
  `tests/test_audit_remaining_fixes.py::test_updater_rejects_architecture_and_size_mismatch`.

Limitation:

- The checksum text is not explicitly bound to the asset filename when a
  `.sha256` document contains multiple entries or another filename.

---

## 12. Verification status summary

| Calculation / area | Status |
|---|---|
| Money parsing ordinary formats | VERIFIED |
| Malformed `parse_money` letters | KNOWN LOW LIMITATION (L-01) |
| Signed payment parsing | VERIFIED |
| Non-payment import parentheses | KNOWN LOW LIMITATION (L-02) |
| Money formatting | VERIFIED (JPY decimal limitation) |
| Order net | VERIFIED |
| Dashboard summary | VERIFIED |
| Payment/payout totals | VERIFIED WITH LIMITATIONS |
| Etsy fee inference | VERIFIED; pending payout fixed |
| Etsy sale overlap / payout status / manual payout dedupe | VERIFIED synthetic fixtures |
| Mixed currencies | IMPORT GUARD + LEGACY WARNING; no conversion |
| UK base-rate tax | VERIFIED WITH LIMITATIONS |
| UK allowance taper | VERIFIED |
| Loss carry-forward | VERIFIED incl. payment-only years |
| Custom tax | VERIFIED; partial-range allowance limitation L-07 |
| Tax-year bounds | VERIFIED; profile-aware quick period |
| Historic tax rate sets | LIMITATION |
| CSV Shopify totals/statuses | VERIFIED WITH WARNINGS |
| CSV Etsy totals | VERIFIED WITH LIMITATIONS |
| Adjusted Etsy payment columns | VERIFIED synthetic fixture only |
| CSV duplicate detection and same-batch updates | VERIFIED |
| Backup archive/manifest/restore | VERIFIED with process-crash caveat |
| Tax export numeric conversion | VERIFIED |
| Custom currency XML | VERIFIED |
| Invalid custom export dates | VERIFIED |
| Updater checksum/architecture/size | VERIFIED; filename-binding limitation |
