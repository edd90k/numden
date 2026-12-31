# Changelog

All notable changes to NumDen are recorded here. Releases use `vX.Y.Z` tags.

## 0.3.0 — 2026-12-31

- Reworked the interface around a ledger-paper direction: warm cream neutral
  ramp, ink text, one vermilion accent, serif display headings, IBM Plex Mono
  figures and a consistent 4px spacing rhythm.
- Removed hue gradients, colored glows and color washes across every theme;
  quieted category tags to neutral pills with small status dots.
- Replaced uppercase monospaced labels and pill navigation with sentence-case
  labels and underlined ledger tabs; aligned icon sizes at 16px / 1.5 stroke.
- Added a balance bar in the Overview left-over card and a double ledger rule
  under the two key figures (left over and estimated tax).
- Kept the `vstanced` theme key for existing databases; its display label is
  now **Ledger Paper**. Other theme keys and labels are unchanged.
- Added bundled offline Newsreader and IBM Plex Mono fonts; refreshed docs
  screenshots and setup/footer copy.

## 0.2.6 — 2026-12-24

- Deduplicated overlapping Etsy Direct Checkout and monthly statement sales by
  platform and order reference.
- Re-importing a payout with a new status now updates the existing payout row
  instead of creating a duplicate, and manual payouts match imported CSV
  deposits by platform, date and net amount.
- Rejected new payment rows in a different currency from the ledger and added
  a visible mixed-currency warning for legacy mixed data in the dashboard and
  tax-pack notes.
- Read Etsy Payments Sales adjusted gross, adjusted fee, adjusted net and
  refund columns when present.
- Coordinated backup snapshots with upload file writes and deletes using a
  shared data lock, and validated backup manifest files/counts and attachment
  presence before restore.
- Made restore rollback-safe: live database and uploads are moved aside, and
  restored automatically if the staged swap fails.
- Made tax-year dashboard and ledger periods follow the selected market/tax
  profile instead of always using UK tax-year bounds.
- Validated updater bundle architecture, release asset size and download size
  before installation.
- Added regression tests for these reconciliation, backup/restore, profile and
  updater changes; suite now runs 100 tests with no expected failures.

## 0.2.5 — 2026-12-24

- Fixed the pending Etsy payout defect that treated undeposited sales as
  inferred selling fees.
- Fixed same-batch CSV imports so a newly staged order can be reconciled by a
  Shopify financial or shipping export in the same upload.
- Added the missing UK £100,000 personal-allowance taper to the 0% base-rate
  tax estimate.
- Included payment-only years in tax-year discovery and loss carry-forward.
- Required a SHA-256 checksum URL before automatically installing an update.
- Escaped custom currency symbols in XLSX `styles.xml`.
- Rejected invalid custom tax-export dates instead of silently selecting the
  current year.
- Preserved signed fee credits when re-importing NumDen payment CSV exports.
- Fixed Etsy blank `Order Value` and `Shipping Discount` handling.
- Accumulated order fees correctly when platforms differ only by letter case.
- Excluded failed and cancelled payout fees from expense reconciliation.
- Reported missing tax-pack attachments instead of claiming every indexed file
  was copied.
- Checked nested ZIP backup size before extraction.
- Skipped symlinked upload files when creating backups.
- Validated launcher ports, including port 0 and out-of-range values.
- Resolved relative `XDG_DATA_HOME` values to a stable absolute data path.
- Added independent calculation and regression tests plus a full AI handover
  under `docs/ai-handover/`.

## 0.2.4 — 2026-12-23

- Fixed in-app Flatpak updates failing with `Failed to change to directory
  "/app/share/numden"`: `flatpak-spawn` now runs the host install command
  with a host-valid working directory (`/`) instead of the sandbox app path.
- Added a regression test asserting the installer uses the host-safe cwd.

## 0.2.3 — 2026-12-23

- Fixed jumpy page scrolling when actions reloaded the current page or
  redirected to anchored sections (for example **Settings → Updates → Check
  for updates now**, tax settings, backups, filters and recurring actions).
- Removed global smooth scrolling and preserved/restored the scroll position
  across same-page form submissions, so the page no longer jumps to the top
  and animates back down.
