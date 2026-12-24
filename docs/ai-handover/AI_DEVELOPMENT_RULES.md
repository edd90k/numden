# AI Development Rules for NumDen

These rules exist to prevent a future AI agent from accidentally breaking
financial calculations or existing behaviour. They are not suggestions.

---

## 1. Read before changing

Before modifying anything, read:

1. `docs/ai-handover/MASTER_CONTEXT.md`
2. `docs/ai-handover/CALCULATIONS_REFERENCE.md`
3. `docs/ai-handover/KNOWN_ISSUES.md`
4. The exact production function you intend to change
5. Every caller of that function

If your task is “make a small UI tweak,” you may skip the calculation
reference. If your task touches money, tax, totals, CSV import, backup,
restore, or export, you must read all of the above.

---

## 2. Files that must not be changed casually

Treat these files as high-risk:

```text
app.py
csv_import.py
tax_export.py
backup.py
updater.py
desktop_launcher.py
tests/test_app.py
tests/test_audit_fixes.py
tests/test_audit_remaining_fixes.py
```

Inside `app.py`, these functions are especially sensitive:

```text
parse_money
format_money
order_net_cents
resolve_period
date_filter
uk_tax_year_for_date
tax_profile_year_bounds
percentage_cents
estimate_uk_tax
estimate_custom_tax
compute_payment_summary
compute_summary
compute_tax_for_profile
build_tax_export_data
extract_import_archive
_prepare_database
```

Inside `backup.py`, these functions are especially sensitive:

```text
create_backup
_create_backup_locked
backup_due
data_lock
```

Inside `csv_import.py`, these functions are especially sensitive:

```text
parse_import_money
parse_payment_money
parse_import_date
_parse_order_rows
_parse_payment_rows
_parse_shipping_rows
_parse_financial_rows
order_effective_cents
order_dedupe_keys
expense_dedupe_keys
payment_base_key
payment_fingerprint
payment_identity_keys
mark_duplicates
mark_shipping_matches
mark_financial_matches
```

---

## 3. Calculation rules that must be preserved

1. **Never use floats for stored money.**
   - All money is integer cents.
   - Use `Decimal` only for input parsing and percentage arithmetic.
   - Never convert cents to `float` before storing or summing.

2. **Use `ROUND_HALF_UP`, not banker’s rounding.**
   - `percentage_cents()` is the canonical tax rounding helper.
   - Do not replace it with `round()`.

3. **Do not silently change tax formulas.**
   - UK tax is an estimate, but its current arithmetic is deliberately
     documented and tested.
   - The £100,000 allowance taper is implemented. If you change any tax
     formula, update both `CALCULATIONS_REFERENCE.md` and the independent
     regression tests.

4. **Do not change the meaning of `total_cents`.**
   - It is seller turnover after platform-specific exclusions.
   - `gross_total_cents` is the original customer total.
   - Do not swap them.

5. **Do not add payouts to turnover.**
   - Payouts are cash received, not sales.

6. **Do not count a fee twice without explicit user intent.**
   - Current behaviour already has known double-count risks. Do not add more.

7. **Do not change CSV fingerprints casually.**
   - Fingerprints control duplicate detection.
   - Any change can cause duplicate imports or lost updates.

8. **Do not change backup archive layout without updating restore.**
   - A backup must remain a `.tar.gz` containing `ledger.db`,
     `manifest.json`, and `uploads/`.

9. **Do not remove security controls.**
   - CSRF
   - security headers
   - archive path validation
   - upload filename validation

10. **Do not remove tax-responsibility wording.**
    - The app explicitly states that figures are estimates and are not tax
      advice.

---

## 4. Required tests before modifying calculations

Before changing any calculation:

```bash
python -m unittest discover -s tests
```

Then add or update an independent test that:

1. Uses a hand-derived expected value.
2. Does not copy the implementation.
3. Covers normal, boundary, and invalid input.
4. Covers the UI/export path affected, not just the helper function.

Minimum cases for money changes:

```text
0
0.00
0.005
12.50
12,50
1,234.56
1.234,56
-12.50
(12.50)
very large value
blank
```

Minimum cases for tax changes:

```text
profit 0
small profit
loss year
profit after loss
base rate 20
base rate 40
base rate 45
base rate 0
custom rate
custom allowance > profit
each supported market profile
each supported year mode
```

Minimum cases for payment changes:

```text
sale
refund
fee
adjustment
tax
payout
pending payout
failed payout
mixed platforms
Etsy and Shopify together
```

---

## 5. Required tests after modifying calculations

Run the full suite again:

```bash
python -m unittest discover -s tests
```

Expected current baseline:

```text
Ran 100 tests
OK
```

