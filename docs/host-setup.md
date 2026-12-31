# Host Setup

Prerequisites for working with this repo locally, applied once per machine before opening the devcontainer or building outside one.

Supported hosts, weighted per [`GOVERNANCE.md` "Supported Development Platforms"][governance-platforms]:

- **Linux** - the primary platform. Both the devcontainer flow and the host-install flow.
- **Windows** - fully supported. The supported devcontainer route is opening the repo from inside a **WSL2** distribution. Native Windows (PowerShell + winget) is supported for the host-install flow described in `README.md`. A native launch of a `catalog/snippets/devcontainer/` definition opens the repo from Windows instead, and has its own conditions, per [Devcontainer troubleshooting][devcontainer-troubleshooting].
- **macOS** - best-effort, with no CI. Both the devcontainer flow and the host-install flow, where a host may need installs beyond what macOS ships.

> **Shell assumptions in this doc**: every command snippet below assumes a **POSIX shell** (bash/zsh) and POSIX path conventions (`~/.ssh/...`, `mkdir -p`, `$(...)` command substitution). A block marked `powershell` is the exception. Such a block is the **Windows-native** form of the step it sits in, meant to run in PowerShell rather than translated. On Windows, run the POSIX snippets from **WSL2** or **Git Bash**, since they will not work as-is in PowerShell or `cmd.exe`. The git config and `gh` commands are portable, and only the file and path manipulation differs by shell.

## What a Host Must Provide

This section is the **contract**: which tools a host needs and which repo procedure stops working without each one. It deliberately names no installer, because `winget`, `brew` and `apt` differ per platform while the requirement does not. Per-platform install commands are tracked separately, in [`host-setup/`][host-setup-dir], so this table stays true on every host.

| Tool | Needed by | Present when | Floor |
| --- | --- | --- | --- |
| `git` | everything, and the identity and signing contract in [`STANDUP.md`][standup] step 0 | `git --version` | none |
| `bash` | `repo-config/configure.sh`, and the `lib/sh/secrets.sh` library it sources | `bash --version` | **4.4**, measured, on macOS only |
| `gh` | the PR and review loop, `gh api` queries, `repo-config/configure.sh` | `gh --version` | **2.47.0**, measured |
| Python 3 | `scripts/` and `spec/` (standard library, and the few libraries a hub script declares inline, which `uv` supplies) | `python3 --version` | **3.13**, target |
| `jq` | the ruleset normalizer in `repo-config/configure.sh`, the ruleset diff in [`AUDIT.md`][audit] section 6, and payload regeneration | `jq --version` | **1.7**, target |
| Ripgrep | repository searches and file discovery by coding agents | `rg --version` | **13.0.0**, target |
| `docker` | the four linters, which run as pinned images rather than local installs | `docker --version` | **29.6.2**, target |
| `uv` / `uvx` | the Python toolchain (`ruff`, `pyright` or `mypy`) in a Python repo, and coverage runs. It also backs the hub scripts that run as `uv run --no-project --script`, among them the prose gate, the audit, and the review loop | `uv --version` | **0.12.2**, target |

The **Floor** column exists because presence and sufficiency are different questions and the first's answer was being read as the second's. A tool below its floor still answers `--version`, so every other column reports it as fine while `scripts/host_gate.py` fails it. The kind is named beside the number, since the two kinds differ. A **measured** floor sits above a version known to break a documented procedure and gives a failing host a defect to point at. A **target** floor names a version chosen rather than measured and gives no such defect to point at. The next section carries the reasoning behind each one.

Two consequences worth reading off the table rather than discovering later. **Python 3 needs no packages installed.** A script needing a library declares it inline, and the test suite names its libraries in `tests/requirements.txt`. `uv` resolves both, so a bare interpreter beside `uv` is enough. And **the linters need only `docker`**, not `node`, `dotnet` or a local `markdownlint`, since each runs as a pinned image. That is what keeps a local run and CI the same check.

**The interpreter is called `python3` everywhere, and on native Windows that is something the tooling provides rather than something the platform ships.** Windows registers `python` and `py` through the interpreter's own installer. Windows gives `python3` by default to an *app execution alias stub*. That stub is a zero-byte reparse point in the WindowsApps directory belonging to App Installer, which only ever offers to open the Microsoft Store. A Microsoft Store Python registers aliases under those same two names carrying the same reparse tag. Those reach a real interpreter somebody chose. So the target package rather than the tag is what tells a placeholder from a working setup. The installer reports each alias, says which kind it is, and removes none. Measured on a fleet Windows host, that stub writes its `Python was not found` message to **stderr** and exits **9009**. It therefore fails loudly, and a `&&` chain does stop on it. What it does instead is occupy the name. WindowsApps is on `PATH` by default, so wherever it sits ahead of the install directory the stub answers. The installed interpreter then cannot be reached under that name at all. [`host-setup/windows/install-tools.ps1`][install-tools-windows] covers both halves when it manages the `python` tool. It names each stub with the Settings page that turns it off, and it puts a real `python3` beside the interpreter it installed. Stock Debian is the mirror image, carrying `python3` and no bare `python`, so `python3` is the one name that is correct on all three platforms. For that reason it is what every script and brief should use.

**Turn the stub off in Settings rather than deleting it, since the toggle keeps reading `On` after a delete.** The page is Settings, Apps, Advanced app settings, App execution aliases. The alias has two layers. One is the package's own copy under the App Installer subdirectory of WindowsApps. `winget.exe` sits beside it, so leave it alone. The other is the enabled copy in WindowsApps itself, which is the one on `PATH`. Deleting it frees the name immediately, measured rather than assumed. But the store the Settings page reads is not that file, and no documented interface writes it. The page therefore still shows `On`, and the alias can return when App Installer is next serviced. Turning the two toggles off in Settings is what stops it coming back at all. `install-tools.ps1` checks on every report and every apply that manages `python`, so an alias that returns is named again.

**Two further Windows states survive that and are reported rather than fixed.** A `python3` from MSYS2, Cygwin or Scoop earlier on `PATH` is a real interpreter that answers cleanly. It is therefore the wrong one silently rather than loudly. `install-tools.ps1 -Report python` names it, and `PATH` order is the only thing deciding it. And an activated virtual environment on Windows carries `python.exe` but no `python3.exe`, so a bare `python3` there reaches the host interpreter rather than the environment's. Use `python` inside an environment, which is the interpreter an environment puts first on purpose.

