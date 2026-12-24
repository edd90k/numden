# NumDen Calculations Reference

This document records every important calculation in NumDen, its formula,
units, rounding, limitations, and independent verification status.

All monetary values are stored as **integer cents**. No floats are used for
ledger arithmetic. Percentages are decimal strings converted through
`decimal.Decimal`. Rounding is `ROUND_HALF_UP` to whole cents.

---

## 1. Money parsing and formatting

### 1.1 `parse_money` — non-negative user input

**Source:** `app.py:675-732`  
**Purpose:** Convert user-entered money strings to integer cents.

Inputs:

- `raw`: user string.
- `required`: whether blank is an error.

Output:

- Integer cents, always non-negative.

Accepted formats:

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
- Arbitrary non-numeric characters are stripped before parsing.

Formula:

```text
cents = ROUND_HALF_UP(Decimal(cleaned) * 100)
```

Verification: **VERIFIED**

Independent tests:

- `tests/test_audit_calculations.py::test_money_parsing_and_signed_rounding`

Limitations:

- `"1e3"` is accepted as `£13.00` because the `e` is stripped.
- `"12abc34"` is accepted as `£1,234.00`.
- Accounting parentheses are not accepted here; use payment parsing for that.

---

### 1.2 `parse_payment_money` — signed payment input

**Source:** `csv_import.py:714-755`  
**Purpose:** Parse signed payment/payout/fee values.

Output:

- Signed integer cents.

Rules:

- Parentheses imply negative: `(12.50)` -> `-1250`.
- Leading `-` implies negative.
- Blank/dash/`N/A` -> `0`.
- More than two decimals are rejected.

Verification: **VERIFIED**

Independent tests:

- `tests/test_audit_calculations.py::test_money_parsing_and_signed_rounding`

---

### 1.3 Money formatting

**Source:** `app.py:630-639`

```text
money_to_input(cents) -> "-1234.56"
format_money(cents, symbol) -> "-£1,234.56"
```

Rules:

- Uses `divmod(abs(cents), 100)`.
- Thousands separators are inserted.
- Sign is placed before the currency symbol.

Verification: **VERIFIED**

Example:

```text
format_money(-123456, "£") == "-£1,234.56"
```

Limitation:

- `¥` is still formatted with two decimals even though JPY has none.

---

## 2. Order net and dashboard summary

### 2.1 Per-order net

**Source:** `app.py:642-653`

```text
if status == "cancelled":
    net = 0
elif status == "refunded" and refund <= 0:
    net = 0
else:
    net = max(0, total - refund)
```

Units: cents.

Verification: **VERIFIED WITH LIMITATIONS**

Limitation:

- Summary SQL does not special-case `refunded` with zero refund exactly the
  same way. This only matters for legacy/inconsistent data because normal
  validation prevents a refunded row with zero refund.

---

### 2.2 Dashboard summary

**Source:** `app.py:1816-1945`

Inputs:

- `start`, `end`: optional inclusive dates.
- All orders and expenses in the date range.
- All payment/payout rows in the same range.

Outputs:

- `order_count`
- `turnover`
- `order_shipping`
- `order_fees`
- `order_costs`
- `logged_expenses`
- `platform_extra_fees`
- `total_expenses`
- `left_over`
- `avg_order`
- `margin`

Core formulas:

```text
order_count     = count(non-cancelled orders)
turnover        = sum(max(0, total - refund)) for non-cancelled orders
order_costs     = sum(shipping) + sum(fees)
logged_expenses = sum(expense amounts by category bucket)
total_expenses  = order_costs + logged_expenses + platform_extra_fees
left_over       = turnover - total_expenses
avg_order       = round_half_up(turnover / order_count)
margin          = left_over / turnover * 100 if turnover > 0 else None
```

Verification: **VERIFIED**

Independent fixture:

```text
5 non-cancelled orders
6 total orders including cancelled
Etsy and Shopify payment rows
Pending payout
PayPal payout fee
```

Expected and observed:

```text
order_count          = 5
turnover             = 964_500 cents
order_costs          = 1_300 cents
logged_expenses      = 375_000 cents
platform_extra_fees  = 800 cents
total_expenses       = 377_100 cents
left_over            = 587_400 cents
avg_order            = 192_900 cents
payment_turnover     = 4_500 cents
payout_total         = 61_700 cents
payout_pending       = 1_200 cents
```

