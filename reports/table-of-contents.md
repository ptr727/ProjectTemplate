# Fleet Table of Contents Report

The Table of Contents part of the `readme-structure` audit, one row per cataloged repository. It judges the list and the `<!-- omit from toc -->` markers per [`spec/readme-structure.md`][readme-structure] item 4, and no other README check. It is a snapshot, so re-run both commands before acting on a row.

- **Date:** 2026-12-29
- **`main`:** the README section and Markdown findings of `uv run --no-project --script spec/audit.py`. The run stamp is `audit run 2026-12-29T11:37:49Z | hub 4f9b64d7 | main 26d30474`.
- **`develop`:** `scripts/toc_lint.py --check` from hub `4f9b64d7`, run in a clone of each branch.

A `current` cell means every list matches its headings and every marker is in place. A `missing` cell means the README carries no Table of Contents.

| Repository | `main` | Result | `develop` | Result |
| --- | --- | --- | --- | --- |
| ProjectTemplate | `26d3047` | current | `4f9b64d` | current |
| Utilities | `80c5937` | current | `af8a910` | current |
| LanguageTags | `b71bb7c` | current | `c5a4bb6` | current |
| aiopurpleair | `d42b26b` | current | `4406256` | current |
| homeassistant-purpleair | `e1d2dce` | current | `810bc53` | current |
| homeassistant-vantage-diagnostics | `1a94738` | current | `c4907e2` | current |
| Financial-Modeling | `32d3248` | current | `ef42c15` | current |
| PlexCleaner | `8320931` | current | `b799f62` | current |
| ESPHome-NonRoot | `a6d5a34` | current | `4352a5b` | current |
| VSCode-Server-DotNetCore | `d06855b` | current | `7744ca6` | current |
| NxWitness | `580ea8b` | current | `ffaf736` | current |
| HomeAutomation-Config | `47df38d` | current | `2033e63` | current |
| KiCadLibrary | `6251d7f` | current | `316c213` | current |
| EspDinIoT | `65eae5f` | missing | `fca7f65` | current |
| ESPHome-Config | `a363ac3` | current | `c0d1929` | current |
| HomeAssistant-Config | `fe48af2` | current | `1fca92a` | current |
| PhotoCleaner | `2858eaa` | current | `4c41c82` | current |
| AudioCleaner | `7c7d8e6` | missing | `d24877f` | current |
| Vantage-Config | `e938320` | current | `b8ec6f6` | current |
| HolidayLights | `6487cd3` | current | `dfe5ca2` | current |
| Blog | `0a9f549` | current | `f7f84de` | current |
| Employment | `fdfde29` | current | `e134d64` | current |
| ImmichMerge | `ed22121` | current | `ca39707` | current |

Every `develop` branch passes. The two `main` branches reading `missing` pass on `develop`, so the next promotion of each repository carries the fix.

<!-- Repo -->

[readme-structure]: ../spec/readme-structure.md
