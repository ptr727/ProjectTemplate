#!/bin/bash

# Keeps the coding-agent tools a user installed current, and installs one only when it is named.
# These tools live in the user's own home and each carries its own updater, so this script runs as that user, never as root.
# For the same reason it drives each tool's updater rather than replacing it.
# An upgrade touches only a tool already present, so a host where nobody installed codex never gets codex from a nightly run.
#
# A tool installed through a package manager is never given its own updater, which would fight the manager for the same files.
# An upgrade runs that manager's own upgrade for that one package instead: Homebrew and mise.
# Nix is declarative, apt is upgraded by upgrade-host.sh, and snapd refreshes a snap, so each is reported and nothing is run.
# Nothing here elevates, so an npm prefix this user cannot write to is reported with its removal command and left.
# The package name is a per-tool record in this file (npm_package), because a manager's files do not always carry it.
# An npm or bun package must own the tool's files, so a fork providing the same command is reported and not removed.
# A herdr upgraded by a manager gets the same integration and restart step the self-updater path runs.
# A mise shim is followed through mise which to the file it stands for.
# A Node runtime is never upgraded for an agent inside it, since the new Node would not hold the agent.
# A tool recording a managed copy is managed through that copy, and another copy ahead of it is reported for a fix by hand.
# A claude copy behind the managed one is reported the same way, and stops nothing.
# The Homebrew name is read from where brew put the files, and the mise key from mise's own listing.
# The npm on PATH must confirm it owns the files it removes, by their sitting under the global root it reports.
# Every step is idempotent, and a tool that fails is reported while the rest still run.

set -Eeuo pipefail

# The managed agent tools, in no particular order, since none depends on another.
readonly TOOLS=(claude codex opencode herdr cswap)

# Seconds one updater or installer may run before it is treated as hung.
# The limit is long enough for a slow download and short enough that a nightly run ends.
readonly STEP_TIMEOUT=900

MODE="report"
DRY_RUN=false
JSON_OUTPUT=false
ASSUME_YES=false
INSTALL_ALL=false
SELECTED=()
REQUESTED=()

NOTES=()
NOTE_TEXTS=()
FAILED=()
CHANGED=()
# The version record_change last read, so the floor check judges the reading the change list shows.
NOW_VERSION=""

USAGE_REFUSED=false

TMP_DIR=$(mktemp -d)
readonly TMP_DIR

# Exit status 64 is reserved for a refused argument, per CODESTYLE.md "Command-Line Arguments".
# Under set -e a failed command's own status becomes the script's, so a 64 that die_usage did not exit leaves as 1.
# shellcheck disable=SC2317,SC2329  # The EXIT trap runs it.
on_exit() {
    local status=$?
    rm -rf "$TMP_DIR"
    if [[ $status -eq 64 && $USAGE_REFUSED == false ]]; then
        exit 1
    fi
}

# An interrupt names the signal and re-raises it, per CODESTYLE.md "Interrupts in Shell".
# shellcheck disable=SC2317,SC2329  # The INT and TERM traps run it.
interrupted() {
    printf 'install-agents.sh: interrupted by SIG%s.\n' "$1" >&2
    trap - "$1"
    kill -s "$1" "$$"
}
trap on_exit EXIT
trap 'interrupted INT; exit 130' INT
trap 'interrupted TERM; exit 143' TERM

# --- Output ---