A missing tool is a host gap, not a repo problem. Install it and re-run, rather than working around it in a repo.

### Where a Tool Comes From, and How Old It May Be

Presence is the weaker half of this contract. Both host defects this fleet has actually hit are **version** facts on a tool that is installed, answers `--version`, and looks healthy. The table above therefore cannot see either one. [`spec/host-tools.json`][host-tools] carries the floors as data and records the defect each one encodes, and [`scripts/host_gate.py`][host-gate] reads it. A floor is one of two kinds and names its own kind in the `why` it carries. A **measured** floor sits above a version known to break a documented procedure, which is what `gh`, `git-restore-mtime`, and `bash` carry. A **target** floor names a version chosen rather than measured, which is what `docker`, `jq`, `ripgrep`, and `uv` carry. `python3` carries one at 3.13, where `pyproject.toml` sets ruff, mypy, and pyright to that version and the code uses 3.13 features. Either kind is a floor and not a ceiling. The platform rather than this repo decides how high a host can go, since a Linux distribution ships the line it ships. A host at the floor and a host above it therefore both pass. Everything else carries none, deliberately: a floor nobody can justify becomes a host failure nobody can act on.

**`gh` must not come from the distribution's package on Linux.** This is the one place this document names a source, because here the source *is* the requirement rather than a convenience. The GitHub CLI maintainers state that the community-distributed `2.45.x` / `2.46.x` is **broken by deprecated GitHub APIs**. Therefore install from the official apt repository at [cli.github.com][cli-install-link] and upgrade from there. Both `gh` limitations recorded in [`OPERATIONS.md`][operations] were observed on a host carrying a distribution `gh 2.46.0`, and both are the deprecation class that note describes. On **Windows** `winget` tracks upstream releases, and on macOS Homebrew does, so neither raises this hazard and neither needs a note of its own.

**`git-restore-mtime` must not come from it either, where a repo uses it.** Debian and Ubuntu package **2022.12**, which shells out to `git whatchanged`. Current `git` refuses that without a hidden opt-in flag a caller cannot pass through. The tool therefore restores nothing, prints its ordinary statistics and **exits 0**. A deploy keyed on mtimes then ships a full copy and reports success. Take the upstream release from [git-tools][git-tools-link], or in CI the [action][git-restore-mtime-action-link] that vendors it. Note the direction of that interaction: a **newer** `git` is the trigger rather than the remedy. A host old enough to still allow `whatchanged` therefore hides the defect rather than avoiding it. No procedure in this repo needs the tool, so the gate declares it **optional** and skips it when absent.

**`docker` must not come from the distribution's own package either, with one exception.** Debian and Ubuntu package `docker.io`, an older build that trails and conflicts with `docker-ce`. [`host-setup/linux/install-tools.sh`][host-setup-dir] therefore removes it and installs from Docker's own apt repository at [download.docker.com][docker-install-link] instead, the same shape it already uses for `gh` and `node`. The exception is a **WSL distribution**, where the only sanctioned source is Docker Desktop's own WSL integration. That integration is under Settings, Resources, WSL integration, on the Windows side, and [`setup-wsl.ps1`][host-setup-windows] reports it read-only. A native install is refused outright there, with no override, because running `docker-ce` directly inside a WSL distribution risks a second engine beside Desktop's own. On native **Windows**, `winget` already tracks upstream Desktop releases, so neither hazard arises there.

**`docker`'s floor is read from the engine, not from the CLI banner.** The `docker` on `PATH` inside a WSL distribution can be a separately packaged client that talks to Docker Desktop's engine over the integration socket. The two then carry different versions. A host was recorded with a distribution client at `29.1.3` against an engine at `29.7.2`, so `docker --version` failed a floor the engine cleared comfortably. The gate therefore asks the daemon first, with `docker version --format '{{.Server.Version}}'`. It likewise falls back to the `docker --version` banner only where that exits non-zero, which is what a stopped or unreachable daemon does. The **Present when** column above still names the banner, because it answers presence and a host with the daemon stopped still has `docker` installed.

**`bash` carries its floor on macOS alone, and the `bash` on `PATH` is the one that counts.** The `secret_state` function in `lib/sh/secrets.sh` splits a path with `readarray -d`, whose `-d` option arrived in bash 4.4. Stock macOS ships bash 3.2, which has no `readarray` at all, so the split fails there. The library then refuses every secret path `repo-config/configure.sh` checks as one that could not be split into its components. That refusal names no bash version, so the floor is what points a macOS host at the cause. Install Homebrew's `bash`, and put Homebrew's `bin` directory ahead of `/bin` on `PATH`, which `eval "$(brew shellenv)"` in the shell profile does. Order matters because `configure.sh` runs through `#!/usr/bin/env bash`, which takes the first `bash` on `PATH`. A newer `bash` that `/bin/bash` still shadows is therefore never the one that runs. [`scripts/host_gate.py`][host-gate] probes `bash` the same way, so it reports the version a script will actually get. The entry's `platforms` key scopes it to macOS, because macOS is the one platform whose own `bash` sits below the floor. Every supported Linux distribution ships bash 5, and on native Windows `configure.sh` runs under the bash 5 that Git for Windows ships. On those two platforms the gate reads nothing for it and says so in a note.

**The rest of the table takes the distribution's package, and one more does not.** `git` and the Python interpreter come from the distribution. This is because each keeps up well enough that a second source buys nothing and costs a repository to trust. `jq` is the same on a current Debian or Ubuntu, which carries a version at or above the floor. The upstream release binary is the answer only where the distribution does not. `uv` is published by its authors as a release archive and packaged by neither distribution, so upstream is the only source there is. Where a repository needs `node`, it comes from the NodeSource repository on the line upstream currently carries as long term support. This is because the distribution's package trails upstream by whole release lines. Where a repository needs `dotnet`, the distribution's feed is preferred where it carries an SDK and Microsoft's feed is the fallback. This is because mixing the two is what breaks a host rather than either one alone, and Microsoft's carries `amd64` only. Where a repository needs `pwsh`, that same feed is the only source, since no distribution packages it. Where a repository needs it, the tooling installs it as the `powershell` tool under `--optional`, with `pwsh` the command that tool provides.

Ripgrep also comes from the distribution, where every supported current release meets its floor. It provides `rg` search and `rg --files` discovery for coding agents.

