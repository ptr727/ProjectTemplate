# Sets up git and GitHub on a Windows host: the SSH key, the git configuration, and commit signing.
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
#
# The path settings are written in the tilde form the Linux peer writes, because of the following.
#   - Git expands it on Windows too.
#   - A home shared with a WSL distribution then carries one value rather than two that disagree.

[CmdletBinding()]
param(
    [Alias('s')][switch]$Status,
    [Alias('c')][switch]$Configure,
    [Alias('n')][switch]$DryRun,
    [Alias('y')][switch]$Yes,
    [string]$Name,
    [string]$Email,
    [string]$SharedCheckout,
    [switch]$GhSshProtocol,
    [Alias('h')][switch]$Help
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
# A non-zero exit from git or ssh is an answer here rather than a failure.
# Setting this keeps a profile that turned it on from turning every read into a terminating error.
$PSNativeCommandUseErrorActionPreference = $false

$KEY = Join-Path $HOME '.ssh\id_ed25519'
$ALLOWED_SIGNERS = Join-Path $HOME '.config\git\allowed_signers'

# Writing the tilde form leaves an already configured host untouched, because of the following.
#   - Git expands a leading tilde in a path setting on Windows as well.
#   - The hosts already configured by hand hold the tilde form.
# File operations use the expanded paths above, since only git expands the tilde.
$KEY_SETTING = '~/.ssh/id_ed25519.pub'
$ALLOWED_SIGNERS_SETTING = '~/.config/git/allowed_signers'
$KEY_SETTINGS_URL = 'https://github.com/settings/ssh/new'

# The command that sets gh's git protocol, named in the report as the remedy and run by the opt-in switch.
# A per-host value outranks the global one, and gh auth login writes one, so the global form alone can leave https.
$GH_PROTOCOL_ARGUMENTS = @('config', 'set', 'git_protocol', 'ssh', '--host', 'github.com')
$GH_PROTOCOL_COMMAND = "gh $($GH_PROTOCOL_ARGUMENTS -join ' ')"
# The command that adds the key scopes to a gh login, named wherever a missing scope is the likely cause.
$GH_SCOPE_COMMAND = 'gh auth refresh -h github.com -s admin:public_key,admin:ssh_signing_key'

# The identity the maintainer's commits carry, used only where the host names none of its own.
$DEFAULT_NAME = 'Pieter Viljoen'
$DEFAULT_EMAIL = 'ptr727@users.noreply.github.com'

# Every parameter is read into a variable here rather than from inside a function.
# A script parameter reached only from a nested scope reads as declared and never used.
# That is a finding on each one, and it hides a parameter that genuinely is unused.
$ACTIONS = [ordered]@{
    status    = [bool]$Status
    configure = [bool]$Configure
}
$WANT_HELP = [bool]$Help

$MODE = 'status'
$DRY_RUN = [bool]$DryRun
$ASSUME_YES = [bool]$Yes
$WANT_NAME = $Name
$WANT_EMAIL = $Email
$SHARED = $SharedCheckout
$GH_SSH_PROTOCOL = [bool]$GhSshProtocol
$GITHUB_USER = ''
$MANAGED_KEY_AUTHENTICATES = $false
$GH_SIGNING_LISTED = $false
$GH_AUTH_LISTED = $false
$GH_SIGNING_PENDING = $false
$GH_AUTH_PENDING = $false
$GH_ACCOUNT = ''
$GENERAL_USER = ''
$GENERAL_PROBED = $false
$DERIVED_PUBLIC_KEY = ''

# --- Output ---

function log { param([string]$Message = '') Write-Host $Message }
function info { param([string]$Message) Write-Host "  $Message" }
function step { param([string]$Message) Write-Host "`n==> $Message" }
function warn { param([string]$Message) [Console]::Error.WriteLine("WARNING: $Message") }
function die { param([string]$Message) [Console]::Error.WriteLine("ERROR: $Message"); exit 1 }

function ok { param([string]$Message) Write-Host "  [ ok ] $Message" }
function missing { param([string]$Message) Write-Host "  [    ] $Message" }

function usage {
    # The closing marker of a here-string has to sit at column 0, so this block is deliberately unindented.
    Write-Host @'
Usage: setup-github.ps1 [options]

Sets up git and GitHub on this host: the SSH key, the git configuration, and commit signing.

Actions, name one, default -Status:
  -s, -Status       Report what is set up and what is not, change nothing
  -c, -Configure    Create the key, apply the configuration, and check both registrations
  -h, -Help         Show this help

Options:
  -n, -DryRun       Print the commands instead of running them
  -y, -Yes          Do not prompt before changing the host
      -Name         Name for git commits
      -Email        Email for git commits
      -SharedCheckout PATH
                    Configure a checkout that several accounts share, at PATH. This turns off git's
                    ownership check for that path, so it is named rather than assumed: a host one
                    account uses needs it for nothing. "*" applies it to every path on the host,
                    which is the broadest form and is reported as such.
      -GhSshProtocol
                    With -Configure, set the git protocol gh uses for github.com to ssh. Without
                    it gh's protocol is only reported, -Configure included, because rewriting a
                    working authentication setup is the operator's call.

The identity comes from -Name and -Email, or from what this host already carries, or from the
default the maintainer commits under, in that order. A host configured for somebody else keeps its
own identity rather than being quietly rewritten.

The same key is registered twice, once as an authentication key and once as a signing key:
authentication reaches private repositories, signing is what marks a commit verified. Where gh is
already logged in with the admin:public_key and admin:ssh_signing_key scopes, -Configure registers
whichever is missing through gh ssh-key add, provided any ssh identity the host already has
answers as gh's account too. GitHub refuses an authentication key already in use on another
account, and the signing key is added only after the authentication key took. Logging gh in is
never run for you, and
gh auth refresh -h github.com -s admin:public_key,admin:ssh_signing_key adds the scopes. Where gh
cannot register the key, -Configure stops at each registration and prints what to paste. That
covers no login, missing scopes, and a host identity answering as an account other than gh's,
whose warning names both. Each registration is checked, so a run says whether it took rather
than assuming it.

Two host settings are reported and never written, because both need administrator and rewriting a
working host is worse than naming what to change: the ssh-agent service, and the key file's ACL.

Examples:
  setup-github.ps1                     Report, change nothing
  setup-github.ps1 -Configure          Set the host up
  setup-github.ps1 -Configure -DryRun  Show what it would do
  setup-github.ps1 -Configure -GhSshProtocol
                                       Set the host up, and set gh's git protocol to ssh
  setup-github.ps1 -Configure -Email you@users.noreply.github.com
'@
}

# --- Execution ---

# Run a command, or print it under -DryRun.
# A read used to decide what to do runs either way, and only a command that changes the host goes through here.
function run {
    param([Parameter(Mandatory)][string]$Command, [Parameter(ValueFromRemainingArguments)][string[]]$Arguments)
    if ($script:DRY_RUN) {
        Write-Host "  [dry run] $Command $($Arguments -join ' ')"
        return 0
    }
    # The command's own output goes to the console rather than down the pipeline.
    # A native command writes to this function's output stream.
    # So without this the caller receives every line the command printed with the exit code appended.
    # A check against 0 then compares against the first line of output.
    & $Command @Arguments | Out-Host
    return $LASTEXITCODE
}

function confirm {
    param([Parameter(Mandatory)][string]$Question)
    if ($script:ASSUME_YES -or $script:DRY_RUN) { return $true }
    # Both are checked because a scheduled task reports one and not the other, and either alone misses a case.
    if (-not [Environment]::UserInteractive -or [Console]::IsInputRedirected) {
        die 'Not a terminal and -Yes was not given, refusing to change the host unattended'
    }
    return ((Read-Host "$Question [y/N]") -match '^(y|yes)$')
}

# --- Prerequisites ---

# Both git and ssh ship with Git for Windows, and neither is installed from here.
# Installing them belongs to install-tools.ps1, so a gap is named with the command that closes it rather than closed twice in two scripts.
# Every executable this script calls is named, rather than the three it is most obviously about.
# One left out fails partway through with whatever that command says when it is missing.
# That failure comes in place of the one message here that names the remedy.
function Test-Prerequisite {
    $absent = @()
    foreach ($tool in 'git', 'ssh', 'ssh-keygen', 'ssh-keyscan', 'ssh-add') {
        if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { $absent += $tool }
    }
    if ($absent.Count -eq 0) { return }
    die "Not found on this host: $($absent -join ', '). All of these ship with Git for Windows, which install-tools.ps1 -Install git installs."
}

# --- Key ---

# Without the private key a real run generates a new pair over any public key left behind.
# So a dry run reads that leftover as no key, since its registrations say nothing about the key the run registers.
# A dry run that derived the public key from the private key holds it in memory rather than in the file.
function Test-PublicKeyReady {
    if ($script:DERIVED_PUBLIC_KEY) { return $true }
    return (Test-Path "$($script:KEY).pub") -and (-not $script:DRY_RUN -or $script:MODE -eq 'status' -or (Test-Path $script:KEY))
}

function Get-KeyBody {
    if (-not (Test-PublicKeyReady)) { return $null }
    if ($script:DERIVED_PUBLIC_KEY) { return $script:DERIVED_PUBLIC_KEY }
    $text = (Get-Content "$script:KEY.pub" -Raw).Trim()
    if (-not $text) { return $null }
    return $text
}

function New-KeyIfAbsent {
    step 'Checking the SSH key'
    if (Test-Path $script:KEY) {
        if (Test-Path "$($script:KEY).pub") {
            info "Already at $($script:KEY)"
            return
        }
        # A private key with no public half is the harder case, because everything downstream reads the public one:
        #   - The registration paste.
        #   - The allowed signers entry.
        #   - Both registration checks.
        # The public key is derived from the private key rather than the pair being regenerated, since regenerating would invalidate a key that is already registered.
        info "Deriving the missing $($script:KEY).pub from the private key"
        $derived = (& ssh-keygen -y -f $script:KEY | Out-String).Trim()
        if ($LASTEXITCODE -ne 0) { die "ssh-keygen -y exited $LASTEXITCODE, so the public key could not be derived from $($script:KEY)" }
        if ($script:DRY_RUN) {
            info "[dry run] ssh-keygen -y -f $($script:KEY) > $($script:KEY).pub"
            # The checks below then read the key a real run registers, held in memory so the host is left untouched.
            $script:DERIVED_PUBLIC_KEY = $derived
            return
        }
        [IO.File]::WriteAllText("$($script:KEY).pub", "$derived`n")
        return
    }
    $directory = Split-Path -Parent $script:KEY
    if (-not (Test-Path $directory)) {
        if ($script:DRY_RUN) { info "[dry run] create $directory" } else { New-Item -ItemType Directory -Path $directory -Force | Out-Null }
    }
    info "Creating $($script:KEY)"
    # An empty passphrase is not chosen here, so ssh-keygen asks, which is the one question only the operator can answer.
    $code = run -Command 'ssh-keygen' -Arguments '-t', 'ed25519', '-C', $script:WANT_EMAIL, '-f', $script:KEY
    if ($code -ne 0) { die "ssh-keygen exited $code" }
}

# The ACL is reported and never rewritten.
# A wrong one is named with the command that repairs it, because of the following.
#   - Creating the key with ssh-keygen already sets it correctly on Windows.
#   - Rewriting an ACL is hard to undo and hard to preview under -DryRun.
function Test-KeyAcl {
    if (-not (Test-Path $script:KEY)) { return $null }
    $acl = Get-Acl $script:KEY
    $others = @($acl.Access | Where-Object { $_.IdentityReference.Value -ne $acl.Owner -and $_.IdentityReference.Value -notmatch 'NT AUTHORITY\\SYSTEM|BUILTIN\\Administrators' })
    return ($others.Count -eq 0)
}

function Test-GitHubKnownHost {
    $null = (& ssh-keygen -F github.com 2>&1 | Out-String)
    return ($LASTEXITCODE -eq 0)
}

# One download or read, tried again after a timeout, a failed connection or name lookup, or a status below.
# -OutFile names the file the request writes, removed after a failed try so part of a file is never taken for the whole.
# Each script that downloads is fetched or run alone, so each carries this function, and a test holds the copies identical.
function Invoke-WithRetry {
    param(
        [Parameter(Mandatory)][scriptblock]$Request,
        [string]$OutFile,
        [int]$Budget = 60,
        [scriptblock]$Wait = { param($Seconds) Start-Sleep -Seconds $Seconds }
    )
    $PSDefaultParameterValues = @{} + $PSDefaultParameterValues
    foreach ($name in 'Invoke-WebRequest', 'Invoke-RestMethod') {
        if ((Get-Command -Name "Microsoft.PowerShell.Utility\$name").Parameters.ContainsKey('OperationTimeoutSeconds')) {
            $PSDefaultParameterValues["${name}:OperationTimeoutSeconds"] = 15
        }
    }
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $delay = 1
    for ($retry = 0; ; $retry++) {
        try {
            & $Request
            return
        } catch {
            if ($OutFile) { Remove-Item -LiteralPath $OutFile -Force -ErrorAction SilentlyContinue }
            $transient = $false
            $after = 0
            $property = $_.Exception.PSObject.Properties['Response']
            $response = if ($property) { $property.Value } else { $null }
            if ($response -and [int]$response.StatusCode -ge 300) {
                $transient = [int]$response.StatusCode -in 408, 429, 500, 502, 503, 504
                $header = [string]$response.Headers.RetryAfter
                $date = [DateTimeOffset]::MinValue
                if ($header -match '^\d+$') {
                    $after = [double]$header
                } elseif ([DateTimeOffset]::TryParse($header, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::None, [ref]$date)) {
                    $after = ($date - [DateTimeOffset]::UtcNow).TotalSeconds
                }
            } else {
                $outer = $null
                for ($cause = $_.Exception; $cause; $cause = $cause.InnerException) {
                    if ($cause -is [Net.Sockets.SocketException]) {
                        $transient = $transient -or "$($cause.SocketErrorCode)" -in 'ConnectionRefused', 'ConnectionReset', 'ConnectionAborted', 'TimedOut', 'HostNotFound', 'TryAgain'
                    } elseif ($cause -is [TimeoutException] -or $cause -is [OperationCanceledException] -or $cause.GetType().Name -eq 'HttpIOException') {
                        $transient = $true
                    } elseif ($cause -is [IO.IOException] -and $outer -is [Net.Http.HttpRequestException]) {
                        # A cut TLS handshake is a plain IOException here, and one outside a request is a local failure such as a full disk.
                        $transient = $true
                    }
                    $outer = $cause
                }
            }
            $left = $Budget - $clock.Elapsed.TotalSeconds
            if (-not $transient -or $retry -ge 6 -or $left -le 0 -or $after -gt $left) { throw }
            if ($response -is [IDisposable]) { $response.Dispose() }
            & $Wait ([int][Math]::Max($delay, [Math]::Ceiling($after)))
            $delay *= 2
        }
    }
}

function Add-KnownHost {
    step 'Checking that github.com is a known host'
    $known = Join-Path $HOME '.ssh\known_hosts'
    if (Test-GitHubKnownHost) {
        info 'Already known'
        return
    }
    info 'Adding the github.com host keys'
    if ($script:DRY_RUN) {
        info "[dry run] check the github.com host key against the fingerprints GitHub publishes, then record it in $known"
        return
    }

    # Comment lines carry the banner rather than a key, and ssh-keygen refuses a file holding one.
    $scanned = @(& ssh-keyscan github.com 2> $null | Where-Object { $_ -and $_ -notmatch '^\s*#' })
    if ($scanned.Count -eq 0) {
        die 'ssh-keyscan returned no host key for github.com. The OpenSSH under %SystemRoot%\System32 is older than the key exchange github.com offers and fails with "unsupported KEX method", where the copy shipped with Git for Windows under %ProgramFiles%\Git\usr\bin succeeds. Put that one first on PATH and run this again.'
    }

    # What was offered is checked against what GitHub publishes before it is recorded, matching the Linux peer.
    # Recording whatever answered would persist a substituted key on the one run where nothing yet pins the real one.
    # Every later connection would then verify against it.
    $temp = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString() + '.pub')
    try {
        [IO.File]::WriteAllText($temp, ($scanned -join "`n") + "`n")
        $offered = @(& ssh-keygen -lf $temp 2> $null |
                ForEach-Object { ($_ -split '\s+')[1] -replace '^SHA256:', '' } |
                Where-Object { $_ } | Sort-Object -Unique)
    } finally {
        Remove-Item $temp -Force -ErrorAction SilentlyContinue
    }
    if ($offered.Count -eq 0) { die 'The host key github.com offered could not be fingerprinted, so it is not being recorded' }

    $published = @()
    try {
        $meta = Invoke-WithRetry -Request { Invoke-RestMethod -Uri 'https://api.github.com/meta' -TimeoutSec 10 }
        $published = @($meta.ssh_key_fingerprints.PSObject.Properties |
                Where-Object { $_.Name -like 'SHA256*' } | ForEach-Object { $_.Value })
    } catch {
        $published = @()
    }
    if ($published.Count -eq 0) {
        die 'Cannot read the host key fingerprints GitHub publishes, so the key it offered cannot be checked. Compare it by hand against https://docs.github.com/authentication/keeping-your-account-secure/githubs-ssh-key-fingerprints and record it with ssh-keyscan.'
    }

    foreach ($fingerprint in $offered) {
        if ($published -notcontains $fingerprint) {
            die "github.com offered a host key GitHub does not publish (SHA256:$fingerprint), so it is not being recorded"
        }
    }
    info 'The offered host key matches what GitHub publishes'

    $directory = Split-Path -Parent $known
    if (-not (Test-Path $directory)) { New-Item -ItemType Directory -Path $directory -Force | Out-Null }
    Add-Content -Path $known -Value $scanned
}

