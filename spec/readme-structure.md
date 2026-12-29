# README Structure

The preferred `README.md` shape for a fleet project. The audit's `readme-structure` dimension checks a repo's README against this. It checks the sections below, in this order (to the letter where a section applies, to intent where a project legitimately has nothing to say). A section that does not apply to a project type is N/A, not a defect. For example, a library has no running-app "Installation", and a source-only repo has no "Usage".

The order, the requirement, and the shield sets are declared data in [`readme-sections.json`][readme-sections], which is what the audit reads. This file is the prose that model encodes, and the two are edited together. The model constrains the sections it names and nothing else. A heading it does not name is dropped before the order comparison. So a genuinely repo-specific section sits wherever the project wants it, per the recurrence rule in [`section-model.md`][section-model].

## Sections and Order

1. **Title (`# <Name>`)** - the H1 **is the repository name** (a hyphenated name may render its hyphens as spaces: `Financial-Modeling` -> `Financial Modeling`). Then comes the **tagline** as the first line of the next paragraph. The tagline is a **single sentence, link-free plain text, at most 100 characters**. It is one canonical short description shared with the GitHub About description (GOVERNANCE.md "Repository Details") and the `HISTORY.md` opening. For a repo that publishes a Docker image it is shared with the Docker Hub short description too. Those surfaces render no Markdown, and Docker Hub caps the short description near 100 characters, the tightest surface, which sets the limit. The tagline also opens that repo's `Docker/README.md`. Once a repo declares `registry/repos.json`'s optional `description` field, that field is the canonical value and the tagline follows it. A repo that has not adopted the field keeps the tagline itself as the source. **Further paragraphs below the tagline are free prose**, carrying whatever a reader needs to understand the project before the fold. They are under no length or link rule and are read by no mirror. The rule is scoped to the one line the mirrors take. That is precisely so that a README is not forbidden from saying anything more about itself above the fold. The audit checks the H1 name, the tagline's length and link-free form, and the About, `HISTORY.md`, and Docker Hub short description mirrors.
2. **Build and Distribution (`##`)** - a bullet per distribution channel the project actually ships, each linking where it lives. Channel names include **Source Code** (the GitHub repo), **Versioned Releases** (GitHub Releases), **Docker Images** (Docker Hub), **NuGet Packages** (NuGet.org), **PyPI Packages** (PyPI.org). List only the channels the project uses. Name a channel for what it ships, so a repo publishing executables writes Binary Releases where one publishing source archives writes Versioned Releases. It carries three sub-sections:
   - **Build Status (`###`)** - the CI and build status shields.
   - **Releases (`###`)** - one sentence stating when a release happens, then the version shields, one group per channel the project publishes, per "Shields" below. The sentence follows the repository's publishing model, its registry `releaseTrigger`. A `dispatch-only` repository says releases ship on demand. A `scheduled` one says weekly on Monday, or on demand. A `scheduled-upstream-pin` one adds when the upstream version changes. A `bot-push` one says when an automated dependency or code-generation update reaches `main`, or on demand, since a human merge publishes nothing.
   - **Release Notes (`###`)** - the current version and a short summary, any breaking-change callout, then a link to `HISTORY.md`. The Release Notes entry closes with the wording that `HISTORY.md` holds the complete release notes and older versions.
