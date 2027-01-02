# Hub-Hosted Reusable Workflows (Hub-Only) <!-- omit from toc -->

The design for moving the fleet's standard GitHub Actions workflows out of every repo and into the hub, once. They become reusable workflows a downstream repo reaches rather than carries. This doc is **hub-only** and is not carried downstream. It states the target model, the hook contract, and the pin and secrets policy. It also states the staged rollout with its completion state, and the measurement that tracks the burn-down. [GOVERNANCE.md "Hub-Hosted Tooling"][governance-hub-hosted-tooling] is the law this doc applies to workflows. [WORKFLOW.md][workflow] keeps the CI/CD contract every hosted workflow still has to satisfy.

## Table of Contents <!-- omit from toc -->

- [Why](#why)
- [Measured State](#measured-state)
- [Target Model](#target-model)
  - [Layers](#layers)
  - [The Hook Contract](#the-hook-contract)
  - [Pinning](#pinning)
  - [Secrets and Permissions](#secrets-and-permissions)
  - [The Hub Is Its Own First Consumer](#the-hub-is-its-own-first-consumer)
- [Hook Catalog](#hook-catalog)
- [The Docker Family](#the-docker-family)
- [Rollout](#rollout)
  - [Stage 0: Design, Measurement, and the Merge-Bot Task](#stage-0-design-measurement-and-the-merge-bot-task)
  - [Stage 1: Merge-Bot Adoption](#stage-1-merge-bot-adoption)
  - [Stage 2: The Gates](#stage-2-the-gates)
  - [Stage 3: The Pure Functions](#stage-3-the-pure-functions)
  - [Stage 4: The Release Chain and the Docker Core](#stage-4-the-release-chain-and-the-docker-core)
  - [Stage 5: The Type-Specific Tasks](#stage-5-the-type-specific-tasks)
- [Adopting the Merge-Bot](#adopting-the-merge-bot)
- [Adopting the Gates](#adopting-the-gates)
- [Adopting the Pure Functions](#adopting-the-pure-functions)
- [Adopting the Release Chain](#adopting-the-release-chain)
- [Adopting the Type-Specific Tasks](#adopting-the-type-specific-tasks)
- [What a Pilot Proves](#what-a-pilot-proves)
- [Open Decisions](#open-decisions)

## Why

A standard workflow copied into twenty repos is twenty files that go stale at twenty different rates. A fix to a shared job is a fleet sweep rather than one edit. A defect in a snippet seeds itself into every repo that adopted it. The carry-versus-reach test in [GOVERNANCE.md "Hub-Hosted Tooling"][governance-hub-hosted-tooling] already decides this for scripts. A workflow whose job graph is identical across repos of a type meets the same test, so it is reached rather than carried.

The audit today grades a carried workflow at `interface` fidelity, meaning it checks the job keys and the artifact seam and leaves the body owned. That was the strongest contract the schema could express for a copied file. Two of the most-copied files, `publish-release.yml` and `validate-task.yml`, could not even take that. This is because their job lists come in six and twelve shapes across the fleet. Hosting the job graph in the hub is the contract the schema could not express.

## Measured State

`uv run --no-project --script spec/workflow_reuse.py --report` reads every cataloged repo's `.github/workflows/` from its ground-truth branch. It compares each file against the hub canonical of the same name, after the normalization the verbatim engine applies. It clusters the copies of each canonical into variants and writes [reports/workflow-reuse.md][workflow-reuse-report]. That report is the burn-down. Its fleet total names the files, the lines, and the share of lines byte-identical to a canonical. It also names the files that already reach a hub reusable workflow or composite action. The migration is done when the copies of each standard workflow reach zero and the callers reach the number of repos that need it.

The first run, at hub `7c67328` on 2026-08-15 before the merge-bot moved, read 108 workflow files and 10,964 lines across 20 downstream repos. 5,385 of those lines, 49 percent, were byte-identical to a hub canonical. The rest is mostly a per-repo edit of the same canonical rather than independent code. One file reaches the hub, PhotoCleaner's `validate-task.yml` consuming the `prose-gate` action. Every other copy carries its job bodies.

The identical share is read against the hub's current canonical, so it falls twice for one workflow. It falls once when the hub canonical becomes a caller stub, since every copy still carrying the job bodies stops matching it. It falls again when the copies adopt the stub and their lines leave the fleet. The second reading for the merge-bot was at hub `47c0c28`. There the identical share had fallen, with the files, the lines, and the callers unchanged. The three numbers to watch across phases are therefore the files, the lines, and the callers. The identical share is the duplication that remains inside them.

## Target Model

A workflow whose job graph is identical across repos of a type is reached, not carried. The hub hosts it as a `workflow_call` reusable workflow. A downstream repo carries a caller stub. The stub is the trigger, the concurrency group, one pinned `uses:`, an explicit `secrets:` map, and a `with:` block for the inputs it sets. Where a repo has behavior of its own, it carries a composite action at the conventional hook path. Everything else a repo carries today for that workflow is deleted.

### Layers

1. **The hub reusable workflow**, at `.github/workflows/<name>-task.yml` in the hub. It follows [GOVERNANCE.md "Workflow YAML Conventions"][governance-workflow-yaml-conventions], so the file ends `-task.yml` and its `name:` ends "task". It owns the job graph, the permissions each job needs, the validate-at-entry step, the artifact seam, retention, and the ruleset-bound aggregator name. It checks out the caller's repo by default. A hub-owned action or sibling workflow uses GitHub's `$/` self-repository syntax, which resolves it at the reusable workflow's commit. When a gate needs an implementation file, its composite action owns that file and invokes it through `GITHUB_ACTION_PATH`. So the workflow does not need a second hub checkout.
2. **The hook**, a composite action at `.github/actions/<hook>/action.yml` in the caller's repo. A hub job resolves it in one order: the caller's path when `hashFiles('.github/actions/<hook>/action.yml')` is non-empty, else the hub default through `$/.github/actions/<default>`. A required hook with no default fails its job with `::error::` naming the missing path.
3. **The caller stub**, downstream, under thirty lines. The audit grades it at `interface` fidelity. The caller job key, the hub task the `uses:` names, and the secrets it maps are the contract. The `with:` block is the repo's own.
4. **The hub's own use.** The hub calls its own task files by `./` path. So every hub pull request exercises the reusable file at least at parse level, and fully for the workflows the hub itself runs.

### The Hook Contract

A hook receives the fixed inputs [WORKFLOW.md "Reusable-Task Parameter Contract"][workflow-reusable-task-parameter-contract] gives a leaf today. Those are `ref`, `branch`, `smoke` where relevant, and the NBGV version outputs where a build needs them. It reports back through step outputs and, for a release target, through the existing artifact seam, `release-asset-<branch>-<target>`, which the hub's `github-release` job collects by pattern. Each task finds a hook by its `action.yml` alone, so a hook named `action.yaml` is never run. The `install-test-deps` hook is an exception, taking `leg` and `directories` inputs and reporting nothing back. It may also run a check that needs that leg's environment. A failure there fails the leg's `unit-test` job before its Python tests run. The `pre-test` hook is another, taking no inputs and reporting nothing back. Each `unit-test-dotnet` leg runs it before the .NET SDK setup, where a .NET test project exists and the caller carries the hook. So a system tool a .NET test shells out to is installed before those tests run. The `build-release-asset` hook is another, writing its files into the `output-directory` it receives, on a smoke run too, and leaving the upload to the task. The task accepts only regular files at that directory's top level and refuses a subdirectory, a symlink, or a dot-prefixed name. A package hook also uploads the artifact its publish job consumes: a NuGet hook uploads `nuget-build-<branch>` as well as its `release-asset-*`. A PyPI hook uploads `pypi-build-<branch>`, and a PyPI-only caller whose hook uploads no `release-asset-*` sets `expect_release_assets` false. A NuGet or PyPI hook has to carry that exact package-artifact name or its publish job finds nothing. The `package-consume` hook is another, optional and taking `frameworks`, `package-id`, `version`, and `feed-dir` inputs while reporting nothing back. `build-nuget` runs it once after the hub default's own package consume check, in smoke and publish runs alike. So the hook loops over the JSON `frameworks` array itself. A caller carrying its own `build-nuget` hook gets neither check, since that hook's output location is unknown to the hub. The `validate` and `resolve-upstream` hooks can also take one string from their caller. `validate-task.yml` and `check-upstream-version-task.yml` each declare an optional `hook-input` input. Each passes a non-empty value on to its hook's own `hook-input` input. The task passes it from a step of its own, run only when the caller sets it. So a caller passing none runs a hook declaring no such input exactly as before. A caller that sets it needs a hook declaring `hook-input` as an optional input. The caller defines what the value means. It can name which of two callers runs the hook, or carry a change-gate result an expensive check skips on. The hub's no-op `validate-default` never receives it. A hook may use marketplace actions, which is the reason a hook is a composite action rather than a script. A toolchain setup, a Docker build, or a coverage upload is a `uses:` step, and a shell script cannot carry one. Action pins inside a hook follow the SHA-pinning rule like any other workflow content, and Dependabot bumps them in the repo that carries the hook. A hook runs with no persisted git credential, since every checkout ahead of a hook sets `persist-credentials: false`. A hook that runs git against the remote therefore passes its own credential to that call.

### Pinning

A downstream `uses:` reads `ptr727/ProjectTemplate/.github/workflows/<name>-task.yml@<sha> # <tag>`. The SHA is the hub `main` commit a release tag points at, and the comment is that tag. Hub tags carry no `v`, so the comment reads `# 2.0.334` rather than `# v2.0.334`. A `develop` SHA is not bumpable. That is because Dependabot compares the pinned commit against tags and a commit no tag names has no version to bump from. PhotoCleaner's `prose-gate` pin documents this in place. Dependabot's `github-actions` ecosystem keeps reusable-workflow references current the same way it keeps action pins current. So a released pin bumps on the same schedule as every other action in the repo. The first such bump in the fleet is the live proof of both sentences.

A downstream pull request may pin a hub feature-branch SHA to test a hub change that is still in flight. Such a pull request re-pins to a released `main` SHA before it merges. `scripts/repo_gate.py check_sha_pin` reads the owner and repository out of the reference and confirms the SHA resolves, for a reusable workflow exactly as for an action.

The sequencing consequence is that a hub task lands on `develop`, promotes to `main`, and is released before any downstream carries a bumpable pin. The catalog snippet for a caller stub therefore lands one release after the task it names. That is because a snippet under `catalog/snippets/workflows/` is scanned by the same pin gate and cannot carry a placeholder SHA. The [Rollout][rollout] section carries that ordering as checkboxes per stage.

A stub in this document pins `@<hub-main-commit-sha> # <release-tag>`, never a literal. No Dependabot scan reads a pin quoted in a document or a snippet, so a literal there only goes stale. A catalog snippet keeps a literal minimum known-good pin, a release carrying every input the snippet passes. That pin moves when the task's interface changes, not with each release. An adopter therefore resolves every hub pin to the latest release before committing the stub, and Dependabot bumps it from there. `gh release view --repo ptr727/ProjectTemplate --json tagName --jq .tagName` names that release. `gh api "repos/ptr727/ProjectTemplate/commits/<release-tag>" --jq .sha` names the `main` commit its tag points at.

### Secrets and Permissions

Every hub task declares the secrets it needs by name under `on.workflow_call.secrets`, and a caller maps each one explicitly. Most are `required: true`. A mechanism's secret is `required: false` where the task treats it as one of several opt-in targets, such as `DOCKER_HUB_USERNAME`/`DOCKER_HUB_ACCESS_TOKEN` in `build-release-task.yml`. A package-registry credential is not among them, since `NUGET_USERNAME` and the PyPI OIDC exchange are read by the caller stub's own `publish-nuget` / `publish-pypi` job. They are not passed into the task, per [Adopting the Release Chain][adopting-the-release-chain]. The same names are `required: true` in a task built around that one mechanism instead, such as `DOCKER_HUB_USERNAME`/`DOCKER_HUB_ACCESS_TOKEN` in `build-docker-task.yml`. Whether `secrets: inherit` is used is decided by the call's own boundary, not by the fleet's preference. [GitHub documents the keyword][gh-reusing-workflows] for a caller in the same organization or enterprise as the called workflow, and the fleet is a personal account. So a cross-repository call to a hub task names each secret it passes, and `inherit` is never used on one. A call whose job needs none passes no `secrets:` key, which is what the [Adopting the Gates][adopting-the-gates] `validate` stub does. A call by local path stays inside one repository. There the caller's own secret store is the one the called workflow reads, so `inherit` is available. Availability is not a reason to use it, and this repository's own local-path calls name their secrets or pass none. Both shapes run in the fleet today. One repo carries a local-path `inherit` call beside a cross-repository call that names its secrets. Another proves an inherited value reaches a publishing task that authenticates from it. The declared names are the ones [`spec/secrets.json`][secrets] already declares for the mechanism the task implements, so the secret audit and the workflow agree by construction. An environment-scoped secret is the exception. `spec/secrets.json` declares none of `DEPLOY_SSH_PRIVATE_KEY` and the `SITE_AUTH_TOKEN_ID`/`SITE_AUTH_TOKEN` pair beside it. That is because each lives in a GitHub Environment rather than the repository store. It is also because no hub audit or configuration tool inventories the secrets an environment holds, per the `deploy-ssh` mechanism note in `spec/secrets.json`. The deploy task itself fails its run when one it needs reaches its job empty, which is a runtime check rather than an audit. The optional `SUBMODULES_TOKEN` of `validate-task.yml` is the other exception. It implements no mechanism, so the caller maps whichever of its own secrets reads its private submodules. That secret's name is in the caller's registry `requiredSecrets`, with its scope in `spec/secrets.json`, which is where the secret audit reads it.

A hub task declares no job-level `permissions:` where every write goes through the App token, and the caller sets `permissions: {}`. A called workflow can only keep or reduce the caller's grant. A callee job naming a scope the caller did not grant fails at startup even when its `if:` is false. Declaring nothing in the callee is therefore the shape that cannot fail against any caller, and it gives `GITHUB_TOKEN` no scope. A task whose job genuinely writes with `GITHUB_TOKEN`, such as a release upload, declares that scope in the callee job. It also documents it in the stub's comment so the caller grants it.

A caller of `validate-task.yml` grants `pull-requests: read` beside `contents: read`, for the lint job's live read of a pull request's labels. GitHub serves that read with no grant only on a public repository. The lint job declares the scope too, since a job's own `permissions:` block narrows the caller's grant to what it names. A callee job naming an ungranted scope fails at startup. So a stub carries the grant before its pin reaches a task whose lint job declares the scope.

### The Hub Is Its Own First Consumer

The hub's own `.github/workflows/` carries the caller stubs it needs, each calling its task by `./` path. The stub is byte-shaped like a downstream stub apart from that one line. So a change to a task is felt in the hub's own CI first. This is also what makes the hook fallback path run on every hub pull request. The hub carries no hook of its own for a job with a default, so the default runs here on every change.

## Hook Catalog

The target set. A row exists once its hub task ships, and until then the row is the plan.

| Hub task | Hooks, at `.github/actions/<hook>/action.yml` in the caller | Hub default |
| --- | --- | --- |
| `merge-bot-task.yml` | none, extra bot rules are a `with:` input | not applicable |
| `validate-task.yml` | `validate` (a repo's own domain checks, beyond the fleet doc-lint block and the generic unit-test jobs), `install-test-deps` (a `test-matrix` leg's dependency install and per-leg checks). Also `pre-test`, for system tools the .NET tests need | no-op for `validate`, none for `install-test-deps`, which is required where `test-matrix` or `test-matrix-file` is set. None for `pre-test` |
| `get-version-task.yml`, `publish-plan-task.yml` | none | not applicable |
| `build-release-task.yml` | `dotnet-publish`, `build-nuget`, `build-pypi`, `build-release-asset`, `package-consume` (optional, run once after the hub default's package consume check, and skipped where the caller carries its own `build-nuget` hook) | `dotnet-publish-default`, `nuget-build-default` followed by `package-consume-nuget`, `pypi-build-default` followed by `package-consume-pypi`, none for `build-release-asset`, which is required where `enable_release_asset` is set, and none for `package-consume` |
| `build-docker-task.yml` | `docker-prepare` (extra tags, build-args, matrix), `docker-build-base` | vanilla single-target from `image`, base build required when `build-base` |
| `publish-docker-readme-task.yml` | `docker-readme-transform` | publish `Docker/README.md` or `README.md` as-is |
| `check-upstream-version-task.yml` | `resolve-upstream` | none, required |
| `deploy-site-task.yml`, `codegen-task.yml` | `deploy`, `codegen` | none, required |

## The Docker Family

The five live `build-docker-task.yml` copies share an identical core. It is QEMU and Buildx setup, a Docker Hub login on every build for the higher rate limit, and `docker/build-push-action` with a `type=registry` `buildcache-<branch>` cache. It tags `latest` or `develop` plus `SemVer2`, passes a `LABEL_VERSION` build-arg, and pushes the Docker Hub description on a `main` publish. What varies is data or a pre-step, never the core.

- **Vanilla single-target** repos differ only in the image name and the build-arg list. That is data, carried in the stub's `with:`.
- **Upstream-pinned** repos read a committed upstream version file before the build and add a `:<upstream-version>` tag and version build-args. That is a `docker-prepare` hook.
- **Multi-image** repos read a matrix file, optionally build base images first, then build each image with its own tags, args and cache repository. That is a `docker-prepare` hook emitting the matrix, plus a `docker-build-base` hook the task calls when `build-base` is set. The task logs in to Docker Hub before that hook runs, since a composite action cannot read secrets. It passes the hook `push`, `ref`, `branch`, and `platforms`, the platform list the core builds the product images for. The hook sets up its own QEMU and Buildx for a multi-arch list.

The hub task takes `push`, `ref`, `branch`, `smoke`, the NBGV version outputs, `image`, an optional `matrix`, and `build-base`. The `matrix` is a JSON list of `{name, tags, build-args, context, dockerfile, cache-repo}`, defaulting to the single entry `image` implies. The core job body stays hub-owned. So the cache policy, the multi-arch platform selection (`linux/amd64,linux/arm64` on every publish, `linux/amd64` on a smoke build), and the login-on-smoke are decided once. The in-job description push earlier per-repo copies carried is not part of the hub core (see the readme paragraph below).

Docker Hub README publishing is a hub task of its own, `publish-docker-readme-task.yml`. It has the size-limited overview, the repository list, and a `docker-readme-transform` hook in place of today's `transform-run` string input. The in-job description push in the build task is dropped in its favor. So the readme publishes once per release rather than once per image build. Upstream dependency monitoring is one hub task, `check-upstream-version-task.yml`, with a `resolve-upstream` hook in place of today's `resolver-command` string input and an `auto-merge` input. A tracker whose bump must wait for a human sets `auto-merge: false`, which gives the pull request a head prefix the merge-bot rules do not match. The rebuild-on-upstream-change trigger stays in the caller stub as a `push` filtered to the state file. Multi-stage Dockerfile builds are inconsistent across the Docker repos. That is Dockerfile content rather than workflow content, so it is tracked as a type-level improvement beside this work rather than inside it.

## Rollout

This section is the tracker a session resumes from, and git is its only persistence. Every item is a checkbox with the evidence that closed it, a pull request, a commit, or a release tag. The change that closed the item writes the evidence into it. A session picking this work up reads this section first. It takes the first unchecked item whose stage is open, and verifies its claim against the current tree before acting on it. It does the work in its own worktree, and ticks the item in the same pull request. Nothing here is ticked by intention. An item is ticked when the thing it names is on `develop`, or, for an adoption, on the named repo's ground-truth branch. [`TODO.md`][todo] "Hub-Hosted Reusable Workflows" carries the reasoning behind each stage, and the open questions and what is settled. This section carries the state.

A stage carries three kinds of item, plus a proof item where a claim needs a live run. **Hub** is the hub pull request that ships the task and its stub, and the catalog snippet that follows the release. **Release** is the promotion and release that gives the task a pinnable `main` commit. It is needed since a downstream stub pins a released tag and nothing can adopt before one exists. **Adoption** is one checkbox per repo, ticked when that repo's ground-truth branch carries the stub and the audit reports no `interface` finding on the file. **Proof** is a checkbox for a behavior only a live run demonstrates, ticked with the run URL. Stage 0 is the merge-bot's hub and release items plus its proofs. Stage 1 is its adoption, split so the adoption list is a stage of its own. The exit metric per stage comes from [reports/workflow-reuse.md][workflow-reuse-report], as follows. Every downstream copy of the stage's files becomes a caller, so the callers column equals the copies column. The report's downstream line total, 10,964 on the first run, also falls toward the stubs plus the genuinely repo-specific hooks. Regenerate that report in the pull request that ticks a stage's last adoption, so the number and the tick land together.

### Stage 0: Design, Measurement, and the Merge-Bot Task

- [x] `docs/reusable-workflows.md`, `spec/workflow_reuse.py`, `reports/workflow-reuse.md`, `.github/workflows/merge-bot-task.yml`, the hub's own caller stub, and the manifest contract for `merge-bot-pull-request.yml`, on `develop` in #744 (`f33fa7e`).
- [x] Promoted to `main` in #746 (`20616e0`) and released as `2.0.338`, the first tag carrying `merge-bot-task.yml`.
- [x] The catalog caller snippet `catalog/snippets/workflows/merge-bot-pull-request.yml`, pinned to `20616e0a70613ad8727d567990f5d0e082f5275c # 2.0.338`, in #748, the pull request that added this section.
- [x] The first Dependabot pull request against hub `develop` after `f33fa7e` merges through `merge-bot-task.yml`. That proves the callee reads the caller's `pull_request_target` payload, the explicit `secrets:` map, App-token minting in a callee, and `permissions: {}` at the caller. If it fails on the token grant, the fallback is at the caller, since a callee cannot widen what its caller grants. In that case replace `permissions: {}` with `contents: read`, the least scope, and widen only to what the failing run names. Dependabot PR #771 merged to `develop` with `--squash` in [run-771][run-771]. The callee job `Merge dependabot pull request job` succeeded, so `permissions: {}` held and the fallback was not needed.
- [x] The first Dependabot pull request against hub `main` after `20616e0` merges with `--merge`. Dependabot PR #770 merged to `main` with `--merge` in [run-770][run-770]. Both pull requests were merged by `app/ptr727-codegen`.
- [x] Release: `2.0.822` is the first hub release carrying the `delete-merged-bot-branch` job, from #2340 (`0d8c6cc`). The catalog snippet lists `closed` in its stub `types` for every adopter, whether or not it sets `delete-branch: true`. Each adopter setting it carries `closed`, as its record in Stage 1 says, per [#2336][issue-2336].
- [ ] Proof: the first Dependabot pull request merged into hub `develop` once the delete job is on `develop` has its head branch deleted. Tick with the run URL.

### Stage 1: Merge-Bot Adoption

Adoptable since `2.0.338`. Each repo replaces the whole of its `.github/workflows/merge-bot-pull-request.yml` with the stub in [Adopting the Merge-Bot][adopting-the-merge-bot], on its own feature branch. The audit's `PENDING` finding on that file, `job 'merge-bot' is pending adoption`, is the work list. The pilot goes first, and its pin's resolution and its first Dependabot bump are proof items here.

- [x] PhotoCleaner (pilot): adopted on `develop` in ptr727/PhotoCleaner#53 at `a3158ce` and promoted to `main`, its ground-truth branch, in ptr727/PhotoCleaner#54 at `4efcae8`, both on 2026-08-15. On `main`, `python3 spec/audit.py PhotoCleaner` reports no `interface` finding on the file. PhotoCleaner was chosen as a release-model repo with Dependabot, .NET publish and Docker targets and a fresh resync, so what it shows is the mechanism. The live proofs it owes are the two proof items directly below. They are cross-repository resolution of the pin with a Dependabot PR to `develop` merged with `--squash` through the callee, and Dependabot bumping the pin. Each is ticked with its evidence when it happens. `delete-branch: true` and `closed` landed in ptr727/PhotoCleaner#187 at `b4b7369`.
- [ ] Proof: the first `pull_request_target` run on PhotoCleaner `develop` after `a3158ce` resolves the owner-scoped `uses:` and merges the Dependabot PR that opened it. Tick with the run URL.
- [ ] Proof: Dependabot opens a `Bump ptr727/ProjectTemplate` PR on PhotoCleaner after the next hub release. Tick with the PR.
- [x] HomeAutomation-Config (operational model at adoption, the direct-to-develop path, and release model since its 2026-09-24 reclassification): adopted on `develop` in ptr727/HomeAutomation-Config#58 at `d920805`. The pull request was merged 2026-08-19 and carried on `main`, its ground-truth branch, where `merge-bot-pull-request.yml` calls `merge-bot-task.yml` by pin. On `main`, `python3 spec/audit.py HomeAutomation-Config` reports no `interface` finding on the file.
- [x] homeassistant-purpleair (third, `rules: '[{"head-prefix": "ha-version-bump/", "base": "develop"}]'` and `delete-branch: true`): adopted on `develop` in ptr727/homeassistant-purpleair#371 at `532ab78` and promoted to `main`, its ground-truth branch, in ptr727/homeassistant-purpleair#373 at `32a33d1`. There `merge-bot-pull-request.yml` calls `merge-bot-task.yml` by pin with both inputs. `closed` landed in ptr727/homeassistant-purpleair#815 at `be8d21a`.
- [x] Proof: the `rules` input end to end. The stub landed on homeassistant-purpleair `develop` in ptr727/homeassistant-purpleair#371 at `532ab78`. The first App pull request its `check-ha-version.yml` tracker opened after that is ptr727/homeassistant-purpleair#417 from `ha-version-bump/matrix`. No built-in pair matches that head, and the stub's `rules` entry matched it in [run-purpleair-417][run-purpleair-417].
- [x] Proof: the `merge-app` job merges a pull request the App opened. The `Merge App pull request job` in [run-purpleair-417][run-purpleair-417] resolved the rule and enabled auto-merge under the App token. `app/ptr727-codegen` merged ptr727/homeassistant-purpleair#417 to `develop` on 2026-10-07.
- [x] ESPHome-NonRoot (`delete-branch: true`, built-in upstream-version pairs cover its tracker): adopted with `closed` on `develop` in ptr727/ESPHome-NonRoot#326 at `54cde69`, merged 2026-10-22. It is carried on `main`, its ground-truth branch, where `merge-bot-pull-request.yml` calls `merge-bot-task.yml` by pin.
- [x] NxWitness (`delete-branch: true`, drops the Dependabot semver-major filter per D8.1 unless the open decision lands first): adopted on `develop` in ptr727/NxWitness#592 at `3c0ea13`. The pull request was merged 2026-09-26 and carried on `main`, its ground-truth branch, where `merge-bot-pull-request.yml` calls `merge-bot-task.yml` by pin. `closed` landed in ptr727/NxWitness#703 at `5f0086c`.
- [x] KiCadLibrary: adopted with the semver-major filter dropped per D8.1, in ptr727/KiCadLibrary#59. The change was promoted to `main` in ptr727/KiCadLibrary#65, where the `main` audit run 2026-10-04T01:15:54Z reports no `interface` finding.
- [x] LanguageTags (`delete-branch: true`): adopted on `develop` in ptr727/LanguageTags#336 at `e44eb09`, merged 2026-09-02 and carried on `main`, its ground-truth branch, where `merge-bot-pull-request.yml` calls `merge-bot-task.yml` by pin. `delete-branch: true` and `closed` landed in ptr727/LanguageTags#502 at `1fdc8f8`.
- [x] aiopurpleair (`delete-branch: true`): adopted on `develop` in ptr727/aiopurpleair#103 at `3b69dc3`, merged 2026-09-09 and carried on `main`, its ground-truth branch, where `merge-bot-pull-request.yml` calls `merge-bot-task.yml` by pin. `closed` landed in ptr727/aiopurpleair#288 at `13d87bf`.
- [x] MediaTools: adopted on `develop` in ptr727/MediaTools#32 at `7ed693e`, merged 2026-09-26 and carried on `main`, its ground-truth branch, where `merge-bot-pull-request.yml` calls `merge-bot-task.yml` by pin. Its stub sets no `delete-branch`.
- [x] VSCode-Server-DotNetCore: adopted on `develop` in ptr727/VSCode-Server-DotNetCore#129 at `ca46db7`, merged 2026-09-26 and carried on `main`, its ground-truth branch, where `merge-bot-pull-request.yml` calls `merge-bot-task.yml` by pin.
- [x] Blog: adopted on `develop` in ptr727/Blog#97 at `71bcb64`, merged 2026-08-23 and carried on `main`, its ground-truth branch, where `merge-bot-pull-request.yml` calls `merge-bot-task.yml` by pin.
- [x] ESPHome-Config: adopted on `develop` in ptr727/ESPHome-Config#100 at `a21dfd7`, merged 2026-08-19 and carried on `main`, its ground-truth branch, where `merge-bot-pull-request.yml` calls `merge-bot-task.yml` by pin.
- [x] HomeAssistant-Config: adopted on `develop` in ptr727/HomeAssistant-Config#33 at `f980637`, merged 2026-08-20 and carried on `main`, its ground-truth branch, where `merge-bot-pull-request.yml` calls `merge-bot-task.yml` by pin.
- [x] PlexCleaner: adopted on `develop` in ptr727/PlexCleaner#940 at `0e9b0b9`, merged 2026-08-30 and carried on `main`, its ground-truth branch, where `merge-bot-pull-request.yml` calls `merge-bot-task.yml` by pin.
- [x] Utilities: adopted on `develop` in ptr727/Utilities#451 at `78c081b`, merged 2026-08-30 and carried on `main`, its ground-truth branch, where `merge-bot-pull-request.yml` calls `merge-bot-task.yml` by pin.
- [x] Vantage-Config: adopted on `develop` in ptr727/Vantage-Config#19 at `e4fd8e2`, merged 2026-09-27 and carried on `main`, its ground-truth branch, where `merge-bot-pull-request.yml` calls `merge-bot-task.yml` by pin.
- [x] AudioCleaner: adopted on `develop` in ptr727/AudioCleaner#39 at `f8c5a45`, merged 2026-12-31 and carried on `main`, its ground-truth branch, where `merge-bot-pull-request.yml` calls `merge-bot-task.yml` by pin.
- [x] EspDinIoT: adopted on `develop` in ptr727/EspDinIoT#36 at `f416260`, merged 2026-12-31 and carried on `main`, its ground-truth branch, where `merge-bot-pull-request.yml` calls `merge-bot-task.yml` by pin.
- [x] Financial-Modeling: adopted on `develop` in ptr727/Financial-Modeling#116 at `66a550a`, merged 2026-08-20 and carried on `main`, its ground-truth branch, where `merge-bot-pull-request.yml` calls `merge-bot-task.yml` by pin.
- [x] HolidayLights: adopted on `develop` in ptr727/HolidayLights#15 at `28a714c`, merged 2026-10-25 and carried on `main`, its ground-truth branch, where `merge-bot-pull-request.yml` calls `merge-bot-task.yml` by pin.
- [x] `reports/workflow-reuse.md` regenerated with `merge-bot-pull-request.yml` showing callers equal to copies, on 2026-12-31 in #5545.

### Stage 2: The Gates

Hub: `validate-task.yml` hosts a `lint` job (the fleet doc-lint block, language lint by tree detection, the prose gate, and the repo gate). It also hosts a `unit-test` job per kind. The `unit-test-dotnet` job runs a `dotnet test` per .NET line, and the `unit-test` job runs a `pytest` or `unittest` suite under coverage in each Python directory. Each skips cleanly where the caller carries no project of its kind. The Python job fails a declared Python directory that has no tests. The task also hosts a `validate` job resolving the `validate` hook for a repo's own domain checks. The `lint` and `unit-test` jobs decide #729 in their `uvx` tool steps. There is no `test-pull-request-task.yml`: the ruleset-bound aggregator stays in the caller stub by design. A task wrapping one line that calls `validate-task.yml` hosts nothing generic, so the stub shapes live in [Adopting the Gates][adopting-the-gates] instead. The trigger shape, operational or release, settles #585 in that same section. This stage is where the hook fallback is first proven live. The hub carries its own `validate` hook. So a hub pull request exercises the override path. That hook is the hub's registry and spec check, script self-tests, fleet-skills check, and unclassified-character report. A repo with no hook of its own exercises the default. The repo gate also shellchecks and schema-checks every composite action under `.github/actions/`, so a downstream repo gets that check at its next pin bump.

- [x] Hub pull request on `develop` with the task, the hub's own hook and default, and the manifest contracts, [#760][pr-760]. The catalog snippets are left for the release that follows.
- [x] Promoted to `main` in #774 (`0b07a59d`) and released as `2.0.352`, the first tag carrying `validate-task.yml`.
- [x] Catalog snippets for both stub shapes in [Adopting the Gates][adopting-the-gates]. The no-build shape has one, `catalog/snippets/workflows/test-pull-request.yml`, re-pinned to `2.0.376` in #826 and to `2.0.1166` to pass the `workflow-model` input. The release-with-smoke shape has `catalog/snippets/workflows/test-pull-request-smoke.yml`, pinned to `2.0.587` when it landed.
- [x] Hook override path observed on a hub pull request run, [proof run][override-path-run] (runs `./.github/actions/validate`, no hub checkout). Default path observed on PhotoCleaner's adoption pull request, [pilot smoke run][pilot-smoke-run], where the hub's `validate-default` ran because that repo carries no `validate` hook. The follow-up self-reference pilot also runs the bundled prose and repository gates through `$/.github/actions/` without checking out the hub.
- [x] PhotoCleaner (pilot, release trigger shape with smoke, the same repo that piloted stage 1): ptr727/PhotoCleaner#55 on `develop` (`c80cb29`). The change was promoted in ptr727/PhotoCleaner#56 (`fa91db0`). Both were on 2026-08-16. `test-pull-request.yml` calls the hub validate task and no repo hook was needed.
- [x] HomeAutomation-Config (second pilot, operational trigger shape at adoption, and release model since its 2026-09-24 reclassification): ptr727/HomeAutomation-Config#58 on `develop` (`d920805`). The pull request was merged 2026-08-19 and carried on `main`, its ground-truth branch, where `test-pull-request.yml` calls `validate-task.yml` by pin. There the same audit reports no `interface` finding on that file.

Other repos are one checkbox each below. A Python adopter owes one precondition before its bump. The `unit-test` job fails when a Python directory's run wrote no `coverage.xml`. That job's Python leg runs in each directory the caller names in `python-directories`, or at the root where it names none. So a `pytest` adopter puts `pytest-cov` among its test dependencies before it bumps, per D1.6. So it also puts a `--cov=<package>` selector in its own `pyproject.toml` before it bumps, per D1.6. aiopurpleair, Financial-Modeling, and homeassistant-purpleair carry both. The hub cannot smoke-test this itself, having no `tests/` of its own.

- [x] Utilities: adopted on `develop` in ptr727/Utilities#451 at `78c081b`, merged 2026-08-30 and carried on `main`, its ground-truth branch, where `test-pull-request.yml` calls `validate-task.yml` by pin.
- [x] LanguageTags: adopted on `develop` in ptr727/LanguageTags#336 at `e44eb09`, merged 2026-09-02 and carried on `main`, its ground-truth branch, where `test-pull-request.yml` calls `validate-task.yml` by pin.
- [x] aiopurpleair: adopted on `develop` in ptr727/aiopurpleair#109 at `c9d889e`, merged 2026-09-10 and carried on `main`, its ground-truth branch, where `test-pull-request.yml` calls `validate-task.yml` by pin.
- [x] homeassistant-purpleair: adopted on `develop` in ptr727/homeassistant-purpleair#441 at `9cae4e1`. The pull request was merged 2026-10-11 and promoted to `main`, its ground-truth branch, in ptr727/homeassistant-purpleair#444 at `c92a9b8`, where `test-pull-request.yml` calls `validate-task.yml` by pin.
- [x] Financial-Modeling: adopted on `develop` in ptr727/Financial-Modeling#115 at `f6882cf`, merged 2026-08-20 and carried on `main`, its ground-truth branch, where `test-pull-request.yml` calls `validate-task.yml` by pin.
- [x] PlexCleaner: adopted on `develop` in ptr727/PlexCleaner#1064 at `84fd00e`. The pull request was merged 2026-10-29 and promoted to `main`, its ground-truth branch, in ptr727/PlexCleaner#1098 at `1876563`, where `test-pull-request.yml` calls `validate-task.yml` by pin. The same change added a `RegressionTests/tests/` suite, and both validator callers name `RegressionTests` in `python-directories`.
- [x] ESPHome-NonRoot: adopted on `develop` in ptr727/ESPHome-NonRoot#326 at `54cde69`, merged 2026-10-22 and carried on `main`, its ground-truth branch, where `test-pull-request.yml` calls `validate-task.yml` by pin.
- [x] VSCode-Server-DotNetCore: adopted on `develop` in ptr727/VSCode-Server-DotNetCore#129 at `ca46db7`, merged 2026-09-26 and carried on `main`, its ground-truth branch, where `test-pull-request.yml` calls `validate-task.yml` by pin.
- [x] NxWitness: adopted on `develop` in ptr727/NxWitness#592 at `3c0ea13`, merged 2026-09-26 and carried on `main`, its ground-truth branch, where `test-pull-request.yml` calls `validate-task.yml` by pin.
- [x] KiCadLibrary: adopted in ptr727/KiCadLibrary#59, promoted to `main` in ptr727/KiCadLibrary#65, where the `main` audit run 2026-10-04T01:15:54Z reports no `interface` finding.
- [x] EspDinIoT: adopted on `develop` in ptr727/EspDinIoT#36 at `f416260`, merged 2026-12-31 and carried on `main`, its ground-truth branch, where `test-pull-request.yml` calls `validate-task.yml` by pin.
- [x] ESPHome-Config: adopted on `develop` in ptr727/ESPHome-Config#100 at `a21dfd7`, merged 2026-08-19 and carried on `main`, its ground-truth branch, where `test-pull-request.yml` calls `validate-task.yml` by pin.
- [x] HomeAssistant-Config: adopted on `develop` in ptr727/HomeAssistant-Config#33 at `f980637`, merged 2026-08-20 and carried on `main`, its ground-truth branch, where `test-pull-request.yml` calls `validate-task.yml` by pin.
- [x] MediaTools: adopted on `develop` in ptr727/MediaTools#32 at `7ed693e`, merged 2026-09-26 and carried on `main`, its ground-truth branch, where `test-pull-request.yml` calls `validate-task.yml` by pin.
- [x] AudioCleaner: adopted on `develop` in ptr727/AudioCleaner#39 at `f8c5a45`, merged 2026-12-31 and carried on `main`, its ground-truth branch, where `test-pull-request.yml` calls `validate-task.yml` by pin.
- [x] Vantage-Config: adopted on `develop` in ptr727/Vantage-Config#19 at `e4fd8e2`, merged 2026-09-27 and carried on `main`, its ground-truth branch, where `test-pull-request.yml` calls `validate-task.yml` by pin.
- [x] HolidayLights: adopted on `develop` in ptr727/HolidayLights#15 at `28a714c`, merged 2026-10-25 and carried on `main`, its ground-truth branch, where `test-pull-request.yml` calls `validate-task.yml` by pin.
- [x] Blog: adopted on `develop` in ptr727/Blog#99 at `fa4b364`, merged 2026-08-23 and carried on `main`, its ground-truth branch, where `test-pull-request.yml` calls `validate-task.yml` by pin.
- [x] `reports/workflow-reuse.md` regenerated with `validate-task.yml` at 0 copies (a hub-only file no repo carries) and `test-pull-request.yml` showing callers equal to copies, on 2026-12-31 in #5545.

### Stage 3: The Pure Functions

Hub: `get-version-task.yml` and `publish-plan-task.yml` hosted, and the downstream copies deleted on adoption. PlexCleaner gains the `plan` job D4.1 requires by adopting rather than by a copy.

- [x] Hub pull request on `develop`, #759.
- [x] Promoted to `main` in #774 (`0b07a59d`) and released as `2.0.352`, the first tag carrying `get-version-task.yml` and `publish-plan-task.yml`.
- [ ] Catalog snippet for a caller stub, after the release. A caller of either task is a job inside a repo's own `publish-release.yml` or a future `build-release-task.yml`. The caller is not a standalone top-level workflow. So today's honest answer is no snippet, only the `with:`/`uses:` lines in [Adopting the Pure Functions](#adopting-the-pure-functions). Revisit if an adopting repo's shape argues otherwise.
- [x] Adoption, one checkbox per carrier added when the hub pull request merges. Every one below is ticked.
  - [x] ESPHome-NonRoot (`get-version-task.yml` and `publish-plan-task.yml`): carries no copy of either, and its `plan` job calls `publish-plan-task.yml` by pin. Versioning runs through the hub's `build-release-task.yml`, which calls `get-version-task.yml`. Read on `main`, its ground-truth branch, at `6ba8634` on 2026-12-31.
  - [x] NxWitness (`get-version-task.yml` and `publish-plan-task.yml`): carries no copy of either, and its `plan` job calls `publish-plan-task.yml` by pin. Versioning runs through the hub's `build-release-task.yml`, which calls `get-version-task.yml`. Read on `main`, its ground-truth branch, at `0756743` on 2026-12-31.
  - [x] PhotoCleaner (`get-version-task.yml`): carries no copy. Versioning runs through the hub's `build-release-task.yml`, which calls `get-version-task.yml`. Read on `main`, its ground-truth branch, at `aa65c7d` on 2026-12-31.
  - [x] PlexCleaner (`get-version-task.yml`, and gains the `plan` job D4.1 requires by adopting `publish-plan-task.yml` rather than by a copy): its copy deleted. Versioning runs through the hub's `build-release-task.yml`, which calls `get-version-task.yml`. Its `plan` job calls `publish-plan-task.yml` by pin. The change was adopted on `develop` in ptr727/PlexCleaner#940 at `0e9b0b9`, merged 2026-08-30 and carried on `main`, its ground-truth branch. There `.github/workflows/` holds only the `merge-bot-pull-request.yml`, `publish-release.yml`, and `test-pull-request.yml` stubs.
  - [x] VSCode-Server-DotNetCore (`get-version-task.yml`): carries no copy, with versioning through the hub's `build-release-task.yml`, which calls `get-version-task.yml`. The change was adopted on `develop` in ptr727/VSCode-Server-DotNetCore#129 and carried on `main`, its ground-truth branch, at `e571822`. There the `main` audit run 2026-10-16T06:40:34Z reports no `interface` finding.
  - [x] KiCadLibrary (`get-version-task.yml`): its copy deleted, with versioning through the hub's `build-release-task.yml`, which calls `get-version-task.yml`, in ptr727/KiCadLibrary#60. The change was promoted to `main` in ptr727/KiCadLibrary#65, where the `main` audit run 2026-10-04T01:15:54Z reports no `interface` finding.
  - [x] aiopurpleair (`get-version-task.yml`): carries no copy. Versioning runs through the hub's `build-release-task.yml`, which calls `get-version-task.yml`. Read on `main`, its ground-truth branch, at `746f33a` on 2026-12-31.
  - [x] homeassistant-purpleair (`get-version-task.yml`): adopted on `develop` in ptr727/homeassistant-purpleair#372 at `2725f91`, which deleted its copy and pointed its local `build-release-task.yml` at the hub's. It is promoted to `main` in ptr727/homeassistant-purpleair#373 at `32a33d1`. Since the Stage 4 adoption below, the call runs through the hub's `build-release-task.yml`, and `main` carries no `get-version-task.yml`.
  - [x] Utilities (`publish-plan-task.yml`): carries no copy, and `publish-release.yml` calls it by pin. Read on `main`, its ground-truth branch, at `2b78e08` on 2026-12-31.
- [x] `reports/workflow-reuse.md` regenerated with `get-version-task.yml` and `publish-plan-task.yml` at 0 copies, since both are hub-only files no repo carries, on 2026-12-31 in #5545.

### Stage 4: The Release Chain and the Docker Core

Hub: `build-release-task.yml` provides the `dotnet-publish`, `build-nuget`, and `build-pypi` hooks. It also provides the `build-release-asset` hook for a file target it ships no leaf for, such as an `eda` data zip. `build-docker-task.yml` follows [The Docker Family][the-docker-family]. The three no-asset release shapes collapse into `expect_release_assets`. No `publish-release-task.yml` ships. A caller stub's `plan`, `validate`, `publish`, `publish-nuget`, and `publish-pypi` jobs each reach one hub task directly or push what the task built. That wiring varies across the fleet's trigger shapes, so another reusable workflow would become caller-owned inputs.

`build-release-task.yml` reaches `get-version-task.yml` and `build-docker-task.yml` through `$/`, so both sibling tasks resolve at the same hub commit the downstream caller pins. It keeps `validate-release` inline because that gate belongs to the release orchestrator. `build-docker-task.yml` also ships as a task in its own right for a caller that wants only the Docker leg. The `dotnet-publish-default`, `nuget-build-default`, and `pypi-build-default` actions require explicit project paths. `dotnet-publish-default` also takes an optional framework, threaded as `dotnet_publish_framework`, which a multi-targeted app sets to the one framework it ships. Each default action validates its required inputs when selected, while caller-provided hooks remain free to use different inputs.

- [x] Hub pull request on `develop` in #762.
- [x] Promoted to `main` in #774 (`0b07a59d`) and released as `2.0.352`, the first tag carrying `build-release-task.yml` and `build-docker-task.yml`. The first release attempt, on `82fecef`, ended in `startup_failure` in [run-startup-failure][run-startup-failure] because `build-nuget` and `github-release` declared job-level permissions. #772 fixed it before #774 promoted.
- [x] PhotoCleaner (pilot, vanilla Docker plus .NET publish): ptr727/PhotoCleaner#55 on `develop` (`c80cb29`), promoted in ptr727/PhotoCleaner#56 (`fa91db0`). The migration deleted five carried task files. It mapped every value to a task input (`dotnet_publish_project`, `docker_image`) and needed no repo hook. The [pilot publish run][pilot-publish-run] released `1.1.11` with the .NET publish asset and Docker image. That run exposed an archive naming regression between the hub default and the repo leaf. The fix derives the name from the project file, with `dotnet_publish_asset_name` as an override. The next PhotoCleaner release proves the fix.
- [x] PlexCleaner (second, the same shape): adopted on `develop` in ptr727/PlexCleaner#940 at `0e9b0b9`, merged 2026-08-30 and carried on `main`, its ground-truth branch. There `publish-release.yml` calls `build-release-task.yml` by pin, and so does the smoke job in `test-pull-request.yml`.
- [x] VSCode-Server-DotNetCore (vanilla Docker only): `publish-release.yml` on `main`, its ground-truth branch, calls `build-release-task.yml` by pin with `enable_docker: true` and the other legs off. The repo's `main` at `e571822` carries only the `merge-bot-pull-request.yml`, `publish-release.yml`, and `test-pull-request.yml` stubs, where the `main` audit run 2026-10-16T06:40:34Z reports no `interface` finding.
- [x] ESPHome-NonRoot (`docker-prepare` hook for the upstream pin): `publish-release.yml` calls `build-release-task.yml` by pin, and `.github/actions/docker-prepare` reads the pinned upstream versions. Read on `main`, its ground-truth branch, at `6ba8634` on 2026-12-31.
- [x] NxWitness (matrix hook and `build-base`): `publish-release.yml` calls `build-release-task.yml` by pin. `.github/actions/docker-prepare` supplies the matrix, and `.github/actions/docker-build-base` builds the base images. Read on `main`, its ground-truth branch, at `0756743` on 2026-12-31.
- [x] KiCadLibrary (`build-release-asset` hook for its library zip, the hook's first caller): adopted in ptr727/KiCadLibrary#60. The change was promoted to `main` in ptr727/KiCadLibrary#65, where the `main` audit run 2026-10-04T01:15:54Z reports no `interface` finding. The adopted change was first published as 2.1.48.
- [x] homeassistant-purpleair (`build-release-asset` hook for its integration zip): adopted on `develop` in ptr727/homeassistant-purpleair#404 at `a9d5060`, promoted to `main`, its ground-truth branch, in ptr727/homeassistant-purpleair#405 at `cfbb112`. There `publish-release.yml` calls `build-release-task.yml` by pin, and the `build-release-asset` hook builds the zip. `test-pull-request.yml` calls `build-release-task.yml` by pin since ptr727/homeassistant-purpleair#441 at `9cae4e1`, promoted to `main` in ptr727/homeassistant-purpleair#444 at `c92a9b8`.
- [x] The NuGet, PyPI and remaining release repos: `publish-release.yml` in each of the 22 downstream repos calls `build-release-task.yml` by pin. None keeps a local copy of a release task. Read on each repo's `main` on 2026-12-31.
- [x] The [pilot smoke run][pilot-smoke-run] exercised `build-release-task.yml` on PhotoCleaner's pull request. Hub defaults ran get-version, validate-release, `dotnet-publish`, `docker-prepare`, and `build-docker`. NuGet, PyPI, and the base build skipped.
- [x] Cross-repository `$/` resolution observed on PhotoCleaner pull request #58 in [self-reference smoke run][self-reference-smoke-run]. Nested get-version and Docker tasks, the .NET publish default, and the Docker prepare default all resolved from the pinned hub feature commit and passed.
- [x] A real publish through `build-release-task.yml` observed on the PhotoCleaner pilot, [pilot publish run][pilot-publish-run]: release `1.1.11` on `fa91db0` with `Publish GitHub release job` and `Build Docker image job` both succeeding.
- [x] The first real (non-smoke) NuGet publish through the chain, from ptr727/Utilities at `f3b4cc9` (`2.0.526`), failed the NuGet.org token exchange `HTTP 401`. That is because the OIDC `job_workflow_ref` claim named this hub's `build-release-task.yml` rather than the publishing repository's own workflow. The build itself passed and every later job skipped, so the run published nothing and left no partial release. PhotoCleaner, the pilot, sets `enable_nuget: false`, so the NuGet leg had never run for real. Fixed by moving the push to the caller stub's own `publish-nuget` job, the shape `build-pypi` already used, per [Adopting the Release Chain][adopting-the-release-chain]. A smoke build never reaches either push, so no pull request can catch this class and each adopter's first real release is where it surfaces. Each NuGet adopter owes a stub edit with its next pin bump. The edit drops `nuget: true`, the `NUGET_USERNAME` secret mapping and `id-token: write` from its `publish` job, and adds the `publish-nuget` job. It is owed because those two names are no longer declared on the task and a pin bump without the edit startup-fails. Every NuGet and PyPI adopter also owes its publish job the artifact-delete condition `if: ${{ !cancelled() && steps.download.outcome == 'success' }}`, per D5.2. The condition goes with `id: download` on the download step, per D5.2. That is because a step left without one skips on exactly the failed push it exists for. The same adopter also confirms its nuget.org trusted-publishing policy names its own `publish-release.yml`. It repoints the policy where the pre-fix workaround for this same failure, pointing the policy at the hub task, left it naming `build-release-task.yml`. Both steps are owed because the `job_workflow_ref` claim moves back to the publishing repository with the push. ptr727/Utilities proved both halves on one commit. A first release run failed the token exchange on the stale policy, and the next succeeded after the policy was repointed.
- [x] The catalog caller snippet `catalog/snippets/workflows/publish-release.yml`, pinned to `6c88850128629bb449fd73c7fbf82968c6cd1557 # 2.0.587`, settling #1473. It landed once the release chain's renamed .NET publish interface had shipped and the package push had moved to the caller's own job.
- [ ] Proof: the next PhotoCleaner release names its .NET publish asset `PhotoCleaner.7z`, which the asset-name fix in this repository derives from the project file. Tick with the release.
- [x] `reports/workflow-reuse.md` regenerated with `build-release-task.yml` and `build-docker-task.yml` at 0 copies (hub-only files) and `publish-release.yml` showing callers equal to copies, on 2026-12-31 in #5545.

### Stage 5: The Type-Specific Tasks

Hub: `publish-docker-readme-task.yml` with a `docker-readme-transform` hook, `check-upstream-version-task.yml` with a `resolve-upstream` hook and an `auto-merge` input, and `deploy-site-task.yml` with a `deploy` hook. The hub also hosts `run-codegen-pull-request-task.yml` with a `codegen` hook. `build-datebadge-task.yml` is retired rather than hosted, since the badge service it renders is deprecated. The `branching-and-release-model` skill's note that the target list stays per repo is retired here. This is done once the release-chain stage that makes it true has shipped.

- [x] Hub pull request on `develop` in #761.
- [x] Promoted to `main` in #774 (`0b07a59d`) and released as `2.0.352`, the first tag carrying `publish-docker-readme-task.yml`, `check-upstream-version-task.yml`, `deploy-site-task.yml`, and `run-codegen-pull-request-task.yml`.
- [ ] Adoption, one checkbox per carrier added when the hub pull request merges.
  - [x] VSCode-Server-DotNetCore (`publish-docker-readme-task.yml`): `publish-release.yml` on `main`, its ground-truth branch, calls `publish-docker-readme-task.yml` by pin and keeps no local copy, at `e571822`. There the `main` audit run 2026-10-16T06:40:34Z reports no `interface` finding.
  - [x] PlexCleaner (`publish-docker-readme-task.yml`): adopted on `develop` in ptr727/PlexCleaner#940 at `0e9b0b9`, merged 2026-08-30 and carried on `main`, its ground-truth branch. There `publish-release.yml` calls `publish-docker-readme-task.yml` by pin and keeps no local copy.
  - [x] NxWitness (`publish-docker-readme-task.yml` and `run-codegen-pull-request-task.yml`): `publish-release.yml` calls the first by pin, and `run-periodic-codegen-pull-request.yml` the second. Read on `main`, its ground-truth branch, at `0756743` on 2026-12-31.
  - [ ] ESPHome-NonRoot (`check-upstream-version-task.yml`, both trackers, the second with `auto-merge: false` and `hook-input`)
  - [x] Blog (`deploy-site-task.yml`): `deploy-site.yml` stays as its own caller and calls the task by pin. Read on `main`, its ground-truth branch, at `254baf0` on 2026-12-31.
  - [x] LanguageTags (`run-codegen-pull-request-task.yml`): `run-periodic-codegen-pull-request.yml` is its scheduler and calls the task by pin. Read on `main`, its ground-truth branch, at `12e4601` on 2026-12-31.
  - [x] KiCadLibrary (deletes `build-datebadge-task.yml` and its caller job outright, adopting no new stub): deleted in ptr727/KiCadLibrary#59. The change was promoted to `main` in ptr727/KiCadLibrary#65, where the `main` audit run 2026-10-04T01:15:54Z reports no `interface` finding.
- [ ] Catalog snippets for `publish-docker-readme-task.yml`, `check-upstream-version-task.yml`, `deploy-site.yml`, `deploy-site-task.yml`, and `run-codegen-pull-request-task.yml` pinned to the release that first carries each task. `catalog/snippets/workflows/run-periodic-codegen-pull-request.yml` now exists, since [Codegen](#adopting-the-type-specific-tasks) already states it keeps the same per-repo shape as today. The other four stay open. `publish-docker-readme-task.yml` and `check-upstream-version-task.yml` are each a job embedded in a repo's own workflow. Neither is a standalone top-level caller with a snippet of its own. And `deploy-site.yml` carries no manifest-wide snippet by design, since each site's own shape varies around the shared `deploy` job.
- [ ] `reports/workflow-reuse.md` regenerated, and the fleet total's callers equal to the sum of the stubs the fleet needs.
- [x] The environment-secret handoff in the deploy-site adoption, the task's own `environment:` binding (not the caller's, which cannot carry one, [issue #942][issue-942]). That binding resolves `DEPLOY_SSH_PRIVATE_KEY` from the caller's environment store across a cross-repository `uses:`. [Confirmed against Blog's own `staging` environment][run-cross-repo-secret-probe]: `DEPLOY_SSH_PRIVATE_KEY` resolved (masked, non-empty), and only the separately-tracked `SITE_BASE_URL` naming mismatch was missing.
- [x] The `deploy` hook's `verify` mode gained a same-shaped secret handoff as `DEPLOY_SSH_PRIVATE_KEY` above it. Blog's `checks/check-live-urls.sh` raised the case, against its own staging environment's token-gated auth. `deploy-site-task.yml` declares an optional, generic `SITE_AUTH_TOKEN_ID`/`SITE_AUTH_TOKEN` pair and forwards it into the `verify` invocation as `env:`, the named-pair shape decided in [issue #929][issue-929]. Which product gates a given environment, and how a caller maps its secrets to these two names, stays that repo's concern, not the hub's.
- [x] A second site served by the same deploy on its own hostname gets its own handoff. That is because a gate's token opens only the resource it was issued for. `deploy-site-task.yml` declares an optional `SITE_EXTRA_AUTH_TOKEN_ID`/`SITE_EXTRA_AUTH_TOKEN` pair, checked both-or-neither and against a non-empty `SITE_EXTRA_BASE_URL` variable. It forwards all three into the `verify` invocation as `env:`, the shape decided in [issue #2031][issue-2031].
- [ ] The default `docker-readme-transform` action resolving through `$/` at the caller's pinned hub commit, observed on a caller with no override hook. Tick with the run URL.
- [ ] `$/` recognized by a released actionlint, so the scoped `.github/actionlint.yaml` ignores can drop.

## Adopting the Merge-Bot

A downstream repo replaces the whole of its `.github/workflows/merge-bot-pull-request.yml` with the stub below and deletes nothing else. The stub is the catalog snippet `catalog/snippets/workflows/merge-bot-pull-request.yml` byte for byte except its pin line, which adoption resolves to the latest release per [Pinning][pinning]. Its App-signed pull requests keep merging by the built-in rules (`codegen-main` to `main`, `codegen-develop` to `develop`, `upstream-version-main` to `main`, `upstream-version-develop` to `develop`). A repo with a tracker outside those pairs adds one `rules` entry per pair. A repo that keeps its repository-wide branch auto-delete off and still wants bot branches gone sets `delete-branch: true`. That input deletes the head of a merged in-repo Dependabot or App pull request from the `closed` event. The delete is a lease-guarded push, so it removes the branch only while its tip still equals the merged head. It never deletes a head named `main` or `develop`. It takes effect once the stub's pin reaches a release carrying the delete job, because an older pin ignores `closed`.

```yaml
name: Merge bot pull request action

# Thin caller: the merge-bot is the hub's reusable merge-bot-task.yml, which every fleet repo reaches rather than carries.
# The trigger is pull_request_target so the called workflow resolves from the trusted base rather than the PR head, and no job checks out PR code.
on:
  pull_request_target:
    types: [opened, reopened, synchronize, closed, auto_merge_disabled]

# GOVERNANCE.md "Workflow YAML Conventions" Concurrency exception (1).
concurrency:
  group: ${{ github.workflow }}-${{ github.event.pull_request.number }}
  cancel-in-progress: false

# Every write in the called workflow uses the App token, so GITHUB_TOKEN gets no scope.
permissions: {}

jobs:

  merge-bot:
    name: Merge bot pull request job
    uses: ptr727/ProjectTemplate/.github/workflows/merge-bot-task.yml@<hub-main-commit-sha> # <release-tag>
    secrets:
      CODEGEN_APP_CLIENT_ID: ${{ secrets.CODEGEN_APP_CLIENT_ID }}
      CODEGEN_APP_PRIVATE_KEY: ${{ secrets.CODEGEN_APP_PRIVATE_KEY }}
    # A repo with a tracker outside the built-in codegen and upstream-version pairs adds a with: block.
    # The block carries a rules JSON array of head or head-prefix plus base.
    # A repo that keeps the repository-wide auto-delete off and still wants bot branches gone sets delete-branch true in the same block.
```

A repo that needs either input appends the block to the `merge-bot` job. This is the shape for a repo with a `ha-version-bump/` tracker into `develop` that also wants its bot branches deleted:

```yaml
    with:
      rules: '[{"head-prefix": "ha-version-bump/", "base": "develop"}]'
      delete-branch: true
```

The task's inputs are `app-login` (default `ptr727-codegen[bot]`), `rules`, and `delete-branch` (default `false`), which when `true` deletes the bot head once the merge lands. The `rules` input is a JSON array of `{"head": "<exact>"}` or `{"head-prefix": "<prefix>"}` plus `"base"`, default `[]`. The merge method follows the base, `develop` squashes and `main` merges, so a rule carries none. An App pull request that matches no rule is annotated with a warning rather than merged. So a renamed tracker branch is visible in the run rather than silent.

GitHub can disable auto-merge with every check green, so the stub also triggers on `auto_merge_disabled`. The task then re-arms once the base branch has settled, and fails instead where the base's rules no longer require status checks. Where every check is green, `gh` merges at once instead, so a refused merge fails the job. [WORKFLOW.md D8.1][workflow-d8] is the contract. A stub carrying the event under an older pin runs nothing on it, since every job of an older task skips that event. The App keeps its permissions for this. A merge it may not perform surfaces as that failed job rather than as a pull request left open and green.

The merge jobs arm auto-merge only on a base whose rules require status checks, since those checks then gate the merge. An operational repository's `develop` requires none. On such a base the merge job waits for every check run and commit status on the pinned head, apart from the merge-bot's own jobs. It merges directly once they pass, and fails on a failed check, a moved head, or its bound, per [WORKFLOW.md D8.1][workflow-d8]. A person then recovers it as the [branch protection reference][branch-protection-reference] states. A head with no check but the merge-bot's own never passes. So a bot pull request that nothing else checks fails at the bound. That wait reads checks under the App token, so the App holds `checks: read` and `statuses: read`. A read refused there fails the job naming the permission, which means an installation has not accepted it yet.

Two copies today filter Dependabot by ecosystem and semver tier before merging. [WORKFLOW.md D8.1][workflow-d8] says every Dependabot tier merges, with checks rather than the bump magnitude as the gate. Those two repos therefore drop the filter on adoption unless the [Open Decisions][open-decisions] below settle otherwise.

## Adopting the Gates

A downstream repo replaces its own `validate-task.yml` job bodies and its `test-pull-request.yml`'s inline lint job with one of the two stub shapes. It also deletes the copy of `validate-task.yml` per the `retire` disposition in `spec/divergences.json`. The [no-build caller snippet][no-build-caller-snippet] is the complete no-build shape. The release-with-smoke shape below is the [release-with-smoke caller snippet][smoke-caller-snippet] byte for byte except its pin lines. A downstream repo carries the release-with-smoke shape as `.github/workflows/test-pull-request.yml`, since the catalog file takes another name only because the no-build snippet holds that one. Adoption resolves each shape's pins to the latest release per [Pinning][pinning]. A downstream `publish-release.yml` reaches the same `validate-task.yml` by a released pin for its `validate` job. The hub workflow uses its local task path instead.

**No-build repos** carry the operational trigger shape [WORKFLOW.md "Branch Model"][workflow] states and [#585][issue-585] settles. In that shape a direct push to `develop` runs CI advisory (no required check binds the direct-commit allowance). In that shape a `pull_request` runs it pre-merge and actionable. A release-model repo with no build target keeps only the stub's `pull_request` and `workflow_dispatch` triggers. It has no direct-commit allowance to keep advisory. It also drops the stub's `workflow-model` input, since `release` is the default.

An operational repo also names its model in the `workflow-model` input, which defaults to `release`. On that default the prose gate's `comment-added` rule stands down on a `develop -> main` promotion, since each promoted line was reviewed on its own pull request. A conflicted promotion is opened from a branch cut from `main` that merges `develop`, and it stands down too. The gate reads that shape from the head's content, never its name. Each line in a path the head changes has to appear in that path at the head's merge base with `develop` or with `main`. An operational repo may commit to `develop` directly, so its promotion can be the first review those lines get, and the rule runs there:

```yaml
    with:
      workflow-model: operational
```

The value is the registry's `workflowModel`, and any value other than `release` runs the rule on a promotion. A caller reaches the input only from a release carrying it. An operational repo whose pin predates one therefore advances the pin before adding the input. The no-build caller snippet passes it. The audit's `interface.workflow-model` check reports an operational caller that passes no `workflow-model: operational`, and a release caller passing any value other than `release`.

A repo whose `validate` hook runs an expensive domain check, such as a firmware compile, can pass its own change-gate result in the `hook-input` input. The hook then skips a change that does not touch the check. It no longer re-derives the event and the diff, a second copy of logic the caller holds. The hook declares `hook-input` as an optional input and reads it as `inputs.hook-input`. A caller reaches the input only from a release carrying it, so its pin advances first.

A repo whose `validate` hook needs a git submodule's content sets the `submodules` input. A board checked against a part library pinned as a submodule is one. Its value is `true` for the top-level submodules, or `recursive` where a submodule carries its own. Only the `validate` job's checkout fetches them, ahead of the hook. No other job fetches a submodule, so the lint job never reads a submodule's files. A private submodule's repository also needs a token. The caller maps a secret of its own holding it to the task's optional `SUBMODULES_TOKEN` secret. `actions/checkout` fetches the caller's repository and every submodule with that one token, so the token reads each of those repositories. A caller passing neither checks out exactly as before. The `validate` job's entry step fails a `submodules` value other than `true` or `recursive`, and a token passed with no `submodules` value. A repo whose `publish-release.yml` also reaches `validate-task.yml` passes both there too. A caller reaches the input only from a release carrying it, so its pin advances first.

```yaml
    with:
      submodules: 'true'
    secrets:
      SUBMODULES_TOKEN: ${{ secrets.LIBRARY_READ_TOKEN }}
```

**Release repos with a smoke build** carry the standard `pull_request` trigger, a `changes` paths-filter job, and a `smoke-build` job. The paths-filter follows WORKFLOW.md D1.1: each of the repo's own targets gets an entry listing that target's own paths, a document it ships included. That leaves both docs outside every target and `.github/workflows/**` matching nothing. So it satisfies D1.4 without naming a workflow path at all. The smoke build reaches the hub's `build-release-task.yml` by pin, the same task the repo's own `publish-release.yml` calls. So the repo deletes its copy of `build-release-task.yml` per the `retire` disposition in `spec/divergences.json`. So the repo does not keep one for the smoke leg, per [Adopting the Release Chain][adopting-the-release-chain].

```yaml
name: Test pull request action

on:
  pull_request:
  workflow_dispatch:

concurrency:
  group: ${{ github.workflow }}-${{ github.ref }}
  cancel-in-progress: true

permissions: {}

jobs:

  # One entry per target this repo builds, listing that target's own paths, so a touched target never falls through unfiltered (D1.1).
  # A negation such as '!.github/workflows/**' marks a pull request changing only docs outside every target as a target change, which scenario S2 requires to skip.
  # A repo carrying its own build hook lists .github/actions/** too, since that hook builds the target.
  changes:
    name: Detect changed targets job
    runs-on: ubuntu-latest
    permissions:
      contents: read
      pull-requests: read
    outputs:
      release: ${{ steps.filter.outputs.release }}
    steps:
      - name: Checkout code step
        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - name: Filter changed paths step
        id: filter
        if: github.event_name == 'pull_request'
        uses: dorny/paths-filter@fbd0ab8f3e69293af611ebaee6363fc25e6d187d # v4.0.1
        with:
          filters: |
            release:
              - 'Widget/**'
              - 'README.md' # Packed into the package, so a shipped input (D1.1).
              - 'Directory.Build.props'
              - 'Directory.Packages.props'
              - 'global.json'
              - 'version.json'
              - '.github/actions/**'

  # A C# or Python repo adds secrets: with CODECOV_TOKEN mapped by name here, per D1.6.
  # A repo keeping its pytest legs in a tracked file names it in a test-matrix-file input, once the pin reaches a release declaring one.
  validate:
    name: Validate sources job
    uses: ptr727/ProjectTemplate/.github/workflows/validate-task.yml@<hub-main-commit-sha> # <release-tag>
    permissions:
      contents: read
      pull-requests: read

  # Never publishes and never uploads (D1.3): smoke: true disables every publish path in build-release-task.
  smoke-build:
    name: Smoke build job
    needs: [changes]
    if: github.event_name == 'workflow_dispatch' || needs.changes.outputs.release == 'true'
    uses: ptr727/ProjectTemplate/.github/workflows/build-release-task.yml@<hub-main-commit-sha> # <release-tag>
    permissions:
      contents: read
    # A Docker repo maps DOCKER_HUB_USERNAME and DOCKER_HUB_ACCESS_TOKEN by name here.
    # That is because the task logs in to Docker Hub on every build for the higher rate limit.
    with:
      smoke: true
      github: false
      dockerhub: false
      # Every enable_* input except enable_release_asset defaults true on the task.
      # This one-target caller turns off the ones it does not build and leaves its own on that default, the same set its publish-release.yml passes.
      enable_docker: false
      enable_pypi: false
      # A PyPI caller sets python-versions here to the value it passes validate-task.yml.
      enable_dotnet_publish: false
      nuget_project: ./Widget/Widget.csproj
      # On a pull_request event github.ref_name is the PR ref (for example 123/merge), never the target branch.
      # The logical branch therefore reads base_ref first and falls back to ref_name only on a non-PR trigger.
      branch: ${{ github.base_ref || github.ref_name }}

  # Treats a skipped smoke-build (an unchanged target) as pass, and blocks on failure or cancelled (D1.5, D7.4).
  # Only a pull_request run takes the ruleset-bound name.
  # So a dispatch on a pull request's head cannot post the required check without that pull request's gates.
  check-workflow-status:
    name: ${{ github.event_name == 'pull_request' && 'Check pull request workflow status job' || 'Check workflow status job' }}
    runs-on: ubuntu-latest
    needs: [changes, validate, smoke-build]
    if: always()
    steps:
      - name: Check workflow results step
        run: |
          set -Eeuo pipefail
          for result in "changes:${{ needs.changes.result }}" "validate:${{ needs.validate.result }}"; do
            name="${result%%:*}"
            value="${result#*:}"
            if [[ "$value" != "success" ]]; then
              echo "::error::Job '$name' did not succeed ($value)."
              exit 1
            fi
          done
          if [[ "${{ needs.smoke-build.result }}" != "success" && "${{ needs.smoke-build.result }}" != "skipped" ]]; then
            echo "::error::Job 'smoke-build' did not succeed (${{ needs.smoke-build.result }})."
            exit 1
          fi
```

Both stub shapes share two trigger rules. The `pull_request` trigger names no base branch. A base filter starts no run for a stacked pull request, one opened against another feature branch. Once retargeted onto `develop`, it waits at "Expected, waiting for status to be reported". The trigger keeps the default activity types, so a retarget starts no run. The head keeps the check its last run posted against the old base. So a retargeted pull request is pushed to, or closed and reopened, before it merges, which validates it against its new base. The aggregator's `name:` is an expression yielding the ruleset-bound name only on a `pull_request` run, per [WORKFLOW.md][workflow] D1.5. A `workflow_dispatch` run, and the no-build shape's push to `develop`, report `Check workflow status job` instead. So a run on a pull request's head that skipped that pull request's gates cannot post its required check. The audit's `interface` check reports a literal aggregator name in a stub that any other event also triggers.

**A repo with a check too slow for every pull request** may run it only on the way to `main`, per [WORKFLOW.md][workflow] D1.2. The job sits beside `validate` in the repo's own `test-pull-request.yml`, and its body in a local task the publisher calls too. The example covers a repo that ships builds for platforms other than the Linux x64 the hub's legs test on:

```yaml
  # Main-only (D1.2), so a pull request into develop tests on Linux x64 alone.
  test-platforms:
    name: Test platforms job
    if: github.event_name == 'workflow_dispatch' || github.base_ref == 'main'
    uses: ./.github/workflows/test-platforms-task.yml
    permissions:
      contents: read
```

The aggregator adds the job to its `needs:`, and accepts a skip only where the condition leaves the job out (D1.5):

```yaml
          platforms="${{ needs.test-platforms.result }}"
          if [[ "$platforms" == "skipped" && "$GITHUB_EVENT_NAME" != "workflow_dispatch" && "$GITHUB_BASE_REF" != "main" ]]; then
            echo "Job 'test-platforms' runs only on the way to main; skipped here."
          elif [[ "$platforms" != "success" ]]; then
            echo "::error::Job 'test-platforms' did not succeed ($platforms)."
            exit 1
          fi
```

In `publish-release.yml` the same job runs on every publish, and the publish job requires it beside `validate`:

```yaml
  test-platforms:
    name: Test platforms job
    needs: [plan]
    if: ${{ needs.plan.outputs.publish == 'true' }}
    uses: ./.github/workflows/test-platforms-task.yml
    permissions:
      contents: read

  publish:
    name: Publish project release job
    needs: [plan, validate, test-platforms]
    if: >-
      ${{ needs.plan.outputs.publish == 'true' && needs.validate.result == 'success'
      && needs.test-platforms.result == 'success' }}
```

`validate-task.yml` expects the following of the repository it gates, and each one fails quietly where it is missing:

- **A mypy target.** The `Type check Python step` passes mypy no path where the config it reads sits in the directory it checks. So that config declares `files`, `packages`, or `modules`, whether it is a `[tool.mypy]` section or a `mypy.ini`, `.mypy.ini`, or `setup.cfg` `[mypy]` section. Without one mypy exits 2 with "Missing target module, package, files, or command", which reads as a broken task rather than a missing declaration. A project usually names `files = ["src", "tests"]`, and a lint-only directory `files = ["."]`.
- **One type checker.** The step runs mypy wherever mypy is configured and pyright only where it is not. A repo that runs both today keeps the second as a step in its own `validate` hook. Adopting without that hook drops the second checker while the job stays green.
- **A `pull_request` trigger for the prose gate.** The `Read comments label step`, the `Resolve prose base step`, and the `Check prose step` run only on a `pull_request` event, since a diff-scoped gate diffs against the pull request's base. A push or dispatch run skips them, while the repo gate beside them still runs. So a direct commit to `develop` reaches the prose gate only in the pull request that promotes it.

A repo that vendors a theme or imports content it does not author excludes it from the Markdown lint rather than fixing it. `.markdownlint-cli2.jsonc` is declared `"fidelity": "verbatim", "whole": true` in `spec/files.json`, so the root config is not locally editable. The exclusion therefore goes in a nested `.markdownlint-cli2.jsonc` inside the excluded directory. `markdownlint-cli2` applies a nested config to the directory it sits in and to every subdirectory below it. So the exclusion holds for a bare local run and for the CI step alike. A nested config's `ignores` patterns resolve against the directory holding it rather than against the repo root. Blog is one of the two repositories owed this, `Financial-Modeling` being the other, and neither has adopted it. Blog excludes `content/**` and `themes/*/**` through the CI input below and nothing else. Its root config also predates the `globs` key. So a bare local run there exits on a usage error rather than linting anything until that re-vendor lands. Migrating it means the re-vendor plus one file per excluded tree. `content/`, its imported WordPress archive, takes the whole subtree:

```jsonc
{
    // Imported WordPress content, not authored prose.
    "ignores": ["**/*.md"]
}
```

`themes/` is the case where that pattern would reach too far, since Blog authors `themes/README.md` and vendors only the theme directories under it. A `themes/.markdownlint-cli2.jsonc` carrying `"ignores": ["*/**"]` excludes one level down instead, which leaves that README linted. It also sits outside the vendored directories, where re-vendoring a theme cannot delete it, which the `content/` placement above does not get.

A nested config's settings merge with the root config's rather than replacing them. So the fleet rule block still governs the files it does not exclude. Express the exclusion as `ignores`. `globs` and `gitignore` are read only from the config in the directory the linter is run from. So a nested copy of either is inert.

The Lint Markdown step's `markdown-exclude-globs` input excludes in CI alone, leaving the same files flagged for anyone who runs the linter locally. It is what Blog carries today:

```yaml
  validate:
    name: Validate sources job
    uses: ptr727/ProjectTemplate/.github/workflows/validate-task.yml@<hub-main-commit-sha> # <release-tag>
    permissions:
      contents: read
      pull-requests: read
    with:
      markdown-exclude-globs: |
        !content/**
        !themes/*/**
```

`validate-task.yml` appends each line after `**/*.md` in the Lint Markdown step's own `globs:` block, unvalidated. A negated glob excludes, the intended use, but a non-negated one adds to what is linted rather than narrowing it.

The repo gate's `sha-pin` and `eol-coverage` checks read the same tracked-file list, hitting the same wall for a vendored subtree carrying its own CI. PaperMod's own workflows pin actions by floating tag, which Blog does not author. Per `themes/README.md`'s byte-identical-to-upstream invariant, Blog does not locally edit them either. `repo-gate-exclude-globs` narrows that scan the same way, one git pathspec pattern per line:

```yaml
    with:
      repo-gate-exclude-globs: |
        themes/PaperMod/**
```

`validate-task.yml` passes each line straight through to the `repo-gate` composite action's own `exclude-globs` input. That input turns each line into a `--exclude` argument for `repo_gate.py`. Unlike `markdown-exclude-globs`, a line here is never negated: it is always a pathspec to drop from `git ls-files`. So `themes/PaperMod/**` excludes, rather than `!themes/PaperMod/**`.

A repo whose Python lives below the root names each project directory in `python-directories`, one repository-relative path per line, each holding a tracked `pyproject.toml`:

```yaml
    with:
      python-directories: |
        Tools
```

Both Python jobs run in each named directory. The `lint` job runs ruff and the type check there, and the `unit-test` job runs that directory's `tests/` under coverage and uploads each report. A directory with its own `uv.lock` or `requirements*.txt` runs `pytest`. One with neither, whose `pyproject.toml` holds no `[project]` or `[build-system]` table, is the `lint-only` profile and runs `unittest` under `coverage`. A named directory that is neither, or has no `tests/`, or configures neither mypy nor pyright, fails its job. Every Python directory owes a suite and a type check. In a named directory with `requirements*.txt` and no `uv.lock`, the `lint` job runs the ruff, mypy, or pyright its environment installs. A version its requirements pin is then the one CI runs. Only for a tool the environment lacks does it fall back to `uvx`. That runs mypy and pyright at `@latest`, and ruff at the version the hub's `python-tool-pins` action reads from the `requirements.txt` beside it. A named subdirectory with no type-checker config of its own uses the root's, running the checker from the root. A uv workspace member carries no lock of its own, since its lock belongs to the workspace root. A workspace is therefore named by its root rather than by its members. A caller naming nothing keeps the root, where a root `pyproject.toml` is tracked. Naming a subdirectory drops the root unless `.` is named beside it. A root named that way sets `testpaths` in its own pytest configuration, since pytest otherwise collects the subdirectory's suite from the root too. The declaration rather than discovery decides what is gated, so the `lint` job only warns about a tracked `.py` file no named directory covers. The fleet audit compares the input against the registry's `pythonDirectories` and reports that file as a finding.

A repo whose package claims more than one interpreter names them all in `python-versions`. That input is a JSON array the `unit-test` job reads through `fromJSON` as its matrix, one leg per entry:

```yaml
  validate:
    name: Validate sources job
    uses: ptr727/ProjectTemplate/.github/workflows/validate-task.yml@<hub-main-commit-sha> # <release-tag>
    permissions:
      contents: read
      pull-requests: read
    secrets:
      CODECOV_TOKEN: ${{ secrets.CODECOV_TOKEN }}
    with:
      python-versions: '["3.13", "3.14"]'
```

The default is empty, so a caller naming nothing runs one leg, on the line its root `.python-version` selects. A caller carrying no such file fails its `lint` job where the job detects a Python directory, since every repo states its line. So a caller adds a `.python-version` before it moves its hub pin. A caller moving its line also moves its nested check name and its Codecov flag to the new line. So a `.codecov.yml` naming the old flag stops matching it. Each leg uploads under a `python-<version>` Codecov flag of its own. That keeps the legs apart in the dashboard rather than merging them into one number. And `fail-fast: false` reports a failing interpreter beside a passing one rather than cancelling the run at the first. Two things move on adoption. The nested check reads `Unit test job (Python <version>)` rather than `Unit test job`, which binds no ruleset, only the caller's own aggregator being bound. A .NET-only caller reports no Python leg, since the job skips where no Python directory resolves. And a repo that already uploaded Python coverage here uploaded it unflagged. So its series stops there and a `python-<version>` one starts beside it.

Quote each entry, and give each one a version. The `Build test matrix job` runs first on every call and refuses an array holding an entry with no non-whitespace character. Such a value would otherwise run green on an interpreter nobody chose. That is because `setup-uv` trims what it reads and then reads an empty input as an absent one. A caller reaches that by interpolating an unset value of its own, or by leaving a stray space beside it. The job also refuses an unquoted entry, since `fromJSON` admits a JSON array of numbers. Some of those numbers `uv` resolves to a real interpreter, `'[3]'` among them, so an unquoted entry is a second silent pass. The job refuses an empty array, a non-array, and concatenated JSON values, each with a named cause. The `lint` and `unit-test` jobs wait on that job, so a bad `python-versions` never reaches them.

A caller carrying a .NET test project as well runs it in the separate `unit-test-dotnet` job, so the Python legs hold no .NET step. A repo holding no Python directory reports no Python leg. The `lint` job runs once, and its Python steps run under the first interpreter `python-versions` names, or the selected line where it names none. So a `uv.lock` whose `requires-python` floor is above the default line still syncs on the selected line. A caller carrying a `.python-version` names that line first, since the release builds on it. Where a Python directory resolves, the `Build test matrix job` refuses one that does not, before the `lint` job or any unit-test job starts. The prose and repo gates beside them stay on 3.13, the floor the hub's own scripts declare. Its type check is performed at that interpreter alone. `mypy` and `pyright` each default their target to the one they run under. That holds where the repo's own `[tool.mypy]` or `[tool.pyright]` section does not name a version. Meanwhile `ruff` takes its target from `requires-python` where the `pyproject.toml` declares a `[project]` table and from its own default where it does not.

Each .NET upload carries the fixed `dotnet` flag and a `dotnet-X.Y` flag naming its line. A caller whose `.codecov.yml` configures flags names `dotnet` for the .NET unit-test share, beside the Python legs' own flags. It may also name a line's flag to read that line apart. A .NET caller's coverage reads as a `dotnet` series from its first pin bump onto a release carrying the flag, rather than unflagged.

A repo whose .NET projects multi-target names every line they build in `dotnet-versions`, such as `'["11.0", "10.0"]'` for `net10.0;net11.0`. It is the .NET counterpart of `python-versions`, and each entry is its own `Unit test job (.NET X.Y)` leg running `dotnet test --framework netX.Y`. A leg runs only the tracked `*Tests*.csproj` projects declaring `netX.Y` in their `TargetFramework` or `TargetFrameworks`, and logs each project it skips by name. A leg where no test project declares its line fails with an error naming the line. One SDK builds every target framework, and each framework's tests run under that framework's own runtime. So every leg installs every listed line beside the selected one. A caller naming none runs the one leg for the line `global.json` selects, or the fallback line. The `lint` job fails a caller carrying no `global.json` selector where a `.csproj` exists. The first entry is the `X.Y` line the root `global.json` selects, the highest target framework's, since the release builds on it. The `dotnet-sdk` action refuses a first entry naming another line, with a named cause. It also refuses an entry that is not a quoted `X.Y` line. The `Build test matrix job` runs that check, as it does for `python-versions`. The `lint` job and each unit-test job wait on that job, so a refused value fails there and none of them starts. A caller carrying no `global.json` `sdk.version` installs every entry instead of the fallback line. Without the input, the one leg runs `--framework` for the selected line alone, so a lower framework's tests never run.

A repo whose .NET suite passes only on a platform the hub's Ubuntu legs do not run, such as Windows, lists it in `dotnet-test-exclude`. Each line is the repository-relative path of a tracked `*Tests*.csproj` project.

```yaml
    with:
      dotnet-test-exclude: |
        WindowsTests/WindowsTests.csproj
```

The `Build test matrix job` fails the run on a path naming no tracked test project, with an error naming it. Each .NET leg then skips and names each listed project. A leg passes with a notice where the list holds every test project, or its line has declarers and the list holds them all. A listed project declaring a platform form of the line, such as `net10.0-windows`, counts as a declarer. So does one whose evaluation fails on Ubuntu, rather than failing the leg. The `lint` job and every other check still cover the listed projects. The `lint` job sets `EnableWindowsTargeting`, so a Windows desktop or Windows SDK project restores on its Ubuntu runner. The repo runs the listed projects, with their coverage upload, in its own validator job beside the call. The aggregator requires that job to succeed wherever it runs (WORKFLOW.md D1.2). That job renames each Cobertura report to `coverage-<guid>.cobertura.xml`, since `codecov-cli`'s finder does not match the default name. It also fails its test step when its run wrote no report, since the best-effort upload passes a missing report too (WORKFLOW.md D1.6).

A PyPI repo names the lines its built package must work under in the `python-versions` input of `build-release-task.yml`, as it does for `validate-task.yml`. The two inputs hold the same value. The input is validated like the unit-test one. Empty consumes under the one line the root `.python-version` selects. With none the default `build-pypi` leaf fails before it builds, and the `lint` job also fails the caller where it detects the Python directory. A caller's own `build-pypi` hook skips that step. After the hub default builds, the `build-pypi` job installs the wheel and, separately, the sdist into a fresh environment per line, outside the checkout. It then installs the project's locked dependency groups without the project. It asserts the installed version and that the package imports from site-packages. It runs the caller's `tests/` folder against the installed copy, from outside the project. The suite must read no path relative to the project root, and no tool setting from the working directory. It must import a sibling helper as part of a package. The project directory must hold its own `uv.lock`. A smoke run runs it unchanged and uploads nothing, and a caller's own `build-pypi` hook is outside it. WORKFLOW.md D1.8 states the guarantee.

A repo whose pytest legs differ by dependency versions names them in `test-matrix`, a JSON array of objects, one leg per entry. It replaces the `python-versions` legs. Each entry needs a string `label` naming the leg and its Codecov flag. It may carry a `python-version`, defaulting to the first `python-versions` entry, or to the selected line where `python-versions` is empty. Any other key is the repo's own, passed through to its hook.

```yaml
    with:
      test-matrix: '[{"label": "minimum", "lib": "minimum"}, {"label": "latest", "lib": "pin"}]'
```

Each label is unique, 1 to 38 characters from letters, digits, underscore, dot, and hyphen, so `python-<label>` stays a valid Codecov flag. A `python-version`, when present, is a string with a non-whitespace character. The `test-matrix` job checks all of this and builds the matrix, so a malformed value fails there with a named cause.

A repo whose legs are written by a tool keeps them in a tracked file. It names that file's path in `test-matrix-file` instead. The file holds a `test-matrix` value. The job checks the caller's tree out, reads the file, and holds its content to the same checks. Setting both inputs fails the run. A path naming no file in the checked-out tree fails it with an error naming the path, and so does content `test-matrix` would refuse.

```yaml
    with:
      test-matrix-file: .github/test-matrix.json
```

The task installs the directory's base dependencies and calls the caller's `.github/actions/install-test-deps/action.yml`. Then it runs pytest without re-syncing, so the hook's overrides survive. The hook receives a `leg` input holding the whole matrix entry as a JSON string. It also receives a `directories` input holding the resolved Python projects, one `<kind><TAB><directory>` line each. It runs at the repository root, so a repo's hook enters each directory itself. A pip directory's environment is its `.venv`. A set `test-matrix` or `test-matrix-file` with no hook fails the leg with an error. With either set, the nested check reads `Unit test job (<label>)`, which binds no ruleset. With both empty, the `python-versions` legs run with no hook.

## Adopting the Pure Functions

Neither `get-version-task.yml` nor `publish-plan-task.yml` has a caller-stub snippet of its own. That is because a caller reaching either one is a job inside a repo's own `publish-release.yml` or a future `build-release-task.yml`. A second reason is that the caller is not a standalone top-level workflow. A repo whose publisher reads NBGV's version outputs directly, without carrying the whole release orchestrator, reaches `get-version-task.yml` by pin in place of its own copy:

```yaml
  get-version:
    name: Get version information job
    uses: ptr727/ProjectTemplate/.github/workflows/get-version-task.yml@<hub-main-commit-sha> # <release-tag>
    # Outputs: SemVer2, AssemblyVersion, AssemblyFileVersion, AssemblyInformationalVersion, GitCommitId, Prerelease.
```

A repo whose publisher needs the release-gate decision reaches `publish-plan-task.yml` by pin the same way:

```yaml
  plan:
    name: Plan release job
    uses: ptr727/ProjectTemplate/.github/workflows/publish-plan-task.yml@<hub-main-commit-sha> # <release-tag>
    with:
      event_name: ${{ github.event_name }}
      actor: ${{ github.actor }}
      ref_name: ${{ github.ref_name }}
    # Outputs: publish, stable.
```

`build-release-task.yml` also calls `get-version-task.yml` through `$/`, so the sibling resolves at the release task's pinned hub commit. A caller that needs the version outputs without the rest of the release orchestrator reaches `get-version-task.yml` directly, using the pinned owner-scoped form shown above.

The `get-version` example passes no `ref`, so the task versions the triggering commit. A caller passing `ref` passes a commit on the triggering branch, usually `${{ github.sha }}`, because classification follows the trigger ref per WORKFLOW.md D3.1.

## Adopting the Release Chain

A downstream repo replaces its carried release orchestrator and per-target leaf tasks with a caller stub in its own `publish-release.yml`. The stub reaches the hub tasks by pin. `test-pull-request.yml`'s smoke job calls `build-release-task.yml` the same way, with `smoke: true` and its own fixed `enable_*` set. That set is the one its `publish-release.yml` passes. The `changes` paths filter in `test-pull-request.yml` decides only whether the smoke job runs. A multi-target caller that wires filter outputs into `enable_*` inputs and adds a dispatch bypass must also force them on. A dispatch run has no pull request diff, so the outputs can leave every target disabled. The full shape below is the catalog snippet [`publish-release.yml`][release-caller-snippet] byte for byte except its pin lines, which adoption resolves to the latest release per [Pinning][pinning]. The task declares no job-level `permissions:` of its own. That is because a called job's block is validated against the caller's grant before its `if:` runs. It is also because the block would fail a caller that does not grant it at startup. The caller therefore grants only what its enabled paths write with. That is `contents: write` and `actions: write` when it sets `github: true` on a non-smoke run. Those scopes cover the release upload, the artifact cleanup, and the [`WORKFLOW.md`][workflow] D4.7 publisher dispatch and self-cancel. The caller grants nothing beyond `contents: read` on a build-only or smoke run, where a Dependabot pull request holds a read-only token. No call to this task ever needs `id-token: write`, because neither package push happens inside it, for the reason the next paragraph gives.

Neither package push runs inside the hub task, and that is a constraint rather than a preference. NuGet.org and PyPI trusted publishing both validate the OIDC token's `job_workflow_ref` claim against the repository that owns the package. That claim names the workflow file the job actually ran from. A job running from a hub task therefore carries `ptr727/ProjectTemplate/.github/workflows/build-release-task.yml@<sha>`. So the token exchange is rejected, NuGet.org answering `HTTP 401` with `does not start with <owner>/<repo>/.github/workflows/` and PyPI rejecting the same shape under its own code. A caller hook does not avoid it, since a composite action runs inside the hub's job and leaves the claim unchanged. The hub task instead builds the package and uploads it as `nuget-build-<branch>` or `pypi-build-<branch>`. The caller stub's own `publish-nuget` or `publish-pypi` job downloads that artifact and pushes, so the claim names the publishing repository. A smoke build never reaches either push, which is why a pull request cannot catch this and the first real release is where it surfaces.

The trusted-publishing policy on NuGet.org and PyPI therefore names the publishing repository and its own `publish-release.yml`. Pointing a policy at the hub's workflow file instead would let any repository calling that task publish that package, so it is not the fix. Confirm the policy before the first release after adopting. A repository whose policy already names its own `publish-release.yml` needs no edit. A repository whose policy names `build-release-task.yml`, which is how the `HTTP 401` was worked around before the push moved, mismatches in the other direction. Its first release after adopting fails the token exchange with `expected 'build-release-task.yml', actual 'publish-release.yml'` until the policy is repointed back. Neither direction is catchable before that release, since a smoke build never reaches the token exchange.

The stub keeps the triggers of the publishing model its registry `releaseTrigger` declares, and [`WORKFLOW.md`][workflow] "Release Model" tables each model and how to choose one. The stub's first comment line names that model as `# Publishing model: <token>.`, which the audit reads against the registry. A NuGet or PyPI repo is usually `bot-push`, with `workflow_dispatch` plus a paths-filtered `push` to `main`. That push trigger is not the release gate, `publish-plan-task.yml` is, and a human merge never auto-publishes, per [`WORKFLOW.md`][workflow] D4.1. What moves to the hub is the release-gate decision, the build/version/publish job graph, and the Docker core, never the trigger. The concurrency group is ref-scoped, and a `push` by an identity outside the plan's allowlist gets a per-run group, per [`WORKFLOW.md`][workflow] D7.1. So does a `schedule` run on a publisher whose schedule never publishes. That is a dispatch-only publisher whose schedule only retests. The plan reports every `schedule` as a publish, so each of its jobs calling `build-release-task.yml` gates on `github.event_name == 'workflow_dispatch'`, per [`WORKFLOW.md`][workflow] D4.1. The concurrency block is part of the stub the adopter carries. This is the full shape, for a NuGet-library repo:

```yaml
name: Publish project release action

# Publishing model: bot-push.
# A package version cannot be re-pushed, so each bot merge touching a shipped input ships what it carries.
# Another model names its own token here and takes the triggers WORKFLOW.md "Release Model" gives it.
# Thin caller: the release chain is the hub's reusable build-release-task.yml, which every release repo reaches rather than carries.
# A dispatch-only repo whose schedule only retests also gates the publish job on github.event_name == 'workflow_dispatch', since the plan publishes every schedule.
# That repo swaps the push term in the group below for WORKFLOW.md D7.1's schedule term.

on:
  push:
    branches: [main]
    paths:
      - 'Widget/**'
      - 'README.md' # Packed into the package, so a shipped input (D1.1).
      - 'version.json'
      - 'Directory.Build.props'
      - 'Directory.Packages.props'
      - 'global.json'
  workflow_dispatch:

# GOVERNANCE.md "Workflow YAML Conventions" Concurrency exception (2).
# The expression must track publish-plan-task.yml's push rule and actor allowlist.
concurrency:
  group: ${{ github.workflow }}-${{ github.ref }}${{ github.event_name == 'push' && (github.ref != 'refs/heads/main' || (github.actor != 'ptr727-codegen[bot]' && github.actor != 'dependabot[bot]')) && format('-{0}', github.run_id) || '' }}
  cancel-in-progress: false

# GITHUB_TOKEN gets no scope by default, and each job below grants only what its hub task writes with.
permissions: {}

jobs:

  # Single source of the release-gate decision (publish or not, stable or not), reused by every job below.
  plan:
    name: Plan release job
    uses: ptr727/ProjectTemplate/.github/workflows/publish-plan-task.yml@<hub-main-commit-sha> # <release-tag>
    with:
      event_name: ${{ github.event_name }}
      actor: ${{ github.actor }}
      ref_name: ${{ github.ref_name }}

  # The same reusable gate the PR runs, on the branch tip, running only when a publish will happen.
  validate:
    name: Validate job
    needs: [plan]
    if: ${{ needs.plan.outputs.publish == 'true' }}
    uses: ptr727/ProjectTemplate/.github/workflows/validate-task.yml@<hub-main-commit-sha> # <release-tag>
    permissions:
      contents: read
      pull-requests: read
    secrets:
      CODECOV_TOKEN: ${{ secrets.CODECOV_TOKEN }}

  # Build, version, validate, and release the triggering branch.
  # Grants the write scopes the hub task needs (it declares none of its own except where a job genuinely writes, per its own header).
  publish:
    name: Publish project release job
    needs: [plan, validate]
    if: ${{ needs.plan.outputs.publish == 'true' && needs.validate.result == 'success' }}
    uses: ptr727/ProjectTemplate/.github/workflows/build-release-task.yml@<hub-main-commit-sha> # <release-tag>
    permissions:
      contents: write
      actions: write
    with:
      ref: ${{ github.sha }}
      branch: ${{ github.ref_name }}
      smoke: false
      github: true
      enable_docker: false
      enable_pypi: false
      # A PyPI caller sets python-versions here to the value it passes validate-task.yml.
      enable_dotnet_publish: false
      nuget_project: ./Widget/Widget.csproj

  # The push lives here rather than in the hub task so the OIDC token's job_workflow_ref claim names this repository.
  # A skipped publish job skips this one too, so no separate release gate is needed.
  publish-nuget:
    name: Publish NuGet library job
    needs: [validate, publish]
    runs-on: ubuntu-latest
    permissions:
      id-token: write
      contents: read
      actions: write
    steps:
      # The checkout comes first because it empties a workspace holding no repository, which would delete the download.
      - name: Checkout global.json step
        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          sparse-checkout: /global.json
          sparse-checkout-cone-mode: false
          persist-credentials: false
      - name: Download build artifacts step
        id: download
        uses: actions/download-artifact@3e5f45b2cfb9172054b4087a40e8e0b5a5461e7c # v8.0.1
        with:
          name: nuget-build-${{ github.ref_name }}
          path: ./nuget
      # Only global.json is read, so the job installs the repository's own SDK line rather than a literal that lags it.
      - name: Setup .NET SDK step
        uses: actions/setup-dotnet@0f4a354dd5547a28c70b7853dbd95d5b67886e73 # v6.1.0
        with:
          global-json-file: global.json
      # Trades the GitHub OIDC token for a short-lived NuGet key, so there is no stored API key.
      - name: NuGet login step
        id: nuget-login
        uses: NuGet/login@8d196754b4036150537f80ac539e15c2f1028841 # v1.2.0
        with:
          user: ${{ secrets.NUGET_USERNAME }}
      # Pushing the .nupkg also pushes the co-located .snupkg to nuget.org's symbol server, since no --no-symbols flag is set.
      - name: Push to NuGet.org step
        env:
          NUGET_API_KEY: ${{ steps.nuget-login.outputs.NUGET_API_KEY }}
        run: |
          set -Eeuo pipefail
          dotnet nuget push ./nuget/*.nupkg \
            --source https://api.nuget.org/v3/index.json \
            --api-key "$NUGET_API_KEY" \
            --skip-duplicate
      # See D5.2.
      - name: Delete consumed NuGet build artifact step
        if: ${{ !cancelled() && steps.download.outcome == 'success' }}
        continue-on-error: true
        env:
          GH_TOKEN: ${{ github.token }}
        run: |
          set -Eeuo pipefail
          if ! ids=$(gh api "repos/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID/artifacts" --paginate \
            --jq '.artifacts[] | select(.name == "nuget-build-" + env.GITHUB_REF_NAME) | .id'); then
            echo "::warning::Could not list NuGet build artifacts. The retention-days backstop will reap them."
            ids=""
          fi
          for id in $ids; do
            if ! gh api --method DELETE "repos/$GITHUB_REPOSITORY/actions/artifacts/$id"; then
              echo "::warning::Failed to delete artifact $id. The retention-days backstop will reap it."
            fi
          done
```

A Docker repo's stub removes the `push:` block (its paths filter with it). It adds `schedule: - cron: '0 2 * * MON'` to the trigger block. It sets `enable_docker: true`, `dockerhub: true`, `docker_image: ptr727/widget`, `enable_nuget: false` (dropping `nuget_project` with it) and `expect_release_assets: false`. It maps `DOCKER_HUB_USERNAME`/`DOCKER_HUB_ACCESS_TOKEN` under the `publish` job's `secrets:`. It drops the `publish-nuget` job, since Docker Hub has no OIDC equivalent and the hub task pushes the image itself. A PyPI repo sets `enable_pypi: true` with `pypi_project_dir` and `pypi_version_file`. It also sets `enable_nuget: false` (dropping `nuget_project`) and keeps `expect_release_assets` at its default, since the default PyPI leaf uploads a release asset. It swaps `publish-nuget` for the same shape one registry over, verbatim as today's:

```yaml
  publish-pypi:
    name: Publish PyPI library job
    needs: [validate, publish]
    runs-on: ubuntu-latest
    environment:
      name: pypi
      url: https://pypi.org/project/<package>/
    permissions:
      id-token: write
      contents: read
      actions: write
    steps:
      - name: Download build artifacts step
        id: download
        uses: actions/download-artifact@3e5f45b2cfb9172054b4087a40e8e0b5a5461e7c # v8.0.1
        with:
          name: pypi-build-${{ github.ref_name }}
          path: ./dist
      - name: Publish to PyPI step
        uses: pypa/gh-action-pypi-publish@dc37677b2e1c63e2034f94d8a5b11f265b73ba33 # v1.14.2
        with:
          packages-dir: ./dist
          skip-existing: true
      # See D5.2.
      - name: Delete consumed PyPI build artifact step
        if: ${{ !cancelled() && steps.download.outcome == 'success' }}
        continue-on-error: true
        env:
          GH_TOKEN: ${{ github.token }}
        run: |
          set -Eeuo pipefail
          if ! ids=$(gh api "repos/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID/artifacts" --paginate \
            --jq '.artifacts[] | select(.name == "pypi-build-" + env.GITHUB_REF_NAME) | .id'); then
            echo "::warning::Could not list PyPI build artifacts. The retention-days backstop will reap them."
            ids=""
          fi
          for id in $ids; do
            if ! gh api --method DELETE "repos/$GITHUB_REPOSITORY/actions/artifacts/$id"; then
              echo "::warning::Failed to delete artifact $id. The retention-days backstop will reap it."
            fi
          done
```

A file-target repo, whose release carries a file its own `build-release-asset` hook writes, varies the stub another way. It sets `enable_release_asset: true` and every other `enable_*` input to `false`. It drops `nuget_project` and the `publish-nuget` job, and keeps `expect_release_assets: true`. The hook has no hub default, so the repo carries `.github/actions/build-release-asset/action.yml`, and the task fails without it.

No `publish-release-task.yml` ships alongside `build-release-task.yml`. The jobs above are each a thin call to one hub task or a verbatim OIDC upload. The trigger policy that ties them together differs across the fleet's shapes (scheduled-plus-dispatch Docker, push-gated NuGet, PyPI, or file target). Hosting it would just move the same `with:` block one file over rather than removing it.

## Adopting the Type-Specific Tasks

Stage 5 also hosts `publish-docker-readme-task.yml`, `check-upstream-version-task.yml`, `deploy-site-task.yml`, and `run-codegen-pull-request-task.yml`. Each stub below pins the placeholder per [Pinning][pinning]. Only the codegen task has a catalog snippet, `run-periodic-codegen-pull-request.yml`, the same per-repo shape it carries today. `publish-docker-readme-task.yml` and `check-upstream-version-task.yml` are each a job embedded in a repo's own workflow. Neither is a standalone top-level caller with a snippet of its own. And `deploy-site.yml` carries no manifest-wide snippet by design, since each site's own shape varies around the shared `deploy` job. This section stays the adoption reference for the tasks above that carry no catalog snippet until a follow-on catalog change lands, per [Pinning](#pinning).

`build-datebadge-task.yml` is retired rather than hosted. `deprecatedShields` in `spec/readme-sections.json` settles that the badge service is deprecated and the badge is deleted rather than replaced. So no repo adopts a caller stub for it.

**Docker Hub readme.** A repo publishing an image replaces its `publish-docker-readme-task.yml` job body with a caller stub reaching the hub task. A `docker-readme-transform` hook, `.github/actions/docker-readme-transform/action.yml`, sets a `readme-filepath` step output naming the file to push. It is needed only to render the readme first or to override the hub default, which publishes `Docker/README.md` if present else `README.md` as-is.

```yaml
  publish-docker-readme:
    name: Publish Docker Hub readme job
    permissions:
      contents: read
    uses: ptr727/ProjectTemplate/.github/workflows/publish-docker-readme-task.yml@<hub-main-commit-sha> # <release-tag>
    with:
      ref: ${{ github.sha }}
      branch: ${{ github.ref_name }}
    secrets:
      DOCKER_HUB_USERNAME: ${{ secrets.DOCKER_HUB_USERNAME }}
      DOCKER_HUB_ACCESS_TOKEN: ${{ secrets.DOCKER_HUB_ACCESS_TOKEN }}
```

The caller grants `contents: read` explicitly. This is because the task's own jobs declare that scope for their checkout steps. It is also because a callee can only keep or reduce what its caller grants, never widen it. A multi-image repo passes `manifest` and `manifest-jq` in place of relying on the single-repository default, the same as today. NxWitness derives its Docker Hub repository list from `./Make/Matrix.json` inline in `publish-release.yml` today rather than through a standalone file. So its adoption also moves that job to the stub above.

**Upstream-version tracker.** A repo tracking an upstream release replaces `check-upstream-version-task.yml`'s job body with a caller stub. It also carries a required `resolve-upstream` hook, `.github/actions/resolve-upstream/action.yml`, setting a `versions` step output, a JSON object of name -> version.

```yaml
  check-upstream-version:
    name: Check upstream version job
    uses: ptr727/ProjectTemplate/.github/workflows/check-upstream-version-task.yml@<hub-main-commit-sha> # <release-tag>
    secrets:
      CODEGEN_APP_CLIENT_ID: ${{ secrets.CODEGEN_APP_CLIENT_ID }}
      CODEGEN_APP_PRIVATE_KEY: ${{ secrets.CODEGEN_APP_PRIVATE_KEY }}
```

ESPHome-NonRoot carries two trackers today. `check-upstream-version.yml` adopts the stub above as-is. `check-upstream-dependency.yml` adopts a second instance of the same stub with `with: { branches: '["develop"]', state-file: upstream-dependency.json, bump-branch-prefix: upstream-dependency, auto-merge: false, hook-input: dependency }`. Its bump waits for a human, because its head deliberately does not match a merge-bot rule. Its own `state-file` keeps each tracker's bump from rewriting the other's state. Both instances run the repository's one `resolve-upstream` hook, since the task finds the hook at that fixed path. So the hook declares `hook-input` and branches on it. Given `dependency`, it sets `versions` from its apt-package snapshot, to `{"docker_base_packages": "<sorted, comma-joined package list>"}` rather than a name-to-version map. Given no value, it resolves the upstream version as the first tracker does. The generic title and body this produces read less specifically than today's bespoke "packages added/removed" wording. That is the cost of folding a bespoke tracker into the shared task.

**Deploy-site.** A site repo keeps `deploy-site.yml` as a per-repo caller. It has no manifest-wide catalog snippet either. That is because its `uses:` names the hub. It is also because it still carries the dispatch, the ref gate, and the shared validation call. Its `deploy` job nonetheless reaches the hub-hosted `deploy-site-task.yml`. A job calling a reusable workflow cannot itself carry an `environment:` key. [GitHub's supported-keywords list][gh-reusing-workflows] omits it, and GitHub rejects the combination outright. So the caller's `deploy` job carries none. `DEPLOY_SSH_PRIVATE_KEY` still crosses correctly. The task's own `deploy` job binds `environment: ${{ inputs.environment }}` on itself. Per GitHub's own cross-repository behavior, that resolves against the caller's own GitHub Environment store, not the hub's. That behavior is that the `github` context, and an OIDC token's `sub` claim, always attribute the environment to the *caller*. The caller's `secrets: DEPLOY_SSH_PRIVATE_KEY: ${{ secrets.DEPLOY_SSH_PRIVATE_KEY }}` line is still required. The task declares this a required `workflow_call.secrets` input, and GitHub rejects a call omitting a required one. But for a secret the environment defines, the value the task's own job sees is governed by the task's own `environment:` binding. It is not governed by anything the caller's own (environment-less) job context could resolve. Confirmed against GitHub's documented reusable-workflow secrets mechanics. Also confirmed with a live cross-repository run against Blog's own `staging` environment ([issue #942][issue-942]). `secrets: inherit` was never the alternative here regardless. It is not used on a cross-repository call at all, per [Secrets and Permissions][secrets-and-permissions], and it would not carry an environment-scoped secret across one either. A required `deploy` hook, `.github/actions/deploy/action.yml`, is invoked three times (`build`, `prune`, `verify`). That is so the site keeps its own generator, precompression, and URL contract while the upload-then-flip sequence stays hub-owned. The hook declares all four inputs the three invocations use between them, `mode`, `bundle-path`, `release-id`, and `environment`. That is because a composite action rejects an invocation that supplies an input it does not declare. That holds even for one a different mode leaves unset. Each invocation also passes the GitHub Environment variables that mode needs as plain `env:` vars. These are `SITE_BASE_URL` to `build` and `verify`, and `DEPLOY_SSH_USER` and `DEPLOY_SSH_HOST` to `prune`. It passes them that way since a composite action's own steps are not guaranteed to read the caller's `vars` context directly. `prune` also receives `SSH_TRANSPORT`, the same `ssh` command the upload and the flip use. It names the key file, the known-hosts file, and the pinned options. A hook that prunes over SSH runs that command, as `rsync -e "$SSH_TRANSPORT"` or unquoted as `$SSH_TRANSPORT "<user>@<host>" "<command>"`. It names no key path of its own, since the task keeps both files in a folder of the job's own rather than in `~/.ssh`. The task removes that folder right after the prune step, on success, on failure, and on cancellation. So `verify` runs with no deploy key on disk and no `SSH_TRANSPORT`. `verify` additionally receives an optional `SITE_AUTH_TOKEN_ID`/`SITE_AUTH_TOKEN` secret pair the same way, forwarded whenever the caller maps it. A site whose live check sits behind its own token-gated auth is the reason it exists. `verify` also receives the `SITE_EXTRA_BASE_URL` variable and an optional `SITE_EXTRA_AUTH_TOKEN_ID`/`SITE_EXTRA_AUTH_TOKEN` pair. They are for a second site the same deploy serves on its own hostname behind its own gate.

Blog is the reference adoption, and its real inventory is two scripts, not three. `deploy/make-release.sh` assembles, hard-links, stamps, and installs a release into whatever root it is pointed at. And `checks/check-live-urls.sh` verifies one against a running server. There is no `deploy/prune-releases.sh`. `build` mode wraps `make-release.sh` pointed at the hub-passed `bundle-path` rather than a live root. It runs alongside whatever generator setup the hook itself needs, Hugo and brotli in Blog's case, that `make-release.sh` assumes are already on `PATH`. The script's own tail is a swap of a local `current` symlink to the release the script just wrote. The tail also holds a check that the swap hard-linked something against whatever `current` pointed at before. The tail runs entirely against that ephemeral `bundle-path`. So the tail is local bookkeeping rather than a second real deploy. It is also what leaves `bundle-path/current` in place for the hub task's own build-mode assertion to find. Because `bundle-path` is empty at the start of every run, that local `current` never resolves to anything. For the same reason the hard-link check never has a previous release to compare against, so it is inert in CI. The `build` hook's own `current` is never the live one either way. Only the hub-owned Upload release and Flip current steps that follow touch the real `/<environment>/` root. So the boundary the upload-then-flip sequence draws is between `bundle-path` and the environment, not a seam inside `make-release.sh` itself.

`prune` mode is a no-op for Blog. Its deploy credential is a forced `rsync` command confined write-only, so it can neither list nor delete the remote destination. Retention there is owned by the host's own daily timer instead, which Blog's own `OPERATIONS.md` records by name next to that ownership line. A site whose credential can observe its own destination prunes for real in this mode instead. `deploy-site-task.yml`'s own comment on that step already anticipates that case.

`verify` mode wraps `checks/check-live-urls.sh`, reading the `SITE_BASE_URL` `env:` var the same way `build` mode does. It also gets the optional `SITE_AUTH_TOKEN_ID`/`SITE_AUTH_TOKEN` pair, since Blog's staging environment sits behind its own token-gated auth proxy. Which product gates that environment is Blog's concern to document in its own repository, not the hub's. So is how Blog's own caller maps its secrets to those two generic names. A further adopter behind a different product's token gate needs no hub change. Its own caller just maps its own secret names to `SITE_AUTH_TOKEN_ID`/`SITE_AUTH_TOKEN`.

A hook, not a fixed path convention, is still the better contract even at two scripts. Blog's own generator setup (`install-hugo`, the mtime restore) and its staging auth check are exactly the per-site variation a hardcoded script name could not absorb.

```yaml
  deploy:
    name: Deploy job
    needs: [validate]
    permissions:
      contents: read
    uses: ptr727/ProjectTemplate/.github/workflows/deploy-site-task.yml@<hub-main-commit-sha> # <release-tag>
    with:
      environment: ${{ inputs.environment }}
    secrets:
      DEPLOY_SSH_PRIVATE_KEY: ${{ secrets.DEPLOY_SSH_PRIVATE_KEY }}
```

**Codegen.** A repo generating checked-in files from an external source replaces `run-codegen-pull-request-task.yml`'s job body with a caller stub. It also carries a required `codegen` hook, `.github/actions/codegen/action.yml`, running only the generator invocation. `run-periodic-codegen-pull-request.yml` stays a per-repo caller stub the same shape it is today, calling the hub task by its pinned `uses:` in place of `./`. The full file is now `catalog/snippets/workflows/run-periodic-codegen-pull-request.yml`.

```yaml
  run-codegen:
    name: Run codegen and pull request job
    uses: ptr727/ProjectTemplate/.github/workflows/run-codegen-pull-request-task.yml@<hub-main-commit-sha> # <release-tag>
    secrets:
      CODEGEN_APP_CLIENT_ID: ${{ secrets.CODEGEN_APP_CLIENT_ID }}
      CODEGEN_APP_PRIVATE_KEY: ${{ secrets.CODEGEN_APP_PRIVATE_KEY }}
```

The task is .NET-specific orchestration. It installs the .NET SDK, runs the caller's `codegen` hook, restores the repository's .NET tools, formats with CSharpier, and opens the branch pull requests. It also installs uv, because the format step installs the caller's hooks. The carried pre-commit hook then runs the prose gate through uv when the pull request step commits. The hook carries only the repository's generator invocation, such as `dotnet run --project ...`. It receives no legacy generator-specific secret.

## What a Pilot Proves

The hub's own stub, which sets `delete-branch: true`, proves most of the mechanics on the first Dependabot pull request after the task lands on `develop`. That run shows the callee reading the caller's `github.event.*` under `pull_request_target`. It shows an explicit `secrets:` map reaching the callee and the App token minting inside one. It shows `permissions: {}` at the caller not failing the callee at startup, and `--squash` running on `develop`. A Dependabot pull request against `main` after promotion proves `--merge`, and a maintainer push to a bot branch proves the disable job. The first Dependabot pull request merged into `develop` once the delete job is there proves it, by the branch being gone afterwards. A hub feature branch cannot test itself, since under `pull_request_target` the callee resolves from the base branch. So the proof follows the merge rather than preceding it.

Four things the hub cannot prove fall to downstream adopters. The first is cross-repository resolution of the owner-scoped `uses:` reference. The second is Dependabot bumping a `# <tag>` pin on a reusable workflow. The third is the `rules` input end to end on a repo with a tracker. The fourth is `merge-app` itself, since nothing opens App pull requests against the hub. All four are proof items under Stage 1 above. The first two name PhotoCleaner, and the other two carry a homeassistant-purpleair run.

## Open Decisions

- **`delete-branch` default.** `false` is the task default, and the hub's own stub and several adopters opt in. A fleet default of `true` is one edit to the task and removes those `with:` blocks. The repository setting that protects `develop` from a promotion is unaffected either way, since a bot branch is never `develop`. A fleet default also needs `closed` in each adopter's stub types.
- **The Dependabot semver-major filter.** Two repos skip a nuget semver-major bump. Either it drops on adoption per D8.1, or the task grows a `skip-semver-major-ecosystems` input with a `dependabot/fetch-metadata` step run under the App token. Decide before those two repos adopt, everything else adopts unaffected.

<!-- Sections -->

[adopting-the-gates]: #adopting-the-gates
[adopting-the-merge-bot]: #adopting-the-merge-bot
[adopting-the-release-chain]: #adopting-the-release-chain
[open-decisions]: #open-decisions
[pinning]: #pinning
[rollout]: #rollout
[secrets-and-permissions]: #secrets-and-permissions
[the-docker-family]: #the-docker-family

<!-- Repo -->

[branch-protection-reference]: ../.agents/skills/branching-and-release-model/references/branch-protection-and-promotion.md
[gh-reusing-workflows]: https://docs.github.com/en/actions/reference/workflows-and-actions/reusing-workflow-configurations
[governance-hub-hosted-tooling]: ../GOVERNANCE.md#hub-hosted-tooling
[governance-workflow-yaml-conventions]: ../GOVERNANCE.md#workflow-yaml-conventions
[issue-585]: https://github.com/ptr727/ProjectTemplate/issues/585
[issue-929]: https://github.com/ptr727/ProjectTemplate/issues/929
[issue-942]: https://github.com/ptr727/ProjectTemplate/issues/942
[issue-2031]: https://github.com/ptr727/ProjectTemplate/issues/2031
[issue-2336]: https://github.com/ptr727/ProjectTemplate/issues/2336
[no-build-caller-snippet]: ../catalog/snippets/workflows/test-pull-request.yml
[override-path-run]: https://github.com/ptr727/ProjectTemplate/actions/runs/31950332387/job/95172710046
[pilot-publish-run]: https://github.com/ptr727/PhotoCleaner/actions/runs/31977092102
[pilot-smoke-run]: https://github.com/ptr727/PhotoCleaner/actions/runs/31974932749
[self-reference-smoke-run]: https://github.com/ptr727/PhotoCleaner/actions/runs/32047594855
[pr-760]: https://github.com/ptr727/ProjectTemplate/pull/760
[release-caller-snippet]: ../catalog/snippets/workflows/publish-release.yml
[run-cross-repo-secret-probe]: https://github.com/ptr727/Blog/actions/runs/32618245296
[run-770]: https://github.com/ptr727/ProjectTemplate/actions/runs/31972611554
[run-771]: https://github.com/ptr727/ProjectTemplate/actions/runs/31972622149
[run-purpleair-417]: https://github.com/ptr727/homeassistant-purpleair/actions/runs/37581098442
[run-startup-failure]: https://github.com/ptr727/ProjectTemplate/actions/runs/31972504539
[secrets]: ../spec/secrets.json
[smoke-caller-snippet]: ../catalog/snippets/workflows/test-pull-request-smoke.yml
[todo]: ../TODO.md
[workflow]: ../WORKFLOW.md
[workflow-d8]: ../WORKFLOW.md#d8---bots--automation
[workflow-reusable-task-parameter-contract]: ../WORKFLOW.md#reusable-task-parameter-contract
[workflow-reuse-report]: ../reports/workflow-reuse.md