# --- GitHub, read only ---

# Every probe refuses to write a host key.
# So asking whether authentication works cannot enroll github.com behind the reader's back, and a status run stays a read-only action.
# A status run also refuses to prompt, since it may be run unattended and a passphrase prompt would hang it.
function Get-SshGreeting {
    param([switch]$ManagedKeyOnly)
    $options = @('-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectTimeout=10')
    if ($script:MODE -eq 'status') { $options += @('-o', 'BatchMode=yes') }
    if ($ManagedKeyOnly) {
        if (-not (Test-Path $script:KEY)) { return '' }
        # The ssh client offers the default identity files and an agent's keys besides whatever is named.
        # So a host carrying another account's key authenticates as that account.
        # An empty config file is what isolates the managed key, since the default identity files count as configured identities on their own.
        $options += @('-F', 'NUL', '-o', 'IdentitiesOnly=yes', '-i', $script:KEY)
    }
    return (& ssh @options -T 'git@github.com' 2>&1 | Out-String)
}

function Test-DeployKeyGreeting {
    param([string]$Greeting)
    return $Greeting -like '*/*'
}

function Get-GreetingUser {
    param([string]$Greeting)
    if ($Greeting -match '(?m)^Hi ([^!]+)!') { return $Matches[1] }
    return ''
}

