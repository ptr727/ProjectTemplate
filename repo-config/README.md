# repo-config

Hub-only repository and branch configuration held as committed files, kept out of `.github/` (which holds the GitHub-consumed configuration: workflows, Dependabot). Downstream repositories carry no `repo-config/` directory. Apply and check commands name the target repository. They run from a hub checkout at `main`, except for the `develop` case that the `configure.sh` entry below names.

- `main.json`, `develop.json`, and `operational/develop.json`: the canonical branch rulesets as the managed part of the writable API subset (`name`, `target`, `enforcement`, `conditions`, `rules`). `main.json` is shared. `develop.json` serves release repos, and `operational/develop.json` serves operational repos. `repo-config/configure.sh check "<owner>/<repo>" release` (substitute `operational` for an operational repo) compares the selected payloads with the live rulesets. `bypass_actors` is writable and deliberately unmanaged, so no payload declares one and nothing diffs it. Who may bypass a ruleset is a human decision taken in the UI, which `repo-config/configure.sh` preserves on `apply` and reports without asserting on `check`.
- `labels.json`: the fleet label set, one `name`, `color`, and `description` per label. `repo-config/configure.sh apply "<owner>/<repo>" release` (or `operational`) creates or updates every declared label by name and deletes nothing, so a label a repo adds of its own stays. `check` asserts each declared label on all three fields and reports the undeclared ones without judging them.
- `project.json`: the fleet project every repository is linked to, declared as the project owner, the project number, and the project title. `repo-config/configure.sh apply "<owner>/<repo>" release` (or `operational`) resolves the number to a live project and refuses the run when that project's title is not the declared one. It writes the link only when the repository does not already hold it, so a second apply is a read. `check` asserts the link and counts the repository's other project links without judging them, the same way it treats a label the payload never declared.
- `workflow-permissions.json`: the Actions workflow token defaults, `default_workflow_permissions` and `can_approve_pull_request_reviews`, held on an endpoint of their own rather than on the repository object. `repo-config/configure.sh apply "<owner>/<repo>" release` (or `operational`) writes them only where they differ, so a second apply is a read. `check` asserts each key. See [Workflow Token Defaults][workflow-token-defaults].
- `actions-policies.json`: the repository Actions event policies, a JSON array of policy bodies, each holding `name`, `enforcement`, `conditions`, and `rules`. `repo-config/configure.sh apply "<owner>/<repo>" release` (or `operational`) creates or updates each by name and deletes nothing, so a policy a repo adds of its own stays. `check` asserts each declared policy and warns on an undeclared one. See [Actions Event Policies][actions-event-policies].
- `interaction-verification.json`: the record that a pilot repository's review bots and Dependabot work under an interaction limit. `configure.sh` sets no limit without it. See [Public Interaction][public-interaction].
- `configure.sh`: run from a hub checkout at `main`, per [GOVERNANCE.md "Hub-Hosted Tooling"][governance-hub-hosted-tooling]. Fast-forward the checked-out branch with `git pull --ff-only`, since a fetch leaves an existing local branch where it was. It resolves every payload path against the hub's `repo-config/` directory. Name the target repository explicitly, since the command defaults to whichever repository the shell is sitting in. `repo-config/configure.sh apply "<owner>/<repo>" release` (substitute `operational` for an operational repo) applies the fleet configuration idempotently. With `--checkout "<path>"` it also writes the agent policy files into that local checkout. See [Agent Policy][agent-policy]. `repo-config/configure.sh check "<owner>/<repo>" release` (substitute `operational` for an operational repo) is the read-only counterpart and exits non-zero on drift. It is not an exact inverse. It also asserts the agent policy files on the default branch. It asserts that every environment the registry's `environments` declares for the repo exists and carries the declared deployment-branch policy. `apply` writes no environment, for the reason [docs/repo-config.md][repo-config-doc] "Deployment Environments" gives. The model defaults to the registry `workflowModel` lookup. Pass it explicitly to `check` for a repository outside the registry. `apply` refuses such a repository before any write, as the entry may be on `develop` only. A repository whose entry is merged to `develop` but not promoted is configured and checked from a hub checkout at `develop`. Every other repository's run stays on `main`. Both commands exit early, writing nothing, when the target's registry entry carries `status: "archived"`. GitHub rejects every write to an archived repository, so `apply` could never clear the drift `check` would otherwise report there forever.

- `central/`: the README sources for the owner's central CodeRabbit and Qodo settings repositories, which `scripts/central_config.py` writes. See [docs/repo-config.md][repo-config-doc] "Central Bot Settings".

## Rulesets

Two workflow models share `main.json` but differ on `develop` (registry `workflowModel`):

