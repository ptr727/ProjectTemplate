#!/bin/bash

# Installs and upgrades the host tools the fleet's repositories expect, on Debian and Ubuntu based hosts, Proxmox included.
# A tool comes from the distro where the distro package keeps up, and from upstream where it does not.
# From upstream it comes as an apt repository where upstream publishes one, and as a released binary where it does not.
# No version is written into this script, and each upstream is asked what it carries now, so the script does not go stale between releases.
#
# Every step is idempotent.
# The following happen only on a change:
#   - a keyring or sources file is written only when its content differs
#   - a binary is fetched only when the installed version differs
#   - apt is refreshed only when a sources file changed
# Re-running repairs drift rather than assuming a clean host.

set -Eeuo pipefail

readonly KEYRING_DIR="/etc/apt/keyrings"
readonly SOURCES_DIR="/etc/apt/sources.list.d"
readonly BIN_DIR="/usr/local/bin"
# Where an apt package puts its command.
readonly PACKAGE_BIN_DIR="/usr/bin"
# Where Microsoft's package and its direct download both put PowerShell.
readonly POWERSHELL_DIR="/opt/microsoft/powershell/7"

# The sudo credential cache drop-in, named for the tooling that writes it, and numbered to sort after a drop-in that arrived with a package.
readonly SUDOERS_FILE="/etc/sudoers.d/90-host-setup-sudo-timestamp"

# Minutes the cache stays valid.
# The value is long enough to cover a run started from another terminal and short enough that a host left alone does not stay elevated.
readonly SUDO_TIMESTAMP_TIMEOUT=60

readonly APT_RETRY_DELAY=90
# Under apt's default error mode a failed DNS or connection lookup on a list read only warns and exits 0, so no retry follows.
# This mode makes it exit non-zero.
# Every list read here is retried and reported, so each passes it.
# The option needs apt 2.1.16 or newer.
# An older apt ignores it without a word and keeps the default mode, so a DNS or connection failure there only warns.
readonly APT_UPDATE_STRICT=(-o APT::Update::Error-Mode=any)

# Managed tools, in dependency order: node asks jq to read the upstream release index.
readonly TOOLS=(git gh jq git-restore-mtime node python ripgrep uv docker dotnet powershell op mc)
MANAGED_TOOLS=("${TOOLS[@]}")

# Managed tools left out of the default selection unless --optional is given or the tool is named.
readonly OPTIONAL_TOOLS=(powershell op mc)

# Package sets.
# The default set is what a tool needs to be useful.
# The optional set is what is useful often enough to name but not always wanted, installed only with --optional.
readonly PYTHON_PACKAGES=(build-essential ca-certificates curl python3 python3-dev python3-venv python3-pip)
readonly PYTHON_OPTIONAL=(python-is-python3 python-dev-is-python3 pipx python3-setuptools python3-wheel)

# The fleet's default SDK line, the one the hub's global.json baseline selects, which the dotnet default set carries wherever the feed does.
# It is named here rather than read from the hub's global.json baseline, so the script still runs fetched on its own.
# The hub's tests/test_install_tools.py fails while it differs from that baseline, so a move of that baseline edits both.
readonly DOTNET_FLEET_LINE="10.0"

MODE="report"
DRY_RUN=false
JSON_OUTPUT=false
ASSUME_YES=false
WITH_OPTIONAL=false
APT_REFRESHED=false
APT_DIRTY=false
APT_LISTS_FAILED=false
DISTRO_ID=""
DISTRO_VERSION=""
CODENAME=""
IS_WSL=false
ARCH=""
SUDO=()
SELECTED=()
REQUESTED=()
REPO=""
declare -A REPO_PACKAGES=()
declare -A REPO_KEYS=()
NOTES=()
NOTE_TEXTS=()
FAILED=()
CHANGED=()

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
# Every command runs in the foreground, per that section's launcher case.
# The tools apt-get, dpkg, and the installers start do not stop cleanly on SIGTERM.
# A Ctrl-C that reaches this shell as well runs the trap once the running command returns.
# shellcheck disable=SC2317,SC2329  # The INT and TERM traps run it.
interrupted() {
    printf 'install-tools.sh: interrupted by SIG%s.\n' "$1" >&2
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
Usage: install-tools.sh [options] [tool ...]

Installs the host tools the fleet's repositories expect, from upstream where the distro package
trails upstream. With no tool named, every managed tool is selected except the ones --list marks
optional, which join it under --optional.

Actions, name one, default --report:
  -r, --report      Report installed and available versions, change nothing
  -i, --install     Install what is missing, leave an installed tool at its version
  -u, --upgrade     Install what is missing and upgrade what is behind
  -l, --list        List the managed tools and their package sets
      --sudo-timestamp
                    Share one sudo credential cache across this user's terminals
  -h, --help        Show this help

Options:
  -j, --json        Write the report as JSON rather than a table, for a program to read
  -n, --dry-run     Print the commands instead of running them
  -y, --yes         Do not prompt before changing the host, and retry a failed apt-get list read or
                    install once
  -o, --optional    Include the optional tools and the optional package sets, where a tool has one,
                    the older .NET SDK lines only where dotnet is also named
      --repo PATH   Include apt packages declared by PATH/host-tools.json

Versions read as apt versions for an apt-managed tool and as upstream versions for a standalone
binary, so a column compares like with like. A report reads the apt cache as it stands and does
not refresh it, so an available version is as current as the last apt update.

--json writes one object carrying the same rows: "schema" (2), "platform" ("linux"), "tools", one
entry per tool with "tool", "installed", "available", "source", "mechanism", "status" and that
tool's own "notes", and a top-level "notes" for what belongs to no tool. A version that was not
read is null. Like "source", "mechanism" names how this script manages the tool rather than where
the installed copy came from: "apt", which any apt upgrade moves, "binary", which only this script
moves, or "docker-desktop" for docker inside a WSL distribution, which it leaves to Docker Desktop.

--sudo-timestamp writes a sudoers drop-in for the invoking user alone, so one "sudo -v" covers
every terminal that user has open rather than only the one it ran in. It touches no tool.
Removing the file it names undoes it, and "update-alternatives --auto sudo" undoes the
implementation switch it asks for on a host whose sudo parses no timestamp_type.

Examples:
  install-tools.sh                       Report on every tool but the optional ones
  install-tools.sh --json                Report on the same tools, as JSON
  install-tools.sh --install             Install what is missing
  install-tools.sh --upgrade --yes       Bring the same tools current, no prompt
  install-tools.sh --upgrade node jq     Bring two tools current
  install-tools.sh --install --optional python dotnet
  install-tools.sh --upgrade --dry-run   Show what an upgrade would run
  install-tools.sh --install --repo ../my-repo
  install-tools.sh --sudo-timestamp      Share one sudo credential cache across terminals

Exit status 64 means an argument was refused, so nothing was changed. No other failure exits 64.
EOF
}

# --- Host ---

# Read the host identity, and refuse a host this script cannot install for.
# A Proxmox host reports itself as its Debian base, so it needs no case of its own.
detect_host() {
    [[ -r /etc/os-release ]] || die "/etc/os-release is not readable, cannot identify this host"

    # shellcheck disable=SC1091  # Host file, not present at lint time.
    . /etc/os-release

    DISTRO_ID="${ID:-}"
    DISTRO_VERSION="${VERSION_ID:-}"
    CODENAME="${VERSION_CODENAME:-}"
    if [[ $DISTRO_ID != "debian" && $DISTRO_ID != "ubuntu" ]]; then
        [[ " ${ID_LIKE:-} " == *" debian "* ]] ||
            die "Unsupported distribution \"${DISTRO_ID:-unknown}\", this script installs on Debian and Ubuntu based hosts"
        warn "Distribution \"$DISTRO_ID\" is Debian based but untested, treating it as Debian"
        DISTRO_ID="debian"
    fi

    command -v apt-get >/dev/null || die "apt-get not found, this script installs apt packages"
    ARCH=$(dpkg --print-architecture)

    # WSL has no kernel of its own, and docker there comes only from Docker Desktop's own WSL integration, never a native install.
    if grep -qi microsoft /proc/version 2>/dev/null || [[ -n ${WSL_DISTRO_NAME:-} ]]; then
        IS_WSL=true
    fi

    if [[ $EUID -ne 0 ]]; then
        command -v sudo >/dev/null || die "Not running as root and sudo is not installed"
        SUDO=(sudo)
    fi
}

# --- Execution ---

# Run a command, or print it under --dry-run.
# A read used to decide what to do runs either way, and only a command that changes the host goes through here.
run() {
    if [[ $DRY_RUN == true ]]; then
        printf '  [dry run] %s\n' "$*"
        return 0
    fi
    "$@"
}

run_root() { run "${SUDO[@]}" "$@"; }

confirm() {
    [[ $ASSUME_YES == true || $DRY_RUN == true ]] && return 0
    [[ -t 0 ]] || die "Not a terminal and --yes was not given, refusing to change the host unattended"
    local reply
    read -r -p "$1 [y/N] " reply
    [[ $reply == [yY] || $reply == [yY][eE][sS] ]]
}

