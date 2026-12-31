# NumDen — Current Handover

**Date:** 2026-12-31  
**Version in tree:** `0.3.0`  
**Previous released baseline:** `0.2.6` (`8d31e29`)  
**Current state:** Ledger Paper UI pass complete, tested (100 tests passing)
and released as `v0.3.0`.

---

## 1. What was done in this continuation

The prior `0.2.5` release completed the first audit fix pass. This
continuation addressed the next set of documented reconciliation, integrity,
profile and updater issues, re-ran the full suite, built the Flatpak, and
released `0.2.6`.

A later UI pass (2026-12-31) replaced the dark VStanced-style skin with the
**Ledger Paper** identity: warm cream ramp, ink text, vermilion accent,
Newsreader headings, IBM Plex Mono figures, quieter labels/tags, underline
period tabs and a balance-bar moment in the Overview card. The theme key
`vstanced` is retained for existing databases; its display label is
`Ledger Paper`. `static/fonts/` now bundles Newsreader and IBM Plex Mono.
All 100 tests still pass; `docs/screenshots/` were refreshed.

---

## 2. Current test and build state

Full suite:

```text
Ran 100 tests in 5.8s
OK
```

There are no expected-failure tests.

Test files:

```text
tests/test_app.py
tests/test_updater.py
tests/test_launcher.py
tests/test_audit_calculations.py
tests/test_audit_fixes.py               # 0.2.5 regression fixes
tests/test_audit_remaining_fixes.py     # 0.2.6 regression fixes
```

Local bundle built successfully:

```text
dist/NumDen-0.3.0-x86_64.flatpak
sha256: f7eff7a34e0fe7addc714c38dc0dd386ea0d03ce1ffa483a739ad953b350c370
```

---

## 3. Fixes in `0.2.6`

### Payment reconciliation and import

1. **Overlapping Etsy sales deduplicated.**
   - Etsy Direct Checkout and monthly statement sale rows match by
     case-insensitive platform plus order reference.
2. **Payout status re-imports update the existing row.**
   - Pending -> completed/deposited no longer inserts a duplicate.
   - Payout identity uses platform, reference, date and net amount.
3. **Manual payouts match imported CSV deposits.**
   - A manual payout with an empty reference can match by platform, date and
     net, and is updated with imported details.
4. **Mixed currencies are guarded.**
   - A new imported payment row with a non-empty currency different from the
     ledger currency is rejected.
   - Legacy mixed-currency data shows a dashboard warning and is noted in
     tax-export notes rather than silently looking converted.
5. **Etsy Payments Sales adjusted columns are read.**
   - Adjusted gross, adjusted fee, adjusted net and refund columns are
     supported when non-blank; a warning notes adjusted values were used.

### Backup and restore integrity

1. **Backup snapshot coordinated with upload mutations.**
   - Shared `backup.data_lock` used by backup creation and upload file
     writes/deletes.
2. **Manifest validation before restore.**
   - Manifest file list must match archive uploads.
   - Manifest database counts must match the extracted database.
   - Attachment rows must reference files present in the archive.
3. **Rollback-safe restore swap.**
   - Live DB/WAL/SHM and uploads are moved into a per-restore rollback
     directory.
   - A failed staged swap restores live data automatically.
   - Pre-restore safety archive and post-restore archive are retained.

### Periods and updater

1. **Tax-year quick period follows selected market/tax profile.**
   - Dashboard and ledger no longer force UK 6 Apr–5 Apr bounds for non-UK
     profiles.
   - Period pill/labels adapt for non-UK profiles.
2. **Updater architecture and size checks.**
   - Asset filename must declare an architecture matching this machine.
   - Declared GitHub asset size and downloaded size are compared when
     available.
   - Updates over 1 GiB are rejected; download code enforces the same ceiling.

### Documentation reconciled

`docs/ai-handover/KNOWN_ISSUES.md`, `AUDIT_REPORT.md`,
`CALCULATIONS_REFERENCE.md`, `TESTING_REFERENCE.md`,
`AI_DEVELOPMENT_RULES.md`, `MASTER_CONTEXT.md`, and `ARCHITECTURE.md` were
updated to mark fixed defects as resolved and keep remaining limitations
accurate.