- **`release`** (`develop.json`): `develop` requires squash merges with linear history and a PR, the feature-branch pipeline.
- **`operational`** (`operational/develop.json`): `develop` takes **direct signed pushes**, carrying only `deletion`, `non_fast_forward`, and `required_signatures`, with no PR and no status-check rule. CI runs on the push as advisory feedback. Read the dropped rules as an allowance rather than a prohibition. That is because a PR into `develop` remains legal and the lint workflow triggers on it. Its result is reported and not required (a required check here would gate the direct push as well). Which repos take this model is defined in [GOVERNANCE.md "Operational Repositories"][governance-operational-repositories]. They promote a known-good snapshot to `main` via an occasional PR.

`main` (both models) requires merge-commit merges (no linear-history rule), signed commits, a passing `Check pull request workflow status job`, resolved review threads, and, under the default policy, Copilot review. It also blocks force-pushes and deletion. So, taken together, a `develop -> main` promotion is always gated even when `develop` takes direct commits. The one exception is a registry entry that drops the required check, described below. `main.json` carries the Copilot review rule's canonical shape. `configure.sh` puts the rule on a ruleset only where the rendered policy has an automatic Copilot covering that branch, and removes it elsewhere. See [Agent Policy][agent-policy]. The default policy covers the default branch alone, so the rule lands on `main.json` only. A promotion re-reviews content its feature pull requests already carried, so the hosted review runs once per change, at the `develop -> main` promotion. A feature pull request carries the attested local pass and CI instead (Decision ptr727, 2026-10-23, on #3391, item 4). The rule reviews a pull request when it opens, not on each push or in draft. A later round is requested deliberately per [GOVERNANCE.md "PR Review Etiquette"][governance-pr-review-etiquette] rather than spent on every push. Every ruleset intentionally leaves "Require branches to be up to date before merging" **off**, per [GOVERNANCE.md "Branching Model"][governance-branching-model].

The result is **exactly two rulesets named `develop` and `main`**, and the names are load-bearing (`GOVERNANCE.md` and the workflows reference them). Only the `develop` *content* varies by model. The required check binds by name and only turns green after the repo's PR workflow runs once.

A repository whose pull request workflow cannot post that check records `pullRequestCheck: false` in its registry entry. That covers a repository with no pull request workflow at all and one whose aggregator posts another name. `configure.sh` then drops the `required_status_checks` rule from each ruleset that carries one. Without that, every pull request into a branch requiring the check stays blocked, and only an administrator bypass gets one in. `check` compares against the same composed payloads `apply` writes. So a rule the registry drops is drift while it stays live, and a rule it keeps is drift while it is missing. `spec/audit.py` expects the same rulesets. The field is an exception to retire rather than a setting to keep. Once the repository carries a conformant `test-pull-request.yml`, its registry entry drops the field and a fresh `apply` writes the rule back. The pull request landing that workflow posts the check on its own run, so it merges whether the rule is already back or not.

## Secrets

Publish credentials required per mechanism are enumerated in `spec/secrets.json`. A repo needs only the mechanisms its own publish targets use, so a source-only repo needs none of the publish credentials below. NuGet and PyPI use keyless OIDC Trusted Publishing (no stored key, so the publish job needs `id-token: write`, and PyPI additionally an `environment: pypi` gate). That publish job belongs to the repo's own workflow file. That is because trusted publishing validates the OIDC token's `job_workflow_ref` claim against the repository owning the package, and rejects a reusable workflow's ref. So `id-token: write` is granted at that one entry point and nowhere else. The registry-side policy is the other half of that pairing and is configured on nuget.org or PyPI rather than here. It names the repository and the workflow file the push runs from. So moving the push between workflow files means repointing the policy in the same change. Docker Hub has no OIDC equivalent and uses a stored `DOCKER_HUB_USERNAME` + `DOCKER_HUB_ACCESS_TOKEN` in both the Actions and Dependabot secret stores. Codegen and merge-bot repos add a GitHub App (`CODEGEN_APP_CLIENT_ID` + `CODEGEN_APP_PRIVATE_KEY` in both stores, and the app must be installed, not just created). App-token call sites use `client-id`, never the deprecated `app-id`.

### Provisioning From `~/.secrets/`

`configure.sh apply` ends with a secrets group. It reads each secret a repository owes from the host's `~/.secrets/` directory. It writes the value to every store that needs it. The names come from the same resolver `spec/audit.py` uses, which is `spec/secret_names.py`. So the names the audit expects and the names `apply` sets cannot disagree. Both cover cataloged registry entries only. An excluded or archived entry owes nothing, and neither does a repository with no entry. The group is skipped for each with a note. The repository named on the command line must also be the one the registry entry's `url` names. Otherwise `apply` stops in its pre-flight with nothing written, and `check` fails its secrets group. A cataloged repository whose ground branch does not exist yet is skipped with a note naming why. `apply` still applies every other group and then exits non-zero. `apply --dry-run` exits non-zero, and `check` reports the reason as a note. A ground branch holding only an empty root commit exists, so its names are set as for a tree that holds no file.