# A minimal install carries no curl.
# Without this guard the caller sees "command not found" from inside a command substitution, which reads as an answer rather than as a failure.
# The retries wait out a server that refuses for up to a minute, and the limit also bounds a Retry-After it asks for.
# The exit status of curl can be 0 with no download when that Retry-After is past the limit, so the HTTP status decides.
# Once a server has outlasted the retries, a later download from it gets one try, so its outage costs that minute once.
# The address is the last argument.
fetch() {
    command -v curl >/dev/null || return 1
    local answer started=$SECONDS server="${!#}"
    server=${server#*://}
    local spent="$TMP_DIR/retries-spent.${server%%/*}"
    local -a retry=(--retry 6 --retry-max-time 60)
    [[ ! -e $spent ]] || retry=()
    # A retry cannot take back what a pipe already got, so a body with no -o goes through a file, which curl truncates.
    local -a body_to=()
    [[ " $* " == *" -o "* ]] || body_to=(-o "$TMP_DIR/body")
    if answer=$(curl -fsSL "${retry[@]}" --connect-timeout 10 --speed-limit 1 --speed-time 30 -w '\n%{http_code}' "${body_to[@]}" "$@") &&
        [[ ${answer##*$'\n'} == 2?? ]]; then
        if [[ ${#body_to[@]} -gt 0 ]]; then
            cat "$TMP_DIR/body" || return 1
        else
            printf '%s' "${answer%$'\n'*}"
        fi
        return 0
    fi
    ((SECONDS - started < 30)) || : >"$spent"
    return 1
}

# --- apt ---

apt_installed_version() {
    local version
    version=$(apt-cache policy "$1" 2>/dev/null | awk '/Installed:/ { print $2 }')
    [[ $version == "(none)" ]] && version=""
    printf '%s' "$version"
}

apt_candidate_version() {
    local version
    version=$(apt-cache policy "$1" 2>/dev/null | awk '/Candidate:/ { print $2 }')
    [[ $version == "(none)" ]] && version=""
    printf '%s' "$version"
}

apt_retry() {
    local status=0
    run_root apt-get "$@" || status=$?
    if [[ $status -eq 0 || $ASSUME_YES != true ]]; then
        return "$status"
    fi
    warn "apt-get $* failed (exit $status), a mirror still syncing is the usual cause"
    info "Waiting ${APT_RETRY_DELAY}s, then retrying once"
    sleep "$APT_RETRY_DELAY"
    if [[ $1 != "update" ]]; then
        run_root apt-get update "${APT_UPDATE_STRICT[@]}" || return
        APT_LISTS_FAILED=false
    fi
    run_root apt-get "$@"
}

# Refresh the apt lists, once per run, and again after a sources file changes.
apt_refresh() {
    [[ $APT_REFRESHED == true && $APT_DIRTY == false ]] && return 0
    if apt_retry update "${APT_UPDATE_STRICT[@]}"; then
        APT_LISTS_FAILED=false
    else
        warn "The package lists could not be read, so tools install from the lists already on disk until a later read succeeds"
        APT_LISTS_FAILED=true
    fi
    APT_REFRESHED=true
    APT_DIRTY=false
}

# Whether the package lists hold an index read from a repository, since apt otherwise takes the package from another source.
# The indextargets listing names only an index apt holds, so the answer holds across runs and for a repository two tools share.
apt_lists_hold() {
    local uri="$1" entries entry
    shift
    [[ $DRY_RUN == true ]] && return 0
    if [[ -z $uri ]]; then
        warn "Cannot tell which repository $* comes from, so it is not installed"
        return 1
    fi
    # shellcheck disable=SC2016  # $(REPO_URI) is apt's own format field, not a shell expansion.
    if ! entries=$(apt-get indextargets --format '$(REPO_URI)' 'Identifier: Packages'); then
        warn "Cannot ask apt which repositories its package lists hold, so $* is not installed"
        return 1
    fi
    while IFS= read -r entry; do
        [[ ${entry%/} == "${uri%/}" ]] && return 0
    done <<<"$entries"
    warn "The package lists hold nothing read from $uri, so $* is not installed from another source in its place. Run apt-get update, then run this again"
    return 1
}

# Install packages.
# Installing leaves an installed package at its version.
# So an apt upgrade of a tool the caller did not ask to upgrade cannot ride along.
# Upgrading passes everything to apt.
apt_install() {
    local from="" checked=false
    if [[ ${1:-} == "--from" ]]; then
        from="$2"
        checked=true
        shift 2
    fi
    local -a wanted=()
    local package
    for package in "$@"; do
        if [[ $MODE == "install" ]] && [[ -n $(apt_installed_version "$package") ]]; then
            continue
        fi
        wanted+=("$package")
    done
    [[ ${#wanted[@]} -eq 0 ]] && return 0

    apt_refresh
    if [[ $checked == true ]]; then
        apt_lists_hold "$from" "${wanted[@]}" || return 1
    fi
    apt_retry install -y "${wanted[@]}"
}

# Packages from a set that are not installed, one per line.
# Whether a package is installed is asked of dpkg rather than of apt, here and in the sibling scripts.
# This is because dpkg answers about the installed state while apt-cache also carries a candidate.
# It is also because dpkg and apt-cache disagree on a host whose lists are stale.
# The candidate is still what apt_candidate_version reports, since that is the question the report asks.
package_installed() {
    [[ $(dpkg-query -W -f='${db:Status-Status}' "$1" 2>/dev/null) == installed ]]
}

apt_missing() {
    local package
    for package in "$@"; do
        package_installed "$package" || printf '%s\n' "$package"
    done
    return 0
}

# Whether dpkg owns the file at a path, checking the path as given and, when that misses, its directory canonicalized.
# On a merged-usr host built after that host's own usrmerge, /bin and /sbin are symlinks into their /usr counterparts.
# A package on such a host records only the canonical /usr/bin or /usr/sbin spelling.
# A path spelled through the symlinked directory (/bin/jq) therefore answers "no path found" from dpkg-query -S.
# That holds even when /usr/bin/jq, the same file, is dpkg-owned.
# A package that predates that host's usrmerge keeps its file list under the pre-merge /bin or /sbin spelling instead.
# This is common on Debian bookworm and Ubuntu jammy/noble.
# The given path is therefore checked first rather than only a canonicalized one.
# Only the directory is canonicalized, never the file name.
# Resolving the leaf too would make a plain, unowned symlink that happens to point at a dpkg-owned file misreport as owned.
# One example is a hand-installed /usr/local/bin/jq -> /usr/bin/jq.
# Propagates dpkg-query's own exit status (0 owned, 1 not found, anything else an error) from whichever of the two lookups actually ran.
# A caller distinguishing them can therefore still do so.
dpkg_owns_path() {
    local path="$1" status dir canonical_dir
    dpkg-query -S "$path" >/dev/null 2>&1
    status=$?
    [[ $status -ne 1 ]] && return "$status"

    dir="${path%/*}"
    [[ $dir == "$path" ]] && return 1
    canonical_dir=$(realpath -e -- "$dir" 2>/dev/null) || return 1
    [[ $canonical_dir == "$dir" ]] && return 1

    dpkg-query -S "$canonical_dir/${path##*/}" >/dev/null 2>&1
}

# Return true when no dpkg package owns a path.
# A failed ownership query dies rather than reading as unowned, since a caller tells the operator to remove what this calls unowned.
path_is_unowned() {
    local path="$1" status=0
    dpkg_owns_path "$path" || status=$?
    case "$status" in
    0) return 1 ;;
    1) return 0 ;;
    *) die "Cannot determine dpkg ownership of $path" ;;
    esac
}

# Where PATH first resolves a command, when no dpkg package owns that file, or empty otherwise.
unowned_command_path() {
    local resolved
    resolved=$(type -P "$1" 2>/dev/null || true)
    [[ $resolved == /* ]] || return 0
    if path_is_unowned "$resolved"; then
        printf '%s' "$resolved"
    fi
}

# The command that removes a path by hand, with sudo where this user cannot write its directory.
removal_command() {
    local path="$1" elevate="" recurse=""
    [[ -w ${path%/*} ]] || elevate="sudo "
    [[ ! -d $path || -L $path ]] || recurse=" -r"
    printf '%srm%s %s' "$elevate" "$recurse" "$(hide_home "$(printf '%q' "$path")")"
}

# Install a package that displaces distro packages, asking apt what it would remove and putting that in front of the operator first.
# Asking apt beats naming the conflicts here, because the conflict set belongs to the upstream package and changes without notice.
# Orphaned dependencies are left for a later apt autoremove rather than swept here, since autoremove reaches the whole host.
apt_install_displacing() {
    local package="$1" from="$2"
    apt_refresh
    apt_lists_hold "$from" "$package" || return 1

    if [[ $DRY_RUN == true ]]; then
        info "[dry run] apt-get install -y $package, removals cannot be previewed until the repository is read"
        return 0
    fi

    # The simulation is what removals are previewed from.
    # A simulation that fails to run at all must therefore not read the same as a simulation that ran and found nothing to remove.
    local sim
    sim=$(apt-get -s install "$package" 2>&1) ||
        die "apt-get -s install $package failed, so removals cannot be previewed before the real install runs: $sim"

    local -a removals=()
    readarray -t removals < <(awk '/^Remv / { print $2 }' <<<"$sim")
    if [[ ${#removals[@]} -gt 0 ]]; then
        log "  Installing $package removes ${#removals[@]} package(s): ${removals[*]}"
        log "  Their dependencies are left installed, for a later apt autoremove to clean up"
        confirm "  Continue?" || die "Declined, $package left as it is"
    fi

    apt_retry install -y "$package"
}

# --- Repositories ---

# Install an apt signing keyring, and prove it is the key that signs the repository metadata rather than trusting the download on its own.
# An upstream that rotates or adds a signing key breaks a pinned fingerprint list but not this check.
# Returns 0 when the keyring changed, 1 when it did not, and 2 when the key or the metadata could not be downloaded.
install_keyring() {
    local url="$1" path="$2" release_url="$3" armored="$4"
    local staged
    staged="$TMP_DIR/$(basename "$path")"

    if [[ $armored == true ]]; then
        fetch -o "$staged.asc" "$url" || {
            warn "Cannot download the key at $url"
            return 2
        }
        gpg --dearmor <"$staged.asc" >"$staged" || die "Cannot dearmor the key at $url"
    else
        fetch -o "$staged" "$url" || {
            warn "Cannot download the key at $url"
            return 2
        }
    fi

    # The check is the reason to trust the key at all, so a host without gpgv stops here rather than installing the key unverified.
    # Prerequisites install it before any of this runs.
    command -v gpgv >/dev/null ||
        die "gpgv is not installed, so the key at $url cannot be checked against the repository it signs"
    fetch -o "$TMP_DIR/InRelease" "$release_url" || {
        warn "Cannot read the repository metadata at $release_url"
        return 2
    }
    gpgv --keyring "$staged" "$TMP_DIR/InRelease" >/dev/null 2>&1 ||
        die "The key at $url does not sign the repository at $release_url, refusing to trust it"

    if [[ -f $path ]] && cmp -s "$staged" "$path"; then
        return 1
    fi

    # Its callers run with errexit off and go on to install from this repository, so a failed write ends the run here.
    run_root install -d -m 0755 "$KEYRING_DIR" || die "Cannot create $KEYRING_DIR"
    run_root install -m 0644 "$staged" "$path" || die "Cannot install the keyring at $path"
    return 0
}

# Write a deb822 sources file, matching the format the rest of sources.list.d uses.
# Returns 0 when the file changed.
write_sources() {
    local name="$1" uris="$2" suites="$3" components="$4" keyring="$5"
    local path="$SOURCES_DIR/$name.sources"
    local content
    content=$(printf 'Types: deb\nURIs: %s\nSuites: %s\nComponents: %s\nArchitectures: %s\nSigned-By: %s\n' \
        "$uris" "$suites" "$components" "$ARCH" "$keyring")

    if [[ -f $path ]] && [[ "$(cat "$path")" == "$content" ]]; then
        return 1
    fi

    if [[ $DRY_RUN == true ]]; then
        info "[dry run] write $path"
        return 0
    fi

    # Its callers run with errexit off and go on to install from this repository, so a failed write ends the run here.
    printf '%s' "$content" | "${SUDO[@]}" tee "$path" >/dev/null || die "Cannot write $path"
    return 0
}

# What to do about a vendor's one-line source for a repository this script writes as a deb822 file, or empty without one.
# Apt refuses two entries for one repository that name different keyrings, and that refusal stops every apt call on the host.
one_line_source_finding() {
    local path="$SOURCES_DIR/$1.list"
    [[ -e $path ]] || return 0
    printf '%s is a one-line source for the repository this script configures in %s.sources, and apt refuses two entries for one repository that name different keyrings, so an install or upgrade writes nothing while it is there. Remove it by hand with: %s' \
        "$path" "$1" "$(removal_command "$path")"
}

# Register an upstream apt repository, unless a vendor's one-line source for it is still there.
register_apt_source() {
    local name="$1" key_url="$2" keyring="$3" release_url="$4" armored="$5" uris="$6" suites="$7" components="$8"
    local finding
    finding=$(one_line_source_finding "$name")
    if [[ -n $finding ]]; then
        warn "$finding"
        return 1
    fi
    local keyring_status=0
    install_keyring "$key_url" "$keyring" "$release_url" "$armored" || keyring_status=$?
    case "$keyring_status" in
    0) APT_DIRTY=true ;;
    1) ;;
    *) return 1 ;;
    esac
    if write_sources "$name" "$uris" "$suites" "$components" "$keyring"; then
        APT_DIRTY=true
    fi
    return 0
}

ensure_prerequisites() {
    local -a missing=()
    # The gpgv package is named on its own rather than left to gnupg, since the keyring check depends on it.
    readarray -t missing < <(apt_missing ca-certificates curl gnupg gpgv)
    [[ ${#missing[@]} -eq 0 ]] && return 0
    apt_refresh
    apt_retry install -y "${missing[@]}"
}

# --- Upstream releases ---

# The tag of a repository's current release.
# GitHub's "latest" slug redirects to it, which costs no API quota and needs no token.
github_latest_tag() {
    local repo="$1" url
    # The last line fetch reads is the status, so the address the redirect ended at comes before it.
    url=$(fetch -I -o /dev/null -w '%{url_effective}\n%{http_code}' "https://github.com/$repo/releases/latest") || return 1
    printf '%s' "${url##*/}"
}

verify_sha256() {
    local file="$1" name="$2" sums="$3" expected actual
    expected=$(awk -v name="$name" '$2 == name { print $1 }' "$sums")
    [[ -n $expected ]] || die "No checksum published for $name"
    actual=$(sha256sum "$file" | cut -d ' ' -f 1)
    [[ $actual == "$expected" ]] || die "Checksum mismatch for $name"
}

# --- git ---

git_source() { printf 'distro'; }
git_version() { apt_installed_version git; }
git_target() { apt_candidate_version git; }
git_install() { apt_install git; }

# --- gh ---

gh_source() { printf 'cli.github.com'; }
gh_version() { apt_installed_version gh; }
gh_target() { apt_candidate_version gh; }

gh_install() {
    ensure_prerequisites

    local uri="https://cli.github.com/packages"
    register_apt_source "github-cli" "$uri/githubcli-archive-keyring.gpg" \
        "$KEYRING_DIR/githubcli-archive-keyring.gpg" "$uri/dists/stable/InRelease" false \
        "$uri" "stable" "main" || return 1

    apt_install --from "$uri" gh
}

# --- jq ---

jq_source() { printf 'jqlang/jq'; }

jq_version() {
    command -v jq >/dev/null || return 0
    jq --version 2>/dev/null | sed 's/^jq-//'
}

jq_target() {
    local tag
    tag=$(github_latest_tag "jqlang/jq") || return 1
    printf '%s' "${tag#jq-}"
}

# The distro package stays installed and stays shadowed: /usr/local/bin precedes /usr/bin, so the upstream binary wins without removing a package another package may depend on.
jq_install() {
    local asset="jq-linux-$ARCH"
    fetch -o "$TMP_DIR/$asset" "https://github.com/jqlang/jq/releases/latest/download/$asset" || return 1
    fetch -o "$TMP_DIR/jq-sha256sum.txt" "https://github.com/jqlang/jq/releases/latest/download/sha256sum.txt" || return 1
    verify_sha256 "$TMP_DIR/$asset" "$asset" "$TMP_DIR/jq-sha256sum.txt"
    run_root install -m 0755 "$TMP_DIR/$asset" "$BIN_DIR/jq"
}

# --- git-restore-mtime ---

git_restore_mtime_source() { printf 'MestreLion/git-tools'; }

# Read the version out of the installed script rather than by running it.
# A host that is missing the python3 the script runs on then still reports what it has.
git_restore_mtime_version() {
    local path version
    path=$(command -v git-restore-mtime) || return 0
    version=$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$path" | head -1)
    if [[ -z $version ]]; then
        version=$(git restore-mtime --version 2>/dev/null | awk '{ print $NF }')
    fi
    printf '%s' "$version"
}

# Upstream attaches no asset to a release.
# The script is therefore taken from the tree at the latest release tag rather than from the default branch.
# A tag is a fixed revision that installs the same bytes twice.
# The branch is whatever it holds at the moment of the fetch.
# The version is read from the file that gets installed, so the reported version is the installed one either way.
git_restore_mtime_fetch() {
    local staged="$TMP_DIR/git-restore-mtime" tag
    [[ -s $staged ]] && return 0

    tag=$(github_latest_tag "MestreLion/git-tools") || return 1
    # A transfer cut off part way leaves a file the check above would take as whole.
    fetch -o "$staged" "https://raw.githubusercontent.com/MestreLion/git-tools/$tag/git-restore-mtime" || {
        rm -f "$staged"
        return 1
    }
}

git_restore_mtime_target() {
    git_restore_mtime_fetch || return 1
    sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$TMP_DIR/git-restore-mtime" | head -1
}

# Git runs any executable named git-* on the PATH as a subcommand, so this is all "git restore-mtime" needs.
git_restore_mtime_install() {
    # Upstream ships a python3 script, and a minimal server image carries no python at all.
    apt_install python3 || return 1

    git_restore_mtime_fetch || return 1
    run_root install -m 0755 "$TMP_DIR/git-restore-mtime" "$BIN_DIR/git-restore-mtime"
}

# --- node ---

node_source() { printf 'deb.nodesource.com'; }
node_version() { apt_installed_version nodejs; }
node_target() { apt_candidate_version nodejs; }

# The major release line upstream currently carries as LTS.
# Upstream's index is newest first, so the first entry naming an LTS codename belongs to the current LTS line.
node_lts_major() {
    local index="$TMP_DIR/node-index.json" version
    fetch -o "$index" "https://nodejs.org/dist/index.json" || return 1

    if command -v jq >/dev/null; then
        version=$(jq -r 'first(.[] | select(.lts != false)) | .version' "$index")
    else
        # One pass over the file rather than a pipeline, for the reasons below.
        # Upstream serves this index without spaces today and nothing promises that, so the whitespace JSON allows is tolerated.
        # A reader that stopped early would leave its producer writing to a closed pipe under pipefail.
        version=$(awk -v RS='}' '
            !found && /"lts"[[:space:]]*:[[:space:]]*"/ {
                if (match($0, /"version"[[:space:]]*:[[:space:]]*"v?[0-9]+/)) {
                    field = substr($0, RSTART, RLENGTH)
                    if (match(field, /[0-9]+/)) {
                        print substr(field, RSTART, RLENGTH)
                        found = 1
                    }
                }
            }' "$index")
    fi

    version="${version#v}"
    version="${version%%.*}"
    [[ $version =~ ^[0-9]+$ ]] || return 1
    printf '%s' "$version"
}

node_install() {
    ensure_prerequisites

    local major
    major=$(node_lts_major) || {
        warn "Cannot read the current LTS line from the upstream release index"
        return 1
    }

    local uri="https://deb.nodesource.com/node_$major.x"
    register_apt_source "nodesource" "https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key" \
        "$KEYRING_DIR/nodesource.gpg" "$uri/dists/nodistro/InRelease" true \
        "$uri" "nodistro" "main" || return 1

    # The upstream package carries npm itself and conflicts with the distro npm and nodejs-doc, so installing it displaces them.
    apt_install_displacing nodejs "$uri"
}

# --- python ---

python_source() { printf 'distro'; }
python_version() { apt_installed_version python3; }
python_target() { apt_candidate_version python3; }

python_packages() {
    local -a packages=("${PYTHON_PACKAGES[@]}")
    [[ $WITH_OPTIONAL == true ]] && packages+=("${PYTHON_OPTIONAL[@]}")
    printf '%s\n' "${packages[@]}"
}

python_install() {
    local -a packages=()
    readarray -t packages < <(python_packages)
    apt_install "${packages[@]}"
}

# --- ripgrep ---

ripgrep_source() { printf 'distro'; }
ripgrep_version() { apt_installed_version ripgrep; }
ripgrep_target() { apt_candidate_version ripgrep; }

ripgrep_install() { apt_install ripgrep; }

# --- uv ---

uv_source() { printf 'astral-sh/uv'; }

uv_version() {
    command -v uv >/dev/null || return 0
    uv --version 2>/dev/null | awk '{ print $2 }'
}

# Upstream tags without a leading v today, and the installed version never carries one, so the tag is normalized rather than trusted.
# A tag that gains a prefix would otherwise read as permanently outdated and re-download on every run.
uv_target() {
    local tag
    tag=$(github_latest_tag "astral-sh/uv") || return 1
    printf '%s' "${tag#v}"
}

# Upstream names its assets by rust target triple rather than by dpkg architecture.
uv_triple() {
    case "$ARCH" in
    amd64) printf 'x86_64-unknown-linux-gnu' ;;
    arm64) printf 'aarch64-unknown-linux-gnu' ;;
    armhf) printf 'armv7-unknown-linux-gnueabihf' ;;
    i386) printf 'i686-unknown-linux-gnu' ;;
    *) return 1 ;;
    esac
}

# Both binaries ship in one archive: uv resolves and runs projects, and uvx runs a tool without installing it into the project.
uv_install() {
    local triple asset
    triple=$(uv_triple) || die "Upstream publishes no uv build for $ARCH"
    asset="uv-$triple.tar.gz"

    fetch -o "$TMP_DIR/$asset" "https://github.com/astral-sh/uv/releases/latest/download/$asset" || return 1
    fetch -o "$TMP_DIR/$asset.sha256" "https://github.com/astral-sh/uv/releases/latest/download/$asset.sha256" || return 1
    verify_sha256 "$TMP_DIR/$asset" "$asset" "$TMP_DIR/$asset.sha256"

    tar -xzf "$TMP_DIR/$asset" -C "$TMP_DIR"
    run_root install -m 0755 "$TMP_DIR/uv-$triple/uv" "$BIN_DIR/uv"
    run_root install -m 0755 "$TMP_DIR/uv-$triple/uvx" "$BIN_DIR/uvx"
}

# --- docker ---

# Matches docker_install: a WSL distribution never reaches download.docker.com, so the report says where docker actually comes from there instead.
docker_source() {
    if [[ $IS_WSL == true ]]; then
        printf "Docker Desktop's WSL integration"
    else
        printf 'download.docker.com'
    fi
}

# Read directly from the CLI rather than from apt_installed_version docker-ce, unlike gh and node.
# On a WSL distribution using Docker Desktop's own WSL integration, docker is a working command with no docker-ce apt package behind it at all.
# Reading the apt package version would misreport that working install as absent.
# This also matches exactly what scripts/host_gate.py's own probes and pattern read, in the same order, so the two never disagree about one host.
# The daemon is asked first and its own banner is the fallback.
# This is because the docker on PATH inside a WSL distribution can be a separately packaged client talking to Docker Desktop's engine.
# It is also because the two carry different versions (a 29.1.3 client against a 29.7.2 engine was measured).
# A stopped or unreachable daemon makes the first reading exit non-zero, which is what the banner answers.
# So this reports the weaker number rather than nothing.
docker_version() {
    command -v docker >/dev/null || return 0
    local engine
    engine=$(docker version --format '{{.Server.Version}}' 2>/dev/null) || engine=""
    if [[ $engine =~ ^[0-9]+(\.[0-9]+)*$ ]]; then
        printf '%s' "$engine"
        return 0
    fi
    docker --version 2>/dev/null | sed -n 's/^Docker version \([0-9][0-9.]*\).*/\1/p'
}

# Stripped of the epoch and the Debian package revision apt_candidate_version otherwise carries (e.g. "5:29.7.2-1~debian.13~trixie").
# It therefore compares like for like against docker_version's plain reading rather than against dpkg's own packaging metadata.
# Only the native path reaches here.
# There the engine docker_version reports and the docker-ce package this reads are the same install.
# The two therefore remain comparable now that the engine is what it asks for.
docker_target() {
    local raw
    raw=$(apt_candidate_version docker-ce)
    [[ -z $raw ]] && return 0
    raw="${raw#*:}"
    printf '%s' "${raw%%-*}"
}

# Old and conflicting packages named here, per Docker's own uninstall list.
# Debian and Ubuntu never ship a package named docker-ce.
# So unlike gh and node there is no distro package the upstream one could be confused with.
# The function tool_configured therefore needs no entry for it.
docker_install() {
    # The only sanctioned source inside a WSL distribution is Docker Desktop's own WSL integration, confirmed with the maintainer as a hard rule with no override.
    # A native install here would run a second engine beside Desktop's.
    # So this is always a skip rather than an install, on the same pattern dotnet_feed uses for an architecture Microsoft's feed does not carry.
    if [[ $IS_WSL == true ]]; then
        warn "This is a WSL distribution, and docker here comes only from Docker Desktop's own WSL integration, never from installing docker-ce directly. Enable it in Docker Desktop under Settings, Resources, WSL integration, or check it from Windows with setup-wsl.ps1 -Status. Skipping the native install."
        # A skip is success only where the integration already answers, since --install/--upgrade otherwise exits 0 having neither installed docker nor found it working.
        command -v docker >/dev/null && return 0
        warn "docker is not on PATH here either, so Docker Desktop's WSL integration is not enabled for this distribution yet."
        return 1
    fi
    [[ -n $CODENAME ]] ||
        die "/etc/os-release names no VERSION_CODENAME, so the Docker apt repository's suite cannot be worked out"

    local -a conflicts=(docker.io docker-doc docker-compose docker-compose-v2 docker-buildx podman-docker containerd runc)
    local -a present=() held=()
    local pkg
    for pkg in "${conflicts[@]}"; do
        package_installed "$pkg" || continue
        if [[ $(dpkg-query -W -f='${db:Status-Want}' "$pkg" 2>/dev/null) == hold ]]; then
            held+=("$pkg")
        else
            present+=("$pkg")
        fi
    done
    if [[ ${#held[@]} -gt 0 ]]; then
        warn "Conflicting package(s) ${held[*]} are held, so nothing is removed and docker is not installed. Release the hold with apt-mark unhold ${held[*]}, or remove them by hand, then run this again."
        return 1
    fi
    ensure_prerequisites

    local uri="https://download.docker.com/linux/$DISTRO_ID"
    register_apt_source "docker" "$uri/gpg" \
        "$KEYRING_DIR/docker.gpg" "$uri/dists/$CODENAME/InRelease" true \
        "$uri" "$CODENAME" "stable" || return 1

    if [[ ${#present[@]} -gt 0 ]]; then
        # Checked before the removal, so an unread repository leaves the distro's packages in place.
        apt_refresh
        apt_lists_hold "$uri" docker-ce || return 1
        log "  Removing ${#present[@]} conflicting package(s): ${present[*]}"
        run_root apt-get remove -y "${present[@]}"
    fi

    apt_install --from "$uri" docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

    # Non-root use (usermod -aG docker $USER) is left to the operator, the same way this file leaves orphaned dependencies to a later apt autoremove.
    # This is because non-root use is a user/group choice rather than a question of whether the tool is present and current.
}

# --- dotnet ---

microsoft_feed_configured() {
    [[ -f "$SOURCES_DIR/microsoft-prod.sources" || -f "$SOURCES_DIR/microsoft-prod.list" ]]
}

# The repository Microsoft's own package configured, as apt reads it, or nothing while the feed is unconfigured.
microsoft_feed_uri() {
    local entries entry uri
    # shellcheck disable=SC2016  # $(SOURCESENTRY) and $(REPO_URI) are apt's own format fields, not shell expansions.
    entries=$(apt-get indextargets --no-release-info --format '$(SOURCESENTRY) $(REPO_URI)' 'Identifier: Packages') || return 0
    while read -r entry uri; do
        if [[ ${entry%:*} == "$SOURCES_DIR/microsoft-prod."* ]]; then
            printf '%s' "$uri"
            return 0
        fi
    done <<<"$entries"
}

microsoft_feed_arch() { [[ $ARCH == "amd64" ]]; }

microsoft_feed_pending() {
    microsoft_feed_configured && return 1
    microsoft_feed_arch || return 1
    case "$1" in
    powershell) return 0 ;;
    dotnet) [[ -z $(dotnet_sdk_latest) ]] ;;
    *) return 1 ;;
    esac
}

dotnet_source() {
    if microsoft_feed_configured || microsoft_feed_pending dotnet; then
        printf 'packages.microsoft.com'
    else
        printf 'distro'
    fi
}

# SDK packages apt can see, lowest major first.
# An empty result means no feed carries one yet.
dotnet_sdk_packages() {
    apt-cache search --names-only '^dotnet-sdk-[0-9]+\.[0-9]+$' 2>/dev/null | awk '{ print $1 }' | sort -V
}

dotnet_sdk_latest() { dotnet_sdk_packages | tail -1; }

# The fleet line's SDK package, printed only where the feed carries it.
dotnet_sdk_fleet() {
    local package
    while read -r package; do
        if [[ $package == "dotnet-sdk-$DOTNET_FLEET_LINE" ]]; then
            printf '%s' "$package"
            return 0
        fi
    done < <(dotnet_sdk_packages)
}

# The package the dotnet row reports on.
# The fleet line comes first, since a host holding only a newer line builds no repository on the fleet default.
dotnet_sdk_primary() {
    local package
    package=$(dotnet_sdk_fleet)
    [[ -n $package ]] || package=$(dotnet_sdk_latest)
    printf '%s' "$package"
}

dotnet_version() {
    local package
    package=$(dotnet_sdk_primary)
    [[ -n $package ]] || return 0
    apt_installed_version "$package"
}

dotnet_target() {
    local package
    package=$(dotnet_sdk_primary)
    [[ -n $package ]] || return 0
    apt_candidate_version "$package"
}

# Microsoft's feed is the fallback rather than the default, for these reasons:
#   - where the distro carries .NET, mixing the two feeds is what breaks a host
#   - Microsoft's feed carries amd64 only
dotnet_feed() {
    # The decision rests on what the distro feed carries, so it is made against lists that have been read at least once.
    # A host whose lists were never populated reports no SDK at all.
    # Adding Microsoft's feed to a distribution that ships its own is the mixing this exists to avoid.
    apt_refresh

    [[ -n $(dotnet_sdk_latest) ]] && return 0

    if ! microsoft_feed_arch; then
        warn "No .NET SDK in the distro feed and Microsoft's feed carries amd64 only, skipping dotnet on $ARCH"
        return 1
    fi

    # A host Microsoft publishes no feed for is a failed tool, which is status 2 so dotnet_install tells it from the architecture skip above.
    microsoft_feed || return 2
}

# Register Microsoft's apt repository, the feed powershell always needs and dotnet falls back to when the distro carries no SDK.
# The upstream deb is the whole registration, keyring and sources file in one, so this installs it rather than reimplementing it with install_keyring and write_sources.
microsoft_feed() {
    # The feed already configured is the fast path.
    # A repeat run, or a run selecting both dotnet and powershell, therefore does not re-install the deb.
    # Nor does it force the apt refresh this file reserves for a changed sources file.
    if microsoft_feed_configured; then
        return 0
    fi

    local deb="$TMP_DIR/packages-microsoft-prod.deb"
    # No published config for this host fails the tool and not the run.
    # The caller collects it, and the rest of the tools still run.
    if ! fetch -o "$deb" "https://packages.microsoft.com/config/$DISTRO_ID/$DISTRO_VERSION/packages-microsoft-prod.deb"; then
        warn "Microsoft publishes no feed for $DISTRO_ID $DISTRO_VERSION, or the download failed"
        return 1
    fi
    # Both callers run with errexit off, so a failed install ends the run here.
    # The missing feed above fails only the tool.
    run_root dpkg -i "$deb" || die "Cannot install Microsoft's feed from $deb"
    APT_DIRTY=true
    apt_refresh
}

# The default set is the fleet's SDK line and the newest line, one package where the two are the same.
# The fleet line is the default the hub's global.json baseline selects, so a host without it builds no repository on that default.
# The newest line is installed beside it, so a newer line stays an addition rather than a replacement.
# The optional set is every other SDK line the feed carries, for a host that has to build against more than one.
dotnet_install() {
    local feed_status=0
    dotnet_feed || feed_status=$?
    # Status 1 is the named architecture skip.
    # Any other failing status is a feed that could not be had, which fails the tool.
    if [[ $feed_status -eq 1 ]]; then
        return 0
    elif [[ $feed_status -ne 0 ]]; then
        return 1
    fi

    local -a from=()
    if microsoft_feed_configured; then
        from=(--from "$(microsoft_feed_uri)")
    fi

    local latest
    latest=$(dotnet_sdk_latest)
    if [[ -z $latest ]]; then
        warn "No .NET SDK package is available for $DISTRO_ID $DISTRO_VERSION"
        return 1
    fi

    local fleet
    fleet=$(dotnet_sdk_fleet)
    local -a packages=()
    if [[ -z $fleet ]]; then
        # The run carries on, so a stand-up on a distro that lags the fleet line still completes, and the warning and report name the gap.
        if [[ $(dotnet_source) == "packages.microsoft.com" ]]; then
            warn "Microsoft's feed carries no dotnet-sdk-$DOTNET_FLEET_LINE for $DISTRO_ID $DISTRO_VERSION, so a fleet .NET repository selecting it will not build here"
        else
            warn "The distro feed carries no dotnet-sdk-$DOTNET_FLEET_LINE, so a fleet .NET repository selecting it will not build here. Adding Microsoft's feed beside the distro's .NET packages is the mixing that breaks a host, so install that line by hand from a source that does not mix with them"
        fi
    else
        packages+=("$fleet")
    fi
    if [[ $latest != "$fleet" ]]; then
        packages+=("$latest")
    fi

    # The dotnet row reads the fleet line, so apply_tool's summary does not see the newest line move.
    # It is recorded here instead, where the newest line is a package of its own.
    # Without a fleet line the row reads the newest line itself, so apply_tool already records it.
    local before=""
    if [[ -n $fleet && $latest != "$fleet" ]]; then
        before=$(apt_installed_version "$latest")
    fi
    local row_before
    row_before=$(dotnet_version)

    # Each set is one apt_install, so apt's exit status is the function's.
    # That matters because apply_tool runs this function with set -e off, where a failed call in a sequence would be passed over.
    local default_status=0
    apt_install "${from[@]}" "${packages[@]}" || default_status=$?

    if [[ -n $fleet && $latest != "$fleet" ]]; then
        local now
        now=$(apt_installed_version "$latest")
        [[ $now == "$before" ]] || CHANGED+=("$latest ${before:--} -> ${now:--}")
    fi
    if [[ $default_status -ne 0 ]]; then
        local default_row_now
        default_row_now=$(dotnet_version)
        [[ $default_row_now == "$row_before" ]] || CHANGED+=("dotnet ${row_before:--} -> ${default_row_now:--}")
        return 1
    fi

    if dotnet_optional_selected; then
        local -a optional=()
        local package
        while read -r package; do
            if [[ $package != "$latest" && $package != "$fleet" ]]; then
                optional+=("$package")
            fi
        done < <(dotnet_sdk_packages)
        if [[ ${#optional[@]} -gt 0 ]]; then
            local -a optional_before=()
            for package in "${optional[@]}"; do
                optional_before+=("$(apt_installed_version "$package")")
            done
            local optional_status=0
            apt_install "${from[@]}" "${optional[@]}" || optional_status=$?
            local index now
            for index in "${!optional[@]}"; do
                now=$(apt_installed_version "${optional[$index]}")
                [[ $now == "${optional_before[$index]}" ]] || CHANGED+=("${optional[$index]} ${optional_before[$index]:--} -> ${now:--}")
            done
            if [[ $optional_status -ne 0 ]]; then
                local row_now
                row_now=$(dotnet_version)
                [[ $row_now == "$row_before" ]] || CHANGED+=("dotnet ${row_before:--} -> ${row_now:--}")
                return 1
            fi
        fi
    fi
}

dotnet_optional_selected() {
    [[ $WITH_OPTIONAL == true ]] || return 1
    local requested
    for requested in "${REQUESTED[@]}"; do
        [[ $requested == "dotnet" ]] && return 0
    done
    return 1
}

# --- powershell ---

powershell_source() { printf 'packages.microsoft.com'; }

powershell_version() { apt_installed_version powershell; }
powershell_target() { apt_candidate_version powershell; }

# The distro never carries a powershell package, so Microsoft's feed is the only source, and there is no dotnet-style mixing concern to decide against.
powershell_install() {
    if ! microsoft_feed_arch; then
        warn "Microsoft's feed carries amd64 only, skipping powershell on $ARCH"
        return 0
    fi

    microsoft_feed || return 1

    local uri
    uri=$(microsoft_feed_uri)
    apt_install --from "$uri" powershell
}

# --- op ---

op_source() { printf 'downloads.1password.com'; }
op_version() { apt_installed_version 1password-cli; }
op_target() { apt_candidate_version 1password-cli; }

# The repository's 386 and arm trees declare Go architecture names, which apt matches to no dpkg architecture.
op_arch_supported() {
    case "$ARCH" in
    amd64 | arm64 | armhf) return 0 ;;
    *) return 1 ;;
    esac
}

# The vendor's optional debsig step is skipped, since apt already checks the package against the signed InRelease.
# The 1Password desktop app's package writes this same sources file naming its own keyring, and a later install or upgrade of op writes it back.
op_install() {
    if ! op_arch_supported; then
        warn "1Password's repository carries amd64, arm64 and armhf only, skipping op on $ARCH"
        return 0
    fi

    ensure_prerequisites

    local uri="https://downloads.1password.com/linux/debian/$ARCH"
    register_apt_source "1password" "https://downloads.1password.com/linux/keys/1password.asc" \
        "$KEYRING_DIR/1password-archive-keyring.gpg" \
        "$uri/dists/stable/InRelease" true \
        "$uri" "stable" "main" || return 1

    apt_install --from "$uri" 1password-cli
}

# --- mc ---

mc_source() { printf 'distro'; }
mc_version() { apt_installed_version mc; }
mc_target() { apt_candidate_version mc; }
mc_install() { apt_install mc; }

# --- Tool dispatch ---

tool_function() {
    local tool="$1" suffix="$2"
    printf '%s_%s' "${tool//-/_}" "$suffix"
}

tool_command() {
    case "$1" in
    ripgrep) printf 'rg' ;;
    powershell) printf 'pwsh' ;;
    *) printf '%s' "$1" ;;
    esac
}

tool_sources_stem() {
    case "$1" in
    gh) printf 'github-cli' ;;
    node) printf 'nodesource' ;;
    docker) printf 'docker' ;;
    op) printf '1password' ;;
    *) return 1 ;;
    esac
}