3. **Getting Started (`##`)** - *optional.* The shortest path to using the project. The **default is to omit it and go straight to the Table of Contents**. Include Getting Started only when it is short and genuinely helpful, and skip it when it would be long or complex.
4. **Table of Contents (`##`)** - **every README carries one**, with no size threshold. That is because navigability is the point and a threshold makes the shape depend on a length that changes. The list is generated, never written or edited by hand. The Markdown All in One extension rebuilds it on a VS Code save. The hub-hosted `scripts/toc_lint.py --fix`, run from the repository root, writes the same list for an agent. It lists the headings below it at the levels the workspace's `markdown.extension.toc.levels` sets, which is `"2..3"`. A heading carrying `<!-- omit from toc -->` at the end of its line stays out of the list. That marker goes on the H1, on every heading above the Table of Contents, and on the `## Table of Contents` heading itself. No heading below the Table of Contents carries it at a level the list includes, so every section from Overview to License is listed. An empty list, a stale one, and a misplaced or missing marker are each a finding. The same rules hold for any other Markdown file carrying a `Table of Contents` heading. The list's inline anchor links are the one exception to the reference-link rule.
5. **Overview (`##`)** - *optional.* What the project is and what problems it solves. **This heading has no accepted aliases**. `Use Cases`, `Features`, and `About` are the same slot under a different name, and the audit reports each as a rename. One name is chosen because four spellings of one section make the slot unrecognizable to a reader moving between repos. `Overview` is the one that reads correctly for a configuration or hardware repo as well as for an application.
6. **Installation (`##`)** - how to install or pull it, per channel. N/A for source-only.
7. **Configuration (`##`)** - settings, environment, config files. N/A when there is nothing to configure.
8. **Usage (`##`)** - commands, API, or integration. For a CLI, sub-sections such as `### Command Quick Reference`, `### Global Options`, and a test/example command. N/A for source-only.
9. **Questions or Issues (`##`)** - which channels the repository takes, and what each one is for. The section links no channel that is off. In a repository declaring `issues` or `community`, Discussions take questions and ideas, and issues take bugs. An `issues` repository has Discussions off, so its section says it takes bug reports only. **Required in a public repo**, and optional in a private one, since a private repo has no audience to route.
10. **Development Environment Setup (`##`)** - *optional.* Build, test, and lint locally; commit-signing; devcontainer. Point at shared docs rather than restating them.
11. **Contributing (`##`)** - *optional.* The branching workflow, code style, and repository setup, pointing at [`WORKFLOW.md`][workflow], [`CODESTYLE.md`][codestyle], and the applicable governance sections rather than restating them. Where the repo carries `CONTRIBUTING.md`, link it too, since it states who may open a pull request.
12. **3rd Party Tools (`##`)** - the notable dependencies, actions, and tools the project uses, alphabetized. Each is linked and paired with a **short description of what the tool is**. Required, since every project stands on something and a reader has no other place to find what. The section opens with one line, **"The third-party tools, libraries, and actions this project depends on."** That wording is the same in every repo. That is because a lead-in written per repo is a sentence about this repo's circumstances sitting where a reader expects a list. **The entries are a bullet list, one tool per line, each shaped `- [Name][name-link]: Description.`**, a hyphen bullet, the reference link, a colon, and the description. A table is not used, and neither is prose in place of entries. One shape everywhere means a reader moving between repos and an entry copied from one repo to another never need translating between formats. It also makes each entry a single line, which a diff shows whole. **An entry is a tool this repository's own tree uses.** That covers a direct package dependency and a tool its own workflows, scripts, container files, hooks, or editor tasks run. It covers a third-party action in its own `uses:` lines, a linter whose configuration it carries, and a service it is enrolled in. It also covers an upstream program or platform it wraps, runs, or runs on. An action that only installs or runs a tool already listed folds into that tool's entry, and GitHub's own actions fall under GitHub Actions. An editor extension is a convenience rather than a dependency, so it is not listed. What a hub-hosted reusable workflow runs on its behalf is the hub's dependency rather than this repository's. So the hub's README lists it and this one does not. A copy here would go stale each time the hub changed its own internals. A language runtime or SDK is not listed unless wrapping it is the repository's purpose, and neither is build-only packaging plumbing. The fleet's own repositories and images are not third-party, so they are not listed either. A tool the tree no longer uses is removed rather than kept for history. Each description is written as a sentence, opening with a capital and closing with a full stop. Describe the tool rather than this repo's use of it. For example, "Spell checker." rather than "spell-checks `README.md` and `HISTORY.md` in CI", and "Version computation from git height." rather than a named config file. A role written against local wiring is a second copy of a fact that lives in the workflow. So such a role goes stale on its own schedule and reads as fleet divergence when the next repo wires the same tool differently. Carry no license column, because a license belongs to the dependency and is authoritative at its source. So restating it here adds a maintenance obligation and no information. **A tool the fleet shares is named, linked, and described identically everywhere it appears**, from the catalog in [`third-party-tools.json`][third-party-tools]. The catalog is a standard set rather than a complete one. Most of a repo's tools are its own, and the audit checks only their shape and order. A repo using a cataloged tool, however, matches its link and its description. A tool becomes shared by being added to the catalog, which is a hub edit rather than a finding on a repo.
13. **Credits (`##`)** - *optional, and present when the project is directly based on someone else's work.* What it is based on and why it diverged, then which original copyright is retained, in `LICENSE` and `NOTICE`.
14. **License (`##`)** - **the last section in the file.** It states that the project is licensed under the MIT License, linking `LICENSE`, then carries the license shield, and the link definitions follow it. It closes the file because a license is what a reader checks last and never what they navigate to first.