log() { printf '%s\n' "$*"; }
info() { printf '  %s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }
die() {
    printf 'ERROR: %s\n' "$*" >&2
    exit 1
}

# A refused argument exits 64, EX_USAGE from sysexits.h, so a caller can tell it from a run that started and failed.
die_usage() {
    printf 'ERROR: %s\n' "$*" >&2
    USAGE_REFUSED=true
    exit 64
}

note() {
    NOTES+=("$1: $2")
    NOTE_TEXTS+=("$2")
}

hide_home() {
    local path="$1"
    if [[ -n ${HOME:-} && ($path == "$HOME" || $path == "$HOME/"*) ]]; then
        printf '~%s' "${path#"$HOME"}"
    else
        printf '%s' "$path"
    fi
}

json_string() (
    export LC_ALL=C
    local s="$1" out="" i n b c cp need min j hi lo
    if [[ $s != *[!\ -~]* && $s != *[\"\\]* ]]; then
        printf '"%s"' "$s"
        return 0
    fi
    n=${#s}
    for ((i = 0; i < n; i++)); do
        printf -v b '%d' "'${s:i:1}"
        b=$((b & 0xff))
        if ((b == 34 || b == 92)); then
            out+="\\${s:i:1}"
        elif ((b < 32)); then
            printf -v c '\\u%04x' "$b"
            out+=$c
        elif ((b < 128)); then
            out+=${s:i:1}
        else
            if ((b >= 0xc2 && b <= 0xdf)); then
                need=1 cp=$((b & 0x1f)) min=0x80
            elif ((b >= 0xe0 && b <= 0xef)); then
                need=2 cp=$((b & 0x0f)) min=0x800
            elif ((b >= 0xf0 && b <= 0xf4)); then
                need=3 cp=$((b & 0x07)) min=0x10000
            else
                continue
            fi
            for ((j = 1; j <= need; j++)); do
                ((i + j < n)) || break
                printf -v c '%d' "'${s:i+j:1}"
                c=$((c & 0xff))
                ((c >= 0x80 && c <= 0xbf)) || break
                cp=$(((cp << 6) | (c & 0x3f)))
            done
            if ((j <= need || cp < min || cp > 0x10ffff || (cp >= 0xd800 && cp <= 0xdfff))); then
                continue
            fi
            i=$((i + need))
            if ((cp < 0x10000)); then
                printf -v c '\\u%04x' "$cp"
            else
                cp=$((cp - 0x10000))
                hi=$((0xd800 + (cp >> 10)))
                lo=$((0xdc00 + (cp & 0x3ff)))
                printf -v c '\\u%04x\\u%04x' "$hi" "$lo"
            fi
            out+=$c
        fi
    done
    printf '"%s"' "$out"
)

json_value() {
    if [[ -n $1 ]]; then
        json_string "$1"
    else
        printf 'null'
    fi
}

json_notes() {
    local i sep=""
    printf '['
    for ((i = $1; i < $2; i++)); do
        printf '%s' "$sep"
        json_string "${NOTE_TEXTS[i]}"
        sep=", "
    done
    printf ']'
}

usage() {
    cat <<'EOF'
Usage: install-agents.sh [options] [tool ...]

Keeps the coding-agent tools this user installed current, through each tool's own updater, and
installs a tool only when it is named. Runs as the user who owns the tools, never as root.

Actions, name one, default --report:
  -r, --report      Report each tool, where it lives, and what manages it, change nothing
  -u, --upgrade     Upgrade each tool already installed, and install nothing
  -i, --install     Install the named tools that are missing, leave an installed one alone
  -l, --list        List the managed tools and where each installs from
  -h, --help        Show this help

Options:
  -a, --all         With --install, name every managed tool
  -j, --json        Write the report as JSON rather than a table, for a program to read
  -n, --dry-run     Print the commands instead of running them
  -y, --yes         Do not prompt before changing anything

With no tool named, --report and --upgrade select every managed tool, while --install selects
none, so an install always names what it installs, or says --all.

A tool reads as "self" when no package manager owns it, so this script runs the tool's own
updater, or for the managed opencode its installer, and as the name of a package manager when one owns it. --upgrade then runs that
manager's upgrade for that one package: Homebrew upgrades the formula or cask, and mise upgrades
the tool. npm and bun are not run, since no tool's managed copy comes from them. apt is upgraded
by upgrade-host.sh, snapd refreshes a snap itself, and Nix is declarative, so none is run. Nothing here ever uses sudo. herdr's agent integrations are reinstalled after an upgrade wherever herdr reports
one outdated, and a herdr server still running the previous binary is left running and reported
as needing a restart, since stopping it would end every pane inside it.

claude, codex, and opencode each have a managed copy from their own installer, since each ships from
several sources: ~/.local/bin/claude, codex in CODEX_INSTALL_DIR or else ~/.local/bin, and
~/.opencode/bin/opencode. Running the tool's updater, or for opencode its installer again, is how
--upgrade keeps it current. A copy from any other source that PATH reaches first, an npm package or
a Homebrew formula among them, is reported with how to remove it and then --install, and
is never removed here, nor upgraded, even where no managed copy exists. --upgrade and --install
leave the tool alone while one is first on PATH, and act on the managed copy once none is. A claude
copy behind the managed one is reported too, with the copy this run's PATH reaches and how to remove
the other, and it stops nothing.

Under WSL the script passes over every PATH entry on a Windows drive, under /mnt or wherever the
[automount] root in wsl.conf puts it, so a Windows copy is never managed, upgraded, or removed here.
Where a Linux copy is installed and a Windows one comes first on PATH, the script says so, and that
putting the Linux folder ahead of the Windows ones on PATH fixes it.

claude carries a fleet floor, recorded once in this script. --report notes a copy below it, and --upgrade or --install
fails that tool where the updater, package manager, or installer it runs leaves it below.

--json writes one object: "schema" (1), "platform" ("linux"), "tools", one entry per tool with
"tool", "installed", "path", "manager", "status" ("present" or "absent"), "restart_pending" (true,
false, or null where the tool cannot say) and that tool's own "notes", and a top-level "notes".

It exits 0 on success, 3 where a tool failed or was refused while the others still ran, 64 where an
argument was refused, so nothing was changed, and 1 where the run itself refused or stopped. No
other failure exits 64.

Examples:
  install-agents.sh                        Report on every tool
  install-agents.sh --upgrade --yes        Upgrade every tool already installed, no prompt
  install-agents.sh --upgrade herdr        Upgrade herdr, if it is installed
  install-agents.sh --install herdr cswap  Install two tools
  install-agents.sh --install --all        Install every tool that is missing
EOF
}

# --- Execution ---

# Run a command, or print it under --dry-run.
# A read used to decide what to do runs either way, and only a command that changes something goes through here.
# Standard input is closed and the time bounded, so an updater that stops to ask a question fails rather than hanging a nightly run.
run() {
    if [[ $DRY_RUN == true ]]; then
        printf '  [dry run] %s\n' "$*"
        return 0
    fi
    timeout "$STEP_TIMEOUT" "$@" </dev/null
}

confirm() {
    [[ $ASSUME_YES == true || $DRY_RUN == true ]] && return 0
    [[ -t 0 ]] || die "Not a terminal and --yes was not given, refusing to change anything unattended"
    local reply
    read -r -p "$1 [y/N] " reply
    [[ $reply == [yY] || $reply == [yY][eE][sS] ]]
}

# Fetches an installer to a file and runs it from there rather than piping it into a shell.
# A truncated download then fails before it runs rather than part way through.
run_installer() {
    local url="$1" shell="$2" file
    file="$TMP_DIR/$(basename "$url").installer"
    if [[ $DRY_RUN == true ]]; then
        printf '  [dry run] curl -fsSL %s -o %s && %s %s\n' "$url" "$file" "$shell" "$file"
        return 0
    fi
    command -v curl >/dev/null || {
        warn "curl is not installed, so $url cannot be fetched"
        return 1
    }
    # The exit status of curl can be 0 with no download when the server's Retry-After is past the limit, so the HTTP status decides.
    local code
    code=$(curl -fsSL --proto '=https' --tlsv1.2 --retry 6 --retry-max-time 60 --connect-timeout 15 --speed-limit 1 --speed-time 30 --max-time "$STEP_TIMEOUT" -w '%{http_code}' "$url" -o "$file") || return 1
    [[ $code == 2?? ]] || return 1
    timeout "$STEP_TIMEOUT" "$shell" "$file" </dev/null
}

# A nightly run reaches this through runuser or a systemd unit, whose PATH carries none of the per-user directories these installers write to.
# Each is appended rather than prepended, so a caller whose PATH already orders them keeps its own order.
extend_path() {
    local dir
    for dir in "$HOME/.local/bin" "$HOME/.opencode/bin"; do
        [[ -d $dir && ":$PATH:" != *":$dir:"* ]] && PATH="$PATH:$dir"
    done
    export PATH
}

# --- Detection ---

tool_function() {
    printf '%s_%s' "$1" "$2"
}

tool_path() {
    command -v "$1" 2>/dev/null || true
}

# The first dotted version in the tool's own banner, since each prints it with different words around it.
tool_version() {
    local path="$1" out
    out=$(timeout 30 "$path" --version 2>/dev/null </dev/null) || true
    [[ $out =~ ([0-9]+\.[0-9]+\.[0-9]+[0-9A-Za-z.+-]*) ]] && printf '%s' "${BASH_REMATCH[1]}"
    return 0
}

tool_minimum() {
    local fn
    fn=$(tool_function "$1" minimum)
    declare -F "$fn" >/dev/null || return 0
    "$fn"
}

# Mirrors install-tools.ps1's Compare-HostVersion, so the two installers read a version alike.
# Parts split on a dot, underscore, or hyphen, stop at the first non-number, and the shorter pads with zeros.
version_parts() {
    local -a parts
    local part
    IFS='._-' read -r -a parts <<<"$1"
    for part in "${parts[@]}"; do
        [[ $part =~ ^[0-9]+$ ]] || break
        printf '%s\n' "$((10#$part))"
    done
}

version_below() {
    local -a have want
    local i n
    mapfile -t have < <(version_parts "$1")
    mapfile -t want < <(version_parts "$2")
    n=$((${#have[@]} > ${#want[@]} ? ${#have[@]} : ${#want[@]}))
    for ((i = 0; i < n; i++)); do
        ((${have[i]:-0} < ${want[i]:-0})) && return 0
        ((${have[i]:-0} > ${want[i]:-0})) && return 1
    done
    return 1
}

floor_note() {
    local tool="$1" installed="$2" upgrades="$3" minimum
    minimum=$(tool_minimum "$tool")
    [[ -n $minimum ]] || return 0
    if [[ -z $installed ]]; then
        note "$tool" "its version could not be read, so it is not known to meet the fleet floor $minimum"
    elif version_below "$installed" "$minimum"; then
        if [[ $upgrades == true ]]; then
            note "$tool" "at $installed, below the fleet floor $minimum, --upgrade updates it"
        else
            note "$tool" "at $installed, below the fleet floor $minimum, which --upgrade does not fix here, per the note above"
        fi
    fi
}

# An updater, package manager, or installer that exits cleanly and leaves the tool below its floor has not done what the run needed.
# So the run fails.
# A version unreadable afterwards is warned about rather than failed, as an unreadable one is everywhere else here.
check_floor() {
    local tool="$1" now="$2" minimum
    [[ $DRY_RUN == false ]] || return 0
    minimum=$(tool_minimum "$tool")
    [[ -n $minimum ]] || return 0
    if [[ -z $now ]]; then
        warn "$tool: its version could not be read after the run, so it is not known to meet the fleet floor $minimum"
    elif version_below "$now" "$minimum"; then
        warn "$tool: at $now after the run, still below the fleet floor $minimum"
        FAILED+=("$tool")
    fi
    return 0
}

# The npm registry name of a tool, which the removal of a stray npm or bun copy names, or nothing where none is recorded.
# These are the names each tool's own documentation gives, and herdr and cswap are not published there.
npm_package() {
    case "$1" in
    claude) printf '@anthropic-ai/claude-code' ;;
    codex) printf '@openai/codex' ;;
    opencode) printf '@opencode/cli' ;;
    esac
}

# Every npm registry name a tool has shipped under, current first, one per line.
# A copy under an earlier name is still that tool's, so its removal is named by that name, as opencode 1's opencode-ai is.
npm_packages() {
    npm_package "$1"
    printf '\n'
    case "$1" in
    opencode) printf 'opencode-ai\n' ;;
    esac
}

# The global root of the npm on PATH, real-pathed, and empty where npm cannot say.
# Every caller runs this inside $(...), so nothing it set would outlive the call, and it caches nothing.
npm_root() {
    local root=""
    if command -v npm >/dev/null; then
        root=$(timeout 30 npm root -g 2>/dev/null </dev/null) || root=""
        [[ -z $root ]] || root=$(readlink -f -- "$root" 2>/dev/null) || root=""
    fi
    printf '%s' "$root"
}

# What owns the installed copy, read from where the command resolves to rather than from how it was meant to be installed.
# The real path of a tool, with a mise shim followed to the file it stands for.
# The shims of mise are symlinks to the mise executable, so a tool whose real path is named mise is asked of mise itself.
# Returns 1 and prints nothing where mise cannot say, so a shim is never read as the manager that holds mise.
tool_real_path() {
    local path="$1" tool real out
    tool="${path##*/}"
    real=$(readlink -f -- "$path" 2>/dev/null) || real="$path"
    if [[ ${real##*/} == "mise" && $tool != "mise" ]]; then
        out=$(timeout 30 mise which "$tool" 2>/dev/null </dev/null) || return 1
        [[ -n $out ]] || return 1
        real=$(readlink -f -- "$out" 2>/dev/null) || real="$out"
    fi
    printf '%s' "$real"
}

# The snap a command runs, read from the last link under a snap/bin directory on the way to snapd's own binary.
# It is read before the links are resolved, since every snap's command ends at that one binary, which snapd's package owns.
snap_name() {
    local hop="$1" target name="" i
    for ((i = 0; i < 20; i++)); do
        [[ $hop != */snap/bin/* ]] || name="${hop##*/}"
        [[ -L $hop ]] || break
        target=$(readlink -- "$hop") || break
        [[ $target == /* ]] || target="${hop%/*}/$target"
        hop="$target"
    done
    [[ -n $name ]] || return 1
    printf '%s' "${name%%.*}"
}

tool_manager() {
    local path="$1" real
    if snap_name "$path" >/dev/null; then
        printf 'snap'
        return 0
    fi
    # A mise shim that mise cannot resolve is still mise's, and its plan reports that nothing runs.
    real=$(tool_real_path "$path") || {
        printf 'mise'
        return 0
    }
    # The npm on PATH is asked first, since an ordinary npm global can sit under another manager's node or bun directory.
    # Upgrading that node would leave the tool behind, so what npm holds is npm's whatever else the path looks like.
    local root
    root=$(npm_root)
    if [[ -n $root && $real == "$root"/* ]]; then
        printf 'npm'
        return 0
    fi
    tool_manager_by_path "$real"
}

# Bun's global package directory, real-pathed where it exists, so one expression serves classification and the plan.
# BUN_INSTALL and BUN_INSTALL_GLOBAL_DIR are honored, and the install.globalDir in bunfig.toml is not read.
bun_global_dir() {
    local dir="${BUN_INSTALL_GLOBAL_DIR:-${BUN_INSTALL:-$HOME/.bun}/install/global}" real
    real=$(readlink -f -- "$dir" 2>/dev/null) || real="$dir"
    printf '%s' "$real"
}

# The manager a path suggests once npm has declined it.
tool_manager_by_path() {
    local real="$1" bun_global
    # A relocated bun carries no .bun segment, so bun's own variables name its global directory.
    bun_global=$(bun_global_dir)
    if [[ -n $bun_global && $real == "$bun_global"/* ]]; then
        printf 'bun'
        return 0
    fi
    # MISE_DATA_DIR can move mise's installs off any /mise/installs/ path, so mise's own listing is asked before any shape.
    # Read by shape there, a relocated mise tool would fall to its own updater over mise's files.
    if [[ -n $(mise_key "$real") ]]; then
        printf 'mise'
        return 0
    fi
    case "$real" in
    # A mise, Homebrew, bun, or Nix directory can hold a node_modules of its own, so each is read before the generic npm shape.
    */mise/installs/*) printf 'mise' ;;
    */Cellar/* | */Caskroom/*) printf 'brew' ;;
    */.bun/*) printf 'bun' ;;
    /nix/store/*) printf 'nix' ;;
    */node_modules/*) printf 'npm' ;;
    */linuxbrew/* | /opt/homebrew/*) printf 'brew' ;;
    *)
        if [[ $real == /usr/* && $real != /usr/local/* ]] && command -v dpkg >/dev/null && dpkg -S "$real" >/dev/null 2>&1; then
            printf 'apt'
        else
            printf 'self'
        fi
        ;;
    esac
}

# The key mise lists the tool under, such as npm:opencode-ai, for the entry whose install path holds the given real path.
# Prints nothing where mise, jq, or a matching entry is missing, so nothing is upgraded on a guess.
# The last answer, an empty one included, is kept in a file, since every caller runs this inside $(...).
# One tool is asked about more than once.
mise_key() {
    local real="$1" out="" found="" key install memo="$TMP_DIR/mise-key"
    local -a kept=()
    [[ ! -f $memo ]] || mapfile -t kept <"$memo"
    if [[ ${kept[0]:-} == "$real" ]]; then
        printf '%s' "${kept[1]}"
        return 0
    fi
    command -v mise >/dev/null && command -v jq >/dev/null || return 0
    out=$(timeout 30 mise ls --json 2>/dev/null </dev/null) || out=""
    while IFS=$'\t' read -r key install; do
        [[ -n $install ]] || continue
        install=$(readlink -f -- "$install" 2>/dev/null) || continue
        if [[ $real == "$install"/* ]]; then
            found="$key"
            break
        fi
    done < <(jq -r 'to_entries[] | .key as $k | .value[]? | select(.install_path != null) | [$k, .install_path] | @tsv' <<<"$out" 2>/dev/null)
    printf '%s\n%s\n' "$real" "$found" >"$memo"
    printf '%s' "$found"
}

# The npm or bun command that removes the package owning a real path, as PKG_CMD, or PKG_WHY where none runs.
# Only a stray copy reaches it, since no managed tool is upgraded through npm or bun.
# A removal also matches a name the tool shipped under earlier.
# The matched name must own the files, so a fork providing the same command is never removed.
PKG_CMD=()
PKG_WHY=""

package_step() {
    local tool="$1" real="$2" manager="$3" recorded pkg="" candidate dir modules
    local -a command=()
    PKG_CMD=()
    PKG_WHY=""
    recorded=$(npm_package "$tool")
    # The path shape only suggests npm, so the npm on PATH is asked where it installs and must own the files.
    if [[ $manager == "bun" ]]; then dir="$(bun_global_dir)/node_modules"; else dir=$(npm_root); fi
    # Where npm cannot say, the path itself must show a global root, which npm keeps at lib/node_modules under its prefix.
    # Its first package is the one npm installed, so the tool's package nested inside a fork does not count.
    modules="$dir"
    if [[ -z $modules && ${real%%/node_modules/*} == */lib ]]; then modules="${real%%/node_modules/*}/node_modules"; fi
    while IFS= read -r candidate; do
        if [[ -n $candidate && -n $modules && $real == "$modules/$candidate"/* ]]; then
            pkg="$candidate"
            break
        fi
    done < <(npm_packages "$tool")
    if [[ $manager == "bun" ]]; then command=(bun remove -g "$pkg"); else command=(npm uninstall -g "$pkg"); fi
    if [[ $manager == "bun" && -z $pkg ]]; then
        PKG_WHY="its files at $(hide_home "$real") are not under bun's global package $recorded, so that package does not own it, remove it where it was installed"
    elif [[ -n $dir && $real != "$dir"/* ]]; then
        PKG_WHY="its files at $(hide_home "$real") are not under the global root of the npm on PATH, so that npm does not own it, remove it where it was installed"
    elif [[ -n $dir && -z $pkg ]]; then
        PKG_WHY="its files at $(hide_home "$real") are not under the npm package $recorded, so that package does not own it, remove it where it was installed"
    elif [[ -z $pkg ]]; then
        PKG_WHY="its files at $(hide_home "$real") could not be read as a global npm package of $tool, so remove it where it was installed"
    elif ! command -v "$manager" >/dev/null; then
        PKG_WHY=$(shown_command "$real" "$manager is not on PATH, so run: " "${command[@]}")
    elif [[ -z $dir ]]; then
        PKG_WHY=$(shown_command "$real" "the $manager on PATH did not report where it installs, so run: " "${command[@]}")
    elif [[ $manager == "npm" && ! -w $dir ]]; then
        PKG_WHY=$(shown_command "$real" "the npm global directory $(hide_home "$dir") is not writable by this user, so run as its owner: " "${command[@]}")
    else
        PKG_CMD=("${command[@]}")
    fi
}

# The mise command for a step, upgrade or remove, on the tool mise's listing holds at a real path.
# It is MISE_CMD, or MISE_WHY where none runs.
# An upgrade and a stray's removal share it, so both read the key from mise's own listing and both leave mise's Node alone.
MISE_CMD=()
MISE_WHY=""

mise_step() {
    local step="$1" real="$2" name action
    MISE_CMD=()
    MISE_WHY=""
    if [[ $step == "upgrade" ]]; then action="upgrade"; else action="remove"; fi
    # The tool is named by mise's own listing, matched on install path, rather than read from the directory name.
    name=$(mise_key "$real")
    if [[ -z $name ]]; then
        MISE_WHY="mise and jq must both be on PATH and mise's listing must hold an entry whose install path holds $(hide_home "$real"), and none does, so $action it with mise by hand"
        return 0
    fi
    # A Node runtime is never changed for an agent in it.
    # An upgrade would leave the agent behind, and a removal would take the runtime from under it.
    case "$name" in
    node | core:node | nodejs)
        MISE_WHY="it sits inside mise's Node, and the npm on PATH does not own it, so $action it where it was installed"
        return 0
        ;;
    esac
    if [[ $step == "upgrade" ]]; then MISE_CMD=(mise upgrade "$name"); else MISE_CMD=(mise unuse -g "$name"); fi
}

# The brew command for a verb, upgrade or uninstall, on the package holding a real path, as BREW_CMD, or BREW_WHY where none runs.
# An upgrade and a stray's removal share it, so both read the name from where brew put the files and both leave Homebrew's Node alone.
BREW_CMD=()
BREW_WHY=""

brew_step() {
    local verb="$1" tool="$2" real="$3" name
    BREW_CMD=()
    BREW_WHY=""
    if [[ $real == */Caskroom/* ]]; then
        name="${real#*/Caskroom/}"
        BREW_CMD=(brew "$verb" --cask "${name%%/*}")
    elif [[ $real == */Cellar/* ]]; then
        name="${real#*/Cellar/}"
        name="${name%%/*}"
        if [[ $name == "node" || $name == node@* ]]; then
            BREW_WHY="it sits inside Homebrew's Node, and the npm on PATH does not own it, so $verb it where it was installed"
            return 0
        fi
        BREW_CMD=(brew "$verb" "$name")
    else
        BREW_WHY="Homebrew's name for $tool could not be read from $(hide_home "$real"), so run brew $verb with it by hand"
        return 0
    fi
    command -v brew >/dev/null || {
        BREW_WHY=$(shown_command "$real" "brew is not on PATH, so run: " "${BREW_CMD[@]}")
        BREW_CMD=()
    }
}

# What an upgrade does for a tool a package manager owns, as PLAN_CMD (the command to run) or PLAN_WHY (why none runs).
# Never both.
# The reason names the command where one exists, so the person can run it where this script may not.
PLAN_CMD=()
PLAN_WHY=""

manager_plan() {
    local tool="$1" path="$2" manager="$3" real
    PLAN_CMD=()
    PLAN_WHY=""
    if ! real=$(tool_real_path "$path"); then
        PLAN_WHY="$tool is a mise shim and mise which could not resolve it, so upgrade it with mise by hand"
        return 0
    fi
    case "$manager" in
    apt)
        PLAN_WHY="apt owns it and upgrade-host.sh upgrades it"
        ;;
    snap)
        PLAN_WHY="snap owns it and snapd refreshes it itself"
        ;;
    nix)
        PLAN_WHY="Nix is declarative, so update it where it is declared, for example with nix profile upgrade or in your flake or home configuration"
        ;;
    npm | bun)
        PLAN_WHY="no managed tool is upgraded through $manager, so upgrade $tool with $manager by hand"
        ;;
    brew)
        brew_step upgrade "$tool" "$real"
        PLAN_CMD=("${BREW_CMD[@]}")
        PLAN_WHY="$BREW_WHY"
        ;;
    mise)
        mise_step upgrade "$real"
        PLAN_CMD=("${MISE_CMD[@]}")
        PLAN_WHY="$MISE_WHY"
        ;;
    esac
}

# --- Managed Copies ---

# A tool can record one managed copy, the one this script installs and upgrades.
# Another copy PATH reaches first is reported with the commands that fix it, and never removed here, since the fix is a one-off.
# A claude copy behind the managed one is reported with how to remove it, and stops nothing.
# A tool recording none keeps whatever copy it has and is upgraded through whatever owns it.
tool_managed() {
    if declare -F "$(tool_function "$1" managed)" >/dev/null; then
        "$(tool_function "$1" managed)"
    fi
    return 0
}

# Whether a path is the tool's managed copy, compared by identity so a link to it counts.
is_managed_copy() {
    local tool="$1" path="$2" managed real
    managed=$(tool_managed "$tool")
    [[ -n $managed && -e $managed ]] || return 1
    real=$(tool_real_path "$path") || return 1
    [[ $real -ef $managed ]] || return 1
    [[ $(tool_manager "$path") == "self" ]]
}

# Whether a copy of the tool PATH resolves to is another copy than its managed one.
is_stray_copy() {
    local tool="$1" path="$2"
    [[ -n $(tool_managed "$tool") ]] || return 1
    ! is_managed_copy "$tool" "$path"
}

# Whether a package a manager names is the tool's own, so removing it removes nothing else.
# A removal command names a package only where this holds.
own_package() {
    case "$1:$2" in
    claude:claude-code | claude:claude-code@latest | codex:codex | opencode:opencode | opencode:opencode-v2) return 0 ;;
    esac
    return 1
}

# The same for a key in mise's listing, which names a tool by its backend as well.
own_mise_key() {
    case "$1:$2" in
    claude:claude | claude:claude-code | claude:http:claude | claude:aqua:anthropics/claude-code | claude:npm:@anthropic-ai/claude-code) return 0 ;;
    codex:codex | codex:aqua:openai/codex | codex:npm:@openai/codex) return 0 ;;
    opencode:opencode | opencode:github:anomalyco/opencode | opencode:aqua:anomalyco/opencode) return 0 ;;
    opencode:npm:@opencode/cli | opencode:npm:opencode-ai) return 0 ;;
    esac
    return 1
}