# The account the host's own ssh identity answers as, kept for the run since in configure mode the probe may prompt for a passphrase.
# Only an authentication add can change it, and Register-KeyThroughGh clears GENERAL_PROBED after one.
function Get-GeneralUser {
    if (-not $script:GENERAL_PROBED) {
        $script:GENERAL_USER = Get-GreetingUser (Get-SshGreeting)
        $script:GENERAL_PROBED = $true
    }
    return $script:GENERAL_USER
}

# Prefer the account the managed key belongs to, since that is the one the registration checks are about.
# Say so when the host answers as somebody else.
function Resolve-GitHubUser {
    $general = Get-GeneralUser
    $managed = Get-GreetingUser (Get-SshGreeting -ManagedKeyOnly)

    $script:MANAGED_KEY_AUTHENTICATES = [bool]$managed
    if ($managed) {
        $script:GITHUB_USER = $managed
        if ($general -and $general -ne $managed) {
            warn "This host authenticates as $general with another key, while the managed key belongs to $managed"
        }
        return
    }
    $script:GITHUB_USER = $general
}

# GitHub publishes both key lists for an account.
# So a registration can be checked from the host without a token and without the browser that made it.
# Each returns registered, missing, or unknown, and the third is not the second.
# A momentary failure to reach GitHub reported as "not registered" sends the reader to register a key that is already there.
# PowerShell separates those two by itself, since an account with no signing key returns an empty list where an unreachable GitHub throws.
function Test-KeyRegistered {
    param([ValidateSet('auth', 'signing')][string]$Kind)
    $body = Get-KeyBody
    if (-not $script:GITHUB_USER) { return 'unknown' }
    # A key not created yet, or a deploy key's greeting naming a repository rather than an account, has no published list to read.
    if (-not $body -or (Test-DeployKeyGreeting $script:GITHUB_USER)) { return 'missing' }
    # The comment field is not part of what GitHub publishes, so only the type and the key itself are compared.
    $wanted = (($body -split '\s+') | Select-Object -First 2) -join ' '
    try {
        if ($Kind -eq 'auth') {
            $keys = (Invoke-WithRetry -Request { Invoke-RestMethod -Uri "https://github.com/$($script:GITHUB_USER).keys" -TimeoutSec 10 }) -split "`n"
        } else {
            $keys = @((Invoke-WithRetry -Request { Invoke-RestMethod -Uri "https://api.github.com/users/$($script:GITHUB_USER)/ssh_signing_keys" -TimeoutSec 10 }) | ForEach-Object { $_.key })
        }
    } catch {
        return 'unknown'
    }
    foreach ($key in $keys) {
        if ($key.Trim() -eq $wanted) { return 'registered' }
    }
    return 'missing'
}