**The 1Password CLI, `op`, comes from 1Password's own apt repository on Linux, per the [vendor's install steps][op-install-link].** No distribution packages it. It serves a repository that reads its secrets from a 1Password vault, not a fleet procedure. [`spec/host-tools.json`][host-tools] therefore declares it optional with no floor, and the tooling installs it as the `op` tool under `--optional`. The hub manages it rather than the repository needing it. That is because a repository's own `host-tools.json` names only a package, never a repository or a signing key. Its key is proved against the repository's own `InRelease`, as the `gh`, `node`, and `docker` keys are. The vendor's optional debsig policy step is skipped, since the signed repository is the trust path. The repository carries `amd64`, `arm64`, and `armhf` builds, and any other architecture is a named skip. On Windows it comes from `winget` as `AgileBits.1Password.CLI`, and on macOS from the Homebrew cask `1password-cli`.

Neither `node`, `dotnet`, `pwsh`, nor `op` is in the table above, deliberately. They serve the repositories that need them rather than the fleet contract. A repository needing one declares it in the `host-tools.json` at its own root, which [`scripts/host_gate.py`][host-gate] merges over this one. The merge tightens only, so a repository may raise a floor or add one and may not lower or remove one. It may likewise widen the platforms an entry applies on and may not narrow them.

**A host being stood up needs no Python.** The tooling under [`host-setup/`][host-setup-dir] is shell and PowerShell, deliberately, because of the first step of standing a host up. Requiring an interpreter to upgrade a package or install a tool would make that step depend on the thing it exists to provide. The Python floor above is a development requirement, meaning [`scripts/`][scripts-dir] and [`spec/`][spec-dir], and a host that only runs services never has to meet it. `bootstrap.sh` needs `curl`, `tar`, and `flock`, each of which a base install carries or can install without a network tool of its own. `bootstrap.ps1` needs only `tar.exe`, which has shipped with Windows since 1803, and installs its one further dependency, PowerShell 7, itself through `winget`. The exception is the agent setup at the end of a stand-up. Its skills step drives the Python installer in [`scripts/`][scripts-dir]. Its safety kit step needs Python 3.11 and runs only where Claude Code is present. Its rules step runs on any Python 3 and needs 3.11 only where Codex or opencode is present. It runs last for exactly that reason: `install-tools` has provided the interpreter by then. The skills step, run alone on a host without one, stops and names the tools step as its prerequisite.

**Standing a host up.** [`host-setup/`][host-setup-dir] carries the tooling that makes a host satisfy this contract, and its README is the usage. A host with nothing runs [`host-setup/bootstrap.sh`][bootstrap], which fetches this repository and runs that tooling from the fetched tree. A native Windows host with nothing runs [`host-setup/bootstrap.ps1`][bootstrap-ps1] the same way. That script finds or installs PowerShell 7 before it fetches anything, since every script under [`host-setup/windows/`][host-setup-windows] requires it. Neither is called by [`scripts/host_gate.py`][host-gate] and neither calls it. The gate measures a host against the floors above, and the tooling is a remedy a person chooses when the gate reports a gap.

**Restoring secrets first.** A rebuilt host has no `op` and no checkout until the bootstrap has run. Its own SSH key may already be escrowed in a secret bucket. `bootstrap.sh --secrets LIST`, or `bootstrap.ps1 -Secrets LIST`, installs `op` and the interpreter. It then pulls exactly the named buckets with [`scripts/secrets_sync.py`][secrets-sync]. Given with `--host` or `--dev`, the pull runs after the tools step and before the GitHub step. A restored `~/.ssh/id_ed25519` is then the key that step keeps, so a key already registered needs no paste. A pull after the GitHub step skips the escrowed key, which is older than the key that step just made. The host then keeps a new key that needs a paste. Any other action refuses `--secrets`.

**Every repository carries a `host-tools.json` at its root, whether or not it declares anything in it.** [`spec/files.json`][files] lists it as a baseline file of every repository, on the same footing as [`OPERATIONS.md`][operations]. A maintainer who needs to declare a floor therefore finds the file where it already is rather than having to know one may be created. A repository with nothing to add carries an empty `tools` list, and that stub is the conformant state rather than a leftover to remove. [`scripts/host_gate.py`][host-gate] treats an absent one as nothing to report, since reporting it is the audit's job. The gate measures a host against floors, and the audit in [`AUDIT.md`][audit] is what reports a baseline file a repository does not carry. What the gate does say, on a bare run started in a subdirectory, is that an ancestor's overlay went unapplied. The gate stays silent about a stub, which has no floor to miss. An overlay it cannot parse is named like a declaring one, since the failed parse is what leaves the question open.

A repository that needs more than the fleet does declares it in its own `host-tools.json`, which the gate layers over the hub's. It may add a tool nobody else uses, raise a floor, turn an optional tool required, or widen the platforms an entry applies on. It may **not** lower a floor, turn a required tool optional, or narrow those platforms. Each of those edits retires a fleet check from inside the repository it protects. The gate reports a rejected relaxation rather than dropping it.

A repository-only tool can declare constrained package metadata under `install.linux` or `install.windows`. Linux accepts only an `apt` package name. Windows accepts only a `winget` package ID. The installer reads those values as package identifiers and never evaluates `remedy` text from the repository.

Run the platform installer with the repository path to include those packages:

```shell
host-setup/linux/install-tools.sh --install --repo /path/to/repository
```

```powershell
host-setup\windows\install-tools.ps1 -Install -Repo C:\path\to\repository
```

The report, list, dry-run, install, and upgrade actions accept the same repository option. A platform with no matching metadata reports no constrained installer for that tool. The Linux reader needs `jq`, which the fleet tools provide. Install the fleet tools first when a minimal host does not carry it.

**A report can be written for a program to read.** Both installers take a JSON flag beside their report action, `--report --json` on Linux and `-Report -Json` on Windows, and the flag applies to no other action. Each writes one object carrying a `schema` number and the `platform`. The object also carries a `tools` list with one entry per tool, and a top-level `notes` list for what belongs to no tool. A change to what a field means raises `schema`, so a reader checks it before trusting any field. The [Linux README][host-setup-linux-readme] defines the fields every platform shares, and the [Windows README][host-setup-windows-readme] names the one field it adds and the values it reports differently.

## Git Identity

Configure your name and email, used for commit authorship. **The email is the committing account's GitHub `noreply` address, never a private, personal, or invented one**. This is per [GOVERNANCE.md "Git and Commit Rules"][governance-git-and-commit-rules], which owns the rule and states the fleet's value. A private address trips GitHub's email-privacy push protection (GH007), and an invented one pollutes history.