---

## 4. Fixes retained from `0.2.5`

- Pending Etsy payouts no longer become inferred fees.
- Same-batch new order + financial/shipping CSV updates reconcile.
- UK £100,000 personal-allowance taper.
- Payment-only years in year discovery and loss carry-forward.
- Mandatory updater checksum URL.
- XML-escaped custom currency in XLSX.
- Invalid custom tax-export dates rejected.
- NumDen CSV signed fee credits preserved.
- Etsy blank `Order Value` fallback and `Shipping Discount` handling.
- Case-insensitive platform fee accumulation.
- Unknown Shopify status warnings.
- Failed/cancelled payout fees excluded.
- Missing tax-pack attachments reported.
- Nested ZIP size pre-check; backup symlinks skipped; tax exports locked.
- Launcher port validation and absolute `XDG_DATA_HOME` handling.
- Restore keeps at least two archives; corrupt newest backups trigger
  reminders.
- Legacy turnover migration excludes Etsy duty/tax rows.

---

## 5. Remaining known issues

The following remain documented in `docs/ai-handover/KNOWN_ISSUES.md`:

1. **Legacy mixed-currency rows are still summed** with a warning; no
   conversion or per-currency totals.
2. **Payment fees can double-count manually logged platform expenses** — a
   product/reconciliation decision remains.
3. **Historic tax years use current rate thresholds.**
4. **Custom annual allowance is applied to custom/all-time ranges.**
5. **`parse_money` accepts malformed letters** (`1e3`, `12abc34`).
6. **Non-payment accounting parentheses are parsed positive** rather than
   rejected.
7. **UK 0% taxable-profit display label** shows profit before allowance.
8. **Backup/restore locking is in-process**; hard crash/power loss during the
   multi-file swap can leave a `.restore-rollback-*` recovery directory.
9. **Updater checksum text is not explicitly bound to the asset filename** if
   multiple entries exist.
10. **Launcher free-port selection retains a narrow bind TOCTOU window.**
11. **Etsy adjusted/overlap handling is verified with synthetic fixtures
    only**; real exports should be added when available.
12. **No static type checker/linter**, migration framework, or real
    `flatpak-spawn` portal integration test.

---

## 6. Recommended next priorities

1. Decide legacy mixed-currency behaviour: per-currency totals or explicit
   exchange-rate entry.
2. Add an anonymised real Etsy adjusted-sales fixture and validate field
   semantics.
3. Add a user-facing rule/option for payment fees already logged as platform
   bill expenses.
4. Fix the low-severity parser/display issues (L-01, L-02, L-05, L-07).
5. Bind updater checksum entries to the asset filename.
6. Add concurrency/crash-recovery tests and startup cleanup for leftover
   restore rollback directories.
7. Add MyPy or Ruff and real-format Shopify/Etsy fixtures.

---

## 7. Release state

- Version: `0.3.0`
- Tag: `v0.3.0`
- Release assets:
  - `NumDen-0.3.0-x86_64.flatpak`
  - `NumDen-0.3.0-x86_64.flatpak.sha256`
- Release URL: `https://github.com/edd90k/numden/releases/tag/v0.3.0`
- Local bundle: `dist/NumDen-0.3.0-x86_64.flatpak`
- Local sha256: `f7eff7a34e0fe7addc714c38dc0dd386ea0d03ce1ffa483a739ad953b350c370`

---

## 8. Important rules for the next developer

1. Keep `docs/ai-handover/` current; it is the permanent maintainer reference.
2. Read `AI_DEVELOPMENT_RULES.md` and `CALCULATIONS_REFERENCE.md` before
   changing calculations.
3. Keep all money in integer cents; use `Decimal`/`ROUND_HALF_UP` for parsing
   and percentages.
4. Do not remove or weaken audit regression tests.
5. Do not assume CSV preview success without verifying the database after
   confirmation.
6. Do not change backup archive layout without updating restore, manifest
   validation and tests.
7. Keep the estimate/responsibility disclaimers.
8. Add independently derived regression tests for every defect fix.