There are no expected-failure tests in the current suite. If you add a new
confirmed defect, document it in `KNOWN_ISSUES.md` and add a focused regression
test; do not weaken or remove an existing audit regression test. When fixing a
documented defect, update `KNOWN_ISSUES.md` and
`CALCULATIONS_REFERENCE.md` and run the full suite again.

---

## 6. CSV import safety rules

Before changing import behaviour, test all of these combinations:

1. One order CSV.
2. One payment CSV.
3. One shipping CSV.
4. One financial CSV.
5. Order + unrelated payment.
6. Order + duplicate order.
7. New order + financial update in the same batch.
8. New order + shipping update in the same batch.
9. Pending payout.
10. Completed payout.
11. Pending payout re-imported as completed.
12. Manual payout + matching CSV payout.
13. Etsy statement + Direct Checkout overlap.
14. Refunded Etsy sale.
15. Mixed currencies.

Do not assume “the preview looks right.” Confirm the database after the
confirmation POST.

---

## 7. Backup and restore safety rules

Before changing backup code:

1. Create a backup.
2. Inspect every archive member.
3. Restore into a clean data directory.
4. Confirm database rows and uploads.
5. Test a corrupt archive.
6. Test path traversal.
7. Test retention.
8. Test restore failure after live swap.
9. Test concurrent backup and attachment mutation if feasible.

Never call `tar.extractall()` on user-supplied archives.

---

## 8. UI change rules

Frontend changes must not alter calculation semantics.

Before changing `static/app.js` or templates:

1. Verify no calculation is duplicated in JavaScript.
2. Verify forms still submit the same field names.
3. Verify CSRF fields remain intact.
4. Verify export and ledger routes still receive the same query parameters.
5. Run the full suite.

Client-side code is presentational. It must not become a second calculation
engine.

---

## 9. Coding conventions

1. Python 3.12.
2. Standard library first.
3. No ORM.
4. No new runtime dependency without a strong reason.
5. Keep functions pure where practical.
6. Use integer cents.
7. Use `Decimal` for parsing percentages.
8. Use descriptive names.
9. Do not introduce TypeScript, bundlers, React, or a build pipeline.
10. Do not split `app.py` unless a behavioural-preserving refactor is
    explicitly authorized.

---

## 10. Database rules

1. Never change a table without a migration.
2. Never assume an existing user’s database has the newest columns.
3. Always test migration from an old backup.
4. Preserve old data.
5. Do not rename existing tables or columns.
6. New columns must have safe defaults.
7. Keep `CHECK` constraints compatible with old SQLite backups.

---

## 11. Release rules

Before tagging a release:

1. Update `version.py`.
2. Update `CHANGELOG.md`.
3. Update Flatpak metainfo release notes.
4. Run the full test suite.
5. Build the Flatpak bundle.
6. Verify the bundle installs.
7. Commit, tag, and push.
8. Confirm GitHub Actions succeeds.
9. Confirm release assets exist.

Do not tag a release with failing tests or unverified fixes. Run the full
suite and build the Flatpak before tagging.

---

## 12. Documentation update requirements

If you change any of the following, update the corresponding handover file:

| Change | Required update |
|---|---|
| Money parsing | `CALCULATIONS_REFERENCE.md` |
| Tax formula | `CALCULATIONS_REFERENCE.md` |
| Summary formula | `CALCULATIONS_REFERENCE.md` |
| Payment reconciliation | `CALCULATIONS_REFERENCE.md` |
| CSV import | `CALCULATIONS_REFERENCE.md`, `KNOWN_ISSUES.md` |
| Backup/restore | `ARCHITECTURE.md`, `KNOWN_ISSUES.md` |
| Tax export | `CALCULATIONS_REFERENCE.md` |
| Updater | `ARCHITECTURE.md`, `KNOWN_ISSUES.md` |
| New defect | `KNOWN_ISSUES.md` + focused regression test |
| Defect fix | `KNOWN_ISSUES.md` + update/remove resolved entry + `CALCULATIONS_REFERENCE.md` |
| Test commands | `TESTING_REFERENCE.md` |
| Architecture | `ARCHITECTURE.md`, `MASTER_CONTEXT.md` |

---

## 13. Things you must not do

1. Do not rewrite calculations to make tests pass.
2. Do not weaken tests to hide a regression.
3. Do not convert cents to pounds as floats.
4. Do not remove the “estimate only” disclaimers.
5. Do not assume Shopify and Etsy CSV columns have stable meanings.
6. Do not trust a preview page without checking the database.
7. Do not modify user data during tests.
8. Do not use real personal CSV exports as test fixtures.
9. Do not push directly to `main` without running tests.
10. Do not change the Flatpak app ID.