# --- WSL ---

# WSL puts the Windows PATH on its own, and a copy of a tool in one of those folders belongs to Windows.
# This run drops those directories, so it resolves, installs, and upgrades as a plain Linux host does.
# The PATH it was started with is kept, to say where a Windows copy still runs ahead of the Linux one.
ORIGINAL_PATH=""
# How a note names the PATH its order is read from, since the one this run was started with can put another copy first.
PATH_NAME="this run's PATH"

in_wsl() {
    grep -qi microsoft /proc/version 2>/dev/null || [[ -n ${WSL_DISTRO_NAME:-} ]]
}

# The folders the Windows drives are mounted on, since wsl.conf or a mount by hand can put one outside /mnt.
# WSL 1 mounts a drive as drvfs.
# WSL 2 uses 9p, where the share name tells a drive from a mount such as /usr/lib/wsl/drivers.
# A virtiofs mount names no drive, so one on a folder of a single letter counts.
# The same two patterns are in install-safety-kit.sh and scripts/skills_install.py.
WINDOWS_DRIVES=()
read_windows_drives() {
    local line point
    local named='^[^ ]+ [^ ]+ [^ ]+ / ([^ ]+) .* - (drvfs [A-Za-z]:([\\/]|\\134)? |9p [^ ]+ ([^ ]*,)?aname=drvfs;path=[A-Za-z]:([\\/]|\\134)?([;, ]|$))'
    local unnamed='^[^ ]+ [^ ]+ [^ ]+ /[0-9A-Fa-f-]* ([^ ]*/[a-z]) .* - virtiofs '
    while IFS= read -r line; do
        [[ $line =~ $named || $line =~ $unnamed ]] || continue
        # The kernel writes a space or a backslash in a path as a backslash and three octal digits.
        printf -v point '%b' "${BASH_REMATCH[1]//\\/\\0}"
        WINDOWS_DRIVES+=("$point")
    done 2>/dev/null </proc/self/mountinfo || return 0
}