# The paste is the fallback where gh cannot register the key, so this prints what to paste and where, then stops.
function Show-RegistrationNeeded {
    param([string]$Kind, [string]$Type)
    log ''
    log "The key is not registered for $Kind. This step happens in a browser:"
    info "1. Open $($script:KEY_SETTINGS_URL)"
    info "2. Set the key type to `"$Type key`""
    info "3. Paste the key below, and give it this host's name"
    log ''
    # A dry run reports what it would create rather than creating it, so the key this block exists to print may not be there.
    $body = Get-KeyBody
    if ($body) { log $body } else { info "There is no key to paste yet. A run that is not a dry run generates a new pair at $($script:KEY), replacing any public key left there, and prints that public key here." }
    log ''
}

# --- git configuration ---

function Get-GitConfig {
    param([string]$Key)
    $value = (& git config --global --get $Key 2>$null | Out-String).Trim()
    return $value
}

# Set a value only where it differs, so a re-run is silent rather than rewriting the same file.
function Set-GitConfig {
    param([string]$Key, [string]$Value)
    if ((Get-GitConfig $Key) -eq $Value) { return $false }
    run -Command 'git' -Arguments 'config', '--global', $Key, $Value | Out-Null
    return $true
}

# The safe.directory setting is multi valued, so setting it again appends a duplicate rather than replacing it.
function Add-GitConfigOnce {
    param([string]$Key, [string]$Value)
    $current = @(& git config --global --get-all $Key 2>$null)
    if ($current -contains $Value) { return $false }
    run -Command 'git' -Arguments 'config', '--global', '--add', $Key, $Value | Out-Null
    return $true
}

# The flag wins, then whatever the host already carries, then the default.
# Reading the host first is what keeps a machine configured for somebody else from being rewritten by a run meant to be safe to repeat.
function Resolve-Identity {
    if (-not $script:WANT_NAME) {
        $existing = Get-GitConfig 'user.name'
        $script:WANT_NAME = if ($existing) { $existing } else { $script:DEFAULT_NAME }
    }
    if (-not $script:WANT_EMAIL) {
        $existing = Get-GitConfig 'user.email'
        $script:WANT_EMAIL = if ($existing) { $existing } else { $script:DEFAULT_EMAIL }
    }
}

function Set-GitIdentity {
    step 'Configuring git'
    info "Identity: $($script:WANT_NAME) <$($script:WANT_EMAIL)>"

    $changed = 0
    if (Set-GitConfig 'user.name' $script:WANT_NAME) { $changed++ }
    if (Set-GitConfig 'user.email' $script:WANT_EMAIL) { $changed++ }
    # Git Credential Manager ships with Git for Windows and is what gh expects there.
    # The Linux peer writes a cache helper instead, because no manager exists on Linux.
    # Written only where nothing is set, so a host already carrying a helper keeps it.
    if (-not (Get-GitConfig 'credential.helper')) {
        if (Set-GitConfig 'credential.helper' 'manager') { $changed++ }
    }

    if ($changed -eq 0) { info 'Already configured' } else { info "$changed setting(s) written" }
}

# A checkout several accounts share needs two settings that are relaxations rather than defaults, so they are applied only for a path the caller names.
function Set-SharedCheckout {
    if (-not $script:SHARED) { return }
    step "Configuring the shared checkout at $($script:SHARED)"

    $changed = 0
    if (Set-GitConfig 'core.sharedRepository' 'group') { $changed++ }
    if (Add-GitConfigOnce 'safe.directory' $script:SHARED) { $changed++ }

    if ($script:SHARED -eq '*') {
        warn 'safe.directory is set to every path on this host, which turns the ownership check off everywhere'
    } elseif (-not (Test-Path $script:SHARED)) {
        info "$($script:SHARED) does not exist yet, and the setting waits for it"
    }

    if ($changed -eq 0) { info 'Already configured' } else { info "$changed setting(s) written" }
}

function Set-Signing {
    step 'Configuring commit signing'

    $changed = 0
    if (Set-GitConfig 'gpg.format' 'ssh') { $changed++ }
    if (Set-GitConfig 'user.signingkey' $script:KEY_SETTING) { $changed++ }
    if (Set-GitConfig 'commit.gpgsign' 'true') { $changed++ }
    if (Set-GitConfig 'tag.gpgsign' 'true') { $changed++ }
    if (Set-GitConfig 'gpg.ssh.allowedSignersFile' $script:ALLOWED_SIGNERS_SETTING) { $changed++ }

    # The allowed signers file is what verifies a signature locally, and it is appended to rather than rewritten, since it can carry other identities.
    $body = Get-KeyBody
    if ($body) {
        $entry = "$($script:WANT_EMAIL) namespaces=`"git`" $body"
        $existing = if (Test-Path $script:ALLOWED_SIGNERS) { @(Get-Content $script:ALLOWED_SIGNERS) } else { @() }
        if ($existing -notcontains $entry) {
            if ($script:DRY_RUN) {
                info "[dry run] append this host's key to $($script:ALLOWED_SIGNERS)"
            } else {
                $directory = Split-Path -Parent $script:ALLOWED_SIGNERS
                if (-not (Test-Path $directory)) { New-Item -ItemType Directory -Path $directory -Force | Out-Null }
                Add-Content -Path $script:ALLOWED_SIGNERS -Value $entry
            }
            $changed++
        }
    } elseif ($script:DRY_RUN -and -not (Test-Path $script:KEY)) {
        info "[dry run] append this host's key to $($script:ALLOWED_SIGNERS)"
        $changed++
    }

    if ($changed -eq 0) { info 'Already configured' } else { info "$changed setting(s) written" }
}