# Whether a tool's upstream repository is in place.
# A tool installed while its sources file is absent reads as current against whatever apt already has.
# That is the one thing the report must not say, so it reads as unmanaged instead.
tool_configured() {
    case "$1" in
    # No distro carries 1password-cli, so the cases this guards for op are the vendor's one-line source and a .deb installed by hand.
    gh | node | op) [[ -f "$SOURCES_DIR/$(tool_sources_stem "$1").sources" ]] ;;
    powershell) microsoft_feed_configured || ! microsoft_feed_arch ;;
    *) return 0 ;;
    esac
}

tool_is_optional() {
    local tool
    for tool in "${OPTIONAL_TOOLS[@]}"; do
        [[ $tool == "$1" ]] && return 0
    done
    return 1
}

tool_effective_status() {
    local tool="$1" status
    status=$(tool_status "$2" "$3")
    if [[ $status == "current" || $status == "outdated" ]] && ! tool_configured "$tool"; then
        status="unmanaged"
    elif [[ $status == "unavailable" ]] && microsoft_feed_pending "$tool"; then
        status="unmanaged"
    fi
    printf '%s' "$status"
}

tool_status() {
    local installed="$1" target="$2"

    if [[ -z $target ]]; then
        [[ -n $installed ]] && printf 'unknown' || printf 'unavailable'
        return 0
    fi
    if [[ -z $installed ]]; then
        printf 'missing'
        return 0
    fi
    if [[ $installed == "$target" ]] || dpkg --compare-versions "$installed" ge "$target" 2>/dev/null; then
        printf 'current'
    else
        printf 'outdated'
    fi
}

