# Audit: `<repo>`

- **Audited branch:** `<branch>` (`<sha>`), `main` unless a standup's first report per AUDIT.md section 8, which then states the re-audit at `main` it owes
- **Run stamp:** `<the audit run line spec/audit.py printed, naming any branch override>`
- **Types:** `<from registry, or resolved>`
- **Verdict:** operational | not operational
- **Date:** `<YYYY-MM-DD>`

## Develop Drift

`develop` vs `main`: ahead `<n>`, behind `<n>`. Classify by **content**, not commit count: promotion merge commits leave `main` permanently ahead with identical trees (benign, inherent to merge-commit promotions - a cherry-pick would be an empty no-op). A drift finding only when `main` carries content `develop` lacks; the audit's content-based branch check is the authority.

## Dimensions

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | | | | |
| nuget | | | | |
| pypi | | | | |
| python | | | | |
| dotnet-publish | | | | |
| hugo | | | | |
| docker | | | | |
| branch-model | | | | |
| carried-scope | | | | |
| repo-setup | | | | |
| runtime-secrets | | | | |
| file-naming | | | | |
| verbatim-tree | | | | |
| linter-parity | | | | |
| recurring-violations | | | | |
| readme-structure | | | | |
| workflow (WORKFLOW.md 5A/5B) | | | | |

Verdict values: operational | not-operational | N/A. Letter and Intent values: pass | miss | N/A, where a letter miss with intent pass is a drift finding and both missing is a defect. A hub task no job calls yet is pending adoption, per AUDIT.md section 7. Mark a row N/A, in all three columns, only when its checks govern a construct the repo does not contain, and never delete a row, so the report shows the dimension was judged.

## Defects (most severe first)

1. `<defect>` - input/condition -> observed vs expected, at `file:line`.

## Drift Findings

- `<letter miss, intent satisfied>` - `file:line`.

## Pending Adoption

- `<hub task no job calls yet>` - `file:line`.

## Proposed Registry / Spec Updates

- `<e.g. resolve classificationPending: types = [...]>`
