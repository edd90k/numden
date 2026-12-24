# NumDen Audit Report

**Initial audit date:** 2026-12-24  
**Initial audit target:** `0.2.5` tree based on commit `f3f598b`  
**Follow-up fixes:** released in `0.2.5` and `0.2.6`  
**Current suite status:** 100 tests passing, no expected failures  
**Audit type:** Independent code, calculation, test, build, and handover review

---

## 1. Executive summary

NumDen is a well-structured local Flask application for a small seller's
bookkeeping. Core money handling is integer-cent based, which is the correct
foundation for financial arithmetic. The main business flows are covered by
tests, and the Flatpak release workflow validates packaging and health.

The audit independently checked money parsing, dashboard arithmetic, payment
and payout reconciliation, UK and custom tax estimates, loss carry-forward,
tax-year boundaries, backup integrity and restore, archive safety, updater
behaviour, and launcher helpers.

The audit found real defects in edge cases that could materially distort
profit, tax, imported data, backups or updates. They were fixed in two
maintenance releases:

- **`0.2.5`** — calculation, import, tax, export, backup and launcher fixes,
  plus the permanent AI handover.
- **`0.2.6`** — payment cross-export/status deduplication, currency import
  guards, backup/restore hardening, profile-aware tax-year periods, and
  updater architecture/size validation.

Remaining limitations and product decisions are tracked in
`KNOWN_ISSUES.md`. No expected-failure tests remain in the suite.

---

## 2. Overall application health

### Strengths

- **Correct money foundation:** all stored values are integer cents.
- **Good tax rounding:** `Decimal` with `ROUND_HALF_UP`.
- **Strong test coverage:** 100 tests, including independent expected-value
  calculations and regression tests for every fixed audit defect.
- **Packaging validation:** the release workflow checks that all root Python
  modules are packaged and smoke-tests `/healthz`.
- **Security basics:** CSRF, security headers, upload filename and magic
  checks, archive path/member validation, bounded extraction sizes.
- **Local-first design:** no external database or cloud dependency.
- **Clear user disclaimers:** tax figures are explicitly estimates.
- **Flatpak updater hardening:** checksum required, architecture checked,
  release asset/download size checked, and host-safe `cwd="/"`.

### Remaining weaknesses

- `app.py` concentrates routing, calculations, migrations and security in one
  large module.
- No static type checker or linter is configured.
- Payment inference still depends on incomplete platform exports.
- Single-currency assumption remains: legacy mixed currencies are warned about
  but not converted or grouped.
- Some backup/restore concurrency guarantees are process-local.
- Historic tax years use the current documented rate set.

---

## 3. Calculation and behaviour verification

### Verified correct

- Money parsing for supported ordinary formats, including signed payment
  parentheses and rounding.
- Money formatting.
- Percentage rounding with `ROUND_HALF_UP`.
- Dashboard summary for the synthetic mixed-order fixture.
- Order refunds and cancellation handling.
- Payment totals and pending-payout exclusion.
- UK 20%, 40%, and 45% base-rate calculations.
- UK 0% band arithmetic including the £100,000 personal-allowance taper.
- Class 4 NIC.
- Custom flat-rate tax with allowance.
- Loss carry-forward including payment-only years.
- UK, calendar, Australia, and New Zealand year bounds.
- Profile-aware dashboard/ledger tax-year period bounds.
- Backup manifest and archive round-trip.
- Archive path-traversal, unsafe member, size and manifest rejection.
- Restore rollback on staged-swap failure.
- Updater host working directory, checksum requirement, size and architecture
  validation.
- Same-page form scroll preservation.

### Verified with documented limitations

- Etsy fee inference works for complete, executed, non-overlapping fixtures;
  overlapping Direct Checkout/statement sales and status changes now have
  deduplication/update handling. Real Etsy fixtures with populated adjusted
  fields are still absent.
- Payment fee reconciliation subtracts order fees only; manually logged
  platform expenses can still double-count the same fee.
- Historic year selection uses current tax rates.
- Custom annual allowance is applied to arbitrary custom/all-time ranges.
- Cancelled/refunded orders still contribute shipping and fee expenses by
  design.
- Legacy mixed-currency rows are still summed with a warning; new imports with
  a different non-empty currency are rejected.

### Unverified or requiring real fixtures

- Real Etsy exports with non-empty adjusted refund/fee columns.
- Real multi-currency exports.
- High-load concurrent backup/restore and attachment mutation.
- Actual `flatpak-spawn --host` update portal in a desktop session.

---

## 4. Tests executed during the final follow-up

```bash
python -m unittest discover -s tests
```

Result:

```text
Ran 100 tests in 4.455s
OK
```

Breakdown:

- Existing application/updater/launcher tests.
- Independent audit calculation tests in `tests/test_audit_calculations.py`.
- `0.2.5` regression tests in `tests/test_audit_fixes.py`.
- `0.2.6` regression tests in `tests/test_audit_remaining_fixes.py`.

No tests are marked expected failure.

Syntax check:

```bash
python -m compileall -q .
```

Build and release:

```bash
./build-flatpak.sh
```

Produces:

```text
dist/NumDen-0.2.6-x86_64.flatpak
```

The GitHub Actions release workflow rebuilds, tests, verifies, checksums and
publishes the tagged release assets.

---

## 5. Defects found and resolution status

### Priority 1 — fixed

1. **Pending Etsy payout fee inference** — fixed in `0.2.5`.
2. **Same-batch CSV new-order update defect** — fixed in `0.2.5`.
3. **Missing checksum update installation** — fixed in `0.2.5`.
4. **UK personal-allowance taper** — fixed in `0.2.5`.
5. **Mixed currencies** — future mixed imports rejected and legacy data warned
   in `0.2.6`; conversion/per-currency totals remain a documented limitation.