# Puts $BIN_DIR first on PATH when the caller's PATH leaves it out, as a cron job's /usr/bin:/bin does.
# Every managed binary this script installs lives there.
# So without it a managed copy reads as missing.
# A distro copy then reads as the answer, with a false note that it shadows the managed one.
# A caller whose PATH names $BIN_DIR keeps its own order, so a copy ahead of it is still reported as the real shadow it is.
ensure_bin_dir_on_path() {
    local dir
    local -a path_dirs
    IFS=':' read -ra path_dirs <<<"$PATH"
    for dir in "${path_dirs[@]}"; do
        [[ $dir == / ]] || dir="${dir%/}"
        [[ $dir == "$BIN_DIR" ]] && return 0
        [[ $dir == /* && $dir -ef $BIN_DIR ]] && return 0
    done
    PATH="$BIN_DIR${PATH:+:$PATH}"
    export PATH
}

# Where PATH currently resolves $1 to, when that directory precedes $BIN_DIR, or empty otherwise.
# Walks PATH itself, since "type -P" answers with the same path whether that directory is ahead of $BIN_DIR or behind it.
tool_shadow_path() {
    local name="$1" dir candidate is_absolute
    local -a path_dirs
    IFS=':' read -ra path_dirs <<<"$PATH"
    for dir in "${path_dirs[@]}"; do
        # A trailing slash names the same directory, so strip it before comparing or building a path.
        # "/" itself is the one entry with none to strip.
        [[ $dir == / ]] || dir="${dir%/}"
        is_absolute=false
        [[ $dir == /* ]] && is_absolute=true
        [[ $dir == "$BIN_DIR" ]] && return 0
        # A doubled slash or a dot segment matches $BIN_DIR by identity, not by literal spelling.
        # Absolute only, so a relative entry can never short-circuit the walk past a real shadow.
        [[ $is_absolute == true && $dir -ef $BIN_DIR ]] && return 0
        # A relative PATH entry (".", "./bin") makes this relative to the caller's current directory, not a real shadow.
        # What this returns is named for removal by hand, so only an absolute path is ever trusted as one.
        candidate="${dir:-.}/$name"
        if [[ -x $candidate && -f $candidate ]]; then
            [[ $is_absolute == true ]] && printf '%s' "$candidate"
            return 0
        fi
    done
    return 0
}

# What to do about a copy that stands ahead of the one this script manages, one finding to a line, or empty without one.
# The copy stays, since removing it here could take the only copy before a replacement is in place.
tool_ahead_findings() {
    local tool="$1" name resolved
    case "$tool" in
    jq | uv | git-restore-mtime)
        local -a names=("$tool")
        [[ $tool != "uv" ]] || names+=(uvx)
        for name in "${names[@]}"; do
            resolved=$(tool_shadow_path "$name")
            [[ -z $resolved ]] || managed_ahead_finding "$tool" "$name" "$resolved"
        done
        ;;
    op)
        resolved=$(unowned_command_path op) || exit 1
        if [[ -n $resolved ]] && op_may_wrap "$resolved"; then
            if copy_runs "$resolved"; then
                printf '%s belongs to no apt package and comes first on the PATH. It can be a wrapper or a shim, so it stays and stops nothing\n' "$(hide_home "$resolved")"
            elif op_wrapper_waits; then
                printf '%s belongs to no apt package, comes first on the PATH, and does not run. It can be a wrapper that needs the 1password-cli package, so this copy fails op only if it still does not run once that package is installed\n' "$(hide_home "$resolved")"
            else
                printf '%s belongs to no apt package, comes first on the PATH, and does not run. It can be a wrapper or a shim, so repair or remove it by hand\n' "$(hide_home "$resolved")"
            fi
        fi
        unpackaged_copy_finding op
        ;;
    *) unpackaged_copy_finding "$tool" ;;
    esac
}

# Whether a copy, named by path or by command, runs.
# A git-restore-mtime from before 2022.07 refuses --version, so that one is asked for its help.
copy_runs() {
    local flag="--version"
    [[ ${1##*/} != "git-restore-mtime" ]] || flag="--help"
    "$1" "$flag" >/dev/null 2>&1 </dev/null
}

