# Changelog

All notable changes to NumDen are recorded here. Releases use `vX.Y.Z` tags.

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