Test:

- `tests/test_audit_calculations.py::test_summary_refunds_payments_and_platform_fees`

Assumption:

- Shipping and fees for cancelled/refunded orders remain expenses. This is
  intentional but should be documented in product copy.

---

## 3. Payment and payout reconciliation

**Source:** `app.py:1697-1813`

### 3.1 Held payouts

A payout is “held” when normalized status contains:

```text
pending
scheduled
in transit
failed
cancel
```

Held payouts are excluded from `payout_total`, but their fee is still counted.

Verification: **VERIFIED WITH LIMITATIONS**

Limitations:

- `failed` and `cancelled` payouts are included in “pending payouts”.
- Held payout fees still affect expenses.

---

### 3.2 Platform fee totals

For each platform:

```text
txn_fees    = -sum(non-payout fee_cents)
payout_fees = -sum(payout fee_cents)

effective_fees =
    payout_fees if payout_fees > 0
    else txn_fees
```

Then:

```text
fees_by_platform = max(0, effective_fees + allocated_etsy_other_fees)
```

Finally:

```text
platform_extra_fees =
    sum(max(0, fees_by_platform - order_fees_for_same_platform))
```

Verification: **VERIFIED WITH LIMITATIONS**

Limitations:

1. Transaction and payout fees are never added together.
2. Only order-level fees are subtracted; expenses logged as platform bills can
   be double-counted.
3. Platform case differences can overwrite each other in the order-fee map.

---

### 3.3 Etsy inferred selling fees

Global pool:

```text
global_non_net    = sum(all Etsy non-payout net_cents)
global_payout_net = sum(non-held Etsy payout net_cents)
payout_count      = count(all Etsy payouts)

if global_non_net > 0 and payout_count > 0:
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

Confirmed defect for pending payouts:

```text
Etsy sale net  = 9_800 cents
Pending payout = 9_800 cents
Executed       = 0
```

Current output:

```text
payment_other_fees = 9_800 cents
payment_balance    = 0
payout_pending      = 9_800 cents
```

Desired output:

```text
payment_other_fees = 0
payment_balance    = 9_800
payout_pending      = 9_800
```

Known-defect test:

- `tests/test_audit_fixes.py::test_pending_etsy_payout_is_not_treated_as_other_fees`

Additional limitations:

- Overlapping Etsy Direct Checkout and statement sales are not deduplicated by
  order reference.
- Mixed currencies are summed.
- Negative net periods can produce negative inferred fees.

---

## 4. UK sole-trader tax estimate

### 4.1 Percentage rounding

**Source:** `app.py:926-930`

```text
tax_cents = ROUND_HALF_UP(amount_cents * rate_percent / 100)
```

Examples:

```text
percentage_cents(1001, 20) = 200
percentage_cents(1003, 20) = 201
```

Verification: **VERIFIED**

---

### 4.2 Base rates 20%, 40%, 45%

**Source:** `app.py:933-977`

If a main job exists, the selected marginal rate is applied to all positive
taxable profit:

```text
income_tax = taxable_profit * selected_rate
```

Class 4 NIC is always calculated separately.

Verification: **VERIFIED**

Independent example at £60,000:

```text
20%: income_tax = £12,000
40%: income_tax = £24,000
45%: income_tax = £27,000
Class 4 NIC = £2,456.60
```

---

### 4.3 Base rate 0% (no main job)

Current constants:

```text
Personal allowance       = £12,570
Basic band               = £37,700
Higher-rate threshold   = £50,270
Additional threshold     = £125,140
Class 4 lower limit      = £12,570
Class 4 upper limit      = £50,270
```

Formula:

```text
A = max(0, profit - £12,570)

basic      = min(A, £37,700)
higher     = min(max(A - £37,700, 0), £74,870)
additional = max(A - £112,570, 0)

income_tax =
    20% * basic +
    40% * higher +
    45% * additional

class4_main  = max(0, min(profit, £50,270) - £12,570)
class4_upper = max(0, profit - £50,270)

class4 =
    6% * class4_main +
    2% * class4_upper
```

Verification: **VERIFIED WITH LIMITATIONS**

Independently verified values:

```text
Profit £60,000:
    income_tax = £11,432.00
    class4     = £2,456.60

Profit £125,700:
    income_tax = £37,740.00
    class4     = £3,770.60