# Whether an op no package owns can be a wrapper around the package's own.
# One in $BIN_DIR is 1Password's manual install, and one in the package's directory stands where the package's own would.
op_may_wrap() {
    [[ $1 != "$BIN_DIR/op" && ! ${1%/*} -ef $PACKAGE_BIN_DIR ]]
}

# An op elsewhere can be a wrapper around the package's own, so one that does not run is judged only once the package is installed.
# Nothing waits for a package this script skips.
op_wrapper_waits() {
    [[ $(type -P op || true) != "$BIN_DIR/op" && -z $(op_version) && -z $(package_overwrites op) ]]
}

# Whether every command of a tool that a copy answers ahead of the managed one runs, for a tool with a finding.
copies_ahead_run() {
    local tool="$1" name path
    local -a names
    [[ $tool != "op" ]] || ! op_wrapper_waits || return 0
    names=("$(tool_command "$tool")")
    [[ $tool != "uv" ]] || names+=(uvx)
    for name in "${names[@]}"; do
        path="$name"
        if [[ $(tool_mechanism "$tool") == "binary" ]]; then
            path=$(tool_shadow_path "$name")
            [[ -n $path ]] || continue
        fi
        copy_runs "$path" || return 1
    done
}

# How to remove one copy by hand.
# A direct download lands in one of two directories here, and a copy anywhere else can belong to a package manager dpkg knows nothing of.
# A plain removal would leave that manager's record behind, and its next upgrade could put the copy back.
removal_advice() {
    local command
    command=$(removal_command "$1")
    if [[ $1 == "$BIN_DIR/"* || $1 == "$POWERSHELL_DIR" || $1 -ef "$POWERSHELL_DIR/pwsh" ]]; then
        printf 'with "%s"' "$command"
    else
        printf 'through the package manager that did the install, or with "%s" where none did' "$command"
    fi
}

# The version of one copy of a binary tool, read with that copy first on PATH.
copy_version() {
    local tool="$1" path="$2"
    if [[ ${path##*/} == "uvx" ]]; then
        "$path" --version 2>/dev/null | awk '{ print $2 }' || true
        return 0
    fi
    local PATH="${path%/*}:$PATH"
    "$(tool_function "$tool" version)" 2>/dev/null || true
}

# A downloaded tool is installed beside the other copy, so both are named, and the correction only once the managed one is in place.
managed_ahead_finding() {
    local tool="$1" name="$2" path="$3" managed="$BIN_DIR/$2" version correction=""
    version=$(copy_version "$tool" "$path")
    printf '%s (%s) comes first on the PATH, so a call to %s reaches it. ' "$(hide_home "$path")" "${version:-version not readable}" "$name"
    copy_runs "$path" || printf 'It does not run. '
    # Removing a distro package's own file would desync dpkg's database from the filesystem, so the fix there is the PATH order.
    if ! path_is_unowned "$path"; then
        correction="The other one belongs to a distro package, so to call the managed copy directly, put $BIN_DIR ahead of ${path%/*} on the PATH"
    fi
    if ! managed_copy_stands_alone "$name" "$path"; then
        printf '%s holds no copy of its own, and this script leaves the other one alone\n' "$managed"
        return 0
    fi
    version=$(copy_version "$tool" "$managed")
    printf 'The managed copy is %s (%s). %s\n' "$managed" "${version:-version not readable}" \
        "${correction:-To call it directly, remove the other one by hand $(removal_advice "$path")}"
}

# The apt package of a tool people also install by hand, or empty for any other tool and for an architecture with no package.
hand_installed_package() {
    case "$1" in
    ripgrep) printf 'ripgrep' ;;
    op) ! op_arch_supported || printf '1password-cli' ;;
    powershell) ! microsoft_feed_arch || printf 'powershell' ;;
    *) ;;
    esac
}

# A copy no package owns that answers ahead of a tool's apt package, or empty without one.
package_copy_ahead() {
    local tool="$1" resolved
    [[ -n $(hand_installed_package "$tool") ]] || return 0
    resolved=$(unowned_command_path "$(tool_command "$tool")") || exit 1
    [[ $tool == "op" ]] && op_may_wrap "$resolved" && return 0
    printf '%s' "$resolved"
}