## Shields

Shields live under **Build and Distribution**, as the **Build Status** and **Releases** sub-sections. There is one exception: **the license shield sits in the closing License section**, below the license line. Each shield is a reference-style link, with the definitions grouped under `<!-- Shields -->` at the bottom of the file. Stack a group's badges by ending each line except the last with a trailing backslash.

The sets are **additive by deliverable**. Every repo carries the base group, and each publishing channel adds its own on top, as does a repo that owes test coverage. That is why the label is per-channel rather than one fixed list:

| Class | Applies when | Build Status | Releases |
| --- | --- | --- | --- |
| Base | every repo | workflow status, last commit | GitHub release, GitHub pre-release |
| Docker | the repo publishes a Docker image | the Docker build status, where the image builds separately | a version shield per image and channel, `latest` and `develop` for a single-image repo |
| NuGet | the repo publishes to NuGet.org | none | the NuGet release version |
| PyPI | the repo publishes to PyPI.org | none | the PyPI release version |
| Coverage | the repo owes Codecov coverage, by the test that decides its `.codecov.yml` and `CODECOV_TOKEN` | the Codecov coverage of the default branch | none |

**NuGet and PyPI carry one version shield each, not a stable-and-prerelease pair**, and that asymmetry with GitHub and Docker is deliberate. A GitHub pre-release and a Docker `develop` tag are each a separately addressable channel a shield can point at. A NuGet or PyPI prerelease is a property of the version string with no separate address. In fact, shields.io publishes no PyPI prerelease badge at all. Its `nuget/vpre` endpoint renders the newest version *including* prereleases, which is the stable version whenever that is newest. A badge that duplicates the one beside it is worse than an absent one, because it reads as current.

**The GitHub pre-release shield carries `filter=*-g*` beside `include_prereleases`.** `include_prereleases` only adds prereleases as candidates, and the shield still renders the newest release. After every promotion that is the stable one, so the badge captioned as the pre-release would show the stable version. NBGV prerelease tags carry a `-g<sha>` suffix and stable tags do not, so the glob selects exactly the prereleases. shields.io applies the filter to the newest 100 releases only. A repository whose newest 100 releases are all stable therefore renders "no matching releases found" instead of a version, even where older prereleases exist. That still reads as what it is, where the unfiltered badge would read a stable version as a prerelease.

The audit matches a shield by its **shields.io endpoint**, never by its alt text or its reference name. This is because those are captions each repo writes to suit itself. A class states a floor rather than a closed set, so an extra shield is never a finding.

A **retired badge service** is the one exception to that floor, and the audit reports it wherever it sits. A dead badge renders broken rather than absent. That reads as current to a visitor who has no way to tell a stale badge from a failing build. The retired list is `deprecatedShields` in [`readme-sections.json`][readme-sections]. It holds `byob.yarr.is`, the service behind a former last-build badge. No class requires a last-build badge, so the fix is to delete the shield and its reference definition rather than to find a replacement.