Each name carries a scope in `spec/secrets.json`, and the scope decides the one file the value is read from.

| Name | Scope | File under `~/.secrets/` |
| --- | --- | --- |
| `CODEGEN_APP_CLIENT_ID` | fleet | `github_codegen_app_client_id` |
| `CODEGEN_APP_PRIVATE_KEY` | fleet | `github_codegen_app_private_key` |
| `NUGET_USERNAME` | fleet | `github_nuget_username` |
| `DOCKER_HUB_USERNAME` | fleet | `github_docker_hub_username` |
| `DOCKER_HUB_ACCESS_TOKEN` | fleet | `github_docker_hub_access_token` |
| `CODECOV_TOKEN` | repository | `github_<repo>_codecov_token` |
| `KICADLIBRARY_READ_TOKEN` | repository | `github_<repo>_kicadlibrary_read_token` |

A consumer secret that no provisioning reads, such as a read-only API token a repository keeps for its own scripts, takes no `github_` name. Its file is `<shortName>_<purpose>[_<part>]`, where `<shortName>` is its owning repository's registry `shortName`, and the file name is the ownership record. The `fleet` token is reserved, so a `fleet_` file has no owner and reads as unclaimed. No README is kept in the directory.

A fleet name has one value shared by every repository that needs it. A repository name has a value of its own per repository, and `<repo>` is the repository name in lower case with its hyphens kept. That is the repository name field CODESTYLE.md "Script and Utility File Names" defines. A cataloged repository whose name carries `_` or `.` is therefore refused when it owes a repository-scoped name. `spec/validate.py` reads no tree, so a type that owes coverage counts as owing its Codecov name whatever its tree holds. That is `python`, or `csharp` unless the entry declares it `lint-only`. Otherwise one owing only fleet-scoped names is provisioned as any other. A new required name with no scope fails `spec/validate.py`, so every name is classified explicitly.

The scopes are strict:

- Only the file the scope names is ever read, and nothing falls back to another file, an environment variable, or an ambient value. A missing file is reported, never replaced.
- The same name at the other scope is a stray. A stray is a bad secret file or a scope that changed in config. So `apply` and `apply --dry-run` report every one and exit non-zero before any write. A stray is never read and never deleted.
- Each file should be mode `600`, and mode `700` is recommended for the directory. A file is refused with a sentence naming it wherever `lib/sh/secrets.sh` refuses it. Examples are a file open to group or other, a symlink, and a file holding a carriage return. A file is also refused when it is empty. An empty file is the placeholder `scaffold` creates, so it is refused until it is filled.

Every name whose file is readable is written on every run to each store that needs it. The store's current value is ignored, since a stored value can never be read back to compare. The value reaches `gh secret set` on standard input and never in an argument, and nothing prints it. A failed write stops the run with the `gh` error. When the writes finish, two lists name what could not be set. One is for names with no file and one is for files that were refused. The run then exits non-zero if either list holds anything. A secret on GitHub that nothing claims is reported by `check` and never deleted. Environment-scoped secrets are not provisioned here.

`apply --secrets-only` runs only the secrets group, so it writes no settings, labels, rulesets, project link, or policy files. Unlike a full `apply`, an `excluded` or `backlog` entry ends it non-zero, a dry run included, since the secrets group does not cover it. It reads the registry and the `~/.secrets/` files, and it applies every refusal described here as a full `apply` does. `--dry-run` previews it the same way. An archived entry stops with exit 0, as a full `apply` does. A standup runs it before the first pull request opens, because that run's CI needs the secrets. Its success line names the full `apply` that STANDUP.md section 4 places after that run. It does not name `check`, which fails at that point in a standup. The option is valid only with `apply`, and it is refused together with `--checkout` or `--lower-workflow-token`.

`check --ref "<branch>"` reads the agent policy files from that branch instead of the repository's default branch. It is valid only with `check`. Secret names still come from the registry's ground branch, and the settings, rulesets, and secret stores are not branch-scoped.

`apply --dry-run` runs the whole pre-flight and prints, per store, each name with its scope and file, then the missing and refused lists. It writes nothing and prints no value. Only the secrets group has a dry run, so the other groups are not previewed.

