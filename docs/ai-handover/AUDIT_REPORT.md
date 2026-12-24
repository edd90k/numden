# NumDen Audit Report

**Audit date:** 2026-12-24  
**Version audited:** `0.2.5` (`f3f598b`)  
**Audit type:** Independent code, calculation, test, build, and handover review  
**Production code modified:** No

---

## 1. Executive summary

NumDen is a well-structured, single-user Flask application with unusually good
automated coverage for a small personal finance tool. Core money handling is
integer-cent based, which is the correct foundation for financial arithmetic.
The main business flows are covered by tests, and the packaging workflow is
more rigorous than typical for a project of this size.

The audit found no critical data-loss defect in the ordinary happy path. The
core dashboard and tax calculations independently match hand-derived expected
values for the audited fixtures.

However, the audit also found several **confirmed high-impact defects** in
edge cases that can materially distort profit:

- Pending Etsy payouts are treated as inferred selling fees.
- A new order and a Shopify financial/shipping update in the same CSV batch do
  not reconcile.
- The in-app updater can install a bundle without a checksum.
- The UK 0% base-rate estimate omits the personal-allowance taper above
  £100,000.
- Payment-only years are ignored by loss carry-forward.
- Backup and restore are not atomic snapshots.
- Mixed currencies are summed as if they were one currency.

These are documented in `KNOWN_ISSUES.md` and covered by seven intentional
expected-failure tests in `tests/test_audit_fixes.py`.

---

## 2. Overall application health

### Strengths

- **Correct money foundation:** all stored values are integer cents.
- **Good tax rounding:** `Decimal` with `ROUND_HALF_UP`.
- **Strong normal-path test coverage:** 91 tests.
- **Packaging validation:** the release workflow verifies modules and
  smoke-tests `/healthz`.
- **Security basics:** CSRF, security headers, upload checks, archive path
  checks.
- **Local-first design:** no external database or cloud dependency.
- **Clear user disclaimers:** tax figures are explicitly estimates.
- **Flatpak updater:** host working-directory issue was correctly fixed in
  `0.2.5`.

### Weaknesses

- `app.py` concentrates routing, calculations, migrations, and security in one
  5,900-line file.
- No static type checker or linter is configured.
- Several calculations intentionally infer fees from incomplete platform data.
- Multi-file CSV reconciliation has a confirmed placeholder-ID defect.
- Backup/restore and tax export are not transactional.
- Currency is not enforced.

---

## 3. Calculation verification status

### Verified

The following were independently checked and match expected values:

- Money parsing for supported formats.
- Signed payment parsing.
- Money formatting.
- Percentage rounding.
- Dashboard summary for a synthetic mixed-order fixture.
- Order refunds and cancellation.
- Payment totals and pending-payout exclusion.
- UK 20%, 40%, and 45% base-rate calculations.
- UK 0% band arithmetic below £100,000.
- Class 4 NIC.
- Custom flat-rate tax with allowance.
- Loss carry-forward using orders and expenses.
- UK, Australia, and New Zealand year bounds.
- Backup manifest and archive round-trip.
- Archive path-traversal rejection.
- Updater host working directory.
- Same-page form scroll preservation.

### Verified with limitations

- Etsy fee inference works for the tested complete, executed, non-overlapping
  fixture but fails for pending payouts.
- Payment fee reconciliation subtracts order fees only; manually logged
  platform expenses can be double-counted.
- Historic year selection uses current tax rates.
- Custom annual allowance is applied to arbitrary custom ranges.
- Cancelled/refunded orders still contribute shipping and fee expenses.

### Incorrect

- UK base-rate 0% personal-allowance taper above £100,000.
- Pending Etsy payout fee inference.
- Same-batch new order + financial/shipping update.
- Missing updater checksum verification.
- Payment-only year loss carry-forward.
- Invalid custom export date fallback.
- Custom currency `"` in XLSX XML.

### Unverified

- Real Etsy exports with non-empty adjusted refund fields.
- Real multi-currency behaviour.
- Concurrent backup mutation.
- Concurrent same-period tax export.
- Real pending-to-completed payout re-import.
- Launcher port `0` and out-of-range ports in the packaged app.
- Nested ZIP decompression bomb in a real deployment.

---

## 4. Tests executed

### Automated suite

```bash
python -m unittest discover -s tests
```

Result:

```text
Ran 91 tests in 4.146s
OK
```

Breakdown:

- Existing tests: 78 passing.
- New audit calculation tests: 7 passing.
- New known-defect tests: 7 expected failures.

### Syntax check

```bash
python -m compileall -q .
```

Result: passed.

### Build

```bash
./build-flatpak.sh
```

Result:

```text
dist/NumDen-0.2.5-x86_64.flatpak
```

Build completed successfully.

### Runtime smoke test

```bash
desktop_launcher.py --server-only
curl /healthz
```

Result:

```json
{"status":"ok"}
```

Pages exercised:

```text
/
/settings
/tax-export
/ledger
```