```shell
git config --global user.name "Your Name"
git config --global user.email "<id>+<username>@users.noreply.github.com"
```

Set this **globally**, once per machine. Repositories inherit it, so a repo-local `user.email` is redundant where the global is right and a wrong identity where it is not. An agent standing up a repo verifies this configuration rather than setting it ([`STANDUP.md`][standup] step 0).

## SSH Key

Generate an Ed25519 SSH key for both authentication and commit signing. One key serves both roles.

```shell
ssh-keygen -t ed25519 -C "you@example.com" -f ~/.ssh/id_ed25519
```

Add the public key (`~/.ssh/id_ed25519.pub`) to GitHub twice:

1. **Authentication key** - [GitHub -> Settings -> SSH and GPG keys -> New SSH key][keys-link], key type **Authentication Key**.
2. **Signing key** - same page, but **Signing Key** type. GitHub treats these independently even though it's the same public key.

Test the auth key:

```shell
ssh -T git@github.com
```

## SSH Config

Tell SSH which key to use for `github.com`. Pick the snippet for your platform.

### Linux / WSL2

```sshconfig
# ~/.ssh/config
Host github.com
    HostName github.com
    User git
    IdentityFile ~/.ssh/id_ed25519
    IdentitiesOnly yes
```

Make sure ssh-agent is running and the key is loaded. On systemd-based distros:

```shell
systemctl --user enable --now ssh-agent.socket
ssh-add ~/.ssh/id_ed25519
```

For non-systemd shells, add to `~/.bashrc` or `~/.zshrc`. The check probes the agent for at least one loaded key. This is because `[ -z "$SSH_AUTH_SOCK" ]` alone would miss the case where `SSH_AUTH_SOCK` is set but points at a stale socket or a keyless agent:

```shell
if [ -z "$SSH_AUTH_SOCK" ] || ! ssh-add -l >/dev/null 2>&1; then
    eval "$(ssh-agent -s)" >/dev/null
    ssh-add ~/.ssh/id_ed25519 2>/dev/null
fi
```

### macOS

```sshconfig
# ~/.ssh/config
Host github.com
    HostName github.com
    User git
    IdentityFile ~/.ssh/id_ed25519
    IdentitiesOnly yes
    UseKeychain yes
    AddKeysToAgent yes
```

Load the key into the macOS Keychain so it's available without re-entering the passphrase:

```shell
ssh-add --apple-use-keychain ~/.ssh/id_ed25519
```

## Allowed Signers File

Required for SSH signature verification by `git verify-commit` and similar tools. Without it git can sign commits but not verify them locally.

```shell
mkdir -p ~/.config/git
echo "$(git config --global user.email) namespaces=\"git\" $(cat ~/.ssh/id_ed25519.pub)" >> ~/.config/git/allowed_signers
git config --global gpg.ssh.allowedSignersFile ~/.config/git/allowed_signers
```

## Configure Git for SSH Signing

```shell
git config --global gpg.format ssh
git config --global user.signingkey ~/.ssh/id_ed25519.pub
git config --global commit.gpgsign true
git config --global tag.gpgsign true
```

See [SSH commit signing][ssh-signing] for verification steps and per-OS troubleshooting.

## GitHub CLI

Install [`gh`][cli-link] and authenticate.

```shell
gh auth login --hostname github.com --git-protocol ssh
```

Choose the SSH key generated above when prompted.

**The git protocol `gh` uses for github.com is `ssh`.** `gh repo clone` and `gh pr checkout` set a checkout's remote in that protocol. An `https` remote authenticates by token, so revoking the host's SSH key does not cut that checkout's access. `gh auth login` records the protocol per host, and a per-host value outranks the global one, so set it for the host:

```shell
gh config set git_protocol ssh --host github.com
```

Both setup scripts report this under **GitHub CLI**, as the account `gh` is logged in as and whether the protocol is `ssh`. A protocol other than `ssh` reads as a gap that names the command above:

```text
GitHub CLI
  [ ok ] authenticated as example-user
  [    ] git protocol is ssh, it is https, set it with: gh config set git_protocol ssh --host github.com, or --configure --gh-ssh-protocol
```

The Windows script names `-Configure -GhSshProtocol` in the same place. Where `gh` is not logged in, the report names only the login, which sets the protocol too. Neither script changes the protocol by default, and `--configure` alone leaves it as it found it. Rewriting a working authentication setup is the operator's call. Setting it is therefore an explicit opt-in on the configure run, `--gh-ssh-protocol` for [`setup-github.sh`][setup-github-linux] and `-GhSshProtocol` for [`setup-github.ps1`][setup-github-windows]:

```shell
host-setup/linux/setup-github.sh --configure --gh-ssh-protocol
```

```powershell
host-setup\windows\setup-github.ps1 -Configure -GhSshProtocol
```

The opt-in sets nothing on a host where `gh` is not installed or not logged in, and warns instead. Setting the protocol before a login leaves a tokenless github.com entry that `gh` reports as a failed login, and `gh auth login --hostname github.com --git-protocol ssh` sets both at once.

## Agent Tool Updates

The coding-agent tools, Claude Code, Codex, opencode, herdr, and cswap, are not host requirements. A host carries whichever of them its user chose. The tooling therefore keeps current only the ones already installed, and installs one only when it is named. An upgrade that installed every tool would put an agent on a host where nobody asked for one. That is a larger change than an upgrade is allowed to make. A development stand-up, `bootstrap.sh --dev` or `bootstrap.ps1 -Dev`, names `claude`, `herdr`, and `cswap`, the tools a development machine is used with. Each then stays current through the same upgrade as any other installed tool.