### Priority 2 — fixed

1. **Payment-only years in loss carry-forward** — fixed in `0.2.5`.
2. **Overlapping Etsy exports double-counting sales** — fixed for
   platform/reference sale matching in `0.2.6`.
3. **Payout status transitions duplicating rows** — fixed in `0.2.6`.
4. **Manual payout + CSV deposit duplication** — fixed in `0.2.6`.
5. **Etsy adjusted refunds/fees ignored** — adjusted fields supported in
   `0.2.6`; real-export verification remains pending.
6. **NumDen payment round-trip flipping fee credits** — fixed in `0.2.5`.
7. **Unrecognized Shopify statuses silently becoming paid** — warning added in
   `0.2.5`.

### Priority 3 — fixed / hardened

1. **Backup DB+uploads consistency** — coordinated with shared in-process data
   lock in `0.2.6`; process-crash caveat documented.
2. **Restore atomicity** — staged rollback-safe swap in `0.2.6`; hard-crash
   recovery directory caveat documented.
3. **`BACKUP_KEEP=1` deleting safety archive** — fixed in `0.2.5`.
4. **Corrupt newest backup suppressing reminders** — fixed in `0.2.5`.
5. **Nested ZIP size check after extraction** — fixed in `0.2.5`.
6. **Missing attachment files reported as copied** — fixed in `0.2.5`.
7. **Same-period tax exports unsynchronized** — lock added in `0.2.5`.
8. **Manifest counts/files not validated** — validation added in `0.2.6`.

### Priority 4 — fixed

1. **Blank Etsy Order Value becoming near-zero** — fixed in `0.2.5`.
2. **Etsy Shipping Discount ignored** — fixed in `0.2.5`.
3. **Invalid custom export dates selecting current year** — fixed in `0.2.5`.
4. **Custom currency quote breaking XLSX** — fixed in `0.2.5`.
5. **Malformed money strings accepted** — remains documented low-priority
   limitation.
6. **Platform case differences overwriting fee totals** — fixed in `0.2.5`.
7. **Launcher port validation** — fixed in `0.2.5`; narrow bind TOCTOU remains
   documented.
8. **Non-UK dashboard tax-year bounds** — fixed in `0.2.6`.

---

## 6. Security and integrity review

Strengths:

- CSRF required for POST requests.
- Security headers applied to HTML responses.
- Upload filenames sanitized; file magic checked; size/count bounded.
- Archive extraction rejects path traversal, absolute paths, backslashes,
  symlinks/non-regular members, duplicate/unexpected files, excessive member
  counts/sizes, and manifest mismatches.
- Tax-pack attachment copy stays within the resolved upload root.
- Updater requires SHA-256, validates architecture and declared/downloaded
  size, and uses a host-valid working directory.

Remaining concerns:

- Updater `.sha256` text is not explicitly bound to the asset filename when
  multiple entries exist.
- Backup/restore locking is process-local; a hard crash during the multi-file
  swap can leave a recovery directory.
- Archive ZIP decompression checks rely on declared member sizes and totals;
  tests are synthetic rather than hostile real-world corpus tests.

---

## 7. What could not be verified here

1. Actual GUI behaviour inside the user's desktop Flatpak session.
2. Real GitHub download failure modes beyond mocked tests.
3. Real Etsy exports with populated adjusted columns.
4. Real Shopify/Etsy multi-currency exports.
5. High-load concurrent backup during attachment deletion.
6. Multi-process restore/backup interleaving.
7. Actual performance with very large ledgers.
8. Flatpak updater behaviour when the host portal is unavailable.

---

## 8. Recommended next steps

### Immediate maintenance

1. Add a real-format anonymised Etsy adjusted sales fixture and confirm field
   semantics.
2. Decide product behaviour for mixed-currency legacy ledgers (per-currency
   totals or explicit conversion).
3. Fix the low-severity parser/validation issues (`parse_money` letters,
   non-payment parentheses, custom allowance on partial ranges, UK 0% taxable
   profit label).
4. Bind updater checksum text to asset filename when present.

### Near term

1. Add MyPy or Ruff.
2. Add stress/concurrency tests for backup, restore, export and CSV confirm.
3. Make backup/restore robust across process crashes (startup cleanup or
   recovery journal).
4. Consider a historical tax-rate table.
5. Split `app.py` only as a behaviour-preserving refactor with full suite.

### Longer term

1. Add a database migration framework.
2. Add real-format fixtures for Shopify/Etsy edge cases.
3. Add an integration test for the in-app Flatpak update portal.

---

## 9. Handover artifacts

```text
docs/ai-handover/
├── HANDOVER.md
├── MASTER_CONTEXT.md
├── CALCULATIONS_REFERENCE.md
├── ARCHITECTURE.md
├── TESTING_REFERENCE.md
├── KNOWN_ISSUES.md
├── AI_DEVELOPMENT_RULES.md
└── AUDIT_REPORT.md
```

Regression suites:

```text
tests/test_audit_calculations.py
tests/test_audit_fixes.py
tests/test_audit_remaining_fixes.py
```

---

## 10. Final conclusion

NumDen's ordinary bookkeeping and tax-estimate path is reliable for its
intended single-shop, single-currency use. The audited calculation and
integrity defects have been fixed and are covered by regression tests.

The most fragile areas remain **platform reconciliation** and **data
integrity under edge cases**: real platform export variations, legacy mixed
currencies, manual expense/fee overlap, and crash-level backup/restore
atomicity. Future changes should preserve the integer-cent core, add
independently derived regression tests, and keep `KNOWN_ISSUES.md` honest.