All returned HTTP 200.

### Manual probes

Independent in-memory probes confirmed:

- Pending Etsy payout defect.
- Same-batch order + financial update defect.
- Same-batch order + shipping update defect.
- Missing checksum updater defect.
- Invalid custom date fallback.
- Custom currency XML defect.

---

## 5. Confirmed defects by priority

### Priority 1 — Fix before relying on profit/tax figures

1. **Pending Etsy payout fee inference**
   - Can turn a pending deposit into a fee and reduce profit to zero.
2. **Same-batch CSV new-order update defect**
   - Financial and shipping updates for newly staged orders are lost.
3. **Missing checksum update installation**
   - Security-relevant.
4. **UK personal-allowance taper**
   - Understates tax above £100,000.
5. **Mixed currencies**
   - Sums incompatible currencies without warning.

### Priority 2 — Fix before heavy platform-import use

1. Payment-only years omitted from loss carry-forward.
2. Overlapping Etsy exports double-count sales.
3. Payout status changes duplicate rows.
4. Manual payout + CSV deposit duplicates.
5. Etsy adjusted refunds/fees ignored.
6. NumDen payment round-trip flips positive fee credits.
7. Unrecognized Shopify statuses become paid.

### Priority 3 — Reliability and integrity

1. Backup is not a consistent DB+uploads snapshot.
2. Restore is not atomic.
3. `BACKUP_KEEP=1` can delete the safety archive.
4. Corrupt newest backup suppresses reminders.
5. Nested ZIP size check occurs after extraction.
6. Missing attachment files are still reported as copied.
7. Same-period tax exports are not synchronized.

### Priority 4 — Input validation and UX consistency

1. Blank Etsy Order Value becomes near-zero.
2. Etsy Shipping Discount ignored.
3. Invalid custom export dates silently select current year.
4. Custom currency quote breaks XLSX.
5. Malformed money strings are accepted.
6. Platform case differences can overwrite fee totals.
7. Launcher port validation.

---

## 6. Outstanding risks

1. **No static analysis.**
   - Type errors can only be found at runtime or by tests.
2. **No integration test for in-app Flatpak update.**
   - Host command is mocked.
3. **No concurrency tests.**
   - Backup, restore, and export can overlap in the threaded server.
4. **No real multi-currency fixtures.**
   - Mixed-currency behaviour is not covered.
5. **No real Etsy adjusted-refund fixture.**
   - Adjusted fields are always empty in current tests.
6. **Historic tax years use current rates.**
   - Users can export unsupported years.
7. **Payment fee semantics are ambiguous.**
   - The app cannot tell whether a payment fee was already logged as an
     expense.

---

## 7. What could not be verified

The following could not be conclusively verified in this environment:

1. Actual GUI behaviour inside the user’s desktop Flatpak session.
2. Real GitHub release download speed and failure modes.
3. Real Etsy exports with adjusted refund values.
4. Real Shopify exports with unrecognized financial statuses.
5. Concurrent backup during an attachment deletion.
6. Concurrent tax export for the same period.
7. Whether the backup symlink concern is exploitable in the user’s local
   environment.
8. Whether `Shipping Discount` should reduce Etsy turnover; this requires a
   real export or Etsy documentation.
9. Actual performance with very large ledgers.
10. Flatpak updater behaviour when the host `flatpak-spawn` portal is
    unavailable.

---

## 8. Recommended next steps

### Immediate

1. Fix the pending Etsy payout fee inference.
2. Fix same-batch CSV placeholder ID handling.
3. Require updater checksums.
4. Reject or group mixed currencies.
5. Fix invalid custom export dates.
6. XML-escape custom currency.

### Near term

1. Implement UK allowance taper or explicitly restrict the 0% estimate.
2. Include payment dates in loss-year discovery.
3. Deduplicate payouts by reference/status transition.
4. Read Etsy adjusted fields.
5. Make restore atomic.
6. Validate backup archives before treating them as usable.

### Longer term

1. Add MyPy or Ruff.
2. Split `app.py` into route, calculation, and migration modules.
3. Add concurrency tests.
4. Add real-format fixtures for Shopify/Etsy edge cases.
5. Add a database migration framework.
6. Add integration tests for the in-app updater.

---

## 9. Handover artifacts created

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

New tests:

```text
tests/test_audit_calculations.py
tests/test_audit_fixes.py
```

No production source file was modified during this audit.

---

## 10. Final conclusion

NumDen’s normal path is reliable for its intended purpose: a local estimate
tool for one seller’s shop. The arithmetic foundation is sound, and the main
flows are well tested.

The highest risk is not ordinary arithmetic; it is **platform reconciliation
and edge-case assumptions**. Pending payouts, incomplete platform exports,
mixed currencies, and same-batch imports can produce materially wrong profit
and tax figures. Future maintainers should treat payment reconciliation and
CSV import as the most fragile parts of the system.

Before extending NumDen, fix the seven documented expected-failure defects.
After that, the calculation core is in good shape for future development.