# Sign a commit in a throwaway repository and verify it.
# This proves the configuration end to end, which reading the settings back cannot.
# A wrong allowed signers entry reads as correct and fails only when a signature is checked.
function Test-Signing {
    $repository = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString())
    try {
        New-Item -ItemType Directory -Path $repository -Force | Out-Null
        & git init -q $repository 2>&1 | Out-Null
        if ($LASTEXITCODE -ne 0) { return $false }
        & git -C $repository commit -q --allow-empty -m 'signing check' 2>&1 | Out-Null
        if ($LASTEXITCODE -ne 0) { return $false }
        & git -C $repository verify-commit HEAD 2>&1 | Out-Null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    } finally {
        Remove-Item $repository -Recurse -Force -ErrorAction SilentlyContinue
    }
}

# --- Agent ---

# On Windows the agent is a service rather than a socket, and both starting it and setting it to start automatically need administrator.
# Reported with the command that fixes it rather than run, on the same rule as the key ACL.
# This script does not elevate, and naming the change is better than half applying it.
function Show-AgentStatus {
    log ''
    log 'SSH agent'
    $service = Get-Service ssh-agent -ErrorAction SilentlyContinue
    if (-not $service) {
        missing 'the ssh-agent service exists, and OpenSSH is installed as a Windows optional feature'
        return
    }
    if ($service.Status -eq 'Running') {
        ok 'the ssh-agent service is running'
    } else {
        missing "the ssh-agent service is running, it is $($service.Status), start it with: Set-Service ssh-agent -StartupType Automatic; Start-Service ssh-agent"
        return
    }

    $body = Get-KeyBody
    $loaded = (& ssh-add -L 2>&1 | Out-String)
    if ($body -and $loaded -match [regex]::Escape((($body -split '\s+') | Select-Object -First 2) -join ' ')) {
        ok 'the managed key is loaded in the agent'
    } else {
        missing "the managed key is loaded in the agent, add it with: ssh-add $($script:KEY)"
    }
}

# --- GitHub CLI ---

# The account gh acts as on github.com, empty when it is not logged in or the active account's token is broken.
# Not being logged in is an answer rather than a failure, so the exit code is not the result.
# Each entry marks whether it is active, and only the active one is what gh runs as, whichever account is listed first.
function Get-GhAccount {
    # Before 2.57 gh has no --active, and its full listing marks the active entry the same way.
    $null = (& gh auth status --active --help 2>&1 | Out-String)
    if ($LASTEXITCODE -eq 0) {
        $auth = (& gh auth status --active --hostname github.com 2>&1 | Out-String)
    } else {
        $auth = (& gh auth status --hostname github.com 2>&1 | Out-String)
    }
    if ($auth -match 'Logged in to \S+ account (\S+)[^\r\n]*\r?\n\s*- Active account: true') { return $Matches[1] }
    return ''
}

# Read for the host, since a per-host value outranks the global one in what gh repo clone and gh pr checkout use.
function Get-GhProtocol {
    $value = (& gh config get git_protocol --host github.com 2>$null | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) { return '' }
    return $value
}

# Reported, and set only by -GhSshProtocol, since rewriting a working authentication setup is the operator's call.
function Show-GhStatus {
    log ''
    log 'GitHub CLI'
    if (-not (Get-Command gh -ErrorAction SilentlyContinue)) {
        missing 'gh installed, which install-tools.ps1 -Install gh provides'
        return
    }
    $account = Get-GhAccount
    if ($account) { ok "authenticated as $account" } else {
        missing 'authenticated, log in with: gh auth login --hostname github.com --git-protocol ssh'
        # Setting the protocol before a login breaks gh's login state, so the login is the one remedy named.
        missing 'git protocol is ssh, unchecked until gh is logged in, and the login above sets it'
        return
    }

    $protocol = Get-GhProtocol
    if ($protocol -eq 'ssh') { ok 'git protocol is ssh' }
    elseif ($protocol) { missing "git protocol is ssh, it is $protocol, set it with: $($script:GH_PROTOCOL_COMMAND), or -Configure -GhSshProtocol" }
    else { missing "git protocol is ssh, gh did not report one, set it with: $($script:GH_PROTOCOL_COMMAND), or -Configure -GhSshProtocol" }
}

function Set-GhProtocol {
    if (-not $script:GH_SSH_PROTOCOL) { return }
    step 'Setting the GitHub CLI git protocol to ssh'
    if (-not (Get-Command gh -ErrorAction SilentlyContinue)) {
        warn 'gh is not installed, so its git protocol was not set. install-tools.ps1 -Install gh installs it.'
        return
    }
    # Setting it before a login writes a tokenless github.com entry, which gh then reports as a failed login.
    if (-not (Get-GhAccount)) {
        warn 'gh is not logged in, so its git protocol was not set. gh auth login --hostname github.com --git-protocol ssh sets both.'
        return
    }

    $current = Get-GhProtocol
    if ($current -eq 'ssh') {
        info 'Already ssh'
        return
    }
    $code = run -Command 'gh' -Arguments $script:GH_PROTOCOL_ARGUMENTS
    if ($code -ne 0) { die "$($script:GH_PROTOCOL_COMMAND) exited $code" }
    if (-not $script:DRY_RUN) { info "Was $(if ($current) { $current } else { 'unreported' }), set to ssh" }
}