# What installing a tool's apt package would overwrite that no package owns, one path to a line, or empty without any.
# An installed package already owns its files, so it has none.
# PowerShell's direct download shares the package's own directory, so one there counts wherever PATH points.
package_overwrites() {
    local tool="$1" path
    [[ -n $(hand_installed_package "$tool") && -z $("$(tool_function "$tool" version)") ]] || return 0
    path="$PACKAGE_BIN_DIR/$(tool_command "$tool")"
    if [[ -e $path || -L $path ]] && path_is_unowned "$path"; then
        printf '%s\n' "$path"
    fi
    # The binary is what is asked about, since dpkg-query -S answers about files.
    if [[ $tool == "powershell" && -e $POWERSHELL_DIR/pwsh ]] && path_is_unowned "$POWERSHELL_DIR/pwsh"; then
        printf '%s\n' "$POWERSHELL_DIR"
    fi
}

# What to do about a tool's copies no package owns, or empty without one.
# The package is installed beside a copy first, so removing that copy by hand never leaves the host without the tool.
unpackaged_copy_finding() {
    local tool="$1" command package resolved overwritten version broken="" path shown places="" steps=""
    package=$(hand_installed_package "$tool")
    command=$(tool_command "$tool")
    resolved=$(package_copy_ahead "$tool") || exit 1
    overwritten=$(package_overwrites "$tool") || exit 1
    [[ -n $resolved || -n $overwritten ]] || return 0

    while IFS= read -r path; do
        shown=$(hide_home "$path")
        places+="${places:+ and }$shown"
        steps+="${steps:+, and }$shown $(removal_advice "$path")"
    done <<<"${overwritten:-$resolved}"

    if [[ -n $resolved ]]; then
        version=$(answering_version "$command") || broken="It does not run. "
        printf 'A call to %s reaches %s (%s), which no apt package owns. %s' "$command" "$(hide_home "$resolved")" "${version:-version not readable}" "$broken"
    else
        copy_runs "$command" || printf 'A call to %s reaches none that runs. ' "$command"
    fi
    if [[ -n $overwritten ]]; then
        printf 'The %s package would overwrite %s, which no apt package owns, so this script skips the package. ' "$package" "$places"
        printf 'To install the package, remove by hand %s, then run: install-tools.sh --install %s. ' "$steps" "$tool"
        printf 'Until that install succeeds, %s works only if another copy of it stays on this host\n' "$command"
    elif [[ -n $("$(tool_function "$tool" version)") ]]; then
        printf 'The %s package is installed beside it. To use the package alone, remove by hand %s\n' "$package" "$steps"
    else
        printf 'To switch to the package, run: install-tools.sh --install %s. That installs %s beside this copy. Once it succeeds, remove by hand %s\n' "$tool" "$package" "$steps"
    fi
}

# The version the command on PATH gives, failing where it does not run.
answering_version() {
    local banner
    banner=$("$1" --version 2>/dev/null </dev/null) || return 1
    [[ ! $banner =~ [0-9]+(\.[0-9]+)+ ]] || printf '%s' "${BASH_REMATCH[0]}"
}

# Per-tool detail worth a line under the report: a package set that is part installed, or a feed that is not configured yet.
tool_note() {
    local tool="$1" finding findings
    local -a missing=()

    findings=$(tool_ahead_findings "$tool") || exit 1
    while IFS= read -r finding; do
        [[ -z $finding ]] || note "$tool" "$finding"
    done <<<"$findings"

    case "$tool" in
    python)
        local -a packages=()
        readarray -t packages < <(python_packages)
        readarray -t missing < <(apt_missing "${packages[@]}")
        if [[ ${#missing[@]} -gt 0 ]]; then
            note "python" "${#missing[@]} package(s) not installed: ${missing[*]}"
        fi
        if [[ $WITH_OPTIONAL == false ]]; then
            note "python" "optional set not selected: ${PYTHON_OPTIONAL[*]}"
        fi
        ;;
    dotnet)
        local -a sdks=()
        readarray -t sdks < <(dotnet_sdk_packages)
        if [[ ${#sdks[@]} -eq 0 ]]; then
            if ! microsoft_feed_arch; then
                note "dotnet" "no SDK package available, and Microsoft's feed carries amd64 only"
            elif microsoft_feed_configured; then
                note "dotnet" "no SDK package available although Microsoft's feed is configured, so the apt lists may need a refresh"
            else
                note "dotnet" "no SDK package available, Microsoft's feed is not configured"
            fi
        else
            local fleet latest
            fleet=$(dotnet_sdk_fleet)
            latest=$(dotnet_sdk_latest)
            if [[ -z $fleet ]]; then
                note "dotnet" "the feed carries no dotnet-sdk-$DOTNET_FLEET_LINE, the fleet default line"
            fi
            # The row reads the fleet line, so a pending upgrade of the newest line, also in the default set, is named here.
            # Without a fleet line the row reads the newest line itself, so its own status already says so.
            if [[ -n $fleet && $latest != "$fleet" ]]; then
                local have want
                have=$(apt_installed_version "$latest")
                want=$(apt_candidate_version "$latest")
                if [[ -n $have && $(tool_status "$have" "$want") == "outdated" ]]; then
                    note "dotnet" "$latest is at $have and the feed carries $want, --upgrade moves it"
                fi
            fi
            readarray -t missing < <(apt_missing "${sdks[@]}")
            if [[ ${#missing[@]} -gt 0 ]]; then
                note "dotnet" "SDK line(s) not installed: ${missing[*]}"
            fi
        fi
        ;;
    gh | node)
        finding=$(one_line_source_finding "$(tool_sources_stem "$tool")")
        if [[ -n $finding ]]; then
            note "$tool" "$finding"
        elif ! tool_configured "$tool"; then
            # A source saved under any other name is not looked for, so the note claims no more than the names it read.
            local name
            name=$(tool_sources_stem "$tool")
            note "$tool" "$SOURCES_DIR holds no $name.sources or $name.list, so unless another file there names the upstream repository, the available version is the distro's"
        fi
        ;;
    docker)
        if [[ $IS_WSL == true ]]; then
            note "docker" "this is a WSL distribution, docker here comes only from Docker Desktop's own WSL integration, never from installing docker-ce directly, so --install/--upgrade skip it"
            return 0
        fi
        finding=$(one_line_source_finding "$(tool_sources_stem docker)")
        [[ -z $finding ]] || note "docker" "$finding"
        ;;
    powershell)
        # Without the feed apt reads no powershell candidate, since the distro never carries the package, so the note says why no version is available.
        if ! microsoft_feed_arch; then
            note "powershell" "Microsoft's feed carries amd64 only, so no package is available on $ARCH"
            return 0
        fi
        if ! microsoft_feed_configured; then
            note "powershell" "Microsoft's repository is not configured, so apt reads no upstream version yet"
        fi
        ;;
    op)
        if ! op_arch_supported; then
            note "op" "1Password's repository carries no $ARCH build, so --install/--upgrade skip it and leave any copy in place"
            return 0
        fi
        finding=$(one_line_source_finding "$(tool_sources_stem op)")
        if [[ -n $finding ]]; then
            note "op" "$finding"
        elif ! tool_configured op; then
            note "op" "1Password's repository is not configured, so apt reads no upstream version yet"
        fi
        ;;
    *) ;;
    esac

    return 0
}

tool_mechanism() {
    case "$1" in
    jq | uv | git-restore-mtime) printf 'binary' ;;
    docker)
        if [[ $IS_WSL == true ]]; then
            printf 'docker-desktop'
        else
            printf 'apt'
        fi
        ;;
    *) printf 'apt' ;;
    esac
}