- Added a regression test for the scroll-preservation markup and scripts.

## 0.2.2 — 2026-12-23

- Added a **Settings → Updates** panel with installed version, automatic check
  status, last check, latest release, **Check for updates now** and an
  **auto-update check/reminder** toggle.
- Automatic update checks now honour the `auto_update_check` setting and can
  be disabled while manual checks remain available.
- Added stronger packaging validation in `build-flatpak.sh` and the release
  workflow: all root Python modules must be present in the assembled bundle,
  and the workflow smoke-starts the assembled app and checks `/healthz`.
- Added tests for update preferences, manual checks and packaging validation.

## 0.2.1 — 2026-12-23

- **Fixed 0.2.0 startup failure:** `updater.py` was missing from the Flatpak
  bundle because the build copied an explicit module list.
- `build-flatpak.sh` and the `flatpak-builder` manifest now copy all root
  Python modules (`./*.py`), preventing new modules from being omitted.
- Added a packaging test asserting all Python modules are included.

## 0.2.0 — 2026-12-23

- Added automatic update checks against the latest GitHub release on startup
  and at most once per day, rounded to a cached daily interval.
- Added an in-app update pop-up showing the new version and release notes with
  **Update now**, **View release** and **Later** actions; dismissed versions
  stay suppressed until a newer release appears.
- In-app Flatpak updates download the versioned bundle, verify its SHA-256
  checksum, install it with `flatpak-spawn --host flatpak install --user
  --reinstall --bundle`, and prompt for a restart.
- Added `--talk-name=org.freedesktop.Flatpak` to Flatpak permissions for the
  host install command.
- Added updater API routes, tests and documentation.

## 0.1.9 — 2026-12-23

- Flatpak bundles now include the app version in the filename:
  `NumDen-<version>-x86_64.flatpak` (for example
  `NumDen-0.1.9-x86_64.flatpak`).
- Release workflow builds, verifies, checksums, uploads and attaches the
  versioned bundle and `.sha256` file automatically.

## 0.1.8 — 2026-12-23

- Added a live **font selector** next to the theme picker in first-run setup
  and Settings.
- Bundled six popular open-source fonts locally:
  **Inter** (default), **Roboto**, **Open Sans**, **Lato**, **Montserrat**
  and **Poppins**.
- Font selection changes the main text font across the app and previews live;
  headings keep the NumDen display style.
- Added font validation, saved font setting and updated third-party notices.

## 0.1.6 — 2026-12-22

- Added a prominent **UK focus and responsibility notice** across the app,
  README, order/expense forms, CSV import, totals and tax exports.
- Added selectable **market / tax profiles** in onboarding and Settings:
  - UK sole-trader estimate (default, current rules);
  - Custom flat-rate tax estimate with configurable rate, annual tax-free
    allowance and label;
  - Profit & loss only for Generic, United States, Canada, European Union,
    Australia (Jul–Jun) and New Zealand (Apr–Mar).
- Tax exports now follow the selected market/year mode and omit tax estimates
  when profit & loss only is selected.
- Updated tax export wording and PDF/Excel summaries for non-UK/custom
  profiles, with explicit estimate/responsibility notes.

## 0.1.5 — 2026-12-22

Initial NumDen release.

- Local Flatpak bookkeeping app for UK sole traders: orders, expenses,
  dashboard, Ledger, CSV import, payments and payouts, UK tax estimate,
  tax-pack export, backups/restore, themes and first-run setup.
- Platform-matched turnover: Shopify order Total minus positive Outstanding
  Balances and refunds; Etsy Order Value − Discount + Shipping excluding
  buyer-paid duties, fees and taxes remitted by Etsy.
- Multi-file CSV import with preview, duplicate handling, safety backups and
  in-place updates for changed existing orders.
- Manual payout entry with **+ Add payout**, edit/delete and status handling.
- Monthly backup reminder, automatic safety backups, restore and selective
  reset.
- Automated GitHub Actions release workflow: version tags build the Flatpak
  on Ubuntu, run the test suite, verify the bundle and attach the Flatpak and
  SHA-256 checksum to the GitHub Release.