# The lists gh itself returns show both kinds for the logged in account, and are not the cached public lists.
# So they answer right after a registration, and a lagging public list cannot cause a second add or a false paste.
# Each returns registered, missing, or unknown, and the third is not the second.
# The ssh-key commands take no host flag and act on gh's default host, so GH_HOST pins them to the github.com account Get-GhAccount checks.
# The variable is put back afterwards, since a script run from an interactive session shares that session's environment.
function Invoke-GhOnGitHubCom {
    param([scriptblock]$Call)
    $saved = $env:GH_HOST
    $env:GH_HOST = 'github.com'
    try { & $Call } finally { $env:GH_HOST = $saved }
}

function Get-GhKeyState {
    param([ValidateSet('authentication', 'signing')][string]$Kind)
    $body = Get-KeyBody
    if (-not $body) { return 'unknown' }
    $key = ($body -split '\s+')[1]
    # The stderr gh writes names a missing scope, so it is left on the console rather than captured.
    $listing = Invoke-GhOnGitHubCom { & gh ssh-key list | Out-String }
    if ($LASTEXITCODE -ne 0) { return 'unknown' }
    # A row starts with its title and then the key, so the kind is looked for only in the fields after those.
    # A host titled after a kind then cannot pass for that kind's registration.
    foreach ($line in ($listing -split '\r?\n')) {
        $fields = $line -split "`t"
        if ($fields.Count -ge 3 -and $fields[1].Contains($key) -and ($fields[2..($fields.Count - 1)] -contains $Kind)) { return 'registered' }
    }
    # A token without admin:ssh_signing_key still lists the authentication keys and exits 0, leaving the signing rows out.
    # So a signing row missing from gh's list is asked of the list GitHub publishes for gh's account before it reads as missing.
    if ($Kind -eq 'signing' -and $script:GH_ACCOUNT) {
        $user = $script:GITHUB_USER
        $script:GITHUB_USER = $script:GH_ACCOUNT
        # A public list that cannot be read leaves it missing, since gh's own listing answered and an add that is not needed is refused harmlessly.
        try { if ((Test-KeyRegistered -Kind 'signing') -eq 'registered') { return 'registered' } } finally { $script:GITHUB_USER = $user }
    }
    return 'missing'
}

# Where gh's own list showed the signing key this run, or this run's gh add of it succeeded, gh's lists are the check.
# The public lists may lag either one.
# Everywhere else the public lists are the check, so a login missing scopes or a gh listing that fails cannot hide a registered key.
function Get-SigningRegistrationState {
    # Anything short of gh's yes is the public check's to answer.
    # So a GitHub that cannot be reached still reads as unknown rather than as missing.
    # The list gh returns speaks for gh's account alone, so it answers only where this host answers as that account.
    if ($script:GH_SIGNING_LISTED -and $script:GITHUB_USER -eq $script:GH_ACCOUNT -and (Get-GhKeyState -Kind 'signing') -eq 'registered') { return 'registered' }
    return Test-KeyRegistered -Kind 'signing'
}

function Set-RegistrationPending {
    param([ValidateSet('authentication', 'signing')][string]$Kind)
    if ($Kind -eq 'signing') { $script:GH_SIGNING_PENDING = $true } else { $script:GH_AUTH_PENDING = $true }
}

# Registers one kind of key through gh, for an account gh is already logged in as.
# The kind is 'authentication' or 'signing', which is also gh's own --type value.
# The state is Get-GhKeyState's answer for that kind, read once by the caller so the gate and the add act on one listing.
# Returns whether the key is registered or now is, so the next kind may follow.
# A refused registration, such as a token without the scope, is a warning that names the remedy and never ends the run.
# The checks that follow report any key still unregistered and print the paste.
function Register-KeyThroughGh {
    param([ValidateSet('authentication', 'signing')][string]$Kind, [ValidateSet('registered', 'missing', 'unknown')][string]$State)
    if (-not (Test-PublicKeyReady)) {
        # A dry run before the key exists has nothing to read or register, so it says what a real run would do.
        if ($script:DRY_RUN) {
            info "[dry run] gh ssh-key add $($script:KEY).pub --type $Kind"
            Set-RegistrationPending -Kind $Kind
        }
        return $true
    }
    if ($state -eq 'registered') {
        info "Already registered as the $Kind key"
        return $true
    }
    if ($state -eq 'unknown') {
        warn "gh could not list its keys, so whether the $Kind key is registered is unknown. A login missing the admin:public_key or admin:ssh_signing_key scope is one cause, and $($script:GH_SCOPE_COMMAND) adds them."
        return $false
    }

    $title = [System.Net.Dns]::GetHostName()
    $code = Invoke-GhOnGitHubCom { run -Command 'gh' -Arguments @('ssh-key', 'add', "$($script:KEY).pub", '--title', $title, '--type', $Kind) }
    if ($code -ne 0) {
        warn "gh could not register the $Kind key. A missing scope is one cause, and $($script:GH_SCOPE_COMMAND) adds the scopes it needs. The key being in use on another account is the other."
        return $false
    }
    if (-not $script:DRY_RUN) {
        info "Registered as the $Kind key through gh, titled $title"
        if ($Kind -eq 'signing') { $script:GH_SIGNING_LISTED = $true }
        # The host's own answer may now be this key, so the next probe asks again.
        if ($Kind -eq 'authentication') {
            $script:GENERAL_PROBED = $false
            $script:GH_AUTH_LISTED = $true
        }
    } else {
        Set-RegistrationPending -Kind $Kind
    }
    return $true
}

# Whether gh may register the key for its account, warning with the reason where it may not.
# A key on another account needs no check here, since GitHub refuses the authentication add and the signing add follows only one that took.
function Test-GhRegistrationAllowed {
    param([string]$Account)
    # The gh CLI can hold several accounts, so its active one is not proof of the account this host is meant for.
    # A host whose existing ssh identity answers as another account is told so before anything is written, rather than after.
    # A host with no identity GitHub accepts names no account here, so it is unaffected.
    $general = Get-GeneralUser
    # A deploy key greets as owner/repository, which names no account, so it is not an identity to compare.
    if (Test-DeployKeyGreeting $general) { $general = '' }
    if ($general -and $general -ne $Account) {
        warn "gh is logged in as $Account, while this host's ssh identity answers as $general, so the key was not registered through gh. Log gh in as the intended account and re-run, or use the paste the checks below print for any registration still missing."
        return $false
    }
    return $true
}

