# Operations

How this repository is run. It ships no application code, so its operations are the fleet audit, the gates that mirror CI, and the script that applies repository configuration. Those gates and that script serve the whole fleet from this checkout, per [GOVERNANCE.md "Hub-Hosted Tooling"](./GOVERNANCE.md#hub-hosted-tooling), rather than being carried into each repository. So every run below is a run from here against a repository named on the command line.

## Local Verification

What verifying a change here requires, including the part CI cannot perform. The gates below do run in CI, so a local run of them buys an earlier failure rather than a different one. Two exceptions to that are stated where each belongs, the prose gate in the next section and `test_install.py` below the block. The two verifications CI never performs are the fleet audit and the repository-configuration check. Each reads live state in another repository over the API, and a pull request runner is given neither the credentials nor a target to read. That is why CI never performs them. `tests/test_audit_helpers.py` and `tests/test_audit.py` are what CI runs of the audit. They exercise the checker against fixtures and a faked gh, and read no repository at all. So a change to [spec/](./spec/), [registry/](./registry/), [repo-config/](./repo-config/) or [AUDIT.md](./AUDIT.md) is verified by running `uv run --no-project --script spec/audit.py` and `repo-config/configure.sh check` from this checkout before the pull request opens. Each runs from the repository root and takes the arguments the two runbooks below give it. A green pipeline says nothing about either, and taking it as coverage is the failure this section exists to name.

### Run the gates locally, which is wider than CI

A bare `python3 scripts/prose_lint.py`, with or without a path, runs `DEFAULT_RULES`. The two prose invocations in the block below name every rule in that set except `comment-added` between them. That block is not what CI gates with. CI's only whole-tree `prose_lint.py` run is [`.github/actions/validate`](./.github/actions/validate/action.yml)'s `--check charset-unknown --summary`. That run sets `continue-on-error: true` and so reports without gating. What gates a pull request is the `prose-gate` composite action. It passes no `--check` and therefore gates every rule in `DEFAULT_RULES`, `charset-unknown` included, scoped to the pull request's change. `toc` judges each Markdown file the pull request touches whole. The block below is a wider look than either, taken earlier. `comment-added` is left out, and the `--check` block below names it in neither invocation. That is because it reads what a change touches rather than what a file holds. It therefore stands down with no `--diff`, saying so on stderr. The scoped invocation further down does run it. That one passes a base and no `--check`, which is the local run a developer meets it in. Its overrides are `--allow-comments` on the command line and `PROSE_ALLOW_COMMENTS` in the environment, set to anything but a false spelling. The gate reads `PROSE_ALLOW_COMMENTS` directly, so that variable reaches every hook that runs the gate. In CI the flag is passed for either of two reasons. One is the `comments` label on the pull request. The other is the pull request being a promotion on the release workflow model. That means this repository's own `develop` branch into its default branch, whose whole diff was reviewed where it landed. A feature branch targeting the default branch directly is not a promotion, and it carries the rule. A promotion on the operational model carries it too. That is because any of its lines may have landed by direct commit and the promotion is then their first review. The caller names its model in the `workflow-model` input to `validate-task.yml`, and a caller passing none is read as `release`. `PROSE_ALLOW_COMMENTS` stands the rule down for as long as it is set rather than for one commit. The composite action clears it so a runner's environment cannot decide a pull request. `sentence-split` is in neither list, so nothing below runs it and a local run reaches it only by naming it. Run the local invocations:

```bash
set -Eeuo pipefail
PROJECTTEMPLATE_TOOL_CACHE="$(mktemp -d "${TMPDIR:-/tmp}/projecttemplate-tools.XXXXXX")"
trap 'rm -rf "$PROJECTTEMPLATE_TOOL_CACHE"' EXIT
export COVERAGE_FILE="$PROJECTTEMPLATE_TOOL_CACHE/coverage"
export MYPY_CACHE_DIR="$PROJECTTEMPLATE_TOOL_CACHE/mypy"
export UV_CACHE_DIR="$PROJECTTEMPLATE_TOOL_CACHE/uv"
export RUFF_CACHE_DIR="$PROJECTTEMPLATE_TOOL_CACHE/ruff"
uvx --with-requirements .github/actions/python-tool-pins/requirements.txt ruff check .
uvx --with-requirements .github/actions/python-tool-pins/requirements.txt ruff format --check .
uv run --no-project --isolated --with mypy mypy
uv run --no-project --isolated --with mypy mypy scripts/prose_lint.py scripts/repo_gate.py
uv run --no-project --isolated --with-requirements tests/requirements.txt --with coverage coverage run --source=scripts,spec,host-setup -m unittest discover -s tests
uv run --no-project --isolated --with-requirements tests/requirements.txt --with coverage coverage run --source=scripts,spec,host-setup --append -m unittest discover -s tests -p test_audit_helpers.py
uv run --no-project --isolated --with-requirements tests/requirements.txt --with coverage coverage run --source=scripts,spec,host-setup --append spec/workflow_reuse.py --selftest
uv run --no-project --isolated --with coverage coverage run --source=scripts,spec,host-setup --append host-setup/agent-safety/claude/gh-write-guard.py --selftest
uv run --no-project --isolated --with coverage coverage run --source=scripts,spec,host-setup --append host-setup/agent-safety/claude/test_install.py
uv run --no-project --isolated --with coverage coverage run --source=scripts,spec,host-setup --append host-setup/agent-safety/claude/model-tier-guard.py --selftest
uv run --no-project --isolated --with coverage coverage run --source=scripts,spec,host-setup --append host-setup/agent-safety/claude/test_model_tier_guard.py
uv run --no-project --isolated --with coverage coverage report
uv run --no-project --script scripts/build_dist.py --check
uv run --no-project --script scripts/canonical_review.py status > /dev/null
python3 scripts/repo_gate.py
python3 scripts/prose_lint.py . --check charset --check semicolon --check dash --check dupword --check spelling --check comment-wrap --check comment-case --check home-path --check dead-path --check issue-ref --check sentence-length --check paste-safe --check toc
python3 scripts/prose_lint.py . --check charset-unknown --summary
for f in registry/*.json spec/*.json repo-config/*.json; do jq empty "$f"; done
uv run --no-project --script spec/validate.py
python3 scripts/docker_lint.py
```

`uv run --no-project --script scripts/canonical_review.py report` renders the coverage burn-down from the ledger to standard output, and CI writes the same rendering to the run's job summary. Neither refuses anything over what it shows. No command above turns a unit's coverage into a verdict. That is because that read is swept on a schedule rather than owed by a change, per [`GOVERNANCE.md`](./GOVERNANCE.md) "Verification Discipline". The CI step does still fail where the engine could not read what it needs at all, that being a boundary rather than a verdict. `status` is in the block above for that exit code rather than for its output, which is why the output goes nowhere. The local block above runs under `set -Eeuo pipefail`, so a failing gate stops it there and the gates below never run. Reaching a second verdict means fixing the first or running the later command on its own.

The cache directory is unique to this verification run and remains outside the checkout. The operating system can reap it with other temporary data. A restricted executor may deny the first `uv` network request, Docker socket access, or third-party image access to the repository. Record that denial as an execution boundary, then rerun the required command with scoped approval. Persist repository-exposure approval only when the executor constrains the read-only mount, disabled networking, and digest together. Only the rerun's tool output is a lint or test verdict. Provider-specific host configuration lives in [`docs/host-setup.md`](./docs/host-setup.md) "Agent Worktree Access".

The `test_install.py` line behaves differently here than in CI, stated so its failure reads as the verdict it is. Its report cases install from this checkout and assert the machine then reads as current. An install from a checkout carrying uncommitted changes records a dirty stamp that reads as stale. So on a working tree mid-change those cases fail by design where CI's clean checkout passes. The remedy is to run them again once the change is committed, not to read the failure as a regression.

The Docker runner discovers tracked and unignored targets with `git ls-files`, excluding any path under `node_modules` at any depth. File-argument linters receive each path as one argument, so a path that contains whitespace remains one target. The runner splits long target lists into bounded batches before host command-line limits become relevant.

Two gaps in that list are noted here so a local run's coverage is not read as complete. The `jq` glob covers `repo-config/*.json` and does not reach `repo-config/operational/develop.json`, so a malformed operational payload passes. The second is that `sentence-split` is implemented and tested but named by no invocation, so nothing runs it.

Run `python3 scripts/docker_lint.py --linter editorconfig-checker` before pushing a new or programmatically rewritten file. This repository defaults to LF, which most tooling already writes. An editor that writes CRLF regardless of file type still fails this check. A text-mode script can cause the same failure by converting every line ending.

Both prose invocations exit non-zero locally whenever findings exist. The second reports a character that no tier covers, a Latin letter and a U+0300-U+036F diacritic it carries excepted. It is warn-only in CI because the workflow step sets `continue-on-error: true`, not because the command is lenient. So a non-zero exit locally is the expected result rather than a problem.

Scope a run to what changed, which matches the correct-as-next-edited rule:

```sh
python3 scripts/prose_lint.py . --diff "$(git merge-base origin/develop HEAD)"
```

The merge base keeps the run to the branch's own change, as the pull request gate does. Diffing against the tip of `origin/develop` reads `develop`'s newer edits, reverted on the branch, as added lines.

Discovery reads what git tracks plus what it is not ignoring. So a new file is read before it is staged, and a `--diff` run counts every line of one as added. Reading the tracked list alone meant a new file was invisible to both modes until it was staged. That reported clean on exactly the file a change existed to add. An ignored path stays out, since a build output is not authored text. An explicit path is always read whatever git says about it. That holds where git can describe the tree. Where it cannot, the run warns on stderr and falls back to a filesystem walk. That walk skips the generated roots by name and applies no ignore rules.

Every run states its scope on stderr, as the files read and, for a diff-scoped run, the changed lines inside them. A gate that read nothing otherwise prints what a gate with nothing to report prints. Each false clean found so far exited 0 in silence.

## Runbooks

### Audit the fleet

```sh
uv run --no-project --script spec/audit.py                 # every cataloged repo
uv run --no-project --script spec/audit.py "<RepoName>"    # one repo
uv run --no-project --script spec/audit.py --issue "<RepoName>"
```

Findings are a point-in-time snapshot read live over the API. Re-run before acting on one, and quote the run stamp in any issue derived from it. The deterministic subset lives here, and the full letter-and-intent verdict is [AUDIT.md](./AUDIT.md). No project-type check in `spec/project-types.json` runs here, and the cross-cutting ones are covered only in part. So read a clean run as evidence for the subset above and not for AUDIT.md section 4.

### Apply or verify repository configuration

Run these commands from a hub checkout at `main`. A repo whose registry entry has merged to `develop` but not yet reached `main` runs them from a hub checkout at `develop` instead. Fast-forward the checked-out branch with `git pull --ff-only`, since a fetch leaves an existing local branch where it was. The payloads, registry, and script are hub-hosted.

```sh
repo-config/configure.sh check "<owner>/<repo>" release  # substitute operational for an operational repo
repo-config/configure.sh apply "<owner>/<repo>" release  # substitute operational for an operational repo
```

**Always pass the command, the repository, and the model.** The command is required. A missing or unknown command, an unknown option, a repository not shaped `owner/name`, and an unknown model are each refused before any read. `--help` prints the usage. An omitted target resolves to the hub repository. Applying fleet configuration there while meaning to configure a downstream repo is a well-formed write to the wrong place. The hub checkout has the registry beside the script, so under `check` a repo the registry does not name resolves to `release`. An operational repo outside the registry therefore requires the explicit model argument. `apply` refuses a repo the registry does not name, writing nothing.

`check` is read-only and exits non-zero on drift. `apply` is idempotent and drives from the committed payloads, its rulesets composed for the repo, so it changes no setting on a conformant repo. One exception is a public repo's interaction limit, whose expiry each run renews. The other is the secrets group, since a stored value can never be read back to compare. Each run rewrites every secret the repo owes from `~/.secrets/`, so a value rotated in the GitHub UI and not in that file is overwritten. `check` also asserts one group `apply` never writes, the existence and deployment-branch policy of every environment the registry's `environments` declares for the repo. So the two are not exact inverses. [docs/repo-config.md](./docs/repo-config.md) "Deployment Environments" says why.

Both modes need admin on the repository and project access on the token. The project access is needed because the fleet project link is read and written through GraphQL. A token that cannot read projects stops `apply` in its pre-flight with nothing written, naming the scope to grant. Under `check` such a token reads as a failing project group. A token that can read them but not write one reaches the link write itself and fails there.

`apply` is not a narrow toggle. One run patches every key in `repo-config/settings.json`, sets the default branch, Discussions, and the declared description, and enables both Dependabot features. On a public repository it also sets who may open a pull request and the fork workflow approval policy. It enables private vulnerability reporting there. It sets the interaction limit there too, once a pilot has verified one. It also sets the Actions workflow token defaults `repo-config/workflow-permissions.json` declares. Where the live default is `write`, it leaves them as they are and the run ends non-zero. Once every job writing through `GITHUB_TOKEN` declares its scope, pass `--lower-workflow-token` to lower that default. It also creates or updates each Actions event policy `repo-config/actions-policies.json` declares. That run also creates or updates every label in `repo-config/labels.json`. It creates or updates both branch rulesets too, and links the repository to the fleet project `repo-config/project.json` declares. Last, it sets every secret the repo owes whose file in `~/.secrets/` is readable. On a repository that has deliberately drifted it silently reasserts the fleet configuration.

The model argument selects which develop payload is applied, so passing the wrong one applies the wrong ruleset.

## Backup and Recovery

The repository is the record, and GitHub holds it. Nothing here keeps state outside git.

A deleted branch is recoverable from any full clone that still has the commit. That is the recovery path when a branch is deleted while another pull request is based on it:

```sh
git push origin "<sha>:refs/heads/<branch>"
```

Never use `--depth 1` on a clone that will amend or force-push, because a shallow clone severs the merge base and orphans the branch.

## Logs and Debugging

Workflow runs are the log. `gh run list --branch "<branch>"` and `gh run view "<id>" --log-failed` reach them.

A local gate reproduces a CI failure exactly, because CI runs the same commands listed under Runbooks against the same committed configuration. Reproduce locally before reading workflow logs.

## Tool Usage

The Docker linters pull the digests `scripts/docker-lint-pins/Dockerfile` pins, the images CI also runs for the EditorConfig, shell, and PowerShell checks:

```sh
python3 scripts/docker_lint.py
```

The runner prints target counts before pulling images. It then prints a phase boundary before any repository mount. Every primary Docker command has a five-minute default timeout, which `--timeout` can change. Each linter emits start and completion markers even when the tool succeeds quietly. Timeout cleanup has a separate 30-second maximum and reports through the failed lint step. Long target lists run in bounded batches. A timeout, container failure, zero-target skip, and successful completion each have distinct output.

Use repeated `--linter` options to run a subset. markdownlint reads every tracked or unignored Markdown file. CSpell reads only `README.md` and `HISTORY.md`, matching CI's deliberate scope.

The `editorconfig-checker` action is setup-only. Using it alone silently skips the check, so CI invokes the checker itself rather than relying on the action.

Two `gh` limitations were carried here as permanent behavior for months. **Both were artifacts of a distribution-packaged `gh` 2.46.0, and both are gone on 2.97.0 installed from the official repository.** The GitHub CLI maintainers name that exact range, `2.45.x` and `2.46.x`, as broken by deprecated GitHub APIs, which is the class both belonged to. Re-tested on this host on 2026-08-09 after the upgrade, rather than assumed from the version number:

- `gh pr checks --json` returned the rollup as JSON. It carried no `--json` flag on 2.46.0, so a watcher built on it printed nothing and a quiet result read as a passing one.
- `gh pr edit --body-file` applied the change and exited 0. On 2.46.0 it failed with a Projects-classic `projectCards` deprecation error whichever field it was given, `--base`, `--title` and `--body-file` alike. That was because the failure was in the mutation the command built rather than in the field asked for. It exited non-zero **without applying the change**, so a stale pull request description survived review rounds.

The `gh api --method PATCH "repos/<owner>/<repo>/pulls/<number>"` form still works and is still correct where a host is stuck on an old `gh`. However, it is no longer the required path here. **The lesson worth keeping is not either symptom.** A tool old enough to be broken answers `--version` cleanly and looks healthy. So the defect arrived as two documented workarounds rather than as an upgrade, and it was the *floor* that found it rather than either symptom. [docs/host-setup.md](./docs/host-setup.md) states where `gh` must come from, and `scripts/host_gate.py` fails a host below the floor.

## Configuration Layout

- **Trusted inputs of [scripts/agent_policy.py](./scripts/agent_policy.py)** are the registry, `spec/agent-policy.default.json`, `spec/files.json`, and the `repo-config/` ruleset payloads. They are also the `--checkout` tree and its `origin`, and the files `check` reads at `--ref`. `configure.sh` pins that ref to the target repository's default branch. All are maintainer-controlled. One that does not parse fails loudly with a nonzero exit. The script adds no guard for a symlinked write target or a non-GitHub origin. It adds none for an inherited `GIT_DIR` or `GIT_CONFIG*`, or for a bot file shape beyond the refusals the code already holds.
- [spec/](./spec/) is the machine-readable ground truth, holding project types, the file and section baseline, and required or forbidden secrets.
- [registry/repos.json](./registry/repos.json) is the fleet registry, naming every project with its types, publish mechanism, and status.
- [repo-config/](./repo-config/) holds the hub-only branch rulesets, fleet settings, documentation, and apply script. It sits outside `.github/`, which is Actions-owned.
- [catalog/](./catalog/) holds reference snippets the audit compares implementations against.
- [reports/](./reports/) holds per-repo audit output.
- [scripts/](./scripts/) holds the gates that run in CI and locally, and that every fleet repository reaches rather than carries.
- [spec/fidelity_text.py](./spec/fidelity_text.py) reads headings and code blocks with markdown-it-py for the audit's region extraction, the carry, the skill build, the review ledger, and the validator. It also reads reference definitions for the audit's README link checks, and link targets for the validator's carried-link check. Its `extract_section()` and `strip_sections()` are the audit's region reading. Its `section_key()` is the one lookup key the audit, the carry, and the review ledger fold a section name to. Its `normalize()` is the comparable form the audit and the carry share.
- [spec/secret_names.py](./spec/secret_names.py) holds the shared secret name resolution, git tree parse, ground-branch lookup, live store comparison, and host file naming. It imports only the standard library, and `spec/audit.py`, `spec/validate.py`, and `spec/resolve_secrets.py` all use it, so search it before writing another.
- `read_regular_file()` and `write_regular_file()` in [host-setup/agent-safety/claude/install.py](./host-setup/agent-safety/claude/install.py) are the shared primitives for reading and replacing a file that must be regular. Each opens without blocking and judges the open descriptor, so a FIFO or a device is refused rather than hanging the call.
