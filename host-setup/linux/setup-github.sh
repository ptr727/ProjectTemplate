#!/bin/bash

# Sets up git and GitHub on a host: the SSH key, the git configuration, and commit signing.
# Every step is idempotent, so a re-run repairs a half configured host rather than duplicating what is already there.
#
# The public key is registered twice, once as an authentication key and once as a signing key.
# Both are gates rather than suggestions.
# Where gh is already logged in with the admin:public_key and admin:ssh_signing_key scopes, the script registers each through gh ssh-key add.
# Where the host already has an ssh identity GitHub accepts, that identity must answer as gh's account too.
# GitHub refuses an authentication key in use on another account, and the signing add follows only an authentication add that took.
# Logging gh in stays interactive and is never run from here.
# Where gh cannot register the key, the script stops at each registration and prints the key to paste and where to paste it.
# That covers no gh login, a login missing the scopes, and a host identity answering as another account.
# The script checks afterwards that the registration took.
# It reads gh's own key lists where gh listed or added the signing key this run and the host also answers as gh's account.
# It reads the keys GitHub publishes for the account otherwise.

set -Eeuo pipefail

readonly KEY="$HOME/.ssh/id_ed25519"
readonly ALLOWED_SIGNERS="$HOME/.config/git/allowed_signers"

# Writing the tilde form leaves an already configured host untouched, because of the following.
#   - Git expands a leading tilde in a path setting.
#   - The hosts already configured by hand hold the tilde form.
# File operations use the expanded paths above, since the shell does not expand a tilde inside a variable.
# shellcheck disable=SC2088  # The tilde is meant to stay literal here, git is what expands it.
readonly KEY_SETTING="~/.ssh/id_ed25519.pub"
# shellcheck disable=SC2088  # As above.
readonly ALLOWED_SIGNERS_SETTING="~/.config/git/allowed_signers"
readonly KEY_SETTINGS_URL="https://github.com/settings/ssh/new"

# The command that sets gh's git protocol, named in the report as the remedy and run by the opt-in flag.
# A per-host value outranks the global one, and gh auth login writes one, so the global form alone can leave https.
readonly GH_PROTOCOL_COMMAND=(gh config set git_protocol ssh --host github.com)

# The command that adds the key scopes to a gh login, named wherever a missing scope is the likely cause.
readonly GH_SCOPE_COMMAND="gh auth refresh -h github.com -s admin:public_key,admin:ssh_signing_key"

# The identity the maintainer's commits carry, used only where the host names none of its own.
readonly DEFAULT_NAME="Pieter Viljoen"
readonly DEFAULT_EMAIL="ptr727@users.noreply.github.com"

NAME=""
EMAIL=""

MODE="status"
DRY_RUN=false
ASSUME_YES=false
GITHUB_USER=""
MANAGED_KEY_AUTHENTICATES=false
GH_SIGNING_LISTED=false
GH_AUTH_LISTED=false
GH_SIGNING_PENDING=false
GH_AUTH_PENDING=false
GH_ACCOUNT=""
PUB_FILE="$KEY.pub"
GENERAL_USER=""
GENERAL_PROBED=false
KEY_REGISTERED=false
SHARED_CHECKOUT=""
GH_SSH_PROTOCOL=false
SUDO=()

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
    printf 'setup-github.sh: interrupted by SIG%s.\n' "$1" >&2
    trap - "$1"
    kill -s "$1" "$$"
}
trap on_exit EXIT
trap 'interrupted INT; exit 130' INT
trap 'interrupted TERM; exit 143' TERM

# --- Output ---