```

Confirmed limitation:

- The personal allowance taper above £100,000 is not implemented.

At £110,000:

```text
Current income_tax = £31,432
Correct income_tax = £33,432
Understatement    = £2,000
```

Known-defect test:

- `tests/test_audit_fixes.py::test_uk_base_rate_zero_applies_personal_allowance_taper`

---

### 4.4 Loss carry-forward

**Source:** `app.py:1145-1282`

For every earlier year:

```text
if profit < 0:
    loss_pool += -profit
elif profit > 0 and loss_pool > 0:
    loss_pool -= min(loss_pool, profit)
```

Current-year loss:

```text
if profit < 0:
    loss_created = -profit
    loss_used = 0
    loss_carried_forward += loss_created
else:
    loss_used = min(loss_pool, profit)
    taxable_profit = profit - loss_used
```

Verification: **VERIFIED for orders/expenses only.**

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

Test:

- `tests/test_audit_calculations.py::test_tax_loss_carry_forward_and_custom_profile`

Confirmed limitation:

- Payment-only years are ignored when finding the earliest year and when
  listing historical year options.

Known-defect test:

- `tests/test_audit_fixes.py::test_payment_only_years_are_discovered_for_loss_carry_forward`

---

## 5. Custom tax estimate

**Source:** `app.py:1093-1111`

Inputs:

- Profit after losses.
- Custom rate percentage.
- Optional annual allowance.

Formula:

```text
allowance_applied = min(max(0, allowance), profit_after_losses)
taxable_profit    = profit_after_losses - allowance_applied
tax               = ROUND_HALF_UP(taxable_profit * rate / 100)
class4            = 0
```

Verification: **VERIFIED**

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

Limitation:

- The full annual allowance is applied even to custom date ranges and “all
  time” exports.

---

## 6. Tax year and period bounds

**Source:** `app.py:848-923`, `app.py:1304-1456`

| Profile | Bounds |
|---|---|
| UK | 6 April – 5 April |
| Calendar | 1 January – 31 December |
| Australia | 1 July – 30 June |
| New Zealand | 1 April – 31 March |

Verification: **VERIFIED**

Tests:

- `tests/test_audit_calculations.py::test_tax_year_boundaries`
- `tests/test_app.py::test_uk_tax_year_helpers_and_pure_estimate`

Limitations:

- Historic years do not select historic rate sets.
- The dashboard’s “UK tax year” display period is always UK bounds even when a
  non-UK profile is selected.

---

## 7. CSV import calculations

### 7.1 Shopify orders

**Source:** `csv_import.py:372-625`

```text
gross = Total
total = max(0, gross - max(0, Outstanding Balance))
```

Verification: **VERIFIED**

Limitation:

- Unrecognized financial statuses such as `pending`, `authorized`, or
  `partially_paid` silently become `paid`.

---

### 7.2 Etsy orders

With an `Order Value` column:

```text
total = max(0, Order Value - Discount + Shipping)
gross = Order Total
```

Without `Order Value` but with `Sales Tax`:

```text
total = max(0, Order Total - Sales Tax)
```

Verification: **VERIFIED WITH LIMITATIONS**

Limitations:

- Blank `Order Value` produces a near-zero valid order.
- `Shipping Discount` is not included.
- Adjusted Direct Checkout refunds/fees are ignored.
- Legacy migration promotes gross total for Etsy rows, which can reintroduce
  buyer-remitted duties/taxes.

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

Etsy Direct Checkout:

```text
amount = Gross Amount
fee    = -abs(Fees)
net    = Net Amount if present, else amount + fee
```

Etsy deposits:

```text
amount = 0
fee    = 0
net    = Amount
```

Verification: **VERIFIED WITH LIMITATIONS**

Limitations:

- NumDen payment CSV round-trip forces every fee to `-abs(fee)`, destroying
  valid positive fee credits.
- Mixed currencies are summed.
- Status changes create new fingerprints.
- Manual payouts have empty fingerprints and are not deduplicated against
  imported deposits.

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

```text
fingerprint = SHA256(platform, date, kind, reference, description,
                    amount, fee, net, currency, status, occurrence)