**Repository visibility does not change the structure, outside item 9.** A private repo carries the same sections and the same shield set as a public one, written in full. The one exception is Questions or Issues, which item 9 leaves optional in a private repo. A private repo cannot be read by shields.io, so its GitHub-sourced badges render broken until it goes public. The `coverage` shield (`/codecov/c/github/`) is owed all the same. It renders "unknown" while the repo is private, because the tokenless endpoint cannot read its Codecov data. That is accepted rather than worked around, and the audit's shield check does not read visibility. The alternative is writing a reduced README while private and adding the missing shields at the visibility flip. That makes the shape depend on a property that is temporary by design. This is because a repo is usually private precisely **while** it is being made presentable, which is exactly when its README is written. Carrying the full shape means going public is a visibility change and nothing else, unless the private README left out Questions or Issues. That section is then the only README work owed at the flip, and the shield set has no second shape for the audit to accept.

## Style

- Write in the current state, present tense, so the reader needs no knowledge beyond what they are reading (GOVERNANCE.md Documentation Style).
- One logical paragraph per line, with no hard-wrap.
- Title-case headings with lowercase short bind words.
- US English and straight quotes. Judge a non-ASCII character against the tiers in the `comment-and-doc-style` Skill's "Character set" section. Restructure a sentence rather than joining its clauses with an em dash or with a spaced hyphen, which that section bans in the same terms.
- Verify every quantitative claim (counts, versions, supported platforms) against current code.
- A project README describes only that project, with no cross-repo references and no template or inheritance framing.
- Reference-style links only: every URI is a reference link defined at the bottom of the file, grouped and named per "Reference Links" below. The auto-generated Table of Contents is the one exception, keeping inline anchor links.

## Reference Links

Every reference definition lives at the foot of the file, in one of five groups, in this order, each introduced by an HTML-comment header. The set is closed. A group not on this list is drift, and the names are fixed so the block looks the same in every repo. The groups and the naming below are declared in [`readme-sections.json`][readme-sections], which is what the audit reads.

| Group | Holds |
| --- | --- |
| `<!-- Sections -->` | In-page anchors. |
| `<!-- Shields -->` | Badges, meaning any reference the document renders as an image. |
| `<!-- Distribution -->` | This project's own presence on a platform: its GitHub repository and the pages under it, its Docker Hub images, its NuGet packages, its PyPI packages. |
| `<!-- Repo -->` | Files and paths inside this repository. |
| `<!-- External -->` | Every other URI, meaning anything that is not this project. |

Distribution is separate from External for these reasons. A reader looking for where the project ships should not have to pick those links out of a list of third-party URLs. Those links are also the ones every repo has and can therefore name identically.

**Within a group, definitions are sorted by the reference name alone**, the text inside the brackets. So a shorter name sorts above one it prefixes (`[governance]` above `[governance-branching-model]`) rather than below it as sorting the whole definition line would put it.

**A reference name says what it points at, by its suffix:**

- A **shield** ends `-shield`. This is judged by how the document uses the reference, not by which host serves it. So a badge from a host other than shields.io is still a shield.
- A **URI** ends `-link`.
- An **in-page anchor** and a **path inside this repository** are bare, with no suffix.

**A destination every repository has carries the same name in every repository**, so the reference is `github-link` and never `plexcleaner-link` or `projecttemplate-link`. A reader moving between repos should not be re-learning names for the same six pages. The fixed names are `github-link` (the repository root), `actions-link`, `releases-link`, `commits-link`, `issues-link`, `discussions-link`, `docker-hub-link`, `nuget-link`, and `pypi-link`. This is keyed to the repository's own URLs. So a link to somebody else's GitHub repository or Docker Hub image is an ordinary external link keeping its own descriptive name. A 3rd Party Tools list is full of such links.