log() { printf '%s\n' "$*"; }
info() { printf '  %s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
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

ok() { printf '  [ ok ] %s\n' "$*"; }
missing() { printf '  [    ] %s\n' "$*"; }

usage() {
    cat <<'EOF'
Usage: setup-github.sh [options]

Sets up git and GitHub on this host: the SSH key, the git configuration, and commit signing.

Actions, name one, default --status:
  -s, --status      Report what is set up and what is not, change nothing
  -c, --configure   Create the key, apply the configuration, and check both registrations
  -h, --help        Show this help

Options:
  -n, --dry-run     Print the commands instead of running them
  -y, --yes         Do not prompt before changing the host
      --name NAME   Name for git commits
      --email MAIL  Email for git commits
      --shared-checkout PATH
                    Configure a checkout that several accounts share, at PATH. This turns off git's
                    ownership check for that path, so it is named rather than assumed: a host one
                    account uses needs it for nothing. "*" applies it to every path on the host,
                    which is the broadest form and is reported as such.
      --gh-ssh-protocol
                    With --configure, set the git protocol gh uses for github.com to ssh. Without
                    it gh's protocol is only reported, --configure included, because rewriting a
                    working authentication setup is the operator's call.

The identity comes from --name and --email, or from what this host already carries, or from the
default the maintainer commits under, in that order. A host configured for somebody else keeps its
own identity rather than being quietly rewritten.

The same key is registered twice, once as an authentication key and once as a signing key:
authentication reaches private repositories, signing is what marks a commit verified. Where gh is
already logged in with the admin:public_key and admin:ssh_signing_key scopes, --configure registers
whichever is missing through gh ssh-key add, provided any ssh identity the host already has
answers as gh's account too. GitHub refuses an authentication key already in use on another
account, and the signing key is added only after the authentication key took. Logging gh in is
never run for you, and
gh auth refresh -h github.com -s admin:public_key,admin:ssh_signing_key adds the scopes. Where gh
cannot register the key, --configure stops at each registration and prints what to paste. That
covers no login, missing scopes, and a host identity answering as an account other than gh's,
whose warning names both. Each registration is checked, so a run says whether it took rather
than assuming it.

Exit status 64 means an argument was refused, so nothing was changed. No other failure exits 64.
EOF
}

# --- Execution ---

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

# --- Prerequisites ---

package_installed() {
    [[ $(dpkg-query -W -f='${db:Status-Status}' "$1" 2>/dev/null) == installed ]]
}

prerequisites_missing() {
    local package
    for package in git openssh-client ca-certificates curl; do
        package_installed "$package" || printf '%s\n' "$package"
    done
    return 0
}

ensure_prerequisites() {
    local -a packages=()
    readarray -t packages < <(prerequisites_missing)
    [[ ${#packages[@]} -eq 0 ]] && return 0

    # Everything above this point works anywhere.
    # Installing is the first step that does not, so a host without apt is told that rather than meeting a missing command part way through.
    command -v apt-get >/dev/null ||
        die "apt-get not found, and installing ${packages[*]} needs it. Install them with this host's package manager, then run this again."

    step "Installing ${packages[*]}"
    run_root apt-get update
    run_root apt-get install -y "${packages[@]}"
}

# --- Key ---

# Without the private key a real run generates a new pair over any public key left behind.
# So a dry run reads that leftover as no key, since its registrations say nothing about the key the run registers.
public_key_ready() { [[ -f $PUB_FILE ]] && [[ $DRY_RUN == false || $MODE == status || -f $KEY ]]; }

# The key as its type and body, without the trailing comment.
# That is the form both of GitHub's published lists carry:
#   - The .keys endpoint publishes two fields per line.
#   - The signing keys API keeps the comment in a separate title field rather than in the key.
# A local public key carries three fields, so a comparison that skipped this would never match.
key_body() {
    public_key_ready || return 1
    awk '{ print $1" "$2 }' "$PUB_FILE"
}

ensure_key() {
    if [[ -f $KEY && -f $KEY.pub ]]; then
        return 0
    fi

    # A private key with no public half is the harder case, because everything downstream reads the public one:
    #   - The registration paste.
    #   - The allowed signers entry.
    #   - Both registration checks.
    # The public key is derived from the private key rather than the pair being regenerated, since regenerating would invalidate a key that is already registered.
    if [[ -f $KEY ]]; then
        step "Deriving the missing public key from the private key"
        # The key is derived into the run's own directory first, so a failed derivation, such as a mistyped passphrase, leaves no empty public key behind.
        # An empty one would pass the check above on every later run and never be derived again.
        ssh-keygen -y -f "$KEY" >"$TMP_DIR/id_ed25519.pub"
        if [[ $DRY_RUN == true ]]; then
            info "[dry run] ssh-keygen -y -f $KEY > $KEY.pub"
            # The checks below then read the key a real run registers, from a copy that leaves the host untouched.
            PUB_FILE="$TMP_DIR/id_ed25519.pub"
            return 0
        fi
        chmod 644 "$TMP_DIR/id_ed25519.pub"
        mv "$TMP_DIR/id_ed25519.pub" "$KEY.pub"
        return 0
    fi

    step "Creating an SSH key"
    info "Generating one asks for a passphrase"
    run mkdir -p "$HOME/.ssh"
    run chmod 700 "$HOME/.ssh"
    run ssh-keygen -t ed25519 -f "$KEY"
}

# The first enrollment is the one moment a substituted host key would be accepted for good, and every later connection trusts whatever was recorded here.
# So what github.com offers is checked against the fingerprints GitHub publishes before it is written down.
# A check that cannot run is a refusal rather than a warning, since recording an unchecked key is what this prevents.
ensure_known_host() {
    ssh-keygen -F github.com >/dev/null 2>&1 && return 0

    step "Trusting the github.com host key"

    local scanned offered published fingerprint
    scanned=$(ssh-keyscan github.com 2>/dev/null) || die "github.com did not answer a host key scan"
    [[ -n $scanned ]] || die "github.com offered no host key"

    offered=$(ssh-keygen -lf - <<<"$scanned" | awk '{ print $2 }' | sed 's/^SHA256://' | sort -u)
    published=$(fetch "https://api.github.com/meta" |
        tr ',' '\n' | sed -n 's/.*"SHA256_[A-Z0-9]*": *"\([^"]*\)".*/\1/p' | sort -u) || published=""
    [[ -n $published ]] ||
        die "Cannot read the host key fingerprints GitHub publishes, so the key it offered cannot be checked. Compare it by hand against https://docs.github.com/authentication/keeping-your-account-secure/githubs-ssh-key-fingerprints and record it with ssh-keyscan."

    while read -r fingerprint; do
        grep -qxF "$fingerprint" <<<"$published" ||
            die "github.com offered a host key GitHub does not publish (SHA256:$fingerprint), so it is not being recorded"
    done <<<"$offered"
    info "The offered host key matches what GitHub publishes"

    run mkdir -p "$HOME/.ssh"
    # The shell owns the redirect, and this file belongs to the user, so no elevation is involved.
    if [[ $DRY_RUN == true ]]; then
        info "[dry run] record the checked host key in $HOME/.ssh/known_hosts"
        return 0
    fi
    printf '%s\n' "$scanned" >>"$HOME/.ssh/known_hosts"
}

# --- GitHub, read only ---

# Every probe refuses to write a host key.
# So asking whether authentication works cannot enroll github.com behind the reader's back, and a status run stays a read-only action.
# Enrolling the host key is ensure_known_host's job, in configure mode, where changing the host is the point.
#
# A status run also refuses to prompt, since it may be run unattended and a passphrase prompt would hang it.
# Configure may prompt, because of the following.
#   - A passphrase for a key with no agent is a question only the operator can answer.
#   - Configure is already an interactive action.
ssh_probe() {
    local -a opts=(-o StrictHostKeyChecking=yes -o ConnectTimeout=10)
    if [[ $MODE == "status" ]]; then
        opts+=(-o BatchMode=yes)
    fi
    # shellcheck disable=SC2029  # These are ssh's own options and its target, not a remote command.
    ssh "${opts[@]}" "$@"
}

# Authentication over SSH, which also names the account answering.
# GitHub always closes the session, so the greeting is the result rather than the exit code.
github_auth_user() {
    greeting_user "$(ssh_probe -T git@github.com 2>&1 || true)"
}

# The same answer kept for the run in GENERAL_USER, since in configure mode the probe may prompt for a passphrase.
# Only an authentication add can change it, and register_through_gh clears GENERAL_PROBED after one.
probe_general_user() {
    if [[ $GENERAL_PROBED == false ]]; then
        GENERAL_USER=$(github_auth_user)
        GENERAL_PROBED=true
    fi
}

# The account a greeting names, empty where it names none.
greeting_user() {
    printf '%s' "$1" | sed -n 's/^Hi \([^!]*\)!.*/\1/p'
}

deploy_key_greeting() { [[ $1 == */* ]]; }

# The same question asked of the managed key alone.
# The ssh client offers the default identity files and an agent's keys besides whatever is named.
# So a host carrying another account's key authenticates as that account, and every check below would then be asking about the wrong one.
# IdentitiesOnly is not enough by itself, since the default files count as configured identities.
#
# That isolation is also why this is a second probe rather than a replacement.
# A host reaching GitHub through a proxy or over port 443 needs the config this probe discards.
# So a failure here means the managed key did not answer, rather than that the host cannot reach GitHub.
github_auth_user_managed() {
    [[ -f $KEY ]] || return 1
    greeting_user "$(ssh_probe -F /dev/null -o IdentitiesOnly=yes -i "$KEY" -T git@github.com 2>&1 || true)"
}

# Prefer the account the managed key belongs to, since that is the one the registration checks are about.
# Say so when the host answers as somebody else.
resolve_github_user() {
    local general managed
    probe_general_user
    general="$GENERAL_USER"
    managed=$(github_auth_user_managed || true)

    MANAGED_KEY_AUTHENTICATES=false
    if [[ -n $managed ]]; then
        MANAGED_KEY_AUTHENTICATES=true
        GITHUB_USER="$managed"
        if [[ -n $general && $general != "$managed" ]]; then
            warn "This host authenticates as $general with another key, while the managed key belongs to $managed"
        fi
        return 0
    fi

    GITHUB_USER="$general"
    return 0
}

# A key not created yet, or a deploy key's greeting naming a repository rather than an account, has no published list to read.
published_list_applies() { public_key_ready && ! deploy_key_greeting "$GITHUB_USER"; }

# GitHub publishes both key lists for an account.
# So a registration can be checked from the host without a token and without the browser that made it.
# Each fetch is captured before it is searched rather than piped into the search.
# Under pipefail a search that stops at its first match leaves the fetch writing to a closed pipe.
# So a key that is registered reports itself as missing on any list long enough for the timing to matter.
# Each returns 0 registered, 1 not registered, and 2 when the answer could not be read at all.
# The third is not the second.
# A momentary failure to reach GitHub reported as "not registered" sends the reader to register a key that is already there.
github_auth_key_registered() {
    local body keys
    published_list_applies || return 1
    body=$(key_body) || return 2
    keys=$(fetch "https://github.com/$GITHUB_USER.keys") || return 2
    grep -qxF "$body" <<<"$keys"
}

github_signing_key_registered() {
    local body payload matches keys rc=0
    published_list_applies || return 1
    body=$(key_body) || return 2
    payload=$(fetch "https://api.github.com/users/$GITHUB_USER/ssh_signing_keys") || return 2

    # An account with no signing key returns an empty list, so grep matches nothing and exits 1.
    # Under pipefail that became the pipeline's status and mapped to "could not be read", which reported a definite no as a network problem and skipped the registration prompt.
    # An account with no signing key is exactly the account this function exists to prompt.
    # Grep's 1 is therefore an empty list and only a higher status is a failure to read.
    matches=$(grep -oE '"key": *"[^"]*"' <<<"$payload") || rc=$?
    ((rc <= 1)) || return 2
    keys=$(sed 's/"key": *"//; s/"$//' <<<"$matches")

    grep -qxF "$body" <<<"$keys"
}

# The paste is the fallback where gh cannot register the key, so this prints what to paste and where, then stops.
# The consequence of not registering differs per caller, so each says its own rather than this saying one for all.
# Authentication failing stops everything that reaches GitHub.
# Signing not being registered stops nothing locally.
# A host authenticating with another key is working and not managed.
registration_needed() {
    local kind="$1" type="$2"
    log ""
    log "The key is not registered for $kind. This step happens in a browser:"
    info "1. Open $KEY_SETTINGS_URL"
    info "2. Set the key type to \"$type key\""
    info "3. Paste the key below, and give it this host's name"
    log ""
    # A dry run reports what it would create rather than creating it, so the key this block exists to print may not be there.
    # Reaching for it anyway ends the run on a cat error, at the one line the reader came for.
    if public_key_ready; then
        cat "$PUB_FILE"
    else
        info "There is no key to paste yet. A run that is not a dry run generates a new pair at $KEY, replacing any public key left there, and prints that public key here."
    fi
    log ""
}

# The lists gh itself returns show both kinds for the logged in account, and are not the cached public lists.
# So they answer right after a registration, and a lagging public list cannot cause a second add or a false paste.
# Each returns 0 registered, 1 not registered, and 2 when the answer could not be read.
# A row holds the title, the key and then the kind, and only the fields after the key are read for the kind.
gh_key_registered() {
    local kind="$1" body key listing
    # The ssh-key commands take no host flag and act on gh's default host, so GH_HOST pins them to the github.com account checked above.
    local -x GH_HOST=github.com
    body=$(key_body) || return 2
    key=$(awk '{ print $2 }' <<<"$body")
    listing=$(gh ssh-key list) || return 2
    # A row starts with its title and then the key, so the kind is looked for only in the fields after those.
    # A host titled after a kind then cannot pass for that kind's registration.
    awk -F '\t' -v key="$key" -v kind="$kind" '
        index($2, key) { for (i = 3; i <= NF; i++) if ($i == kind) found = 1 }
        END { exit !found }' <<<"$listing" && return 0

    # A token without admin:ssh_signing_key still lists the authentication keys and exits 0, leaving the signing rows out.
    # So a signing row missing from gh's list is asked of the list GitHub publishes for gh's account before it reads as missing.
    # A public list that cannot be read leaves it missing, since gh's own listing answered and an add that is not needed is refused harmlessly.
    if [[ $kind == "signing" && -n $GH_ACCOUNT ]]; then
        GITHUB_USER="$GH_ACCOUNT" github_signing_key_registered && return 0
    fi
    return 1
}

gh_lists_keys() {
    local -x GH_HOST=github.com
    gh ssh-key list >/dev/null
}

# Where gh's own list showed the signing key this run, or this run's gh add of it succeeded, gh's lists are the check.
# The public lists may lag either one.
# Everywhere else the public lists are the check, so a login missing scopes or a gh listing that fails cannot hide a registered key.
# Anything short of gh's yes is the public check's to answer.
# So a GitHub that cannot be reached still reads as unknown rather than as missing.
signing_registration_state() {
    # The list gh returns speaks for gh's account alone, so it answers only where this host answers as that account.
    if [[ $GH_SIGNING_LISTED == true && $GITHUB_USER == "$GH_ACCOUNT" ]] && gh_key_registered signing; then
        return 0
    fi
    github_signing_key_registered
}

mark_registration_pending() {
    [[ $1 == "signing" ]] && GH_SIGNING_PENDING=true
    [[ $1 == "authentication" ]] && GH_AUTH_PENDING=true
    return 0
}

# Registers one kind of key through gh, for an account gh is already logged in as.
# The kind is "authentication" or "signing", which is also gh's own --type value.
# The second argument is gh_key_registered's answer for that kind, read once by the caller so the gate and the add act on one listing.
# KEY_REGISTERED says whether the key is registered or now is, so the next kind may follow.
# It always returns 0, since a caller under set -e would end the run on a refusal.
# A refused registration, such as a token without the scope, is a warning that names the remedy and never ends the run.
register_through_gh() {
    local kind="$1" registered_rc="$2" title
    # The ssh-key commands take no host flag and act on gh's default host, so GH_HOST pins them to the github.com account checked above.
    local -x GH_HOST=github.com
    KEY_REGISTERED=false
    # A dry run before the key exists has nothing to read or register, so it says what a real run would do.
    if ! public_key_ready; then
        if [[ $DRY_RUN == true ]]; then
            info "[dry run] gh ssh-key add $KEY.pub --type $kind"
            mark_registration_pending "$kind"
        fi
        KEY_REGISTERED=true
        return 0
    fi
    case "$registered_rc" in
    0)
        info "Already registered as the $kind key"
        KEY_REGISTERED=true
        return 0
        ;;
    2)
        warn "gh could not list its keys, so whether the $kind key is registered is unknown. A login missing the admin:public_key or admin:ssh_signing_key scope is one cause, and $GH_SCOPE_COMMAND adds them."
        return 0
        ;;
    esac

    # Bash sets this itself, so a host image without the hostname command still names its key.
    title="$HOSTNAME"
    if run gh ssh-key add "$KEY.pub" --title "$title" --type "$kind"; then
        if [[ $DRY_RUN == false ]]; then
            info "Registered as the $kind key through gh, titled $title"
            [[ $kind == "signing" ]] && GH_SIGNING_LISTED=true
            # The host's own answer may now be this key, so the next probe asks again.
            [[ $kind == "authentication" ]] && GENERAL_PROBED=false && GH_AUTH_LISTED=true
        else
            mark_registration_pending "$kind"
        fi
        KEY_REGISTERED=true
        return 0
    fi
    warn "gh could not register the $kind key. A missing scope is one cause, and $GH_SCOPE_COMMAND adds the scopes it needs. The key being in use on another account is the other."
    return 0
}

# Whether gh may register the key for its account, warning with the reason and returning 1 where it may not.
# A key on another account needs no check here, since GitHub refuses the authentication add and the signing add follows only one that took.
gh_registration_allowed() {
    local account="$1"
    # The gh CLI can hold several accounts, so its active one is not proof of the account this host is meant for.
    # A host whose existing ssh identity answers as another account is told so before anything is written, rather than after.
    # A host with no identity GitHub accepts names no account here, so it is unaffected.
    local general
    probe_general_user
    general="$GENERAL_USER"
    # A deploy key greets as owner/repository, which names no account, so it is not an identity to compare.
    deploy_key_greeting "$general" && general=""
    if [[ -n $general && $general != "$account" ]]; then
        warn "gh is logged in as $account, while this host's ssh identity answers as $general, so the key was not registered through gh. Log gh in as the intended account and re-run, or use the paste the checks below print for any registration still missing."
        return 1
    fi
    return 0
}

# Registers both keys through gh where gh is logged in, before the checks that read them.
# Not being logged in, or not having gh, is the paste's case, so it is silent here and the checks below report it.
# The login itself is interactive and stays the operator's, so it is never run from here.
# The authentication key goes first, and a refusal there skips the signing key, since a refusal can mean the key belongs elsewhere.
# A key gh already lists as both kinds leaves nothing to write.
# So the gate is not asked, and a configured host is told to paste nothing.
register_keys_through_gh() {
    command -v gh >/dev/null || return 0
    local account auth_rc=0 signing_rc=0
    account=$(gh_account)
    [[ -n $account ]] || return 0
    GH_ACCOUNT="$account"

    gh_key_registered authentication || auth_rc=$?
    gh_key_registered signing || signing_rc=$?
    # What gh's list shows is kept before the gate, so a refusal below does not throw it away for the checks after it.
    ((auth_rc == 0)) && GH_AUTH_LISTED=true
    ((signing_rc == 0)) && GH_SIGNING_LISTED=true
    # A listing gh cannot read is most often a login without the key scopes.
    # So the scope remedy is the answer here, rather than the ssh probe's.
    # A dry run before the key exists has no key to list, which is a different case.
    # It goes on to say what a real run would do.
    if ((auth_rc == 2)) && public_key_ready; then
        register_through_gh authentication 2
        return 0
    fi
    # A dry run with no key yet still asks whether gh can list keys, since a real run that cannot registers nothing.
    if [[ $DRY_RUN == true ]] && ! public_key_ready && ! gh_lists_keys; then
        warn "gh could not list its keys, so a real run registers nothing through gh. A login missing the admin:public_key or admin:ssh_signing_key scope is one cause, and $GH_SCOPE_COMMAND adds them."
        return 0
    fi
    if ((auth_rc != 0 || signing_rc != 0)) && ! gh_registration_allowed "$account"; then
        return 0
    fi

    step "Registering the key through gh, logged in as $account"
    register_through_gh authentication "$auth_rc"
    if [[ $KEY_REGISTERED == true ]]; then
        register_through_gh signing "$signing_rc"
    fi
}

# --- git configuration ---

git_config_get() { git config --global --get "$1" 2>/dev/null || true; }

# Set a value only where it differs, so a re-run is silent rather than rewriting the same file.
git_config_set() {
    local key="$1" value="$2" current
    current=$(git_config_get "$key")
    [[ $current == "$value" ]] && return 1

    run git config --global "$key" "$value"
    return 0
}

# The safe.directory setting is multi valued, so setting it again appends a duplicate rather than replacing it.
git_config_add_once() {
    local key="$1" value="$2"
    # A match that stops early in a pipeline fails git's write, which pipefail then reports as no match.
    local existing
    existing=$(git config --global --get-all "$key" 2>/dev/null) || true
    grep -qxF -- "$value" <<<"$existing" && return 1

    run git config --global --add "$key" "$value"
    return 0
}

# The flag wins, then whatever the host already carries, then the default.
# Reading the host first is what keeps a machine configured for somebody else from being rewritten by a run meant to be safe to repeat.
# Reading the host first is also why the defaults are not written into the variables at the top.
resolve_identity() {
    local existing

    if [[ -z $NAME ]]; then
        existing=$(git_config_get "user.name")
        NAME="${existing:-$DEFAULT_NAME}"
    fi
    if [[ -z $EMAIL ]]; then
        existing=$(git_config_get "user.email")
        EMAIL="${existing:-$DEFAULT_EMAIL}"
    fi
}

configure_git() {
    step "Configuring git"

    resolve_identity
    info "Identity: $NAME <$EMAIL>"

    local changed=0
    git_config_set "user.name" "$NAME" && changed=$((changed + 1))
    git_config_set "user.email" "$EMAIL" && changed=$((changed + 1))
    git_config_set "credential.helper" "cache --timeout=3600" && changed=$((changed + 1))

    if [[ $changed -eq 0 ]]; then
        info "Already configured"
    else
        info "$changed setting(s) written"
    fi
    return 0
}

# A checkout several accounts share needs two settings that are relaxations rather than defaults, so they are applied only for a path the caller names.
# The safe.directory setting turns off the ownership check git added to stop a repository owned by someone else running its hooks as you.
# Widening that setting to every path on a host is a different decision from widening it to one directory that is known to be shared.
# A host with one account needs neither, which is why nothing here runs without the flag.
configure_shared_checkout() {
    [[ -n $SHARED_CHECKOUT ]] || return 0

    step "Configuring the shared checkout at $SHARED_CHECKOUT"

    local changed=0
    git_config_set "core.sharedRepository" "group" && changed=$((changed + 1))
    git_config_add_once "safe.directory" "$SHARED_CHECKOUT" && changed=$((changed + 1))

    if [[ $SHARED_CHECKOUT == "*" ]]; then
        warn "safe.directory is set to every path on this host, which turns the ownership check off everywhere"
    elif [[ ! -d $SHARED_CHECKOUT ]]; then
        info "$SHARED_CHECKOUT does not exist yet, and the setting waits for it"
    fi

    if [[ $changed -eq 0 ]]; then
        info "Already configured"
    else
        info "$changed setting(s) written"
    fi
    return 0
}

configure_signing() {
    step "Configuring commit signing"

    local changed=0
    git_config_set "gpg.format" "ssh" && changed=$((changed + 1))
    git_config_set "user.signingkey" "$KEY_SETTING" && changed=$((changed + 1))
    git_config_set "commit.gpgsign" "true" && changed=$((changed + 1))
    git_config_set "tag.gpgsign" "true" && changed=$((changed + 1))
    git_config_set "gpg.ssh.allowedSignersFile" "$ALLOWED_SIGNERS_SETTING" && changed=$((changed + 1))

    # The allowed signers file is what verifies a signature locally, and it is appended to rather than rewritten, since it can carry other identities.
    local entry
    entry="$EMAIL namespaces=\"git\" $(public_key_ready && cat "$PUB_FILE" 2>/dev/null || true)"
    if ! grep -qxF "$entry" "$ALLOWED_SIGNERS" 2>/dev/null; then
        run mkdir -p "$(dirname "$ALLOWED_SIGNERS")"
        if [[ $DRY_RUN == true ]]; then
            info "[dry run] append this host's key to $ALLOWED_SIGNERS"
        else
            printf '%s\n' "$entry" >>"$ALLOWED_SIGNERS"
        fi
        changed=$((changed + 1))
    fi

    if [[ $changed -eq 0 ]]; then
        info "Already configured"
    else
        info "$changed setting(s) written"
    fi
    return 0
}

# Sign a commit in a throwaway repository and verify it.
# This proves the configuration end to end, which reading the settings back cannot.
# A wrong allowed signers entry reads as correct and fails only when a signature is checked.
signing_works() {
    local repo="$TMP_DIR/signing-check"
    rm -rf "$repo"
    mkdir -p "$repo"
    git init -q "$repo" 2>/dev/null || return 1
    git -C "$repo" commit -q --allow-empty -m "signing check" >/dev/null 2>&1 || return 1
    git -C "$repo" verify-commit HEAD >/dev/null 2>&1
}

# --- GitHub CLI ---

# The account gh acts as on github.com, empty when it is not logged in or the active account's token is broken.
# Not being logged in is an answer rather than a failure, so the exit status is not the result.
# Each entry marks whether it is active, and only the active one is what gh runs as, whichever account is listed first.
gh_account() {
    local auth
    # Before 2.57 gh has no --active, and its full listing marks the active entry the same way.
    if gh auth status --active --help >/dev/null 2>&1; then
        auth=$(gh auth status --active --hostname github.com 2>&1 || true)
    else
        auth=$(gh auth status --hostname github.com 2>&1 || true)
    fi
    awk '/Logged in to [^ ]+ account |Failed to log in to / { entry = $0; next }
        /- Active account: true/ {
            if (entry ~ /Logged in to /) {
                sub(/.*Logged in to [^ ]+ account /, "", entry)
                sub(/ .*/, "", entry)
                print entry
            }
            exit
        }' <<<"$auth"
}

# Read for the host, since a per-host value outranks the global one in what gh repo clone and gh pr checkout use.
gh_protocol() {
    gh config get git_protocol --host github.com 2>/dev/null || true
}

# Reported, and set only by --gh-ssh-protocol, since rewriting a working authentication setup is the operator's call.
report_gh() {
    log ""
    log "GitHub CLI"
    if ! command -v gh >/dev/null; then
        missing "gh installed, which install-tools.sh --install gh provides"
        return 0
    fi

    local account protocol
    account=$(gh_account)
    if [[ -n $account ]]; then
        ok "authenticated as $account"
    else
        missing "authenticated, log in with: gh auth login --hostname github.com --git-protocol ssh"
        # Setting the protocol before a login breaks gh's login state, so the login is the one remedy named.
        missing "git protocol is ssh, unchecked until gh is logged in, and the login above sets it"
        return 0
    fi

    protocol=$(gh_protocol)
    if [[ $protocol == "ssh" ]]; then
        ok "git protocol is ssh"
    elif [[ -n $protocol ]]; then
        missing "git protocol is ssh, it is $protocol, set it with: ${GH_PROTOCOL_COMMAND[*]}, or --configure --gh-ssh-protocol"
    else
        missing "git protocol is ssh, gh did not report one, set it with: ${GH_PROTOCOL_COMMAND[*]}, or --configure --gh-ssh-protocol"
    fi
}

configure_gh_protocol() {
    [[ $GH_SSH_PROTOCOL == true ]] || return 0

    step "Setting the GitHub CLI git protocol to ssh"
    if ! command -v gh >/dev/null; then
        warn "gh is not installed, so its git protocol was not set. install-tools.sh --install gh installs it."
        return 0
    fi
    # Setting it before a login writes a tokenless github.com entry, which gh then reports as a failed login.
    if [[ -z $(gh_account) ]]; then
        warn "gh is not logged in, so its git protocol was not set. gh auth login --hostname github.com --git-protocol ssh sets both."
        return 0
    fi

    local current
    current=$(gh_protocol)
    if [[ $current == "ssh" ]]; then
        info "Already ssh"
        return 0
    fi
    run "${GH_PROTOCOL_COMMAND[@]}"
    [[ $DRY_RUN == true ]] || info "Was ${current:-unreported}, set to ssh"
}

# --- Actions ---

status() {
    log "Host identity"
    if command -v git >/dev/null; then
        ok "git installed"
    else
        missing "git installed, --configure installs it, so the settings below read as unset"
    fi
    if [[ -f $KEY ]]; then
        ok "SSH key at $KEY"
    else
        missing "SSH key at $KEY"
    fi

    local known=true
    ssh-keygen -F github.com >/dev/null 2>&1 || known=false

    resolve_github_user
    if [[ -n $GITHUB_USER ]]; then
        ok "SSH authentication to GitHub, as $GITHUB_USER"
    elif [[ $known == false ]]; then
        missing "SSH authentication to GitHub, unchecked because github.com is not in known_hosts, which --configure adds"
    else
        missing "SSH authentication to GitHub"
    fi
    if [[ $MANAGED_KEY_AUTHENTICATES == true ]]; then
        ok "The managed key is the one that authenticates"
    elif [[ -n $GITHUB_USER ]]; then
        missing "The managed key authenticates, so the account above answered with another key or through this host's ssh config"
    else
        missing "The managed key authenticates"
    fi

    log ""
    log "Registration, as GitHub publishes it"
    if [[ -z $GITHUB_USER || ! -f $KEY.pub ]]; then
        missing "Authentication key registered, unknown until authentication works"
        missing "Signing key registered, unknown until authentication works"
    else
        local rc=0
        github_auth_key_registered || rc=$?
        case "$rc" in
        0) ok "Authentication key registered" ;;
        2) missing "Authentication key registered, GitHub could not be reached to check" ;;
        *) missing "Authentication key registered" ;;
        esac

        rc=0
        github_signing_key_registered || rc=$?
        case "$rc" in
        0) ok "Signing key registered" ;;
        2) missing "Signing key registered, GitHub could not be reached to check" ;;
        *) missing "Signing key registered, commits show as unverified on GitHub" ;;
        esac
    fi

    log ""
    log "git configuration"
    local key value
    for key in user.name user.email credential.helper gpg.format \
        user.signingkey commit.gpgsign tag.gpgsign gpg.ssh.allowedSignersFile; do
        value=$(git_config_get "$key")
        if [[ -n $value ]]; then
            ok "$key = $value"
        else
            missing "$key"
        fi
    done

    # The shared checkout settings are reported apart, because of the following.
    #   - Absent is the right state for a host one account uses.
    #   - Listing them as missing would read as two gaps to close.
    local -a shared=()
    readarray -t shared < <(git config --global --get-all safe.directory 2>/dev/null || true)
    if [[ ${#shared[@]} -gt 0 ]]; then
        local -a unique=()
        readarray -t unique < <(printf '%s\n' "${shared[@]}" | sort -u)
        ok "safe.directory = ${unique[*]}"
        if [[ ${#shared[@]} -gt ${#unique[@]} ]]; then
            info "${#shared[@]} entries for ${#unique[@]} path(s), so this setting was added more than once"
        fi
    else
        info "[    ] safe.directory not set, which --shared-checkout <path> sets where a checkout is shared"
    fi
    value=$(git_config_get "core.sharedRepository")
    if [[ -n $value ]]; then
        ok "core.sharedRepository = $value"
    else
        info "[    ] core.sharedRepository not set, optional as above"
    fi

    report_gh

    log ""
    log "Signing"
    if signing_works; then
        ok "A commit signs and verifies on this host"
    else
        missing "A commit signs and verifies on this host"
    fi
}

# Returns 1 where nothing reaches GitHub, since without that the signing check has no account to read.
# Returns 2 where ssh reached nothing but gh lists the key, since a paste would only send the reader to register it again.
# A dry run returns 0 where a real run registers the key through gh, since that run then reaches GitHub as gh's account.
report_authentication() {
    resolve_github_user
    # GitHub refuses the authentication add of a key that already authenticates, and the signing add follows only one that took.
    [[ $MANAGED_KEY_AUTHENTICATES == true && $GH_AUTH_PENDING == true ]] && GH_AUTH_PENDING=false && GH_SIGNING_PENDING=false
    if [[ $GH_AUTH_PENDING == true ]]; then
        # After the real run's add the managed key answers as gh's account, so that is the account the signing check reads.
        # A host identity answering as anyone else, such as a deploy key's owner/repo, still answers so after the add.
        # So the real run warns of it, and the dry run does too.
        if [[ -n $GENERAL_USER && $GENERAL_USER != "$GH_ACCOUNT" ]]; then
            warn "This host authenticates as $GENERAL_USER with another key, while the managed key belongs to $GH_ACCOUNT"
        fi
        GITHUB_USER="$GH_ACCOUNT"
        info "[dry run] Where gh does not list the managed key yet, a real run registers it as an authentication key through gh, so nothing needs pasting."
        return 0
    fi
    if [[ -z $GITHUB_USER && $GH_AUTH_LISTED == true ]]; then
        warn "ssh could not reach GitHub, so this host's authentication was not checked. gh lists the managed key as $GH_ACCOUNT's authentication key, so nothing needs pasting. Check this host's network or ssh config, then run again."
        return 2
    fi
    if [[ -z $GITHUB_USER ]]; then
        registration_needed "authentication" "Authentication"
        return 1
    fi
    if [[ $MANAGED_KEY_AUTHENTICATES == true ]]; then
        info "Authenticated as $GITHUB_USER, with the managed key"
    elif [[ $GH_AUTH_LISTED == true ]]; then
        # The isolated probe cannot reach GitHub on a host that needs its ssh config.
        # The list gh returns already shows the key on gh's account, whichever account the host's other identity answers as.
        info "Authenticated as $GITHUB_USER, and gh lists the managed key as $GH_ACCOUNT's authentication key"
    else
        # The host reaches GitHub, so this is not a failure, and the isolated probe did not show the managed key doing it.
        # A host reaching GitHub only through its ssh config can still hold the managed key there, so the list GitHub publishes answers before any paste.
        # A host whose managed key is registered nowhere is the state this script exists to leave behind.
        local listed_rc=0
        github_auth_key_registered || listed_rc=$?
        if ((listed_rc == 0)); then
            info "Authenticated as $GITHUB_USER, and GitHub publishes the managed key as $GITHUB_USER's authentication key"
        elif ((listed_rc == 2)); then
            warn "This host authenticates as $GITHUB_USER, but GitHub could not be reached to read whether the managed key is registered there. Run this again once GitHub answers."
        else
            registration_needed "authentication" "Authentication"
            warn "This host authenticates with a key other than the managed one, so the managed key is registered nowhere and revoking this host alone would not cut its access"
        fi
    fi
    return 0
}

report_signing() {
    local signing_rc=0
    if [[ $GH_SIGNING_PENDING == true ]]; then
        info "[dry run] Where gh does not list the signing key yet, a real run registers it through gh where the login holds the admin:ssh_signing_key scope."
        return 0
    fi
    signing_registration_state || signing_rc=$?
    case "$signing_rc" in
    0) info "Registered as a signing key" ;;
    2) warn "GitHub could not be reached, so whether the signing key is registered is unknown" ;;
    *)
        registration_needed "signing" "Signing"
        warn "Commits sign locally but show as unverified on GitHub until the key is registered"
        ;;
    esac
}

configure() {
    ensure_prerequisites
    ensure_key
    ensure_known_host

    # The local configuration comes first, because none of it needs GitHub.
    # A host that cannot authenticate yet, which is every host between creating its key and registering it, still ends this run with:
    #   - Its identity.
    #   - Its signing configuration.
    #   - A commit that verifies locally.
    configure_git
    configure_shared_checkout
    configure_signing
    configure_gh_protocol

    step "Signing a commit to check the configuration"
    if [[ $DRY_RUN == true ]]; then
        info "[dry run] sign and verify a commit in a throwaway repository"
    elif signing_works; then
        info "A commit signs and verifies"
    else
        die "A commit did not verify. Check $ALLOWED_SIGNERS holds this host's key against $EMAIL."
    fi

    register_keys_through_gh

    # Authentication is the gate for everything GitHub answers.
    # Without it this host reaches no private repository, and the registration check below has no account to read.
    step "Checking SSH authentication to GitHub"
    local auth_rc=0
    report_authentication || auth_rc=$?
    case "$auth_rc" in
    1) die "SSH authentication to GitHub failed. Nothing that reaches GitHub works until the key is registered." ;;
    2) return 0 ;;
    esac

    # Signing is the second gate.
    # Only one of those two can be done from here, because of the following.
    #   - The configuration above is what signs and verifies locally.
    #   - The registration is what makes GitHub show the commit as verified.
    step "Checking the signing key registration"
    report_signing

    step "Done"
}