`python3 spec/resolve_secrets.py scaffold` pre-creates every expected file so only the values need filling. It walks every cataloged registry entry and reads the tree of each repository's ground branch through read-only `gh` calls. A registry `requiredSecrets` name is owed in both stores regardless. The tree decides only whether a repository with tests also owes `CODECOV_TOKEN` through the codecov mechanism. It creates a missing directory as mode `700` and each missing file as an empty mode `600` file. It leaves the mode of an existing directory alone. It never opens, changes, or deletes an existing file. It lists what it created, what was already present, and any file nothing claims. A file is claimed when a repository expects or holds it. It is also claimed when its first field, the text before its first `_`, is a registry `shortName`. Any other file in the directory is unclaimed, a `github_` file nothing expects included. A wrong-scope file found anywhere in the directory stops it before it creates anything. A repository with no ground branch yet is listed under its own heading. The other repositories are still scaffolded, and the run exits non-zero. The `--secrets-dir DIR` option chooses another directory, and `--dry-run` creates nothing.

`check` lists both secret stores of the repository. It fails on a required name that is absent and on a forbidden name that is present. It reports an unclaimed name without failing, and it notes that values are never readable through the API.

## Labels

The triage labels classify an issue by the kind of work it needs. So a backlog sweep can pick the gates and scripts ahead of the prose defects. The gates and scripts converge. The prose defects re-enter the review loop when worked one bundle at a time. An issue recording work to be done carries exactly one of these four, or `enhancement` for a feature, beside whatever surface labels it also carries. An issue holding nothing but a question for the maintainer records no such work, so it carries no triage label at all.

- **`gate`**: a rule with no mechanical check, or a check that misses a shape.
- **`script`**: a defect in hub tooling.
- **`prose`**: a defect in rule or procedure text.
- **`chore`**: registry, labels, rollout, and other fleet housekeeping.

`decision` is a marker rather than a fifth triage label. When it goes on an issue, and when it comes off again, are set by [GOVERNANCE.md "Communicating with the User"][governance-communicating-with-the-user]. That section is also what reads the label back, so nothing here decides either.

- **`decision`**: a question waiting on the maintainer, alone or beside whatever else the issue carries.

`blocked` is a marker too, and unlike `decision` it never stands alone. The issue carrying it records work this repository is waiting to do, so it carries its own triage label as well. What the marker adds is that the work waits on a fix in another repository. The body names its issue, or the fix itself where it went to the maintainer and no issue exists. Every count of the open backlog includes it, which is the opposite of what `handoff` below does. That is why the two are stated separately. What a round then does with it, and what it withholds until the blocker clears, is the `backlog-burndown` Skill's "Ranking". When it goes on and when it comes off are set by [GOVERNANCE.md "Durable Knowledge and Self-Improvement"][governance-durable-knowledge]. That section is also what reads it back, so nothing here decides either.

- **`blocked`**: blocked on a fix in another repository, or on a `decision` issue here for a parked handoff.

A parked handoff also carries `blocked`, and differs from the paragraph above in three ways. It carries no triage label, since no handoff does. It waits on a `decision` issue in this repository, named in its parking comment rather than its body. And it stays out of every backlog count, as every handoff does. When it goes on and comes off is set by [GOVERNANCE.md "Durable Knowledge and Self-Improvement"][governance-durable-knowledge] as well.

`deferred` is a marker as well. It goes on an issue whose `decision` the maintainer answered "not yet", as that label comes off. The answer comment states the condition the work waits for. So it differs from `blocked`, which waits on a fix in another repository or on a `decision` issue here, in waiting on the maintainer's timing. Every count of the open backlog includes it. A triage or a round reports it by count, and neither ranks it nor asks it again. It comes off at the maintainer's word. A session lifts it alone only where the stated condition is checkable state, such as an issue closing, and comments the evidence. When it goes on and comes off is set by the `decision-triage` Skill, and what a round does with it is the `backlog-burndown` Skill's "Ranking".

- **`deferred`**: a decision answered not yet, waiting on the condition its answer comment states.

`handoff` is a surface marker like `agents` and `skills` rather than a triage label. A handoff issue carries no triage label at all, because it records work to do next rather than work of its own. Without that stated here, the next reader of this taxonomy reads a handoff issue carrying no triage label as drift. The chain it indexes is found by this label rather than by a title search. That is what lets a handoff title carry a human subject with nothing parsing it. Every enumeration that ranks or counts the open backlog excludes the label for the same reason one is always open by design.

- **`handoff`**: a link in the session handoff chain, one open issue per track.

