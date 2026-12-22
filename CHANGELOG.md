# Changelog

All notable changes to NumDen are recorded here. Releases use `vX.Y.Z` tags.

## 0.1.7 — 2026-12-22

- Added a **Timeline** chart to the dashboard showing **turnover, expenses
  and left over** across the selected reporting period.
- Uses daily buckets for short periods (up to ~2 months, e.g. Last 30 days)
  and monthly buckets for longer periods (This year, UK tax year, All time).
- Responsive inline SVG chart with y-axis money labels, x-axis dates/month
  labels, per-point hover tooltips, series legend and an empty-state message.
- Timeline totals match the dashboard period summary.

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