# Registers both keys through gh where gh is logged in, before the checks that read them.
# Not being logged in, or not having gh, is the paste's case, so it is silent here and the checks below report it.
# The login itself is interactive and stays the operator's, so it is never run from here.
# The authentication key goes first, and a refusal there skips the signing key, since a refusal can mean the key belongs elsewhere.
# A key gh already lists as both kinds leaves nothing to write.
# So the gate is not asked, and a configured host is told to paste nothing.
function Register-KeysThroughGh {
    if (-not (Get-Command gh -ErrorAction SilentlyContinue)) { return }
    $account = Get-GhAccount
    if (-not $account) { return }
    $script:GH_ACCOUNT = $account

    $authState = Get-GhKeyState -Kind 'authentication'
    $signingState = Get-GhKeyState -Kind 'signing'
    # What gh's list shows is kept before the gate, so a refusal below does not throw it away for the checks after it.
    if ($authState -eq 'registered') { $script:GH_AUTH_LISTED = $true }
    if ($signingState -eq 'registered') { $script:GH_SIGNING_LISTED = $true }
    # A listing gh cannot read is most often a login without the key scopes.
    # So the scope remedy is the answer here, rather than the ssh probe's.
    # A dry run before the key exists has no key to list, which is a different case.
    # It goes on to say what a real run would do.
    if ($authState -eq 'unknown' -and (Test-PublicKeyReady)) {
        $null = Register-KeyThroughGh -Kind 'authentication' -State 'unknown'
        return
    }
    # A dry run with no key yet still asks whether gh can list keys, since a real run that cannot registers nothing.
    if ($script:DRY_RUN -and -not (Test-Path $script:KEY)) {
        $null = Invoke-GhOnGitHubCom { & gh ssh-key list | Out-String }
        if ($LASTEXITCODE -ne 0) {
            warn "gh could not list its keys, so a real run registers nothing through gh. A login missing the admin:public_key or admin:ssh_signing_key scope is one cause, and $($script:GH_SCOPE_COMMAND) adds them."
            return
        }
    }
    if (($authState -ne 'registered' -or $signingState -ne 'registered') -and -not (Test-GhRegistrationAllowed -Account $account)) {
        return
    }

    step "Registering the key through gh, logged in as $account"
    if (Register-KeyThroughGh -Kind 'authentication' -State $authState) {
        $null = Register-KeyThroughGh -Kind 'signing' -State $signingState
    }
}

# Returns whether anything reaches GitHub, since without that the signing check has no account to read.
# A dry run returns true where a real run registers the key through gh, since that run then reaches GitHub as gh's account.
function Test-Authentication {
    Resolve-GitHubUser
    # GitHub refuses the authentication add of a key that already authenticates, and the signing add follows only one that took.
    if ($script:MANAGED_KEY_AUTHENTICATES -and $script:GH_AUTH_PENDING) {
        $script:GH_AUTH_PENDING = $false
        $script:GH_SIGNING_PENDING = $false
    }
    if ($script:GH_AUTH_PENDING) {
        # After the real run's add the managed key answers as gh's account, so that is the account the signing check reads.
        # A host identity answering as anyone else, such as a deploy key's owner/repo, still answers so after the add.
        # So the real run warns of it, and the dry run does too.
        $general = Get-GeneralUser
        if ($general -and $general -ne $script:GH_ACCOUNT) {
            warn "This host authenticates as $general with another key, while the managed key belongs to $($script:GH_ACCOUNT)"
        }
        $script:GITHUB_USER = $script:GH_ACCOUNT
        info '[dry run] Where gh does not list the managed key yet, a real run registers it as an authentication key through gh, so nothing needs pasting.'
        return $true
    }
    # Where ssh reached nothing but gh lists the key, a paste would only send the reader to register it again.
    if (-not $script:GITHUB_USER -and $script:GH_AUTH_LISTED) {
        warn "ssh could not reach GitHub, so this host's authentication was not checked. gh lists the managed key as $($script:GH_ACCOUNT)'s authentication key, so nothing needs pasting. Check this host's network or ssh config, then run again."
        return $false
    }
    if (-not $script:GITHUB_USER) {
        Show-RegistrationNeeded -Kind 'authentication' -Type 'Authentication'
        warn 'Authentication does not work yet, so nothing that reaches GitHub will work until the key above is registered'
        return $false
    }
    if ($script:MANAGED_KEY_AUTHENTICATES) {
        info "Authenticated as $($script:GITHUB_USER), with the managed key"
        return $true
    }
    if ($script:GH_AUTH_LISTED) {
        # The isolated probe cannot reach GitHub on a host that needs its ssh config.
        # The list gh returns already shows the key on gh's account, whichever account the host's other identity answers as.
        info "Authenticated as $($script:GITHUB_USER), and gh lists the managed key as $($script:GH_ACCOUNT)'s authentication key"
        return $true
    }
    # The host reaches GitHub, so this is not a failure, and the isolated probe did not show the managed key doing it.
    # A host reaching GitHub only through its ssh config can still hold the managed key there, so the list GitHub publishes answers before any paste.
    $listed = Test-KeyRegistered -Kind 'auth'
    if ($listed -eq 'registered') {
        info "Authenticated as $($script:GITHUB_USER), and GitHub publishes the managed key as $($script:GITHUB_USER)'s authentication key"
    } elseif ($listed -eq 'unknown') {
        warn "This host authenticates as $($script:GITHUB_USER), but GitHub could not be reached to read whether the managed key is registered there. Run this again once GitHub answers."
    } else {
        info "Authenticated as $($script:GITHUB_USER), with a key other than the managed one"
        Show-RegistrationNeeded -Kind 'authentication' -Type 'Authentication'
        warn 'This host authenticates with a key other than the managed one, so the managed key is registered nowhere and revoking this host alone would not cut its access'
    }
    return $true
}

function Show-SigningRegistration {
    if ($script:GH_SIGNING_PENDING) {
        info '[dry run] Where gh does not list the signing key yet, a real run registers it through gh where the login holds the admin:ssh_signing_key scope.'
        return
    }
    switch (Get-SigningRegistrationState) {
        'registered' { info 'The signing key is registered' }
        'missing' {
            Show-RegistrationNeeded -Kind 'signing' -Type 'Signing'
            warn 'Commits sign and verify locally, and show as unverified on GitHub until the key above is registered as a signing key'
        }
        default { warn 'GitHub could not be reached, so whether the signing key is registered is unknown' }
    }
}