**Where a repository publishes more than one of something, the name takes a target prefix rather than a new shape**. For example, one Docker Hub image is `docker-hub-link`, and several are `nxmeta-docker-hub-link` and `nxwitness-lsio-docker-hub-link`. The same rule covers NuGet and PyPI. One shape covers a repo shipping one image and a repo shipping twelve, which is the point of prefixing rather than renaming.

The audit reports a naming defect to the letter and a grouping defect as drift. That split is a measurement rather than a judgment about importance. Across the fleet, 119 of 122 shield references already end `-shield` and 514 of 532 URI references already end `-link`. So the naming rule is being written down rather than imposed. By contrast the fleet carries seventeen distinct group-header names across twenty-two repos. Gating that at once would bury the naming findings under a re-grouping sweep.

## TODO.md

A repo's running backlog lives in a root `TODO.md`, and **a README carries no backlog section**. The README is the adoption surface a reader lands on, so open work does not belong in its section order. The backlog also changes on a different cadence from everything around it. `TODO.md` opens with a `# TODO` heading and an intro saying what it holds, then a bullet list. Each item states the work and the reason it is owed. That is the minimum rather than the shape. So a backlog long enough that selecting from it is itself work groups its items under headings and says on each what it costs. A short one stays a flat list. This repo's own `TODO.md` is the worked example of the grouped form. It is not a template every repo adopts, since a five-line backlog needs no selection procedure.

The file is the declared destination rather than a required file, the same footing as `ARCHITECTURE.md`. A repo with no backlog carries no `TODO.md`, and a repo with one puts it here rather than inventing a location. Work already tracked as an issue belongs in the issue. So an entry here is either not yet filed or is the local pointer to a filed one.

## HISTORY.md

The rule lives in [`CODESTYLE.md`][codestyle] "Markdown and Spelling", which every repo carries, so a repo can read the rule it is measured against. This file states only what the audit does with it. The `readme-structure` dimension checks that the `HISTORY.md` title and **tagline** match the README's, with HTML comments stripped. The mirror is the tagline alone, so a README carrying further paragraphs below it does not repeat them in the changelog. The changelog opens on its title, its one-line description, and then the releases.

## Docker Hub README

Docker Hub has two text fields. One is a **short description** (the tagline, capped near 100 characters) that mirrors the README tagline (item 1). The other is the longer **overview**. A repo that publishes a Docker image keeps a **separate** `Docker/README.md` for the overview. It is published by the docker-readme workflow task, not copied from the root README. The page is mostly static. It repeats a small part of the GitHub content on purpose, and points to GitHub for everything else.

It holds:

- The project description, word for word as the README tagline has it.
- The image tags, with a short line on what each one means.
- The platforms each tag supports.
- Where one project publishes several images, the list of images and how they differ.
- The license.
- A link to GitHub for usage, installation, configuration, and support.

It leaves out run commands, Compose files, setup steps, environment variables, permissions, feature lists, and tool versions. A short stable note, such as the rebuild schedule or a link to the releases, may stay.

The page changes only when something it states changes, such as a tag, a platform, or the description. Any other README change needs no edit to the page. Setup or usage content, a feature list, or a tool version is a finding. So is a wrong tag, a wrong platform, a wrong image list, a wrong license, or a description that is not the tagline. Any other difference from the README is not one by itself.

The short description reaches Docker Hub from the **GitHub About panel**, which the docker-readme task reads as `github.event.repository.description`, rather than from the README. That keeps a Markdown parser out of a publish job. `repo-config/configure.sh apply` writes the About panel from `registry/repos.json`'s declared `description` once a repo has one. So that hop is a tool call rather than a hand edit for an adopting repo. A repo that has not declared the field still closes it by hand. Where About has drifted from the canonical value, the publish faithfully carries the drift onward. That is why the audit checks all three surfaces rather than only the two CI touches.

<!-- Repo -->

[codestyle]: ../CODESTYLE.md
[readme-sections]: ./readme-sections.json
[section-model]: ./section-model.md
[third-party-tools]: ./third-party-tools.json
[workflow]: ../WORKFLOW.md