report() {
    # Wide enough for an Ubuntu backport version, which is the longest of these in practice.
    local format="%-18s %-26s %-26s %-22s %s\n"
    local -a rows=()
    if [[ $JSON_OUTPUT == false ]]; then
        # shellcheck disable=SC2059  # Format string is a constant defined above.
        printf "$format" "TOOL" "INSTALLED" "AVAILABLE" "SOURCE" "STATUS"
    fi

    if ! command -v curl >/dev/null; then
        note "report" "curl is not installed, so an upstream that is not an apt repository cannot be read yet"
    fi
    local report_notes=${#NOTES[@]}

    local tool installed target source mechanism status first
    for tool in "${SELECTED[@]}"; do
        first=${#NOTES[@]}
        if [[ -n ${REPO_PACKAGES[$tool]:-} ]]; then
            installed=$(apt_installed_version "${REPO_PACKAGES[$tool]}")
            target=$(apt_candidate_version "${REPO_PACKAGES[$tool]}")
            source="apt:${REPO_PACKAGES[$tool]}"
            mechanism="apt"
            status=$(tool_status "$installed" "$target")
        else
            installed=$("$(tool_function "$tool" version)" 2>/dev/null || true)
            target=$("$(tool_function "$tool" target)" 2>/dev/null || true)
            source=$("$(tool_function "$tool" source)")
            mechanism=$(tool_mechanism "$tool")
            status=$(tool_effective_status "$tool" "$installed" "$target")
        fi
        if [[ $JSON_OUTPUT == false ]]; then
            # shellcheck disable=SC2059  # Format string is a constant defined above.
            printf "$format" "$tool" "${installed:--}" "${target:--}" "$source" "$status"
        fi
        [[ -n ${REPO_PACKAGES[$tool]:-} ]] || tool_note "$tool"
        if [[ $JSON_OUTPUT == true ]]; then
            rows+=("$(printf '{"tool": %s, "installed": %s, "available": %s, "source": %s, "mechanism": %s, "status": %s, "notes": %s}' \
                "$(json_string "$tool")" "$(json_value "$installed")" "$(json_value "$target")" "$(json_string "$source")" \
                "$(json_string "$mechanism")" "$(json_string "$status")" "$(json_notes "$first" "${#NOTES[@]}")")")
        fi
    done

    if [[ $JSON_OUTPUT == true ]]; then
        local i sep=""
        printf '{\n  "schema": 2,\n  "platform": "linux",\n  "tools": ['
        for ((i = 0; i < ${#rows[@]}; i++)); do
            printf '%s\n    %s' "$sep" "${rows[i]}"
            sep=","
        done
        [[ ${#rows[@]} -eq 0 ]] || printf '\n  '
        printf '],\n  "notes": %s\n}\n' "$(json_notes 0 "$report_notes")"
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

# Whether $BIN_DIR holds a copy of its own beside the one ahead on PATH.
# A link there to that same file is not one, since removing the file would leave the link dangling and the host without the tool.
managed_copy_stands_alone() {
    local managed="$BIN_DIR/$1" ahead="$2"
    [[ -x $managed ]] || return 1
    [[ ! -L $managed || ! $managed -ef $ahead ]]
}

# The version an install or upgrade works from, which is the managed copy's own where another copy stands ahead of it on PATH.
# So the managed copy is installed and kept current beside that copy, and removing the other by hand never leaves the host without the tool.
tool_applied_version() {
    local tool="$1" shadow
    if [[ $(tool_mechanism "$tool") == "binary" ]]; then
        shadow=$(tool_shadow_path "$tool")
        if [[ -n $shadow ]]; then
            managed_copy_stands_alone "$tool" "$shadow" || return 0
            copy_version "$tool" "$BIN_DIR/$tool"
            return 0
        fi
    fi
    "$(tool_function "$tool" version)" 2>/dev/null || true
}

# Install or upgrade one tool.
# A tool whose install returns non-zero is collected rather than fatal, so one failure does not strand the rest of the run.
# A refusal is not a failure and does end the run.
# An unverifiable keyring, a checksum mismatch, or a declined prompt stops everything rather than being collected.
# This is because continuing past one would install something nobody vouched for.
# A failed keyring, sources, or Microsoft feed write stops everything too, since the next step installs from what it configures.
apply_tool() {
    local tool="$1" installed target status

    if [[ -n ${REPO_PACKAGES[$tool]:-} ]]; then
        local package="${REPO_PACKAGES[$tool]}"
        installed=$(apt_installed_version "$package")
        target=$(apt_candidate_version "$package")
        status=$(tool_status "$installed" "$target")
        if [[ $status == "current" || ($MODE == "install" && $status == "outdated") ]]; then
            log "$tool: $status at ${installed}, leaving it alone"
            return 0
        fi
        log "$tool: $status${target:+, apt carries $target}"
        apt_install "$package"
        local now
        now=$(apt_installed_version "$package")
        [[ $now == "$installed" ]] || CHANGED+=("$tool ${installed:--} -> ${now:--}")
        return 0
    fi

    # A download that cannot be read replaces nothing, so an installed copy stays, a shadowing one included.
    # An apt tool goes on, since its version can be unread only because the install registers its repository.
    target=$("$(tool_function "$tool" target)" 2>/dev/null || true)
    if [[ -z $target && $(tool_mechanism "$tool") == "binary" ]]; then
        installed=$("$(tool_function "$tool" version)" 2>/dev/null || true)
        if [[ -n $installed ]]; then
            warn "$tool: at ${installed}, leaving it alone, since the version upstream carries could not be read"
            return 0
        fi
    fi

    installed=$(tool_applied_version "$tool")
    status=$(tool_effective_status "$tool" "$installed" "$target")

    # A package set can be part installed while the tool that names it reads as current.
    # So python and dotnet always carry on into the install, and the mode decides what apt is asked to do.
    local package_set=false
    if [[ $tool == "python" || $tool == "dotnet" ]]; then
        package_set=true
    fi

    if [[ $package_set == false ]]; then
        if [[ $status == "current" ]]; then
            log "$tool: current at ${installed}, leaving it alone"
            return 0
        fi
        if [[ $MODE == "install" && $status == "outdated" ]]; then
            log "$tool: at ${installed}, upstream carries ${target}, leaving it alone"
            return 0
        fi
    fi

    if [[ $status == "current" ]]; then
        log "$tool: current at ${installed}, checking the package set"
    elif [[ $status == "unmanaged" && -z $installed && $tool == "dotnet" ]]; then
        log "$tool: no apt package is installed and Microsoft's feed is not configured, so this install refreshes apt and adds the feed only where the refreshed lists show no distro SDK"
    elif [[ $status == "unmanaged" && -z $installed ]]; then
        log "$tool: no apt package is installed and Microsoft's feed is not configured, so this install adds it where Microsoft publishes one for this release, unless a warning below names what stops it"
    elif [[ $status == "unmanaged" ]]; then
        # The available version is whatever apt already has until the managed source is written, so quoting it here could name the wrong upstream.
        if [[ $tool == "node" || $MODE == "upgrade" ]]; then
            log "$tool: installed without the sources file this script manages, so this run moves it to $("$(tool_function "$tool" source)"), unless a warning below names what stops it"
        else
            # An install leaves an installed package at its version, so the move waits for an upgrade.
            log "$tool: installed without the sources file this script manages, so this install configures the repository at $("$(tool_function "$tool" source)") and --upgrade moves it, unless a warning below names what stops it"
        fi
    else
        log "$tool: ${status}${target:+, upstream carries $target}"
    fi

    # Once this returns, apply names the copy, and fails the tool where that copy does not run.
    local kept copy
    kept=$(package_overwrites "$tool") || exit 1
    if [[ -n $kept ]]; then
        # The install is what refuses a vendor's one-line source, so one is named here, or it would show up only after the removal.
        if [[ $tool == "op" ]]; then
            kept=$(one_line_source_finding "$(tool_sources_stem op)")
            [[ -z $kept ]] || warn "op: $kept"
        fi
        return 0
    fi
    copy=$(package_copy_ahead "$tool") || exit 1

    if ! "$(tool_function "$tool" install)"; then
        warn "$tool failed"
        FAILED+=("$tool")
        return 0
    fi

    local now
    now=$(tool_applied_version "$tool")
    if [[ $now != "$installed" ]]; then
        CHANGED+=("$tool ${installed:--} -> ${now:--}")
    fi

    # Once this returns, apply names a copy that still answers first, so one the package now answers ahead of is named here.
    kept=$(package_copy_ahead "$tool") || exit 1
    if [[ -n $copy && -z $kept ]]; then
        warn "$tool: a call to $(tool_command "$tool") now reaches the package rather than $(hide_home "$copy"), which no apt package owns. That copy stays, so remove it by hand $(removal_advice "$copy")"
    fi
}

apply() {
    log "Selected: ${SELECTED[*]}"
    if [[ $DRY_RUN == true ]]; then
        log "Mode: $MODE (dry run)"
    else
        log "Mode: $MODE"
    fi
    log ""
    confirm "Change this host?" || die "Declined"
    log ""

    # Every tool reads an upstream over https, and a minimal image carries none of this.
    ensure_prerequisites

    local tool finding findings
    for tool in "${SELECTED[@]}"; do
        apply_tool "$tool"
        findings=$(tool_ahead_findings "$tool") || exit 1
        while IFS= read -r finding; do
            [[ -z $finding ]] || warn "$tool: $finding"
        done <<<"$findings"
        # Checked here rather than in apply_tool, so a tool left alone as current fails too.
        if [[ -n $findings && " ${FAILED[*]} " != *" $tool "* ]] && ! copies_ahead_run "$tool"; then
            FAILED+=("$tool")
        fi
    done

    log ""
    if [[ ${#CHANGED[@]} -gt 0 ]]; then
        log "Changed:"
        local entry
        for entry in "${CHANGED[@]}"; do
            info "$entry"
        done
    else
        log "Nothing changed"
    fi

    [[ $APT_LISTS_FAILED == true ]] && FAILED+=("apt-get update")
    if [[ ${#FAILED[@]} -gt 0 ]]; then
        log ""
        warn "Failed: ${FAILED[*]}"
        return 1
    fi
}

list_tools() {
    log "Managed tools:"
    local tool
    for tool in "${MANAGED_TOOLS[@]}"; do
        if [[ -n ${REPO_PACKAGES[$tool]:-} ]]; then
            printf '  %-18s apt:%s (repository)\n' "$tool" "${REPO_PACKAGES[$tool]}"
            continue
        fi
        # An optional tool is marked here, since --list shows the whole registry, and its line says what the default selection leaves out.
        if tool_is_optional "$tool"; then
            printf '  %-18s %s (optional)\n' "$tool" "$("$(tool_function "$tool" source)")"
        else
            printf '  %-18s %s\n' "$tool" "$("$(tool_function "$tool" source)")"
        fi
    done
    log ""
    log "Package sets:"
    info "python default  : ${PYTHON_PACKAGES[*]}"
    info "python optional : ${PYTHON_OPTIONAL[*]}"
    info "dotnet default  : dotnet-sdk-$DOTNET_FLEET_LINE, the fleet default line, and the newest line the feed carries"
    info "dotnet optional : every other SDK line the feed carries, with --optional and dotnet named"
}

load_repo_tools() {
    [[ -n $REPO ]] || return 0
    local declaration="$REPO/host-tools.json"
    [[ -f $declaration ]] || die_usage "--repo $REPO carries no host-tools.json"
    command -v jq >/dev/null || die "--repo needs jq to read constrained package metadata. Install the fleet tools first, then run this command again."

    local name package manager rows key
    rows=$(jq -r '
        if (.tools | type) != "array" then error("tools must be an array")
        elif any(.tools[]; .install.linux != null and ((.name | type) != "string" or .name == "")) then error("Linux install metadata needs a non-empty tool name")
        elif any(.tools[]; .install.linux != null and ((.install.linux | type) != "object" or (((.install.linux | keys_unsorted) - ["manager", "package"]) | length) != 0 or ((["manager", "package"] - (.install.linux | keys_unsorted)) | length) != 0)) then error("Linux install metadata accepts only manager and package")
        elif any(.tools[]; .install.linux != null and ((.install.linux.manager | type) != "string" or (.install.linux.package | type) != "string")) then error("Linux install metadata needs string manager and package values")
        else .tools[] | select(.install.linux != null) | [.name, .install.linux.manager, .install.linux.package] | @tsv
        end
    ' "$declaration") ||
        die "Cannot read constrained Linux install metadata from $declaration"
    [[ -n $rows ]] || return 0
    while IFS=$'\t' read -r name manager package; do
        [[ -n $name ]] || die "$declaration carries Linux install metadata without a non-empty tool name"
        if [[ $manager != "apt" || ! $package =~ ^[a-z0-9][a-z0-9+.-]*$ ]]; then
            die "$name has unsupported or unsafe Linux install metadata"
        fi
        key=${name,,}
        [[ -z ${REPO_KEYS[$key]+x} ]] || die "$declaration declares repository tool $name more than once"
        REPO_KEYS["$key"]="$name"
        REPO_PACKAGES["$name"]="$package"
        local known=false tool
        for tool in "${TOOLS[@]}"; do
            [[ ${tool,,} == "$key" ]] && known=true
        done
        [[ $known == false ]] || die "$name is already managed by the fleet installer and repository metadata cannot replace it"
        MANAGED_TOOLS+=("$name")
    done <<<"$rows"
}

resolve_selection() {
    if [[ ${#REQUESTED[@]} -eq 0 ]]; then
        SELECTED=("${MANAGED_TOOLS[@]}")
        if [[ $WITH_OPTIONAL == false ]]; then
            local -a filtered=()
            local tool
            for tool in "${SELECTED[@]}"; do
                tool_is_optional "$tool" || filtered+=("$tool")
            done
            SELECTED=("${filtered[@]}")
        fi
        return 0
    fi

    local tool requested known
    for requested in "${REQUESTED[@]}"; do
        known=false
        for tool in "${MANAGED_TOOLS[@]}"; do
            [[ $tool == "$requested" ]] && known=true
        done
        [[ $known == true ]] || die_usage "Unknown tool \"$requested\", --list names the managed tools"
    done
    for tool in "${MANAGED_TOOLS[@]}"; do
        for requested in "${REQUESTED[@]}"; do
            if [[ $tool == "$requested" ]]; then
                SELECTED+=("$tool")
            fi
        done
    done
}

# --- sudo timestamp ---

# The user whose credential cache this widens, which is the one who runs sudo rather than the one sudo runs as.
# Under sudo, $EUID is root's, and widening root's cache would leave the caller prompted in every terminal exactly as before.
sudo_target_user() {
    if [[ $EUID -ne 0 ]]; then
        id -un
        return 0
    fi
    [[ -n ${SUDO_USER:-} ]] ||
        die "Running as root with no invoking user to widen the cache for, run this as the user who runs sudo"
    printf '%s' "$SUDO_USER"
}

# The drop-in, scoped to one user, so every other account on this host keeps sudo's per-terminal default.
sudo_timestamp_content() {
    local user="$1"
    cat <<EOF
# Written by host-setup/linux/install-tools.sh --sudo-timestamp, and removing this file undoes it.
# One credential cache for $user across every terminal, so a "sudo -v" in one is what a program started in another runs under.
Defaults:$user timestamp_type=global
Defaults:$user timestamp_timeout=$SUDO_TIMESTAMP_TIMEOUT
EOF
}

# Every installed sudo implementation, as "sudo-path visudo-path".
# The original sudo hides behind update-alternatives wherever sudo-rs holds the link, and it is the alternative rather than the link that names it.
# The --query form prints each slave as "visudo /usr/sbin/visudo.ws", two space-separated fields with no colon, which is the shape the awk matches.
sudo_implementations() {
    command -v update-alternatives >/dev/null || return 0
    local query
    query=$(update-alternatives --query sudo 2>/dev/null) || return 0
    awk '$1 == "Alternative:" { alt = $2 } alt != "" && $1 == "visudo" { print alt, $2 }' <<<"$query"
}

# A visudo named by a bare name resolved to a path, since a Debian host keeps /usr/sbin off an unprivileged PATH.
# The name alone would read there as an implementation that is not installed.
sudo_visudo_path() {
    local name="$1" candidate
    if [[ $name == /* ]]; then
        printf '%s' "$name"
        return 0
    fi
    if candidate=$(command -v "$name" 2>/dev/null); then
        printf '%s' "$candidate"
        return 0
    fi
    for candidate in /usr/local/sbin /usr/sbin /sbin /usr/bin; do
        if [[ -x "$candidate/$name" ]]; then
            printf '%s' "$candidate/$name"
            return 0
        fi
    done
    return 1
}

# Whether an implementation parses the drop-in, asked of its own visudo rather than of a version number.
# Ubuntu ships sudo-rs as its default sudo from 25.10.
# Sudo-rs carries no timestamp_type at all, so a host can hold a sudo that rejects the one setting this writes.
sudo_parses() {
    local file="$1" checker
    checker=$(sudo_visudo_path "$2") || return 1
    "$checker" -cqf "$file" >/dev/null 2>&1
}

# What sudo itself reports as in effect, which is the only answer that accounts for the order it reads the drop-ins in.
# A read that needs a password prints nothing rather than waiting, since a run reaching here has already changed the host.
sudo_timestamp_report() {
    local user="$1" defaults="" effective=""

    if [[ $EUID -eq 0 ]]; then
        defaults=$(sudo -n -l -U "$user" 2>/dev/null) || defaults=""
    else
        defaults=$(sudo -n -l 2>/dev/null) || defaults=""
    fi
    # An unreadable list and a list naming no timestamp option are different answers, and only the raw read separates them.
    if [[ -z $defaults ]]; then
        info "Could not read the settings back, so check them with \"sudo -l\" as $user"
        return 0
    fi
    effective=$(grep -oE 'timestamp_(type|timeout)=[^, ]+' <<<"$defaults" | tr '\n' ' ') || effective=""
    effective="${effective% }"

    # A dry run reports the state it found rather than one this run reached, since nothing was written to reach it.
    if [[ $DRY_RUN == true ]]; then
        info "Set for $user as it stands: ${effective:-neither option, so one cache per terminal}"
        return 0
    fi

    if [[ $effective == *"timestamp_type=global"* ]]; then
        info "In effect for $user: $effective"
    elif [[ -z $effective ]]; then
        warn "sudo names no timestamp option for $user, so $SUDOERS_FILE is not being read"
    else
        warn "sudo reports \"$effective\" for $user, so something it reads after $SUDOERS_FILE overrides it"
    fi
}

# A username escaped for safe embedding in an ERE.
# A username can legally hold a regex metacharacter (a dot is common in a domain-joined account).
# Left unescaped, the metacharacter can match a different user's line as if it were this one's.
sudo_timestamp_user_re() {
    local user="$1" out="" i c
    for ((i = 0; i < ${#user}; i++)); do
        c="${user:i:1}"
        case "$c" in
        '.' | '[' | $'\\' | '^' | '$' | '(' | ')' | '*' | '+' | '?' | '{' | '}' | '|') out+="\\$c" ;;
        *) out+="$c" ;;
        esac
    done
    printf '%s' "$out"
}

# Share one sudo credential cache across a user's terminals, rather than sudo's default of one per terminal.
configure_sudo_timestamp() {
    local user staged
    user=$(sudo_target_user)
    id -u "$user" >/dev/null 2>&1 || die "This host has no account named \"$user\""

    log "Sudo timestamp: one credential cache for $user across every terminal, valid $SUDO_TIMESTAMP_TIMEOUT minutes"

    staged="$TMP_DIR/sudo-timestamp"
    sudo_timestamp_content "$user" >"$staged"

    # The implementation already in place is preferred, so a host carrying the original sudo changes nothing but the drop-in.
    local switch_to="" switch_checker="" alternative checker
    if ! sudo_parses "$staged" visudo; then
        while read -r alternative checker; do
            [[ -n $checker ]] || continue
            if sudo_parses "$staged" "$checker"; then
                switch_to="$alternative"
                switch_checker="$checker"
                break
            fi
        done < <(sudo_implementations)
        [[ -n $switch_to ]] ||
            die "No sudo on this host parses timestamp_type, which is the setting that shares one cache across terminals. sudo-rs carries no such setting, so install the original sudo with \"apt-get install sudo\" and run this again."
    fi

    # A parse error in any file sudo reads makes every sudo on the host fail.
    # The set is therefore proved to parse before this adds to it.
    "${SUDO[@]}" visudo -cq >/dev/null 2>&1 ||
        die "This host's sudoers does not parse as it stands, so fix that before adding to it (\"visudo -c\" names the file)"

    # An implementation this run would switch to has to parse the set as well.
    # This is because switching to one that cannot is what locks every user out.
    if [[ -n $switch_checker ]]; then
        "${SUDO[@]}" "$switch_checker" -cq >/dev/null 2>&1 ||
            die "$switch_to does not parse this host's sudoers, so switching to it would lock every user out. This host is unchanged."
    fi

    local own_current=false
    "${SUDO[@]}" cmp -s "$staged" "$SUDOERS_FILE" 2>/dev/null && own_current=true

    # Another file setting either option is named rather than merged into.
    # This is because which one wins is the order sudo reads them in, and not something this can decide.
    local elsewhere status=0
    # A name holding a dot or ending in a tilde is one sudo skips, this run's own staged file included.
    # A setting in it is therefore an override sudo never reads.
    # Grep's own "no match" exit (1) is folded to 0 inside the privileged shell.
    # So the status sudo hands back distinguishes only "sudo could not even run this" from "the scan ran".
    # It never distinguishes grep's ordinary no-match case from a sudo failure that also happens to exit 1.
    # shellcheck disable=SC2016  # $1/$2 are meant for the inner sh -c script, not this outer shell.
    elsewhere=$("${SUDO[@]}" sh -c '
        out=$(grep -rnsE "$1" --exclude="*.*" --exclude="*~" --exclude="$2" /etc/sudoers /etc/sudoers.d 2>&1)
        rc=$?
        printf %s "$out"
        [ "$rc" -eq 1 ] && exit 0
        exit "$rc"
    ' _ '^[[:space:]]*Defaults.*timestamp_(type|timeout)' "${SUDOERS_FILE##*/}") || status=$?
    if [[ $status -ne 0 ]]; then
        die "Scanning /etc/sudoers and /etc/sudoers.d for other timestamp_type/timestamp_timeout entries failed: $elsewhere"
    fi

    # Only this user's own entry conflicts with what this run writes.
    # A different user's entry, or one with no user named at all, is reported below and stops nothing.
    local -a conflicts=()
    if [[ -n $elsewhere ]]; then
        local user_re
        user_re=$(sudo_timestamp_user_re "$user")
        readarray -t conflicts < <(grep -E "Defaults:${user_re}[[:space:]]+.*timestamp_(type|timeout)=" <<<"$elsewhere" | awk -F: '{print $1}' | sort -u)
    fi

    # A conflict still reaches the die below even when this run's own file needs no change.
    # This is because silently returning here would report success over a same-user conflict.
    if [[ $own_current == true && ${#conflicts[@]} -eq 0 ]]; then
        log "$SUDOERS_FILE already carries exactly this, leaving it alone"
        sudo_timestamp_report "$user"
        return 0
    fi

    if [[ -n $elsewhere ]]; then
        warn "A timestamp option is already set elsewhere, and the file sudo reads last wins:"
        local line
        while read -r line; do
            info "$line"
        done <<<"$elsewhere"
    fi

    if [[ ${#conflicts[@]} -gt 0 ]]; then
        local file
        for file in "${conflicts[@]}"; do
            if [[ $file == "${SUDOERS_FILE%/*}"/* ]]; then
                info "Take $user's timestamp option out of $file with: sudo visudo -f $(printf '%q' "$file")"
                info "Where that file sets nothing else, remove it instead with: sudo rm $(printf '%q' "$file")"
            else
                info "Take $user's timestamp option out of $file with: sudo visudo"
            fi
        done
        die "${conflicts[*]} already sets $user's timestamp option, so this run changed nothing. Correct it by hand as named above, then run this again."
    fi

    if [[ -n $switch_to ]]; then
        log "The sudo this host runs parses no timestamp_type, and $switch_to does"
        info "Switching the alternative changes which sudo implementation every user on this host runs"
        info "\"update-alternatives --auto sudo\" puts that back"
    fi
    confirm "Change this host?" || die "Declined, leaving the host unchanged"

    if [[ -n $switch_to ]]; then
        run_root update-alternatives --set sudo "$switch_to"
        # Each implementation keeps its own credential cache, so the switch invalidates the one this run was using.
        info "The cached credential does not carry across the switch, so the next step may ask for a password"
    fi

    # A drop-in whose name holds a dot is one sudo skips.
    # So the content lands under such a name, is proved where it will be read, and only then is renamed over.
    # Renaming is atomic, which a copy into place is not, and a half-written file in that directory locks every user out of sudo.
    local pending="${SUDOERS_FILE%/*}/.${SUDOERS_FILE##*/}.pending"
    run_root install -m 0440 -o root -g root "$staged" "$pending"
    if [[ $DRY_RUN == false ]]; then
        "${SUDO[@]}" visudo -cqf "$pending" >/dev/null 2>&1 || {
            run_root rm -f "$pending"
            die "The staged drop-in does not parse where sudo would read it, so this host is unchanged"
        }
    fi
    run_root mv "$pending" "$SUDOERS_FILE"

    if [[ $DRY_RUN == true ]]; then
        sudo_timestamp_report "$user"
        return 0
    fi

    "${SUDO[@]}" visudo -cq >/dev/null 2>&1 ||
        die "sudoers stopped parsing once this run's changes landed. Remove $SUDOERS_FILE from a root shell to restore sudo."

    log "Wrote $SUDOERS_FILE"
    sudo_timestamp_report "$user"
}

# --- Entry ---

parse_args() {
    local -a actions=()

    while [[ $# -gt 0 ]]; do
        case "$1" in
        -r | --report) actions+=(report) ;;
        -i | --install) actions+=(install) ;;
        -u | --upgrade) actions+=(upgrade) ;;
        -l | --list) actions+=(list) ;;
        --sudo-timestamp) actions+=(sudo-timestamp) ;;
        -j | --json) JSON_OUTPUT=true ;;
        -n | --dry-run) DRY_RUN=true ;;
        -y | --yes) ASSUME_YES=true ;;
        -o | --optional) WITH_OPTIONAL=true ;;
        --repo)
            [[ $# -gt 1 && -n $2 ]] || die_usage "--repo needs a path"
            REPO="$2"
            shift
            ;;
        -h | --help)
            usage
            exit 0
            ;;
        -*) die_usage "Unknown option \"$1\", --help lists the options" ;;
        *)
            REQUESTED+=("$1")
            ;;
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

    # The sudo-timestamp refusal needs the whole set of tool names a run asked for, so it is checked after the loop rather than inside it.
    if [[ $MODE == "sudo-timestamp" && ${#REQUESTED[@]} -gt 0 ]]; then
        die_usage "--sudo-timestamp changes the host rather than a tool, so it takes no tool, and \"${REQUESTED[*]}\" names one"
    fi

    return 0
}

main() {
    ensure_bin_dir_on_path
    parse_args "$@"
    if [[ $MODE != "sudo-timestamp" ]]; then
        load_repo_tools
        resolve_selection
    fi

    if [[ $MODE == "list" ]]; then
        list_tools
        exit 0
    fi

    detect_host

    case "$MODE" in
    report) report ;;
    install | upgrade) apply ;;
    sudo-timestamp) configure_sudo_timestamp ;;
    esac
}

main "$@"