# --- Actions ---

function Show-Status {
    log 'Host identity'
    foreach ($tool in 'git', 'ssh') {
        if (Get-Command $tool -ErrorAction SilentlyContinue) { ok "$tool installed" } else { missing "$tool installed, which install-tools.ps1 -Install git provides" }
    }
    if (Test-Path $script:KEY) { ok "SSH key at $($script:KEY)" } else { missing "SSH key at $($script:KEY)" }

    $acl = Test-KeyAcl
    if ($null -eq $acl) { missing 'the key file ACL, unknown until the key exists' }
    elseif ($acl) { ok 'the key file is readable only by its owner' }
    else { missing "the key file is readable only by its owner, repair it with: icacls `"$($script:KEY)`" /inheritance:r /grant:r `"`$env:USERNAME:F`"" }

    $known = Test-GitHubKnownHost
    Resolve-GitHubUser
    if ($script:GITHUB_USER) { ok "SSH authentication to GitHub, as $($script:GITHUB_USER)" }
    elseif (-not $known) { missing 'SSH authentication to GitHub, unchecked because github.com is not in known_hosts, which -Configure adds' }
    else { missing 'SSH authentication to GitHub' }

    if ($script:MANAGED_KEY_AUTHENTICATES) { ok 'The managed key is the one that authenticates' }
    elseif ($script:GITHUB_USER) { missing 'The managed key authenticates, so the account above answered with another key or through this host ssh config' }
    else { missing 'The managed key authenticates' }

    log ''
    log 'Registration, as GitHub publishes it'
    # Which account to ask about comes from authentication, so with none there is no question to ask.
    # That reads differently from having asked and failed.
    if (-not $script:GITHUB_USER -or -not (Get-KeyBody)) {
        missing 'Authentication key registered, unknown until authentication works'
        missing 'Signing key registered, unknown until authentication works'
    } else {
        foreach ($pair in @(@('auth', 'Authentication'), @('signing', 'Signing'))) {
            switch (Test-KeyRegistered -Kind $pair[0]) {
                'registered' { ok "$($pair[1]) key registered" }
                'unknown' { missing "$($pair[1]) key registered, GitHub could not be reached to check" }
                default { missing "$($pair[1]) key registered" }
            }
        }
    }

    log ''
    log 'git configuration'
    foreach ($key in 'user.name', 'user.email', 'credential.helper', 'gpg.format',
        'user.signingkey', 'commit.gpgsign', 'tag.gpgsign', 'gpg.ssh.allowedSignersFile') {
        $value = Get-GitConfig $key
        if ($value) { ok "$key = $value" } else { missing $key }
    }

    # The shared checkout settings are reported apart, because of the following.
    #   - Absent is the right state for a host one account uses.
    #   - Listing them as missing would read as two gaps to close.
    $shared = @(& git config --global --get-all safe.directory 2>$null)
    if ($shared.Count -gt 0) {
        $unique = @($shared | Sort-Object -Unique)
        ok "safe.directory = $($unique -join ' ')"
        if ($shared.Count -gt $unique.Count) {
            info "$($shared.Count) entries for $($unique.Count) path(s), so this setting was added more than once"
        }
    } else {
        info '[    ] safe.directory not set, which -SharedCheckout <path> sets where a checkout is shared'
    }

    Show-AgentStatus
    Show-GhStatus

    log ''
    log 'Signing'
    if (Test-Signing) { ok 'A commit signs and verifies on this host' } else { missing 'A commit signs and verifies on this host' }
}

function Invoke-Configure {
    Test-Prerequisite
    Resolve-Identity
    New-KeyIfAbsent
    Add-KnownHost

    # The local configuration comes first, because none of it needs GitHub.
    # A host that cannot authenticate yet, which is every host between creating its key and registering it, still ends this run with:
    #   - Its identity.
    #   - Its signing configuration.
    #   - A commit that verifies locally.
    Set-GitIdentity
    Set-SharedCheckout
    Set-Signing
    Set-GhProtocol

    step 'Signing a commit to check the configuration'
    if ($script:DRY_RUN) {
        info '[dry run] sign and verify a commit in a throwaway repository'
    } elseif (Test-Signing) {
        info 'A commit signs and verifies'
    } else {
        die "A commit did not verify. Check $($script:ALLOWED_SIGNERS) holds this host key against $($script:WANT_EMAIL)."
    }

    Register-KeysThroughGh

    step 'Checking the key registrations at GitHub'
    if (-not (Test-Authentication)) { return }
    Show-SigningRegistration

    Show-AgentStatus
    step 'Done'
}

# --- Entry ---

# PowerShell records which switches were given and not the order they came in, so two actions is a refusal rather than the last one winning.
# Refusing is also the better answer: an action silently discarded is one the caller believes ran.
function Resolve-Mode {
    $given = @($script:ACTIONS.Keys | Where-Object { $script:ACTIONS[$_] })
    if ($given.Count -gt 1) { die "More than one action given ($($given -join ', ')), name one" }
    if ($given.Count -eq 0) { return 'status' }
    return $given[0]
}

# --- Console encoding ---

function Test-OutputToConsole {
    return (-not [Console]::IsOutputRedirected)
}

# Runs the script with the console in UTF-8, since a tool's UTF-8 output otherwise reads as the console's OEM code page.
# Redirected output is left alone, since PowerShell keeps writing it in the encoding it started with and the switch would lose characters.
# A process with no console refuses the switch, which is not a failure.
function Invoke-WithUtf8Console {
    param([Parameter(Mandatory)][scriptblock]$Body)
    $previous = [Console]::OutputEncoding
    $switched = $false
    if (Test-OutputToConsole) {
        try {
            [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
            $switched = $true
        } catch {
            $switched = $false
        }
    }
    try {
        & $Body
    } finally {
        if ($switched) { [Console]::OutputEncoding = $previous }
    }
}

function main {
    if ($script:WANT_HELP) { usage; exit 0 }
    if ($PSVersionTable.PSVersion.Major -lt 7) {
        die "This script needs PowerShell 7 or later, and this is $($PSVersionTable.PSVersion). Install it with: winget install --id Microsoft.PowerShell --exact --source winget"
    }
    $script:MODE = Resolve-Mode
    Test-Prerequisite

    if ($script:MODE -eq 'status') { Show-Status } else { Invoke-Configure }
}

Invoke-WithUtf8Console { main }