Each tool lives in its user's home and carries its own updater, so the updater runs as that user, never as root. For the same reason it drives each tool's own update command rather than replacing it. cswap on Windows is one exception, upgraded through the `uv tool upgrade` its own updater only prints there. This is because that updater cannot replace a launcher that is running. `uv` cannot replace it either, so the upgrade skips cswap while one runs and says what to close. A tool a package manager owns never gets its own updater, which would fight the manager for the same files. The upgrade runs that manager's own upgrade for that one package. On Windows npm installs the latest tag, allowing that one package's install scripts, which npm 12 otherwise skips. Homebrew upgrades the formula or cask, mise upgrades the tool, and scoop updates the app. No tool's managed copy comes from bun, so it is never run, and on Linux npm is not run either. A tool npm or bun owns there is reported with a note to upgrade it by hand. winget and apt are upgraded by the package upgrade steps, and snapd refreshes a snap itself. Nix is declarative and choco needs an elevated shell. Each is reported with its command and nothing is run, and so is a Windows npm directory this user cannot write. Nothing here elevates. A tool can instead record one managed copy, and claude, codex, and opencode each do. Each ships from several sources, and opencode 2 replaced opencode 1's npm package. claude and codex keep the copy their own installer writes. On Linux that is `~/.local/bin/claude`, and `codex` in `CODEX_INSTALL_DIR` or else `~/.local/bin`. On Windows it is `~\.local\bin`, and `CODEX_INSTALL_DIR` or else `%LOCALAPPDATA%\Programs\OpenAI\Codex\bin`. Each is upgraded by its own updater. opencode keeps `~/.opencode/bin/opencode` from its own installer on Linux, upgraded by running that installer again. On Windows, where its installer cannot run, it is the npm package `@opencode/cli`, upgraded through npm. A copy from any other source found first on PATH is reported, an npm or Homebrew one among them. The report says how to remove it and then the install, even where no managed copy exists. The fix is left to a person, since it is a one-off, and such a copy is never upgraded or removed here. The upgrade and the install leave the tool alone while such a copy is first on PATH. They act on the managed copy once none is. Claude Code's native installer is the one supported source, because its copy updates itself. So another `claude` copy on PATH behind it is reported too. The report names the copy this run's PATH reaches, and how to remove the other. It gives a command where one removes only that copy. On Windows that command is `winget uninstall --id Anthropic.ClaudeCode --exact` for a winget copy. Under WSL, the Linux script passes over every PATH entry on a Windows drive, under `/mnt` or wherever the `[automount]` root in `wsl.conf` puts it. So a Windows copy is never managed, upgraded, or removed there. Where a Windows copy comes first on PATH and a Linux copy is installed, the script says so. Putting the Linux folder ahead of the Windows ones fixes it. A copy behind the native one is left in place, and the upgrade and the install carry on. A run without `~/.local/bin` on PATH, such as a `runuser` or systemd run, can see another copy first, and then skips the native one. On Windows, npm must report its prefix to tell its copies apart. Where it cannot, only an npm copy whose shim names `opencode-ai` is told from the managed opencode package. herdr's agent integrations are reinstalled after an upgrade wherever herdr reports one outdated. A herdr server already running keeps its panes on the previous binary until restarted, since stopping it would end every agent inside it. The report therefore marks that restart as pending rather than taking it.

Claude Code carries a fleet floor, 2.1.281, which each agent installer records. The fleet's rules reach it through `AGENTS.md`, which Claude Code 2.1.277 and later reads natively. Before 2.1.281, though, a session on Amazon Bedrock or with telemetry disabled still reads `CLAUDE.md` alone. The fleet carries no `CLAUDE.md` pointer file, so such a session loads no `AGENTS.md` from a repository carrying no `CLAUDE.md`. It still loads the host-wide rules the safety kit renders into the user `CLAUDE.md`. An `AGENTS.md` read directly still differs from one a `CLAUDE.md` imports, at any version. An `InstructionsLoaded` hook does not fire for it. An `@path` import in it of a file outside the working directory loads only where external imports were already approved for the project. No prompt asks for that approval. And with `CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD` set, a directory added with `--add-dir` loads its `CLAUDE.md` but not its `AGENTS.md`. The report notes a copy below the floor and says whether the upgrade fixes it. The upgrade and the install fail that tool where the updater, package manager, or installer they run exits cleanly and still leaves it below. A tool recording no floor is never checked against one.

[`host-setup/linux/install-agents.sh`][install-agents] and [`host-setup/windows/install-agents.ps1`][install-agents-windows] implement this. `bootstrap.sh --upgrade` and `bootstrap.ps1 -Upgrade` run the upgrade after the packages, and `--agents`/`-Agents` installs the named tools. A scheduled run reaches the same script as the user who owns the tools.

## Agent Host-Safety

Host-level safety guards are required where an agent runs with the maintainer's `gh` credentials, and where it runs unattended on the maintainer's machine. Each provider's implementation stays in its own subsection.

The requirements every agent's kit is built and audited against, agent-agnostic, are in
[`host-setup/agent-safety/README.md`][agent-safety], the spec. Each agent's own implementation
detail lives one level down, following the same contract-vs-implementation split this file uses
for [`host-setup/`][host-setup-dir]'s own per-platform subdirectories. This file states the
requirement. The per-agent `README.md` owns the how-to.

### Claude Code Host Safety

The Claude Code safety kit is the first agent-specific control to deploy on a new system, and the
only one implemented today. Install, verify, scope limits, and the cross-owner write grant
mechanism are all in [`host-setup/agent-safety/claude/README.md`][agent-safety-claude]. This is a
**host** control, not a repo one. The carried `GOVERNANCE.md` rules reach fleet repos only. The
hook and the `CLAUDE.md` it renders cover every session on the machine, including ad-hoc work in
no project at all. That is where the incident behind the kit happened.

### Codex Host Safety