`canonical-sweep` is a surface marker too. The one open issue the periodic canonical content review sweep files carries it. The sweep files that issue while any carried unit owes a read, per [GOVERNANCE.md "Verification Discipline"][governance-verification-discipline]. That is every unit whose text has moved past its pass, and a bounded slice of those nothing has read at all. So the issue stands until the backlog is worked off rather than only between one edit and its pass. Only the repository that authors carried content files one, so in this fleet that is the hub alone. The label is declared here rather than there because one payload reaching every repository is what keeps the set auditable. A sweep issue carries no triage label either, for a reason of its own rather than the handoff's. It does record work, and the workflow files it, rewrites its body each week, and closes it. So ranking or counting it as backlog counts work no pull request closes and no round can retire.

- **`canonical-sweep`**: the periodic canonical content review sweep, one open issue while any carried unit owes a read.

`findings-ledger` is a surface marker too. It goes on the repository's findings ledger, an open issue holding one comment per review finding that breaks nothing. A ledger issue carries no triage label either, since its lines are findings rather than one unit of work. So a backlog ranking reads its open lines and never ranks the issue itself.

- **`findings-ledger`**: the standing ledger of review findings that break nothing, per the `pr-review-conduct` Skill's outcome 4.

`history-data` is for private repositories only, per [GOVERNANCE.md "Representative Data in Agent-Authored Text"][governance-representative-data], which says what a public one does instead. It is a surface marker on a pull request, or on an issue the maintainer was told shows observed data in its text. A pull request whose title, body, conversation comment, or review shows it carries it too. It goes on a pull request that recorded observed data still present in a private repository's git history. It also goes on the pull request whose review raised it. Before such a repository becomes public, the maintainer lists the pull requests and issues carrying it or an `Observed data recorded` heading. Each pull request such a heading names joins the list. Where the label is missing, a git history exposure's record is its pull request's body heading. An exposure in an issue's or a pull request's text is recorded in a comment on it under that heading. That list holds every exposure this record caught, a private carrier's escalated one included. The maintainer's own notes hold any other escalated or reported ones.

- **`history-data`**: a pull request that recorded, or whose review raised, observed data still present in git history. Also an issue or pull request the maintainer was told shows observed data in its text.

The class labels `introduced` and `pre-existing` record which class, per the `local-strict-review` Skill's "Disposing of Findings", a filed review finding carried. A `style` finding is never filed, so it has no label. `comments` is the one label that changes a gate's verdict rather than describing the work. A pull request carrying it stands the prose gate's `comment-added` rule down for that change, per the `comment-and-doc-style` Skill. `agents`, `skills`, and `codegen` mark the surface. The rest are GitHub's own defaults and the Dependabot pair, declared so every fleet repo carries at least this set.

## Repo Settings