```

Verification: **VERIFIED for ordinary duplicates.**

Confirmed defect:

- A new order staged from one CSV is remembered with placeholder id `0`.
  A financial or shipping CSV in the same batch matches that `0` and the update
  is silently skipped.

Known-defect test:

- `tests/test_audit_fixes.py::test_new_order_and_financial_update_in_one_csv_batch`

---

## 8. Backup archive calculations

**Source:** `backup.py:92-200`

A backup contains:

```text
ledger.db
manifest.json
uploads/
```

Manifest counts:

```text
orders
expenses
notes
attachments
payments
```

Retention:

```text
keep newest BACKUP_KEEP archives
```

Verification: **VERIFIED**

Independent test:

- `tests/test_audit_calculations.py::test_backup_manifest_roundtrip_and_path_traversal_rejection`

Limitations:

- DB and uploads are not one atomic snapshot.
- Restore is not transactional.
- Restore with `BACKUP_KEEP=1` can delete the pre-restore safety archive.
- Any `numden-*.tar.gz` file suppresses backup reminders, even if corrupt.

---

## 9. Tax export calculations

**Source:** `tax_export.py:820-1110`

XLSX conversion:

```text
pounds = round(cents / 100.0, 2)
```

Because all source values are integer cents, this does not introduce a third
decimal.

PDF/XLSX summary uses the same `compute_summary()` and `compute_tax_for_profile()`
outputs as the dashboard.

Verification: **VERIFIED for numeric conversion.**

Limitations:

- Payment rows with non-shop currencies are still formatted with the shop
  currency style.
- Missing attachment files are skipped, but the PDF heading still counts all
  indexed attachment rows.
- Same-period concurrent exports are not synchronized.
- A custom currency containing `"` produces invalid XLSX XML.

Known-defect test:

- `tests/test_audit_fixes.py::test_custom_currency_quote_produces_valid_xlsx_xml`

---

## 10. Export period selection

**Source:** `app.py:1304-1456`

Supported terms:

```text
year:<year>
all
custom
```

Verification: **VERIFIED for valid dates.**

Confirmed defect:

```text
from = 2026-02-30
to   = 2026-03-31
```

silently selects the current tax year instead of raising an error.

Known-defect test:

- `tests/test_audit_fixes.py::test_invalid_custom_export_dates_are_rejected`

---

## 11. Updater checksum and installation

**Source:** `updater.py:96-310`

Expected flow:

1. Select versioned `.flatpak` asset.
2. Download to `<data-dir>/updates`.
3. Fetch `.sha256`.
4. Compare SHA-256.
5. Install through `flatpak-spawn --host`.
6. Use host-safe `cwd="/"`.
7. Remove downloaded bundle.

Verification:

- Checksum matching and mismatch are tested in `tests/test_updater.py`.
- Host cwd is tested in `tests/test_updater.py`.

Confirmed defect:

- If no `.sha256` asset URL exists, installation proceeds without checksum
  verification.

Known-defect test:

- `tests/test_audit_fixes.py::test_updater_rejects_missing_checksum`

Additional limitations:

- Download size is not bounded.
- Architecture is inferred from the asset name, not validated.
- Checksum text is not bound to a filename.

---

## 12. Verification status summary

| Calculation | Status |
|---|---|
| Money parsing | VERIFIED |
| Signed payment parsing | VERIFIED |
| Money formatting | VERIFIED |
| Order net | VERIFIED WITH LIMITATIONS |
| Dashboard summary | VERIFIED |
| Payment/payout totals | VERIFIED WITH LIMITATIONS |
| Etsy fee inference | VERIFIED with complete data; SUSPECTED DEFECT with pending payouts |
| UK base-rate tax | VERIFIED WITH LIMITATIONS |
| UK allowance taper | INCORRECT above £100,000 |
| Loss carry-forward | VERIFIED for orders/expenses; INCORRECT for payment-only years |
| Custom tax | VERIFIED |
| Year bounds | VERIFIED |
| CSV Shopify totals | VERIFIED WITH LIMITATIONS |
| CSV Etsy totals | VERIFIED WITH LIMITATIONS |
| CSV duplicate detection | VERIFIED with unrelated files; INCORRECT for same-batch updates |
| Backup archive | VERIFIED |
| Backup snapshot atomicity | SUSPECTED DEFECT |
| Tax export numeric conversion | VERIFIED |
| Custom currency XML | INCORRECT for `"` |
| Invalid custom export dates | INCORRECT |
| Updater checksum | INCORRECT when checksum asset is absent |