No equivalent host-safety hook ships yet for Codex. Keep Codex's sandbox and execution policies
enabled meanwhile. [`host-setup/agent-safety/codex/README.md`][agent-safety-codex] states the gap
and what implementing against the spec would look like. [Issue #781][issue-781] tracks it.

### opencode Host Safety

No equivalent host-safety hook ships yet for opencode. Keep opencode's own permission model enabled
meanwhile. [`host-setup/agent-safety/opencode/README.md`][agent-safety-opencode] states the gap and
what implementing against the spec would look like. [Issue #781][issue-781] tracks it.

## Agent Worktree Access

Fleet tasks create registered worktrees beside the primary checkout, under the host's standard worktree directory. That path is host-specific, and permission configuration is agent-specific. Configure each agent on every host rather than carrying one repository setting that assumes a username or home directory.

The shared requirement is access to the same worktree parent. Each agent's configuration stays in its own subsection below.

### Codex Worktree Access

Codex reads its user configuration from `~/.codex/config.toml`, including sessions started by the VS Code extension. Keep the workspace sandbox and add the absolute worktree parent as an extra writable root:

```toml
sandbox_mode = "workspace-write"

[sandbox_workspace_write]
writable_roots = ["/absolute/path/to/repos/worktrees"]
```

Use the real host path. A Linux, macOS, or WSL host using the fleet layout normally resolves it to `/home/<user>/repos/worktrees` or `/Users/<user>/repos/worktrees`. Native Windows uses a form such as `C:/Users/<user>/repos/worktrees`. Use forward slashes in the TOML value. Reload the VS Code window or restart the Codex session after changing the file, since a running session keeps the permissions it started with.

Validate the file before relying on it:

```shell
codex --strict-config --version
```

This setting grants filesystem writes only under the worktree parent. It does not grant Docker socket access or authorize a third-party container to read a checkout. Codex treats those as separate approval boundaries, per [the official configuration reference][codex-config]. Do not replace this setting with `danger-full-access`, and do not add an unconstrained `docker run` execution rule.

### Claude Code Worktree Access

Claude Code does not read Codex's `config.toml`. Keep its permission mode in Claude Code's user-level configuration.

**The one-time approval prompt on `EnterWorktree` into the fleet's worktree parent is expected, and not eliminable through permission rules.** Claude Code's own `EnterWorktree` tool defaults to `.claude/worktrees/<name>/` under the repository root. Entering a path outside that directory (the fleet's own `~/repos/worktrees/<Repo>-<task-slug>` convention always is) asks for approval first. This is because the move relocates the session's working directory, write access, and project configuration. Neither an `EnterWorktree(...)` permission rule nor "don't ask again" suppresses this specific prompt. Only bypassPermissions mode does, whether set as a standing default or as a one-time session override. The standing default is the nested `defaultMode` key under `permissions` in `settings.json`, set to `"bypassPermissions"`. The one-time override is `--permission-mode bypassPermissions`, or its `--dangerously-skip-permissions` alias. None of these is recommended as a standing setting. Stop trying to permission this prompt away. It fires once per worktree entered, by design.

Separately, ordinary `Bash(...)` rules do stop the *follow-up* command prompts once inside the worktree, as long as the pattern matches what actually runs there. A command executed after Claude has moved into the worktree (via `cd`, or via `EnterWorktree` itself) runs with no `-C`/prefix naming the worktree. A rule scoped to `Bash(git -C <worktree-parent>:*)` therefore does not match it. Match the bare command instead:

```json
{
  "permissions": {
    "allow": [
      "Bash(git worktree add:*)",
      "Bash(git worktree list:*)",
      "Bash(git add:*)",
      "Bash(git commit:*)",
      "Bash(git push:*)"
    ],
    "additionalDirectories": [
      "/absolute/path/to/repos/worktrees"
    ]
  }
}
```

`additionalDirectories` grants filesystem read/write scope under that path. It does not itself suppress a Bash or `EnterWorktree` confirmation, so it is necessary alongside the rules above, not a substitute for them.

**These `:*` rules are a confirmation-prompt convenience, not a safety boundary, and admit destructive variants of the same commands** (`git add -A`, `git commit -a`, `git worktree add --force`). Claude Code's permission layer decides whether a prompt appears before a command runs. It does not decide whether the command itself is safe. That is `git-commit-conventions`' "stage by explicit path, never `git add -A`" prose discipline for staging, and `gh-write-guard.py`'s own rule 6 for a mutation aimed at the primary checkout specifically. Neither of these is replaced or narrowed by this permission block. A worktree the agent's own task owns is exactly where these ordinary forms are expected to run, so the trade is deliberate. The trade is broader, prompt-free convenience for routine work inside a task's own worktree, resting on the agent's documented discipline rather than a mechanical block. That is the same posture Claude Code's permission system takes everywhere else.

**Call `EnterWorktree` after `git worktree add`, not just `cd`.** The `repo-worktree` skill already documents this (`git worktree add`, then attach with `EnterWorktree` `path:`), and it is worth the one extra approval. Claude Code tracks a session as "isolated in a worktree" only once `EnterWorktree` (or the `--worktree` launch flag) has actually run. While a session is tracked that way, it gets a further, built-in enforcement layer with no configuration at all. That layer blocks a file edit that targets the main checkout. It also blocks a Bash/PowerShell/Monitor command whose working directory resolves to (or can't be verified to stay outside) the main checkout. It also blocks a git redirect into the main checkout (`git -C`, `--git-dir`, `GIT_DIR`/`GIT_WORK_TREE`, or a `cd` into the main checkout before running git). It blocks any command shape it can't verify stays inside the worktree at all. A `cd` alone, with no `EnterWorktree` call, gets none of this. The session's own bookkeeping never marked the session as isolated, so these checks never engage, and `host-setup/agent-safety/claude/gh-write-guard.py`'s own rule 6 is what remains. It covers a `-C` or an earlier `cd` redirect and a `sh -c`/`bash -c` wrapper. Unlike Claude Code's own layer, it deliberately does not cover a `checkout`/`switch` of an actual ref carrying no force flag, or a fast-forward-only `pull`. The documented base-clone cleanup step needs exactly those, though a `checkout` of something that is not a ref, such as `git checkout .`, is still denied. Rule 6 is also silently inert on a git old enough to lack `rev-parse --path-format`. Its own `claude/README.md` "Scope and Limits" states these precisely.

### opencode Worktree Access

opencode does not read Codex's `config.toml`. Keep its permission mode in opencode's user-level configuration. Its sessions must be allowed to create and edit the same host-specific worktree parent.

## Fleet Skills Install

The fleet's agent skills are hand-authored in the hub at `.agents/skills/` and installed per user by [`scripts/skills_install.py`][skills-install]. The install is an overlay copy into `~/.agents/skills/` for Codex and opencode. It is also a user-scope Claude Code plugin install where the `claude` CLI is present. Every run stamps the hub commit it installed from into `~/.agents/skills-install-stamp.json`. The copy keeps the revision it was taken from. The Claude Code plugin loads its registered directory in place and serves whatever it holds at read time. That directory is a hub checkout or, on a bootstrapped host, the tree the bootstrap keeps. `--report` answers each by name. It gives the commit the copy came from, judged against the promoted `main` as last fetched. That judgment can instead be against `--intended <rev>`, or on a bootstrapped host against the commit its loader resolved. It also gives the commit the registered directory is serving now, and its branch where it is a git checkout. It exits non-zero when the copy is not current, and the live channel following its registered directory is the design rather than a fault. An install leaves a registration from another existing directory where it is and prints the command that moves it. `--snapshot-only` refreshes the copy without touching the registration at all.

Install from a hub checkout, once per machine:

```shell
python3 scripts/skills_install.py            # or the scripts/skills_install.sh / .ps1 wrapper
python3 scripts/skills_install.py --snapshot-only   # the Codex/opencode copy alone
python3 scripts/skills_install.py --report   # read-only: what does each channel hold?
```

A bootstrapped host does not run this by hand. The `--host` mode of [`host-setup/bootstrap.sh`][bootstrap] and [`bootstrap.ps1`][bootstrap-ps1] ends with the agent setup. Its skills step is the same installer, driven from the fetched tree by `install-skills.sh` or `install-skills.ps1`. The `--skills` action runs that step on its own. `--agent-setup` runs it with the rest of the agent setup described below. Those runs keep their tree rather than removing it, since the Claude Code plugin loads it in place. The [`host-setup/`][host-setup-dir] README's "Where the Tree Lives" says where it sits. On such a host the live channel serves that kept tree, which has no git, rather than a hub checkout. `--report` reads it as `live.vcs: archive` with `branch: null`, which is not a detached checkout. `live.commit` is the commit the bootstrap fetched, and is null where the bootstrap could not resolve one.

The `claude` CLI is deliberately absent from the tool catalog in [`spec/host-tools.json`][host-tools]. A Codex-only machine is a complete machine, so the installer degrades where the CLI is missing. It still lands the overlay half, says so, and records the partial install in the stamp. Cataloging the CLI would instead fail every host that never wanted it.

**The refresh cadence**: re-run the installer from a hub checkout on a freshly fetched `main` when `--report` exits non-zero. Re-run it likewise after any promotion to `main` that touches `.agents/skills/`. A copy taken from `develop` reads not current by design, since the snapshot is judged against the promoted revision. `--intended HEAD` judges it against the checkout instead. Session entry runs no automatic check, by design: the trigger is suspicion. A rule that keeps needing to be restated in a session is the loudest form of it. That is the symptom the `check-this-repo` skill routes to this report. On a bootstrapped host with `live.vcs: archive`, the refresh is re-running `bootstrap.sh --agent-setup` or `bootstrap.ps1 -AgentSetup` instead. That refreshes the skills and everything else a host installs for its coding agents. Pass `--dir` or `-Dir` naming the parent of `live.checkout` where an earlier run kept the tree somewhere other than the default. Re-running the installer from any other directory leaves an existing registration where it is. The maintainer runs the refresh by hand, and an automated one stays out of scope until the fleet has evidence the manual cadence fails.

## Agent Setup

One action brings a host's coding agents fully current: `bootstrap.sh --agent-setup`, or `bootstrap.ps1 -AgentSetup` on Windows. It runs these steps in order:

1. Upgrade the coding-agent tools already installed, never adding one. A development stand-up then installs `claude`, `herdr`, and `cswap` where they are missing. It puts `~/.local/bin` on the run's `PATH` where the `claude` installer created it, so the skills step finds `claude`. A failed upgrade or install does not stop the steps after it. Once they finish, the setup names the tools as not current and exits non-zero.
2. Install the fleet skills, as "Fleet Skills Install" above describes.
3. Install the Claude Code safety kit where Claude Code is present. Its hooks, permission rules, and host-wide rules in the user `CLAUDE.md` then match the fetched tree. The kit's stamp records the commit the bootstrap resolved. A fetched tree has no git to name one.
4. Write the same host-wide rules to the global instruction file of each of Codex and opencode that is installed. An agent counts as installed when its CLI is on PATH or its configuration directory exists, since the Codex IDE extension reads that file too. Under WSL, a CLI on a Windows drive does not count, and a configuration directory in Linux still does. The output says when only the directory made it count. Only the top differs: the header comment, and a note that no hook guards that agent yet. The files are `${CODEX_HOME:-~/.codex}/AGENTS.md` and `${XDG_CONFIG_HOME:-~/.config}/opencode/AGENTS.md`. A prior file this step did not write is backed up first. So is one whose rules, below its header and note, were edited by hand since this step wrote it. Where Codex has an `AGENTS.override.md` that is not blank, Codex reads that instead. The status then reports the rules as SHADOWED and the setup warns, and neither touches the override.

`--agent-status` reports each step in the same order and changes nothing in the agent setup. Any bootstrap action on Windows first installs PowerShell 7 where it is missing. The status names every step that is not current. Codex and opencode get rules but no hooks yet, so their sessions are guarded by the rules alone. [`host-setup/agent-safety/README.md`][agent-safety] "Per-Agent Status" states the gap. Restart agent sessions after a setup, since a running session keeps the hooks and rules it started with. The fleet `update-host` skill runs this setup and its status from any session.

## Verify Host Setup

```shell
python3 scripts/host_gate.py           # presence and version floors, from spec/host-tools.json
python3 scripts/skills_install.py --report   # the skills snapshot is current
git config --global --list | grep -E "user\.|signing|gpg\."
# One physical line, not backslash-joined, so the whole probe copy-pastes cleanly into a shell.
d=$(mktemp -d "${TMPDIR:-/tmp}/sign-check.XXXXXX") && ( trap 'rm -rf "$d"' 0; email=$(git config --global --get user.email) && git init -q "$d" && git -C "$d" commit --allow-empty -q -m check && out=$(git -C "$d" log -1 --format='sig=%G? author=%an <%ae> committer=%cn <%ce>') && echo "$out" && ae=$(git -C "$d" log -1 --format='%ae') && ce=$(git -C "$d" log -1 --format='%ce') && case "$out" in sig=G\ *|sig=U\ *) true ;; *) false ;; esac && case "$email" in *@users.noreply.github.com) true ;; *) false ;; esac && [ "$ae" = "$email" ] && [ "$ce" = "$email" ] )
gh auth status
```

`sig` must read `G` (good signature) or `U` (good signature, unrecognized signer). For GPG, `U` is a valid signature from a key whose trust level is merely undefined, common right after generating a new key. For SSH, it's a valid signature from a key not found in the local `allowed_signers` file. That status doesn't affect whether GitHub itself verifies the commit, only local `git verify-commit` output. Both the `author` and `committer` email must be an actual noreply address, and both must match `user.email` from the config line above. The snippet itself enforces both. `ssh-add -L` (or a `gpg --list-secret-keys` equivalent) is not a substitute: it only proves an agent holds a key. A host that signs straight from a key file with no agent running passes this scratch commit while failing that probe. Both claims are per [GOVERNANCE.md "Git and Commit Rules"][governance-git-and-commit-rules]. If signing fails locally, the devcontainer will fail too, so fix here first.

The gate replaced a line that ran `--version` on each tool and read only whether it answered. That form reported a host carrying the broken `gh` as fully set up, which is the failure it exists to stop. It exits non-zero on a missing required tool or one below its floor. A below-floor finding prints the defect behind the floor rather than the number alone. The finding also names where to install from and prints the command that installs or upgrades the tool on the current platform. That failure therefore carries its own fix. A missing tool prints the one-line fact, and [`host-setup/`][host-setup-dir] is its remedy.

**This block is POSIX, and on native Windows one line needs translating.** Run the POSIX form from WSL2 or Git Bash per the shell note, or use the PowerShell form below. Git Bash inherits the Windows `PATH`, so `python3` reaches the same interpreter there that it does in PowerShell. That is the point of [`install-tools.ps1`][install-tools-windows] supplying that name in the first place.

```powershell
python3 scripts/host_gate.py                 # presence and version floors, from spec/host-tools.json
python3 scripts/skills_install.py --report   # the skills snapshot is current
git config --global --list | Select-String "user\.|signing|gpg\."
$d = Join-Path $env:TEMP ([guid]::NewGuid())
try {
  $email = git config --global --get user.email
  git init -q "$d" `
    && git -C "$d" commit --allow-empty -q -m check
  $out = git -C "$d" log -1 --format='sig=%G? author=%an <%ae> committer=%cn <%ce>'
  $out
  $ae = git -C "$d" log -1 --format='%ae'
  $ce = git -C "$d" log -1 --format='%ce'
  if ($out -notmatch '^sig=[GU] ' -or $email -notmatch '@users\.noreply\.github\.com$' `
      -or $ae -ne $email -or $ce -ne $email) {
    throw "signing/identity check failed: $out"
  }
} finally {
  if (Test-Path "$d") { Remove-Item -Recurse -Force "$d" }
}
gh auth status
```

Verified on Windows 11 Pro 10.0.26200 with PowerShell 7.6.4, where `python3 scripts/host_gate.py` exits 0 over eight declared tools. It was supplied under [#483][issue-483], which had deferred it until somebody had executed it on a Windows host. One line differs from the POSIX block, the filter, because `grep` has no Windows peer and `Select-String` is the one that ships.

**The gate probes `py -3` before `python3`, which is the one place that name survives.** Which interpreter *runs* `host_gate.py` does not decide what it measures, because the gate reads its answer from its own probes rather than from itself. What those probes must avoid is grading something other than the host. A bare `python3` is reached through `PATH`. There an activated virtual environment or a foreign interpreter from MSYS2, Cygwin or Scoop answers ahead of the managed one. `py` is the launcher, reaches a registered system interpreter whatever is active, and exists on no other platform. It therefore answers first on Windows and not at all on Linux or macOS, which leaves the `python3` probe to answer for those. The prescription is therefore narrow and internal: `py -3` is the gate's first probe, and `python3` is the name everything else uses. Every probe runs in the `--repo` tree, so a version-manager shim answers for that tree's pin file.

**What the host can do once this passes**, which is the point of the contract above:

| Now possible | Because |
| --- | --- |
| Stand up a new repo through [`STANDUP.md`][standup] | step 0 verifies identity and signing, and its window closes at the first commit |
| Run the four linters locally, matching CI | `docker` runs each as the same pinned image CI uses |
| Run the repo's own gates and tests | Python 3 and `uv` cover `scripts/`, `spec/`, and `tests/`, with `uv` installing `tests/requirements.txt` for the tests |
| Drive the PR and Copilot review loop | `gh` and an authenticated session |
| Let an agent work with the `gh` credentials live | the host-safety kit is installed |
| Have the fleet skills surface in every agent session | the skills snapshot is current per `skills_install.py --report` |

A host that fails any row is not ready for the procedure that row names. The fix belongs on the host rather than in a repo.

## Next Steps

- [Devcontainer setup][devcontainer]: open the repo in the per-language .NET or Python devcontainer.
- [SSH commit signing][ssh-signing]: per-OS setup details, verification, and troubleshooting.

<!-- Repo -->

[agent-safety]: ../host-setup/agent-safety/README.md
[agent-safety-claude]: ../host-setup/agent-safety/claude/README.md
[agent-safety-codex]: ../host-setup/agent-safety/codex/README.md
[agent-safety-opencode]: ../host-setup/agent-safety/opencode/README.md
[audit]: ../AUDIT.md
[bootstrap]: ../host-setup/bootstrap.sh
[bootstrap-ps1]: ../host-setup/bootstrap.ps1
[devcontainer]: ./devcontainer.md
[devcontainer-troubleshooting]: ./devcontainer.md#troubleshooting
[files]: ../spec/files.json
[governance-git-and-commit-rules]: ../GOVERNANCE.md#git-and-commit-rules
[governance-platforms]: ../GOVERNANCE.md#supported-development-platforms
[host-gate]: ../scripts/host_gate.py
[host-setup-dir]: ../host-setup/
[host-setup-linux-readme]: ../host-setup/linux/README.md
[host-setup-windows]: ../host-setup/windows/
[host-setup-windows-readme]: ../host-setup/windows/README.md
[host-tools]: ../spec/host-tools.json
[install-agents]: ../host-setup/linux/install-agents.sh
[install-agents-windows]: ../host-setup/windows/install-agents.ps1
[install-tools-windows]: ../host-setup/windows/install-tools.ps1
[issue-483]: https://github.com/ptr727/ProjectTemplate/issues/483
[issue-781]: https://github.com/ptr727/ProjectTemplate/issues/781
[operations]: ../OPERATIONS.md
[scripts-dir]: ../scripts/
[secrets-sync]: ../scripts/secrets_sync.py
[setup-github-linux]: ../host-setup/linux/setup-github.sh
[setup-github-windows]: ../host-setup/windows/setup-github.ps1
[skills-install]: ../scripts/skills_install.py
[spec-dir]: ../spec/
[ssh-signing]: ./ssh-signing.md
[standup]: ../STANDUP.md

<!-- External -->

[codex-config]: https://developers.openai.com/codex/config-reference/
[cli-install-link]: https://github.com/cli/cli/blob/trunk/docs/install_linux.md
[cli-link]: https://cli.github.com/
[docker-install-link]: https://docs.docker.com/engine/install/
[git-restore-mtime-action-link]: https://github.com/chetan/git-restore-mtime-action
[git-tools-link]: https://github.com/MestreLion/git-tools
[keys-link]: https://github.com/settings/keys
[op-install-link]: https://developer.1password.com/docs/cli/get-started/