The fleet-standard general settings live in [`settings.json`][settings-json] and are applied idempotently by `repo-config/configure.sh apply "<owner>/<repo>" release` (substitute `operational` for an operational repo) alongside the rulesets (`gh api --method PATCH repos/{owner}/{repo}`). Some settings depend on per-repo state, so the script computes them rather than storing them in the file. They are `has_discussions` (visibility and the registry's `publicInteraction`), `default_branch` (main-must-exist), `description` (where the registry declares one), and `pull_request_creation_policy` (public repositories only). `apply` also enables Dependabot vulnerability alerts and automated security updates, fleet policy applied via the API rather than a `settings.json` key. On a public repository it also enables private vulnerability reporting, the channel [`CONTRIBUTING.md`][contributing] names for a security problem. `repo-config/configure.sh check "<owner>/<repo>" release` (substitute `operational` for an operational repo) validates all of these and exits non-zero on drift.

- **Default branch `main`** (the script sets it only when a `main` branch exists, never pointing the default at a missing branch).
- **Merge methods**: `Allow merge commits` and `Allow squash merging` on, **rebase off**, and each branch ruleset then picks its method (merge on `main`, squash on `develop`).
- **Auto-merge on** (the merge-bot needs it) and **`Always suggest updating pull request branches` on**.
- **`Automatically delete head branches` is OFF, deliberately.** With it on, a `develop -> main` promotion (whose PR head is `develop`) would delete `develop`. There is no per-branch exemption, so the repo-wide toggle stays off to protect `develop`. **The CLI has the same trap: never `gh pr merge --delete-branch` a promotion PR whose head is `develop`**. This is because the explicit flag deletes `develop` regardless of this setting (see [GOVERNANCE.md "Branching Model"][governance-branching-model]).
- **Wikis off. Projects on**, since the fleet plans its work in the one project described under [Fleet Project][fleet-project] below. **Discussions on public `community` repos only**, per [Public Interaction][public-interaction] below. **Sponsorships off**, since the button is driven by `.github/FUNDING.yml` rather than a REST toggle, and the fleet ships none.
- **Actions / General**: workflow token permissions read-only by default, and GitHub Actions may neither create nor approve a pull request. Both are declared in [`workflow-permissions.json`][workflow-permissions-json] rather than here, per [Workflow Token Defaults][workflow-token-defaults] below.
- **Actions / Event policies**: the Actions events a workflow may be triggered by, declared in [`actions-policies.json`][actions-policies-json] rather than here, per [Actions Event Policies][actions-event-policies] below.

## Workflow Token Defaults

[`workflow-permissions.json`][workflow-permissions-json] declares two settings GitHub holds on the `actions/permissions/workflow` endpoint rather than on the repository object [`settings.json`][settings-json] patches. So `configure.sh` reads and writes them through their own call, the way it treats the [Fleet Project][fleet-project] link. The values are the maintainer's (Decision ptr727, 2026-11-01, on #1783).

- **`default_workflow_permissions: read`.** It is the scope `GITHUB_TOKEN` gets in a workflow that declares no `permissions:` block of its own. Declaring it means such a workflow gets the same scope in every repository, rather than `write` wherever a repository was created with that.
- **`can_approve_pull_request_reviews: false`.** It decides whether a workflow's `GITHUB_TOKEN` may create or approve a pull request. The fleet workflows that open pull requests, the upstream-version bump and the codegen update, authenticate with an App token instead.

`apply` validates the payload and reads the live values in its pre-flight, before the first of its write groups. So a payload outside its contract, or a token that cannot read the endpoint, stops the run with nothing written. It writes the declared values only where the live ones differ, and prints both. The endpoint answers a write with no body, so `apply` reads the values back and fails the run where they do not match. `check` asserts each key and reports a difference as drift.

Lowering `write` to `read` fails any job that relied on the implicit write. So a repository that reads `write` first needs a read of its workflows. That read confirms every job writing through `GITHUB_TOKEN` declares the scope it needs. The same decision makes the write itself wait for the maintainer's go-ahead. So on such a repository `apply` holds this group back, writing nothing for it, and ends non-zero once its other groups are applied. It lowers the default only when run with `--lower-workflow-token`, which the operator passes once the read is done and the go-ahead given. A repository already on `read` needs neither, so its approval setting is written without the option.

## Actions Event Policies

[`actions-policies.json`][actions-policies-json] declares repository Actions event policies, which GitHub holds on the `actions/policies` endpoints under API version `2026-03-10`. The first declared policy allows the `pull_request_target` event for the merge-bot workflow alone (Decision ptr727, 2026-12-05, on #4633).

- **Why it exists.** GitHub's default policy blocks the `pull_request_target` trigger on a public repository that has no event policy of its own. The merge-bot workflow uses that trigger, so without the policy it ends in a startup failure.
- **Why it is path scoped.** The policy names the merge-bot workflow file in `conditions.workflow_path` and allows only that one event. No other workflow regains the trigger, and the workflows outside the path, such as the pull request CI and Dependabot, keep running as before.
- **Why every repository gets it.** It applies to every repository `configure.sh` manages, private or public, with no branch on visibility. A visibility change then never breaks the merge-bot.

`apply` validates the payload and reads the live policy list in its pre-flight, before the first write group. A token without admin therefore stops the run with nothing written. The list lacks each policy's conditions and rules, so those come from a read of the single policy. `apply` matches by name, creates an absent policy, and updates a differing one by the id that same list gave. It prints that an equal policy already matches and writes nothing. It never deletes a live policy the payload does not declare. It reads each policy it wrote back by its id and fails the run where it does not match. `check` asserts each declared policy on `name`, `enforcement`, `conditions`, and `rules`, comparing parsed JSON with sorted keys. It warns on an undeclared live policy, since that policy may restrict events.

## Outside Pull Requests

Anyone may file an issue on a public repository that takes outside issues, but only a collaborator may open a pull request. [GOVERNANCE.md "PR Review Etiquette"][governance-pr-review-etiquette] states the rule and what an agent does with a pull request that arrives anyway. `configure.sh` enforces it with two settings on every public repository, whatever its `publicInteraction`. Neither expires, and neither waits for the interaction-limit pilot below.

- **`pull_request_creation_policy: collaborators_only`** refuses a pull request from any account that is not a collaborator, and leaves issues open. It is set with the general settings.
- **Fork workflow approval `all_external_contributors`** holds every outside account's `pull_request` workflow runs until a maintainer approves them. It is the second layer, should the first be relaxed. GitHub's default, `first_time_contributors`, stops holding an account's runs after one merged commit. The policy does not hold a `pull_request_target` run, which GitHub starts without approval.

`apply` reads the live approval policy in its pre-flight, writes it only where it differs, and reads it back. `check` asserts both settings. GitHub refuses the approval policy on a private repository, which has no outside account to hold back, so neither setting is written or checked there. A repository made public therefore owes a fresh `apply`, since until then any account can open a pull request on it.

## Public Interaction

A public repository is open to comments and issues from any account unless something limits it. The registry's `publicInteraction` field declares which of three groups each repository is in, and `configure.sh` turns that into GitHub's repository interaction limit (`PUT /repos/{owner}/{repo}/interaction-limits`). It sets that limit only once a pilot repository has verified one, per the pilot rule below.

- **`collaborators`**, the default when the field is absent, is a repository public for reference only, such as the hub. `apply` sets the `collaborators_only` limit, so only collaborators can comment, open an issue, or open a pull request. It also turns Discussions off, since a reference-only repository invites no outside conversation.
- **`issues`** is a repository that takes outside issues but runs no user community. `apply` sets the `existing_users` limit, which blocks only accounts younger than 24 hours, and turns Discussions off. Anyone else can still open and comment on an issue.
- **`community`** is a product with a user community. It takes the same limit as `issues` and keeps Discussions on.

**A channel stays closed until a pattern of need opens it.** Quota-harvesting bots comment and open pull requests at random, and each one costs the maintainer manual effort. So a repository moves to a more open group only when the maintainer decides it, never for convenience.

The default is `collaborators` so that a repository made public starts locked down rather than open. The script applies the field to a public repository only. It reads visibility live. On a private repository it sets no limit and keeps Discussions off. GitHub refuses an interaction-limit read on a private repository, so neither mode reads one there.

The field also selects a carried file. A repository declaring `issues` or `community` carries the hub's [`CONTRIBUTING.md`][contributing] byte for byte, per [`spec/files.json`][files].

**The limit expires.** GitHub's longest expiry is six months, after which it removes the limit silently. Every `apply` that sets a limit sets that longest expiry, so a re-apply is the renewal. Once a limit is owed, `check` asserts the declared limit, set on the repository itself, and warns once fewer than 30 days remain. A lapsed limit reads as missing and fails the check. A limit set on the owning account instead (`PUT /user/interaction-limits`) cannot express the three groups. GitHub then refuses a repository limit. So once a limit is owed, `apply` stops in its pre-flight with nothing written and `check` fails on the limit's origin.

**No limit is set until a pilot verifies one.** A limit that silenced a reviewer would read as a false green in the review gate. So `apply` sets no interaction limit until a committed record, `repo-config/interaction-verification.json`, shows that a pilot repository verified one. Without the record, `apply` skips the limit with a note and applies every other group. `check` then notes that no limit is owed, or names a limit already in force and its expiry, since nothing renews it. The hub was the pilot, and its record is committed. A new pilot replaces that record this way:

1. Pick one public `collaborators` repository as the pilot. Its `collaborators_only` limit is the stricter of the two limits, and the record turns on both.
2. In its settings, under **Moderation options**, open **Interaction limits**. Set the limit its `publicInteraction` declares, for six months.
3. Verify there that Copilot, CodeRabbit, and Dependabot still work under the limit. Qodo is not required, since it answers on almost no repository, so a limit cannot be judged by it.
4. Commit the record through a hub pull request whose body carries that evidence.

The record names the pilot repository, the date of the verification, and those bots, in any order. It holds nothing else:

```json
{
  "pilot": "<owner>/<repo>",
  "date": "<YYYY-MM-DD>",
  "bots": ["Copilot", "CodeRabbit", "Dependabot"]
}
```

A record of any other shape stops `apply` and `check` before any write. Each command reads the record from the hub checkout it runs from, so a checkout at `main` honors it once it is promoted. With it, `apply` sets the limit on every public repository, which renews the pilot's hand-set one. On an existing public repository where `check` reports `live none`, the maintainer runs or approves that `apply`. A new repository's standup is exempt. Also check that the README of each `collaborators` or `issues` repository links to no Discussions page, since `apply` turns Discussions off there.

## Agent Policy

`scripts/agent_policy.py` renders each repository's `.github/agent-policy.json` from `spec/agent-policy.default.json` and the registry entry. An entry may carry an optional `agentPolicy` with a `review.bots` object holding any subset of the fields of `copilot`, `coderabbit`, and `qodo`. Each bot's object is the default bot merged shallowly with the override. The `guard` section cannot be declared, since the workflow model alone decides it. `spec/validate.py` runs the renderer for every entry that declares one, so a malformed override fails CI.

The same render drives the bot-side settings. Copilot's ruleset rule follows the render, as the Rulesets section states. CodeRabbit's `reviews.auto_review.enabled` and `base_branches` in `.coderabbit.yaml` follow it, and so does Qodo's `config.disable_auto_feedback` in `.pr_agent.toml`. The same file always sets `auto_pause_after_reviewed_commits` to `0`. That is because a repository's file replaces CodeRabbit's central and UI settings unless it sets `inheritance: true`, so CodeRabbit's default pause would apply otherwise. Both files also always skip each tree `spec/files.json` carries verbatim, such as `.github/skills/`. CodeRabbit's `reviews.path_filters` holds `!.github/skills/**`, and Qodo's `ignore.glob` holds `.github/skills/**`. Such a tree is the hub's text byte for byte. So a finding on it belongs at the hub's source, not on a carrier's pull request. Each entry is added beside any the repository lists, and only its absence is drift. CodeRabbit's automatic review always includes the default branch, so an automatic CodeRabbit whose `bases` lack `@default` is refused. Qodo's automatic review covers every pull request. An automatic Qodo whose `bases` miss `main` or `develop` is therefore refused. CodeRabbit's `base_branches` search where a policy base matches whole. So each base is written as `^(?:base)$`, unless it already starts with `^` and ends with an unescaped `$`.

`repo-config/configure.sh apply "<owner>/<repo>" --checkout "<path>"` writes the three files into a local checkout of that repository. It touches only the keys above in the two bot files, keeps every other key and comment, and creates an absent file. It refuses a checkout whose `origin` is another repository, and a path that is not the work tree's top level. `apply` plans the files with `write --dry-run` before its first API write, so a checkout that refuses stops the run with nothing applied. It never stages or commits, so the caller commits the files through the ordinary pull request flow. Without `--checkout`, `apply` writes no policy files and says so.

`repo-config/configure.sh check` reads the three files from the repository's default branch. The policy file must equal the render. CodeRabbit's keys must equal the derived values, with `base_branches` compared as a set of the anchored patterns. Qodo's key must be present and equal, because an account-level default may differ from an absent key. A missing file fails and names `apply --checkout` as the fix. A file that cannot be read fails as unreadable rather than missing, and the helper then exits `2`. A missing file or drift exits `1`. Either fails the check. Deriving the policy needs only Python. Writing the files and checking them run under `uv`, and `apply --checkout` stops before any write where `uv` is absent.

## Fleet Project

Every fleet repository is linked to one user-level project, `Fleet Engineering`, which [`project.json`][project-json] declares by owner, number, and title. The link attaches the repository to the project, and it is a different thing from the `has_projects` setting beside it. The setting is a repository toggle [`settings.json`][settings-json] declares. The link is an association between two objects that neither payload's PATCH can express. So each is written and read through its own API and each is applied and checked on its own.

The title is declared alongside the number because a project number is unique only per owner and is reusable. A project that is deleted and recreated can leave the declared number pointing at a project the fleet never chose. `apply` writes the link into every fleet repository, so a number pointing somewhere else would be applied everywhere. `apply` resolves the number and compares the title in its pre-flight, before the first of its write groups. So a number that resolves to nothing or to a project titled otherwise stops the run with nothing written rather than part way through.

The link is read and written through GraphQL rather than the REST endpoints the other groups use. So both modes need project access on the token beside the admin the ruleset endpoints require. A token that cannot read projects stops `apply` in its pre-flight with nothing written, naming the scope to grant. Under `check` such a token reads as a failing project group. A token that can read them but not write one reaches the link write itself and fails there.

A repository linked to a project of its own is left alone, like a label the payload does not declare. `check` reports how many such links a repository carries and asserts none of them.

<!-- Repo -->

[actions-event-policies]: #actions-event-policies
[actions-policies-json]: ./actions-policies.json
[agent-policy]: #agent-policy
[contributing]: ../CONTRIBUTING.md
[files]: ../spec/files.json
[fleet-project]: #fleet-project
[governance-branching-model]: ../GOVERNANCE.md#branching-model
[governance-communicating-with-the-user]: ../GOVERNANCE.md#communicating-with-the-user
[governance-durable-knowledge]: ../GOVERNANCE.md#durable-knowledge-and-self-improvement
[governance-hub-hosted-tooling]: ../GOVERNANCE.md#hub-hosted-tooling
[governance-operational-repositories]: ../GOVERNANCE.md#operational-repositories
[governance-pr-review-etiquette]: ../GOVERNANCE.md#pr-review-etiquette
[governance-representative-data]: ../GOVERNANCE.md#representative-data-in-agent-authored-text
[governance-verification-discipline]: ../GOVERNANCE.md#verification-discipline
[project-json]: ./project.json
[public-interaction]: #public-interaction
[repo-config-doc]: ../docs/repo-config.md
[settings-json]: ./settings.json
[workflow-permissions-json]: ./workflow-permissions.json
[workflow-token-defaults]: #workflow-token-defaults