# A drive letter under /mnt always counts, so a mount table that cannot be read hides no drive in the default place.
is_windows_path() {
    [[ $1 != /mnt/[a-z] && $1 != /mnt/[a-z]/* ]] || return 0
    local drive
    for drive in "${WINDOWS_DRIVES[@]}"; do
        [[ $1 != "$drive" && $1 != "$drive"/* ]] || return 0
    done
    return 1
}

drop_windows_path() {
    ORIGINAL_PATH="$PATH"
    in_wsl || return 0
    read_windows_drives
    local dir
    local -a parts=() kept=()
    IFS=: read -r -a parts <<<"$PATH"
    for dir in "${parts[@]}"; do
        if is_windows_path "$dir"; then PATH_NAME="this run's PATH without its Windows folders"; else kept+=("$dir"); fi
    done
    PATH=$(
        IFS=:
        printf '%s' "${kept[*]}"
    )
    export PATH
}

# What to say where a Windows copy comes ahead of a Linux one on the PATH this run was started with, or nothing.
windows_copy_note() {
    local tool="$1" first
    in_wsl || return 0
    # With no Linux copy, no order of the PATH would change what runs.
    [[ -n $(tool_path "$tool") ]] || return 0
    first=$(PATH="$ORIGINAL_PATH" type -P "$tool") || return 0
    is_windows_path "$first" || return 0
    printf "the Windows copy at %s comes first on the PATH this run was started with, so %s runs that copy, and putting the Linux folder ahead of the Windows ones on PATH fixes it" \
        "$first" "$tool"
}

warn_windows_copy() {
    local text
    text=$(windows_copy_note "$1")
    [[ -z $text ]] || warn "$1: $text"
}

# A path as a word a shell takes back, with the home directory still shown as a tilde.
quoted_path() {
    local shown
    shown=$(hide_home "$1")
    # shellcheck disable=SC2088  # The tilde is printed for the reader's shell to expand.
    if [[ $shown == "~/"* ]]; then printf '~/%q' "${shown:2}"; else printf '%q' "$shown"; fi
}

# A manager's command for the person to run, after a lead, or the reason to give none where it would reach a Windows manager.
# Under WSL their shell still has the Windows folders this run dropped, so a Linux manager behind one is named by its full path.
shown_command() {
    local file="$1" lead="$2" manager="$3" action="remove" first
    shift 3
    [[ $1 != "upgrade" ]] || action="upgrade"
    first=$(PATH="$ORIGINAL_PATH" type -P "$manager") || first=""
    if in_wsl && is_windows_path "$first"; then
        first=$(type -P "$manager") || {
            printf 'the only %s on PATH is a Windows one, which does not own %s, so %s it where it was installed' \
                "$manager" "$(hide_home "$file")" "$action"
            return 0
        }
        manager=$(quoted_path "$first")
    fi
    printf '%s%s %s' "$lead" "$manager" "$*"
}

# Why a file in another package gets no removal command, naming the file and the package.
foreign_package() {
    printf 'its file %s belongs to the package %s, which is not the package of %s, so remove it where it was installed' \
        "$(hide_home "$1")" "${2:-that could not be named}" "$3"
}

# The command that removes a stray copy through whatever owns it, or what to do where no one command does.
stray_removal() {
    local tool="$1" path="$2" manager="$3" real name
    if ! real=$(tool_real_path "$path"); then
        printf 'remove it with mise, since mise which could not resolve its shim'
        return 0
    fi
    case "$manager" in
    npm | bun)
        package_step "$tool" "$real" "$manager"
        if ((${#PKG_CMD[@]} > 0)); then shown_command "$real" "" "${PKG_CMD[@]}"; else printf '%s' "$PKG_WHY"; fi
        ;;
    brew)
        name=""
        [[ $real =~ /(Caskroom|Cellar)/([^/]+) ]] && name="${BASH_REMATCH[2]}"
        if [[ -z $name ]]; then
            printf "Homebrew's name for the package holding %s could not be read, so remove it where it was installed" "$(hide_home "$real")"
            return 0
        fi
        # Homebrew's Node keeps the reason brew_step gives it.
        if [[ $name != node && $name != node@* ]] && ! own_package "$tool" "$name"; then
            foreign_package "$real" "$name" "$tool"
            return 0
        fi
        brew_step uninstall "$tool" "$real"
        if ((${#BREW_CMD[@]} > 0)); then shown_command "$real" "" "${BREW_CMD[@]}"; else printf '%s' "$BREW_WHY"; fi
        ;;
    apt)
        name=$(dpkg -S "$real" 2>/dev/null) || name=""
        name="${name%%:*}"
        if own_package "$tool" "$name"; then
            shown_command "$real" "as root, " apt remove "$name"
        else
            foreign_package "$real" "$name" "$tool"
        fi
        ;;
    snap)
        name=$(snap_name "$path")
        # A parallel install carries an instance suffix after the snap's name.
        if own_package "$tool" "${name%%_*}"; then
            shown_command "$path" "as root, " snap remove "$name"
        else
            foreign_package "$path" "$name" "$tool"
        fi
        ;;
    mise)
        name=$(mise_key "$real")
        # Mise's Node keeps the reason mise_step gives it.
        if [[ -n $name && $name != node && $name != core:node && $name != nodejs ]] && ! own_mise_key "$tool" "$name"; then
            foreign_package "$real" "$name" "$tool"
            return 0
        fi
        mise_step remove "$real"
        if ((${#MISE_CMD[@]} > 0)); then shown_command "$real" "" "${MISE_CMD[@]}"; else printf '%s' "$MISE_WHY"; fi
        ;;
    nix)
        printf 'remove it where Nix declares it, for example with nix profile remove'
        ;;
    self)
        printf 'rm %s' "$(quoted_path "$path")"
        ;;
    esac
}

# How to fix a stray copy by hand: its removal, then an install.
# The install leaves a managed copy in place alone and names any stray still ahead of it.
stray_fixup() {
    local tool="$1" path="$2" manager="$3"
    printf "%s, first on %s, is the %s copy rather than the managed %s, so remove it by hand: %s, and then run: install-agents.sh --install %s" \
        "$(hide_home "$path")" "$PATH_NAME" "$manager" "$(hide_home "$(tool_managed "$tool")")" "$(stray_removal "$tool" "$path" "$manager")" "$tool"
}

# One line for each other claude on PATH behind the managed copy.
# A link to a copy already seen, or a repeated PATH entry, is that same copy.
copies_behind_notes() {
    local tool="$1" first="$2" path real other manager snap
    [[ $tool == "claude" ]] || return 0
    is_stray_copy "$tool" "$first" && return 0
    local -a seen=("$(tool_real_path "$first" || printf '%s' "$first")") snaps=() paths
    # Read whole first, so no command in the loop can consume the list from stdin.
    mapfile -t paths < <(type -aP "$tool")
    for path in "${paths[@]}"; do
        # Every snap's command resolves to one binary, so a snap is told from another by its name.
        if snap=$(snap_name "$path"); then
            [[ " ${snaps[*]} " != *" $snap "* ]] || continue
            snaps+=("$snap")
        else
            real=$(tool_real_path "$path") || real="$path"
            for other in "${seen[@]}"; do
                [[ $real -ef $other ]] && continue 2
            done
            seen+=("$real")
        fi
        manager=$(tool_manager "$path")
        printf "%s reaches %s at %s, and a second copy sits behind it at %s, the %s copy, so remove it by hand: %s\n" \
            "$PATH_NAME" "$tool" "$(hide_home "$first")" "$(hide_home "$path")" "$manager" "$(stray_removal "$tool" "$path" "$manager")"
    done
}

warn_copies_behind() {
    local tool="$1" text
    while IFS= read -r text; do
        warn "$tool: $text"
    done < <(copies_behind_notes "$tool" "$2")
}

# --- claude ---

claude_source() { printf 'https://claude.ai/install.sh'; }

# The native installer links the binary into ~/.local/bin.
claude_managed() { printf '%s' "$HOME/.local/bin/claude"; }

# The fleet's rules load from AGENTS.md, which every Claude Code session reads natively from 2.1.281.
# Below it, a session on Amazon Bedrock or with telemetry off reads CLAUDE.md alone.
claude_minimum() { printf '2.1.281'; }

claude_upgrade() { run claude update; }
claude_install() { run_installer "$(claude_source)" bash; }

# --- codex ---

codex_source() { printf 'https://chatgpt.com/codex/install.sh'; }

# The native installer writes to CODEX_INSTALL_DIR, else ~/.local/bin.
codex_managed() { printf '%s' "${CODEX_INSTALL_DIR:-$HOME/.local/bin}/codex"; }
codex_upgrade() { run codex update; }
codex_install() { run_installer "$(codex_source)" sh; }

# --- opencode ---

# The opencode tool ships from its own installer, npm, bun, Homebrew, and mise, so it records the one copy this script keeps.
# The installer writes ~/.opencode/bin, and running it again is the documented update, which also carries an opencode 1 there to opencode 2.
opencode_source() { printf 'https://opencode.ai/v2/install'; }
opencode_managed() { printf '%s' "$HOME/.opencode/bin/opencode"; }
opencode_upgrade() { run_installer "$(opencode_source)" bash; }
opencode_install() { run_installer "$(opencode_source)" bash; }

# --- herdr ---

herdr_source() { printf 'https://herdr.dev/install.sh'; }

# A plain update rather than --handoff, which is experimental, so a live server keeps its panes on the old binary until someone restarts it.
herdr_upgrade() { run herdr update; }
herdr_install() { run_installer "$(herdr_source)" sh; }

# The integrations herdr reports outdated, one name per line.
herdr_outdated_integrations() {
    local out line
    out=$(timeout 30 herdr integration status --outdated-only 2>/dev/null </dev/null) || return 1
    while IFS= read -r line; do
        [[ $line =~ ^([A-Za-z0-9_-]+):[[:space:]] ]] && printf '%s\n' "${BASH_REMATCH[1]}"
    done <<<"$out"
    return 0
}

# Read from herdr's own status rather than from whether a session is open.
# This is because a session on the current binary needs no restart however many panes it holds.
# Returns 0 when a restart is pending, 1 when none is, and 2 when herdr's answer could not be read.
herdr_restart_pending() {
    local out answer
    command -v jq >/dev/null || return 2
    out=$(timeout 30 herdr status --json 2>/dev/null </dev/null) || return 2
    answer=$(jq -r '.update.restart_needed | if type == "boolean" then tostring else "unknown" end' <<<"$out" 2>/dev/null) || return 2
    case "$answer" in
    true) return 0 ;;
    false) return 1 ;;
    *) return 2 ;;
    esac
}

herdr_post() {
    local name names failed=0
    if ! names=$(herdr_outdated_integrations); then
        warn "herdr: could not read the integration status"
        return 1
    fi
    for name in $names; do
        log "herdr: reinstalling the outdated $name integration"
        run herdr integration install "$name" || failed=1
    done
    return "$failed"
}

herdr_note() {
    local names
    if ! names=$(herdr_outdated_integrations); then
        note herdr "could not read the integration status"
    elif [[ -n $names ]]; then
        note herdr "integrations outdated: ${names//$'\n'/ }, --upgrade reinstalls them"
    fi
    local rc=0
    herdr_restart_pending || rc=$?
    case $rc in
    0) note herdr "a running server is on the previous binary, restart it when no pane needs it: herdr server stop" ;;
    2) note herdr "could not read whether a running server needs a restart" ;;
    esac
}

# --- cswap ---

cswap_source() { printf 'uv tool install claude-swap'; }
cswap_upgrade() { run cswap upgrade; }

cswap_install() {
    [[ $DRY_RUN == true ]] || command -v uv >/dev/null || {
        warn "cswap installs as a uv tool, and uv is not installed, install-tools.sh installs it"
        return 1
    }
    run uv tool install claude-swap
}

# --- Report ---

restart_pending_json() {
    local tool="$1" rc=0
    if [[ $tool != "herdr" ]]; then
        printf 'null'
        return 0
    fi
    herdr_restart_pending || rc=$?
    case $rc in
    0) printf 'true' ;;
    1) printf 'false' ;;
    *) printf 'null' ;;
    esac
}

report() {
    local format="%-10s %-16s %-8s %s\n"
    local -a rows=()
    if [[ $JSON_OUTPUT == false ]]; then
        # shellcheck disable=SC2059  # Format string is a constant defined above.
        printf "$format" "TOOL" "INSTALLED" "MANAGER" "PATH"
    fi

    local tool path installed manager status restart first
    for tool in "${SELECTED[@]}"; do
        first=${#NOTES[@]}
        path=$(tool_path "$tool")
        installed="" manager="" status="absent" restart="null"
        local windows
        windows=$(windows_copy_note "$tool")
        [[ -z $windows ]] || note "$tool" "$windows"
        if [[ -n $path ]]; then
            installed=$(tool_version "$path")
            manager=$(tool_manager "$path")
            status="present"
            local upgrades=true stray=false
            if is_stray_copy "$tool" "$path"; then
                note "$tool" "$(stray_fixup "$tool" "$path" "$manager")"
                stray=true
                upgrades=false
            fi
            local behind
            while IFS= read -r behind; do
                note "$tool" "$behind"
            done < <(copies_behind_notes "$tool" "$path")
            if [[ $stray == false && $manager != "self" ]]; then
                manager_plan "$tool" "$path" "$manager"
                if ((${#PLAN_CMD[@]} > 0)); then
                    note "$tool" "installed through $manager, --upgrade runs: ${PLAN_CMD[*]}"
                else
                    note "$tool" "installed through $manager, --upgrade does not run it: $PLAN_WHY"
                    upgrades=false
                fi
            fi
            # The post step runs after the self-updater and after a manager upgrade alike, so the notes about it do too.
            # A manager that does not run leaves the post step unrun, so the notes would promise what --upgrade does not do.
            if [[ $tool == "herdr" && $upgrades == true ]]; then
                herdr_note
            fi
            floor_note "$tool" "$installed" "$upgrades"
            restart=$(restart_pending_json "$tool")
        fi
        if [[ $JSON_OUTPUT == false ]]; then
            local shown_path="-"
            [[ -z $path ]] || shown_path=$(hide_home "$path")
            # shellcheck disable=SC2059  # Format string is a constant defined above.
            printf "$format" "$tool" "${installed:--}" "${manager:--}" "$shown_path"
        else
            rows+=("$(printf '{"tool": %s, "installed": %s, "path": %s, "manager": %s, "status": %s, "restart_pending": %s, "notes": %s}' \
                "$(json_string "$tool")" "$(json_value "$installed")" "$(json_value "$([[ -z $path ]] || hide_home "$path")")" \
                "$(json_value "$manager")" "$(json_string "$status")" "$restart" "$(json_notes "$first" "${#NOTES[@]}")")")
        fi
    done

    if [[ $JSON_OUTPUT == true ]]; then
        local i sep=""
        printf '{\n  "schema": 1,\n  "platform": "linux",\n  "tools": ['
        for ((i = 0; i < ${#rows[@]}; i++)); do
            printf '%s\n    %s' "$sep" "${rows[i]}"
            sep=","
        done
        [[ ${#rows[@]} -eq 0 ]] || printf '\n  '
        printf '],\n  "notes": []\n}\n'
        return 0
    fi

    [[ ${#NOTES[@]} -eq 0 ]] && return 0
    log ""
    log "Notes:"
    local entry
    for entry in "${NOTES[@]}"; do
        info "$entry"
    done
}

# --- Apply ---

record_change() {
    local tool="$1" installed="$2" path
    NOW_VERSION=""
    path=$(tool_path "$tool")
    [[ -z $path ]] || NOW_VERSION=$(tool_version "$path")
    [[ $NOW_VERSION == "$installed" ]] || CHANGED+=("$tool ${installed:--} -> ${NOW_VERSION:--}")
}

upgrade_tool() {
    local tool="$1" path installed manager
    warn_windows_copy "$tool"
    path=$(tool_path "$tool")
    if [[ -z $path ]]; then
        log "$tool: not installed, leaving it absent"
        return 0
    fi
    if is_stray_copy "$tool" "$path"; then
        warn "$tool: $(stray_fixup "$tool" "$path" "$(tool_manager "$path")")"
        return 0
    fi
    warn_copies_behind "$tool" "$path"
    manager=$(tool_manager "$path")
    installed=$(tool_version "$path")
    if [[ $manager != "self" ]]; then
        manager_upgrade "$tool" "$path" "$manager" "$installed"
        return 0
    fi

    # The herdr updater refuses to run from inside one of its own panes.
    # A run there therefore skips that one step rather than failing on a refusal it already knows is coming.
    if [[ $tool == "herdr" && -n ${HERDR_PANE_ID:-} ]]; then
        log "herdr: at ${installed:-an unreadable version}, and this run is inside a herdr pane, which herdr will not update from, run this outside herdr to update it"
        herdr_post || FAILED+=("herdr integrations")
        return 0
    fi

    log "$tool: at ${installed:-an unreadable version}, running its updater"
    if ! "$(tool_function "$tool" upgrade)"; then
        warn "$tool: its updater failed"
        FAILED+=("$tool")
        record_change "$tool" "$installed"
        return 0
    fi
    record_change "$tool" "$installed"
    check_floor "$tool" "$NOW_VERSION"

    [[ $tool != "herdr" ]] || herdr_after_upgrade
}

# Run whether or not the version moved, since an integration can be outdated against a herdr that was already current.
# One path for the self-updater and for a manager, so both reinstall the integrations and give the same restart guidance.
herdr_after_upgrade() {
    herdr_post || FAILED+=("herdr integrations")
    if [[ $DRY_RUN == false ]]; then
        local rc=0
        herdr_restart_pending || rc=$?
        case $rc in
        0) log "herdr: a running server is on the previous binary and is left running, restart it when no pane needs it" ;;
        2) log "herdr: could not read whether a running server needs a restart" ;;
        esac
    fi
}

# Upgrades a tool through the package manager that owns it, or says why nothing runs.
# A failing manager is recorded and the other tools still run, as a failing updater is.
manager_upgrade() {
    local tool="$1" path="$2" manager="$3" installed="$4"
    manager_plan "$tool" "$path" "$manager"
    if ((${#PLAN_CMD[@]} == 0)); then
        log "$tool: installed through $manager, not run here: $PLAN_WHY"
        return 0
    fi
    log "$tool: at ${installed:-an unreadable version}, installed through $manager, running: ${PLAN_CMD[*]}"
    if ! run "${PLAN_CMD[@]}"; then
        warn "$tool: $manager failed to upgrade it"
        FAILED+=("$tool")
        record_change "$tool" "$installed"
        return 0
    fi
    record_change "$tool" "$installed"
    check_floor "$tool" "$NOW_VERSION"
    [[ $tool != "herdr" ]] || herdr_after_upgrade
}

install_tool() {
    local tool="$1" path now
    warn_windows_copy "$tool"
    path=$(tool_path "$tool")
    if [[ -n $path ]] && is_stray_copy "$tool" "$path"; then
        warn "$tool: $(stray_fixup "$tool" "$path" "$(tool_manager "$path")")"
        return 0
    fi
    if [[ -n $path ]]; then
        warn_copies_behind "$tool" "$path"
        log "$tool: already installed at $(hide_home "$path"), leaving it alone"
        return 0
    fi
    log "$tool: installing from $("$(tool_function "$tool" source)")"
    if ! "$(tool_function "$tool" install)"; then
        warn "$tool: its installer failed"
        FAILED+=("$tool")
        return 0
    fi
    [[ $DRY_RUN == true ]] && return 0
    extend_path
    path=$(tool_path "$tool")
    if [[ -z $path ]]; then
        warn "$tool: its installer finished, but no $tool is on PATH"
        FAILED+=("$tool")
        return 0
    fi
    now=$(tool_version "$path")
    CHANGED+=("$tool - -> ${now:--}")
    check_floor "$tool" "$now"
    warn_windows_copy "$tool"
}

apply() {
    log "Selected: ${SELECTED[*]}"
    if [[ $DRY_RUN == true ]]; then
        log "Mode: $MODE (dry run)"
    else
        log "Mode: $MODE"
    fi
    log ""
    confirm "Change the agent tools of $(id -un)?" || die "Declined"
    log ""

    local tool
    for tool in "${SELECTED[@]}"; do
        "${MODE}_tool" "$tool"
    done

    log ""
    if [[ ${#CHANGED[@]} -gt 0 ]]; then
        log "Changed:"
        local entry
        for entry in "${CHANGED[@]}"; do
            info "$entry"
        done
        info "A session already running keeps its version until it is restarted"
    else
        log "Nothing changed"
    fi

    if [[ ${#FAILED[@]} -gt 0 ]]; then
        log ""
        warn "Failed: ${FAILED[*]}"
        return 3
    fi
}

list_tools() {
    log "Managed agent tools:"
    local tool
    for tool in "${TOOLS[@]}"; do
        printf '  %-10s %s\n' "$tool" "$("$(tool_function "$tool" source)")"
    done
}

# --- Entry ---

resolve_selection() {
    local tool requested known
    for requested in "${REQUESTED[@]}"; do
        known=false
        for tool in "${TOOLS[@]}"; do
            [[ $tool == "$requested" ]] && known=true
        done
        [[ $known == true ]] || die_usage "Unknown tool \"$requested\", --list names the managed tools"
    done

    if [[ ${#REQUESTED[@]} -eq 0 ]]; then
        if [[ $MODE == "install" && $INSTALL_ALL == false ]]; then
            die_usage "--install names the tools it installs, or takes --all, so nothing is installed by default"
        fi
        SELECTED=("${TOOLS[@]}")
        return 0
    fi
    for tool in "${TOOLS[@]}"; do
        for requested in "${REQUESTED[@]}"; do
            [[ $tool == "$requested" ]] && SELECTED+=("$tool")
        done
    done
    return 0
}

parse_args() {
    local -a actions=()

    while [[ $# -gt 0 ]]; do
        case "$1" in
        -r | --report) actions+=(report) ;;
        -u | --upgrade) actions+=(upgrade) ;;
        -i | --install) actions+=(install) ;;
        -l | --list) actions+=(list) ;;
        -a | --all) INSTALL_ALL=true ;;
        -j | --json) JSON_OUTPUT=true ;;
        -n | --dry-run) DRY_RUN=true ;;
        -y | --yes) ASSUME_YES=true ;;
        -h | --help)
            usage
            exit 0
            ;;
        -*) die_usage "Unknown option \"$1\", --help lists the options" ;;
        *) REQUESTED+=("$1") ;;
        esac
        shift
    done

    # The order the actions were given is not a contract, so more than one is a refusal rather than the last one winning.
    if ((${#actions[@]} > 1)); then
        die_usage "More than one action given (${actions[*]}), name one"
    fi
    [[ ${#actions[@]} -eq 1 ]] && MODE="${actions[0]}"

    if [[ $JSON_OUTPUT == true && $MODE != "report" ]]; then
        die_usage "--json changes how a report is written, so it applies only to --report, and the $MODE action was given"
    fi
    if [[ $INSTALL_ALL == true && $MODE != "install" ]]; then
        die_usage "--all names every tool for --install, and the $MODE action was given"
    fi
    if [[ $INSTALL_ALL == true && ${#REQUESTED[@]} -gt 0 ]]; then
        die_usage "--all and a tool name were both given, name one or the other"
    fi
    return 0
}

main() {
    parse_args "$@"
    resolve_selection

    if [[ $MODE == "list" ]]; then
        list_tools
        exit 0
    fi

    # Root's home holds none of these tools on a host where a person uses them.
    # A root run would therefore report everything absent and install into the wrong home.
    [[ $EUID -ne 0 ]] ||
        die "Agent tools live in a user's home, so this runs as that user, for example: runuser -u <user> -- install-agents.sh $*"
    [[ -n ${HOME:-} && -d $HOME ]] || die "HOME is not set to a directory, so there is no user's home to read the tools from"
    drop_windows_path
    extend_path

    case "$MODE" in
    report) report ;;
    install | upgrade) apply ;;
    esac
}

main "$@"
