# NumDen — Current Handover

**Date:** 2026-12-24  
**Version in tree:** `0.2.5`  
**Base commit before this work:** `f3f598b` (`v0.2.4`)  
**Current state:** fixes implemented, full test suite passing, committed, pushed, and released as `v0.2.5`

---

## 1. What was being done

The requested work was:

1. Audit the entire application.
2. Identify and independently verify all calculations and defects.
3. Create a permanent AI handover under `docs/ai-handover/`.
4. Fix the defects found.
5. Bump the version, push, tag, and build a new release.

The audit, fixes, tests, release build, push, tag, and GitHub Actions workflow are complete.

---

## 2. Completed work

### 2.1 Independent audit

Created:

```text
docs/ai-handover/
├── MASTER_CONTEXT.md
├── CALCULATIONS_REFERENCE.md
├── ARCHITECTURE.md
├── TESTING_REFERENCE.md
├── KNOWN_ISSUES.md
├── AI_DEVELOPMENT_RULES.md
└── AUDIT_REPORT.md
```

The audit independently verified:

- Money parsing and formatting.
- Dashboard summary arithmetic.
- Payment and payout reconciliation.
- UK 20%, 40%, and 45% tax calculations.
- UK 0% band arithmetic below £100,000.
- Class 4 NIC.
- Custom tax calculations.
- Loss carry-forward.
- UK/Australia/New Zealand tax-year bounds.
- Backup archive structure and restore.
- Archive path traversal rejection.
- Updater host working-directory behaviour.
- Same-page scroll preservation.

### 2.2 New regression suites

Created:

```text
tests/test_audit_calculations.py
tests/test_audit_fixes.py
```

These use hand-derived expected values rather than copying the implementation.

Current suite result:

```text
Ran 91 tests in 4.062s

OK
```

There are no expected failures. The former known-defect tests are now normal regression tests and all pass.

---

## 3. Fixes implemented in this working tree

### High-priority calculation/import fixes

1. **Pending Etsy payouts no longer become inferred fees.**
   - `compute_payment_summary` now requires an executed payout before
     inferring Etsy “other fees”.
2. **Same-batch CSV imports now reconcile a newly staged order.**
   - New staged orders use negative batch-local IDs.
   - Financial and shipping matchers can target them.
   - Confirmation maps those temporary IDs to real inserted IDs.
3. **UK 0% tax now applies the £100,000 personal-allowance taper.**
4. **Payment-only years now participate in year discovery and loss
   carry-forward.**
5. **Automatic updates now require a SHA-256 checksum URL.**
6. **Custom currency values are XML-escaped in XLSX styles.**
7. **Invalid custom tax-export dates now raise an error instead of silently
   selecting the current year.**

### Additional fixes

1. NumDen payment CSV round-trip now preserves positive fee credits.
2. Etsy blank `Order Value` now falls back to `Order Total − Sales Tax`.
3. Etsy `Shipping Discount` is now subtracted from turnover.
4. Order fees now accumulate correctly when platform names differ only by
   letter case.
5. Unrecognized Shopify financial statuses now produce an import warning.
6. Failed and cancelled payout fees are excluded from expense reconciliation.
7. Missing tax-pack attachments are now reported instead of counted as copied.
8. Nested ZIP backups are size-checked before extraction.
9. Backup creation skips symlinked upload files.
10. Tax export generation is serialized with a lock.
11. Launcher port validation now handles `0`, negative, and out-of-range ports.
12. Relative `XDG_DATA_HOME` values are resolved to an absolute path.
13. Order status comparisons are now case-insensitive.
14. Legacy turnover migration excludes Etsy rows, preserving the intentional
    duty/tax exclusion.
15. Restore now retains both the pre-restore safety archive and the
    post-restore archive even when `BACKUP_KEEP=1`.
16. `backup_due()` ignores corrupt newest archives and requests a fresh backup.

---

## 4. Version and release state

`version.py` is already bumped to:

```text
0.2.5
```

`CHANGELOG.md`, `README.md`, Flatpak metainfo, and the Settings version hint
have been updated for `0.2.5`.

Release state:

1. `main` was pushed.
2. Tag `v0.2.5` was pushed.
3. `./build-flatpak.sh` completed successfully.
4. GitHub Actions completed successfully.
5. Release assets were published:

   - `NumDen-0.2.5-x86_64.flatpak`
   - `NumDen-0.2.5-x86_64.flatpak.sha256`

Release URL:

```text
https://github.com/edd90k/numden/releases/tag/v0.2.5
```

Local bundle:

```text
dist/NumDen-0.2.5-x86_64.flatpak
```

---

## 5. Remaining known issues

The following audit findings are **not yet fixed** and should be the next
priorities:

1. **Mixed currencies are still summed as one shop currency.**
   - Payment rows store currency but all totals ignore it.
2. **Overlapping Etsy Direct Checkout and statement exports can double-count
   the same sale.**
3. **Payout status changes can create duplicate payout rows.**
   - Pending → completed reimports are not deduplicated by reference.
4. **Manual payouts are not deduplicated against matching CSV deposits.**
5. **Etsy adjusted refund/fee fields are still ignored.**
6. **Backup DB and uploads are not one atomic snapshot.**
7. **Restore is not atomic.**
8. **Backup manifest counts are not validated against attachment files.**
9. **Updater download size and architecture are not validated.**
10. **Launcher free-port selection still has a TOCTOU race across different
    data directories.**
11. **Historic tax years still use current-year rates.**
12. **Non-UK profiles can still show a UK-period dashboard beside a
    profile-specific tax card.**
13. **Custom annual allowance is still applied to arbitrary custom ranges.**
14. **Payment fees can still be double-counted if the same fee is also logged
    as a platform-bill expense.**

These are documented in `docs/ai-handover/KNOWN_ISSUES.md`.

---

## 6. Files changed but not committed

```text
CHANGELOG.md
README.md
app.py
backup.py
csv_import.py
desktop_launcher.py
flatpak/com.edd90k.NumDen.metainfo.xml
tax_export.py
templates/settings.html
updater.py
version.py
docs/ai-handover/ (new directory)
tests/test_audit_calculations.py (new)
tests/test_audit_fixes.py (new)
```

No production data under `./data` was touched.

---

## 7. Commands needed to finish the release

From the repository root:

```bash
# Full suite
python -m unittest discover -s tests

# Build the 0.2.5 Flatpak bundle
./build-flatpak.sh

# Commit and push
git add ...
git commit -m "Fix audited calculation and import defects (0.2.5)"
git push origin main

# Tag and push the release
git tag -a v0.2.5 -m "NumDen 0.2.5"
git push origin v0.2.5
```

The GitHub Actions release workflow will then build, test, verify, and publish:

```text
NumDen-0.2.5-x86_64.flatpak
NumDen-0.2.5-x86_64.flatpak.sha256
```

---

## 8. Important handover notes for the next developer

1. Do not remove `docs/ai-handover/`; it is the permanent AI-maintainer
   reference.
2. Read `docs/ai-handover/AI_DEVELOPMENT_RULES.md` before changing any
   calculation.
3. Do not convert cents to floats.
4. Do not alter tax formulas without updating both the tests and
   `CALCULATIONS_REFERENCE.md`.
5. Do not assume CSV preview correctness; always confirm the database after
   the confirmation POST.
6. Do not change backup archive layout without updating restore and tests.
7. Do not remove the tax-responsibility disclaimers.
8. If fixing a remaining issue, add a regression test with independently
   derived expected values.