# --- Entry ---

parse_args() {
    local -a actions=()

    while [[ $# -gt 0 ]]; do
        case "$1" in
        -s | --status) actions+=(status) ;;
        -c | --configure) actions+=(configure) ;;
        -n | --dry-run) DRY_RUN=true ;;
        -y | --yes) ASSUME_YES=true ;;
        --name)
            [[ $# -ge 2 && -n $2 ]] || die_usage "--name takes a value"
            NAME="$2"
            shift
            ;;
        --email)
            [[ $# -ge 2 && -n $2 ]] || die_usage "--email takes a value"
            EMAIL="$2"
            shift
            ;;
        --shared-checkout)
            [[ $# -ge 2 && -n $2 ]] || die_usage "--shared-checkout takes the path of the shared checkout"
            SHARED_CHECKOUT="$2"
            shift
            ;;
        --gh-ssh-protocol) GH_SSH_PROTOCOL=true ;;
        -h | --help)
            usage
            exit 0
            ;;
        *) die_usage "Unknown option \"$1\", --help lists the options" ;;
        esac
        shift
    done

    # The order the actions were given is not a contract, so more than one is a refusal rather than the last one winning.
    if ((${#actions[@]} > 1)); then
        die_usage "More than one action given (${actions[*]}), name one"
    fi
    [[ ${#actions[@]} -eq 1 ]] && MODE="${actions[0]}"
    return 0
}

main() {
    parse_args "$@"

    if [[ $EUID -ne 0 ]]; then
        command -v sudo >/dev/null || die "Not running as root and sudo is not installed"
        SUDO=(sudo)
    fi

    case "$MODE" in
    status) status ;;
    configure)
        confirm "Configure git and GitHub on this host?" || die "Declined"
        configure
        ;;
    esac
}

main "$@"
