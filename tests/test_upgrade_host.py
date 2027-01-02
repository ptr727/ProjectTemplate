#!/usr/bin/env python3
"""Tests for `upgrade-host.ps1`, driven through the script's own functions.

The registry read and write, the directory probe, the session-user check, and the broadcast are stubbed.
So no test reads or changes the host's real `Path`, and the same cases run wherever `pwsh` does.
The package upgrade tests stub winget, the process list, and the command runner, so none runs a command that changes the host.

Run as `python3 tests/test_upgrade_host.py`, or under `python3 -m unittest discover -s tests`.
"""

from __future__ import annotations

import base64
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar
from unittest import mock

import no_live_gh  # noqa: F401
from host_capability import RUNNING_AS_ROOT
from pwsh_status import failure_message, unless_crashed

ROOT = Path(__file__).resolve().parent.parent
UPGRADER = ROOT / "host-setup" / "windows" / "upgrade-host.ps1"

FUNCTIONS = (
    "Get-PathEntryTarget",
    "Get-PathEntryKey",
    "Get-NormalizedFolder",
    "Get-PathEntryState",
    "Get-PathCleanup",
    "Get-PathWriteScope",
    "Show-PathFinding",
    "Invoke-PathCleanup",
    "Show-Status",
    "Test-StaleVariable",
    "Invoke-PackageUpgrade",
    "Show-UpgradeSummary",
    "Format-ExitCode",
    "Get-UpgradeHint",
    "Get-SourceSuffix",
    "Get-PackageLocation",
    "Test-LinkedPackageEntry",
    "Test-KeepFile",
    "Get-CommandExtension",
    "Get-PackageFolderId",
    "Find-OtherCopy",
    "Get-CopyAdvice",
    "Test-PackageLinked",
    "Get-LinkTargetList",
    "Get-RelinkCandidate",
    "Invoke-PackageRelink",
    "Read-RelinkRecord",
    "Save-RelinkRecord",
    "Split-RelinkCandidate",
    "Start-PowerShellHelper",
    "Invoke-PowerShellHandoff",
    "Get-HandoffRefusal",
    "Test-HelperAlive",
    "Invoke-Upgrade",
    "Show-HelperOutcome",
    "ConvertTo-ComparableVersion",
    "Get-MsiFinishRow",
    "Get-MoveRecord",
    "Get-HelperMode",
    "Get-KeptMsiText",
)

HARNESS = r"""
param([string]$Script, [string]$Cases)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$case = Get-Content -Raw -LiteralPath $Cases | ConvertFrom-Json -AsHashtable
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Script, [ref]$null, [ref]$null)
$wanted = $case.functions
foreach ($definition in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $wanted -contains $node.Name }, $true)) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
foreach ($assignment in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.AssignmentStatementAst] -and @('$PATH_KEPT_REASON', '$PATH_REDUNDANT_REASON', '$UNKNOWN_REASON', '$HELPER_WAIT_SECONDS', '$UPGRADED_IDS', '$WINGET') -contains $node.Left.Extent.Text }, $false)) {
    . ([scriptblock]::Create($assignment.Extent.Text))
}

$LINES = [Collections.Generic.List[string]]::new()
$WRITES = [Collections.Generic.List[object]]::new()
$CONFIRMS = [Collections.Generic.List[string]]::new()
$BROADCASTS = 0
function log { param([string]$Message = '') $script:LINES.Add($Message) }
function info { param([string]$Message) $script:LINES.Add("  $Message") }
function step { param([string]$Message) $script:LINES.Add("==> $Message") }
function warn { param([string]$Message) $script:LINES.Add("WARNING: $Message") }
function die { param([string]$Message) throw "DIE $Message" }
function confirm { param([string]$Question) $script:CONFIRMS.Add($Question); return $script:case.confirm }
$READS = @{ Machine = 0; User = 0 }
function Read-PathScope {
    param([string]$Scope)
    $script:READS[$Scope]++
    $raw = $script:case.stored[$Scope].raw
    $kind = $script:case.stored[$Scope].kind
    if ($script:READS[$Scope] -gt 1 -and $script:case.changedOnReread -contains $Scope) { $raw += ';C:\installed-meanwhile' }
    if ($script:READS[$Scope] -gt 1 -and $script:case.kindChangedOnReread -contains $Scope) { $kind = 'String' }
    @{ Raw = $raw; Kind = $kind }
}
function Read-StoredVariable {
    param([string]$Name)
    if ($script:case.storedVariables.ContainsKey($Name)) { return $script:case.storedVariables[$Name] }
    return $null
}
if ($wanted -notcontains 'Get-TargetVariable') {
    function Get-TargetVariable {
        param([string]$Name, [string]$Target)
        $values = $script:case.targetVariables[$Target]
        if ($values -and $values.ContainsKey($Name)) { return $values[$Name] }
        return $null
    }
}
function Write-PathScope {
    param([string]$Scope, [string]$Value, $Kind)
    if ($script:case.failWrite -eq $Scope) { throw 'access denied' }
    $script:WRITES.Add([ordered]@{ scope = $Scope; value = $Value; kind = "$Kind" })
}
function Send-EnvironmentChange { $script:BROADCASTS++; return $true }
function Get-DirectoryState {
    param([string]$Path)
    if ($script:case.directories.ContainsKey($Path)) { return $script:case.directories[$Path] }
    return 'missing'
}
function Get-SessionUserMatch { return $script:case.sessionUser }
function Write-PathLengthWarning { }
function Get-HostDescription { 'a host' }
function Write-Host { param([Parameter(ValueFromRemainingArguments)]$Object) $script:LINES.Add("$Object") }
$COMMANDS = [Collections.Generic.List[string]]::new()
$global:LASTEXITCODE = 0
if ($wanted -notcontains 'Get-Upgradable') {
    function Get-Upgradable {
        if ($script:case.upgradable) { return $script:case.upgradable }
        @{ Ready = @(); Unknown = @(); Explicit = @(); Truncated = @() }
    }
}
if ($wanted -notcontains 'Get-PortableHolder') {
    function Get-PortableHolder {
        param([string]$Id)
        if (-not $script:case.holders.ContainsKey($Id)) { return , @() }
        , @($script:case.holders[$Id])
    }
}
if ($wanted -notcontains 'run') {
    function run {
        param([string]$Command, [Parameter(ValueFromRemainingArguments)][string[]]$Arguments)
        $script:COMMANDS.Add("$Command $($Arguments -join ' ')")
        $id = $Arguments[[array]::IndexOf($Arguments, '--id') + 1]
        if ($script:case.exitCodes.ContainsKey($id)) { return [int]$script:case.exitCodes[$id] }
        return 0
    }
}
$DOWNLOADS = [Collections.Generic.List[string]]::new()
function winget {
    if ($args[0] -eq 'download') {
        $script:DOWNLOADS.Add(($args -join ' '))
        $directory = $args[[array]::IndexOf($args, '--download-directory') + 1]
        $global:LASTEXITCODE = [int]$script:case.downloadCode
        if ($global:LASTEXITCODE -eq 0) {
            foreach ($name in $script:case.downloadFiles.Keys) { [IO.File]::WriteAllBytes((Join-Path $directory $name), [Convert]::FromBase64String($script:case.downloadFiles[$name])) }
        }
        return
    }
    $script:case.wingetText; $global:LASTEXITCODE = [int]$script:case.wingetCode
}
if ($wanted -notcontains 'Test-PackageModified') {
    function Test-PackageModified {
        param([string]$Id, [string]$Version, [string]$Folder)
        $script:CHECKS.Add("$Id $Version $Folder")
        if ($script:case.modified.ContainsKey($Id)) { return @{ State = 'modified'; Files = @($script:case.modified[$Id]); Reason = '' } }
        if ($script:case.uncheckable.ContainsKey($Id)) { return @{ State = 'unknown'; Files = @(); Reason = $script:case.uncheckable[$Id] } }
        return @{ State = 'clean'; Files = @(); Reason = '' }
    }
}
$CHECKS = [Collections.Generic.List[string]]::new()
if ($wanted -notcontains 'Get-DeveloperMode') {
    function Get-DeveloperMode { return $script:case.developerMode }
}
if ($wanted -notcontains 'Get-InstallerType') {
    function Get-InstallerType {
        param([string]$Id, [string]$Version)
        if ($script:case.types.ContainsKey($Id)) { return $script:case.types[$Id] }
        return 'portable'
    }
}
if ($wanted -notcontains 'Get-InstalledVersion') {
    function Get-InstalledVersion {
        param([string]$Id)
        if ($script:case.versions.ContainsKey($Id)) { return $script:case.versions[$Id] }
        return $null
    }
}
function Get-FolderFile {
    param([string]$Path)
    if ($script:case.unreadableFolders -contains $Path) { return $null }
    if ($script:case.folders.ContainsKey($Path)) { return , @($script:case.folders[$Path]) }
    # A Links directory holds the shortcuts the case names, and any other folder not named holds nothing.
    return , @($script:case.links.Keys | Where-Object { $Path.EndsWith('\WinGet\Links') -and (-not $_.Contains('\') -or $_.StartsWith("$Path\", [StringComparison]::OrdinalIgnoreCase)) } | ForEach-Object { ($_ -split '\\')[-1] })
}
function Get-LinkEntryList {
    param([string]$Links)
    if ($script:case.linksUnreadable) { return $null }
    if ($script:case.linksUnreadableAfter -and $script:COMMANDS.Count -gt 0) { return $null }
    $entries = @()
    $sources = @($script:case.links)
    if ($script:COMMANDS.Count -gt 0) { $sources += $script:case.linksAfter }
    foreach ($source in $sources) {
        foreach ($key in $source.Keys) {
            # A key that is a full path belongs to the Links directory it names, and a bare key to every one.
            if ($key.Contains('\') -and -not $key.StartsWith("$Links\", [StringComparison]::OrdinalIgnoreCase)) { continue }
            $entries += [pscustomobject]@{ Name = ($key -split '\\')[-1]; Target = $source[$key] }
        }
    }
    return , $entries
}
$HELPERS = [Collections.Generic.List[string]]::new()
if ($wanted -notcontains 'Get-PowerShellInstallKind') { function Get-PowerShellInstallKind { return $script:case.psKind } }
if ($wanted -notcontains 'Test-PackagePinned') { function Test-PackagePinned { return [bool]$script:case.pinned } }
if ($wanted -notcontains 'Get-MoveOwner') { function Get-MoveOwner { return $script:case.moveOwner } }
function Test-MsiRegistered { param([string]$ProductCode) return $script:case.installedMsis -contains $ProductCode }
function Test-CanPrompt { return [bool]$script:case.canPrompt }
function Get-MsixRegisteredVersion { return $script:case.msixRegistered }
function Get-RunningPowerShellVersion { return $script:case.runningVersion }
if ($wanted -notcontains 'Get-MsiProductCode') { function Get-MsiProductCode { return $script:case.productCode } }
if ($case.registry) {
    function Get-ChildItem {
        param([string]$LiteralPath, $ErrorAction)
        foreach ($entry in $script:case.registry) { [pscustomobject]@{ PSPath = $entry.key; PSChildName = $entry.key } }
    }
    function Get-ItemProperty {
        param([string]$LiteralPath, $ErrorAction)
        $entry = $script:case.registry | Where-Object { $_.key -eq $LiteralPath }
        [pscustomobject]@{ DisplayName = $entry.name; WindowsInstaller = 1 }
    }
}
$REMOVED = [Collections.Generic.List[string]]::new()
function Remove-Item {
    param($LiteralPath, [switch]$Force, [switch]$Recurse, $ErrorAction)
    $script:REMOVED.Add($LiteralPath)
    # Only a directory this script made in the real temp directory is deleted, so the other cases touch nothing.
    if ($LiteralPath -like '*upgrade-host-check-*' -and (Test-Path -LiteralPath $LiteralPath)) { Microsoft.PowerShell.Management\Remove-Item -LiteralPath $LiteralPath -Recurse -Force }
}
function Get-HelperLogPath { return $script:case.helperLogPath }
function Get-RelinkRecordPath { return $script:case.recordPath }
function Write-HelperScript { return 'C:\temp\upgrade-host-pwsh-test.ps1' }
function Start-HelperProcess {
    param([string[]]$Arguments)
    if ($script:case.helperFails) { throw 'no powershell.exe' }
    $script:HELPERS.Add(($Arguments -join ' '))
}
if ($wanted -notcontains 'Read-HelperOutcome') { function Read-HelperOutcome { if ($script:case.helperOutcome) { return [pscustomobject]$script:case.helperOutcome } return $null } }
function Get-CimInstance {
    param($ClassName, $Filter, $ErrorAction)
    $live = $script:case.liveProcess
    if ($live -and $live.ContainsKey("unreadable")) { throw 'access denied' }
    if ($live -and $Filter -eq "ProcessId = $($live.id)") { [pscustomobject]@{ Name = "$($live.name).exe"; CreationDate = $(if ($live["start"]) { [datetime]$live["start"] }) } }
}
$PENDING_HANDOFF = @()
function Assert-DockerStopped { }
function Invoke-WslUpdate { $script:LINES.Add('wsl update') }
if ($case.action -eq 'upgrade') {
    function Invoke-PackageRelink {
        $script:LINES.Add('relink')
        if ($script:case.relinkThrows) { throw 'DIE relink failed' }
    }
}
function Get-RunningProcess { , @($script:case.processes) }
function Get-ParentProcessName { param([int]$ProcessId) return $script:case.parents["$ProcessId"] }
function Get-WslVersion { '2.0' }
function Get-DockerProcess { , @() }

foreach ($name in $case.environment.Keys) { Set-Item -LiteralPath "Env:\$name" -Value $case.environment[$name] }
$ELEVATED = $case.elevated
$DRY_RUN = $case.dryRun
$MODE = if ($case.mode) { $case.mode } else { 'cleanpath' }
$outcome = 'ok'
try {
    switch ($case.action) {
        'plan' { $plan = Get-PathCleanup -Machine $case.stored.Machine.raw -User $case.stored.User.raw }
        'upgradable' { $found = Get-Upgradable }
        'holder' { $found = Get-PortableHolder -Id $case.holderId }
        'version' { $found = Get-InstalledVersion -Id $case.holderId }
        'type' { $found = Get-InstallerType -Id $case.holderId -Version '1.0' }
        'candidates' { $found = Get-RelinkCandidate }
        'targetvariable' {
            $found = [ordered]@{}
            foreach ($target in 'Process', 'User', 'Machine') { $found[$target] = Get-TargetVariable -Name $case.holderId -Target $target }
        }
        'othercopy' { $found = Find-OtherCopy -Program "$($case.holderId)\one.exe" -SearchEntry ($case.stored.User.raw -split ';') -Root $case.holderId -Links (Get-PackageLocation)[0].Links }
        'upgrade' { Invoke-Upgrade }
        'upgradeflow' { Invoke-PackageUpgrade; Invoke-PowerShellHandoff }
        'upgraderelink' { Invoke-PackageUpgrade; Invoke-PackageRelink }
        'kind' { $found = Get-PowerShellInstallKind -InstallPath $case.holderId }
        'productcode' { $found = Get-MsiProductCode }
        'owner' { $found = Get-MoveOwner }
        'helpertext' { $found = Get-HelperScriptText }
        'pinned' { $found = Test-PackagePinned -Id $case.holderId }
        'check' { $found = Test-PackageModified -Id 'Vendor.One' -Version '1.0' -Folder $case.folderPath }
        default { & $case.action }
    }
} catch {
    if ("$_" -notlike 'DIE *') { throw }
    $outcome = "$_"
}
[ordered]@{
    outcome    = $outcome
    lines      = $LINES
    writes     = $WRITES
    confirms   = $CONFIRMS
    broadcasts = $BROADCASTS
    plan       = if ($case.action -eq 'plan') { $plan } else { $null }
    found      = if ($case.action -in 'upgradable', 'holder', 'version', 'type', 'candidates', 'othercopy', 'kind', 'productcode', 'pinned', 'owner', 'helpertext', 'check', 'targetvariable') { $found } else { $null }
    commands   = $COMMANDS
    helpers    = $HELPERS
    removed    = $REMOVED
    downloads  = $DOWNLOADS
    checks     = $CHECKS
} | ConvertTo-Json -Depth 6
"""

LIVE_ROOT = {"C:\\": "present"}
MSI_CODE = "{11111111-2222-3333-4444-555555555555}"
OTHER_CODE = "{99999999-2222-3333-4444-555555555555}"
MOVE_OWNER = "EXAMPLE-HOST/S-1-5-21-1-2-3-1001"


def drive(
    action: str,
    machine: str = "",
    user: str = "",
    directories: dict[str, str] | None = None,
    **options: Any,
) -> dict[str, Any]:
    """Run `action` against stubbed registry halves, returning what it printed and wrote."""
    case = {
        "functions": [*FUNCTIONS, *options.get("real", [])],
        "action": action,
        "stored": {
            "Machine": {"raw": machine, "kind": "ExpandString"},
            "User": {"raw": user, "kind": "ExpandString"},
        },
        "directories": {**LIVE_ROOT, **(directories or {})},
        "elevated": options.get("elevated", False),
        "sessionUser": options.get("session_user", "same"),
        "storedVariables": options.get("stored_variables", {}),
        "targetVariables": options.get("target_variables", {}),
        "changedOnReread": options.get("changed_on_reread", []),
        "kindChangedOnReread": options.get("kind_changed_on_reread", []),
        "failWrite": options.get("fail_write", ""),
        "dryRun": options.get("dry_run", False),
        "confirm": options.get("confirm", True),
        "environment": options.get("environment", {}),
        "upgradable": options.get("upgradable"),
        "holders": options.get("holders", {}),
        "exitCodes": options.get("exit_codes", {}),
        "wingetText": options.get("winget_text", ""),
        "wingetCode": options.get("winget_code", 0),
        "processes": options.get("processes", []),
        "parents": options.get("parents", {}),
        "holderId": options.get("holder_id", ""),
        "developerMode": options.get("developer_mode", True),
        "versions": options.get("versions", {}),
        "folders": options.get("folders", {}),
        "unreadableFolders": options.get("unreadable_folders", []),
        "types": options.get("types", {}),
        "modified": options.get("modified", {}),
        "uncheckable": options.get("uncheckable", {}),
        "downloadCode": options.get("download_code", 0),
        "downloadFiles": options.get("download_files", {}),
        "folderPath": options.get("folder_path", ""),
        "links": options.get("links", {}),
        "linksUnreadable": options.get("links_unreadable", False),
        "linksAfter": options.get("links_after", {}),
        "linksUnreadableAfter": options.get("links_unreadable_after", False),
        "psKind": options.get("ps_kind", "msix"),
        "productCode": options.get("product_code"),
        "msixRegistered": options.get("msix_registered"),
        "pinned": options.get("pinned", False),
        "runningVersion": options.get("running_version", "7.6.1"),
        "helperFails": options.get("helper_fails", False),
        "helperOutcome": options.get("helper_outcome"),
        "helperLogPath": "C:\\logs\\powershell-helper.json",
        "moveOwner": MOVE_OWNER,
        "installedMsis": options.get("installed_msis", [MSI_CODE]),
        "canPrompt": options.get("can_prompt", True),
        "liveProcess": options.get("live_process"),
        "registry": options.get("registry"),
        "mode": options.get("mode", ""),
        "relinkThrows": options.get("relink_throws", False),
    }
    with tempfile.TemporaryDirectory() as directory:
        record = Path(directory, "state", "relink-no-link.json")
        case["recordPath"] = str(record)
        if "record" in options:
            record.parent.mkdir()
            stored = options["record"]
            record.write_text(
                stored if isinstance(stored, str) else json.dumps(stored), encoding="utf-8"
            )
        if "helper_log" in options:
            log = Path(directory, "powershell-helper.json")
            log.write_text(options["helper_log"], encoding="utf-8")
            case["helperLogPath"] = str(log)
        harness = Path(directory, "harness.ps1")
        harness.write_text(HARNESS, encoding="utf-8")
        data = Path(directory, "case.json")
        data.write_text(json.dumps(case), encoding="utf-8")
        result = subprocess.run(
            [
                "pwsh",
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(harness),
                "-Script",
                str(UPGRADER),
                "-Cases",
                str(data),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=120,
        )
        if result.returncode != 0:
            raise AssertionError(failure_message("harness", "pwsh", result))
        output: dict[str, Any] = json.loads(result.stdout)
        stored = record.read_text(encoding="utf-8-sig") if record.exists() else None
        try:
            output["record"] = None if stored is None else json.loads(stored)
        except json.JSONDecodeError:
            output["record"] = stored
    return output


def removed(plan: dict[str, Any], scope: str) -> list[tuple[str, str]]:
    """The entries a plan removes from one half, each with its reason."""
    return [(row["Entry"], row["Reason"]) for row in plan[scope]["Removed"]]


@unittest.skipUnless(shutil.which("pwsh"), "needs pwsh to drive upgrade-host.ps1's own functions")
class TestPathCleanupPlan(unittest.TestCase):
    """Which entries a cleanup removes, which it keeps, and the value it would write."""

    def test_the_first_of_two_equal_entries_is_kept_in_effective_order(self) -> None:
        live = {"C:\\a": "present", "C:\\b": "present"}
        plan = drive(
            "plan",
            machine="C:\\a;c:\\A\\;C:\\b",
            user="C:\\b\\.;C:\\a;C:\\B",
            directories=live,
        )["plan"]
        self.assertEqual(plan["Machine"]["Value"], "C:\\a;C:\\b")
        self.assertEqual([entry for entry, _ in removed(plan, "Machine")], ["c:\\A\\"])
        self.assertEqual(plan["User"]["Value"], "")
        self.assertEqual(
            removed(plan, "User"),
            [(entry, "repeats an earlier entry") for entry in ("C:\\b\\.", "C:\\a", "C:\\B")],
        )

    def test_a_user_entry_repeated_later_in_the_user_half_keeps_the_first(self) -> None:
        live = {"C:\\tools": "present", "C:\\other": "present"}
        plan = drive("plan", user="C:\\tools;C:\\other;C:\\TOOLS\\", directories=live)["plan"]
        self.assertEqual(plan["User"]["Value"], "C:\\tools;C:\\other")

    def test_an_entry_is_dead_only_under_a_root_that_answers(self) -> None:
        directories = {
            "C:\\present": "present",
            "C:\\locked": "unreadable",
            "Z:\\": "missing",
            "\\\\server\\share": "unreadable",
        }
        entries = [
            "C:\\present",
            "C:\\gone",
            "Z:\\tools",
            "\\\\server\\share\\bin",
            "C:\\locked",
            "bin",
        ]
        plan = drive("plan", user=";".join(entries), directories=directories)["plan"]
        self.assertEqual(removed(plan, "User"), [("C:\\gone", "does not exist")])
        self.assertEqual(
            plan["User"]["Value"], "C:\\present;Z:\\tools;\\\\server\\share\\bin;C:\\locked;bin"
        )
        unjudged = {row["Entry"]: row["Reason"] for row in plan["User"]["Unjudged"]}
        self.assertEqual(
            set(unjudged), {"Z:\\tools", "\\\\server\\share\\bin", "C:\\locked", "bin"}
        )
        self.assertIn("did not answer", unjudged["Z:\\tools"])
        self.assertIn("did not answer", unjudged["\\\\server\\share\\bin"])
        self.assertIn("could not be read", unjudged["C:\\locked"])
        self.assertIn("not a full path", unjudged["bin"])

    def test_a_drive_root_is_not_a_duplicate_of_the_bare_drive(self) -> None:
        plan = drive(
            "plan",
            user="C:\\;C:;C:\\.;c:\\\\",
            directories={"C:\\": "present", "c:\\\\": "present"},
        )["plan"]
        self.assertEqual(plan["User"]["Value"], "C:\\;C:")
        self.assertEqual(
            removed(plan, "User"),
            [("C:\\.", "repeats an earlier entry"), ("c:\\\\", "repeats an earlier entry")],
        )
        self.assertIn("not a full path", plan["User"]["Unjudged"][0]["Reason"])

    def test_a_literal_percent_in_a_directory_name_is_judged(self) -> None:
        plan = drive(
            "plan",
            user="C:\\tools\\50%;C:\\gone\\100%",
            directories={"C:\\tools\\50%": "present"},
        )["plan"]
        self.assertEqual(plan["User"]["Value"], "C:\\tools\\50%")
        self.assertEqual(removed(plan, "User"), [("C:\\gone\\100%", "does not exist")])
        self.assertEqual(plan["User"]["Unjudged"], [])

    def test_an_entry_naming_a_file_is_removed(self) -> None:
        plan = drive(
            "plan",
            user="C:\\tools\\tool.exe;C:\\tools",
            directories={"C:\\tools\\tool.exe": "file", "C:\\tools": "present"},
        )["plan"]
        self.assertEqual(
            removed(plan, "User"), [("C:\\tools\\tool.exe", "names a file rather than a directory")]
        )
        self.assertEqual(plan["User"]["Value"], "C:\\tools")

    def test_empty_entries_are_removed(self) -> None:
        plan = drive(
            "plan", user=";C:\\a;; ;C:\\b;", directories={"C:\\a": "present", "C:\\b": "present"}
        )["plan"]
        self.assertEqual(plan["User"]["Value"], "C:\\a;C:\\b")
        self.assertEqual(len(removed(plan, "User")), 4)

    def test_a_quoted_entry_is_judged_by_the_directory_inside_the_quotes(self) -> None:
        plan = drive(
            "plan",
            user='"C:\\Program Files\\x";C:\\Program Files\\x',
            directories={"C:\\Program Files\\x": "present"},
        )["plan"]
        self.assertEqual(plan["User"]["Value"], '"C:\\Program Files\\x"')

    def test_kept_entries_keep_their_unexpanded_text(self) -> None:
        plan = drive(
            "plan",
            user="%T3862%\\bin;%T3862%\\BIN\\;%NOT_SET_3862%\\x",
            directories={"C:\\home\\bin": "present"},
            environment={"T3862": "C:\\home"},
        )["plan"]
        self.assertEqual(plan["User"]["Value"], "%T3862%\\bin;%NOT_SET_3862%\\x")
        self.assertEqual(removed(plan, "User"), [("%T3862%\\BIN\\", "repeats an earlier entry")])
        self.assertIn("does not expand", plan["User"]["Unjudged"][0]["Reason"])

    def test_an_entry_whose_variable_changed_since_the_terminal_started_is_kept(self) -> None:
        plan = drive(
            "plan",
            user="%J3862%\\bin;C:\\jdk-new\\bin",
            directories={"C:\\jdk-new\\bin": "present"},
            environment={"J3862": "C:\\jdk-old"},
            stored_variables={"J3862": "C:\\jdk-new"},
        )["plan"]
        self.assertEqual(removed(plan, "User"), [])
        self.assertEqual(plan["User"]["Value"], "%J3862%\\bin;C:\\jdk-new\\bin")
        self.assertIn("changed after this terminal started", plan["User"]["Unjudged"][0]["Reason"])

    def test_an_unchanged_stored_variable_is_judged(self) -> None:
        plan = drive(
            "plan",
            user="%J3862%\\bin",
            environment={"J3862": "C:\\jdk-old"},
            stored_variables={"J3862": "C:\\jdk-old"},
        )["plan"]
        self.assertEqual(removed(plan, "User"), [("%J3862%\\bin", "does not exist")])


@unittest.skipUnless(shutil.which("pwsh"), "needs pwsh to drive upgrade-host.ps1's own functions")
class TestPathCleanupWrite(unittest.TestCase):
    """Which halves a run writes for its elevation, and what it prints and sends around the write."""

    MACHINE = "C:\\keep;C:\\gone-machine"
    USER = "%T3862%\\bin;C:\\gone-user;C:\\keep"
    LIVE: ClassVar[dict[str, str]] = {"C:\\keep": "present", "C:\\home\\bin": "present"}

    def clean(self, **options: Any) -> dict[str, Any]:
        return drive(
            "Invoke-PathCleanup",
            machine=self.MACHINE,
            user=self.USER,
            directories=self.LIVE,
            environment={"T3862": "C:\\home"},
            **options,
        )

    def test_unelevated_cleans_the_user_half_and_names_the_machine_findings(self) -> None:
        result = self.clean(elevated=False)
        self.assertEqual(result["outcome"], "ok")
        self.assertEqual(
            result["writes"], [{"scope": "User", "value": "%T3862%\\bin", "kind": "ExpandString"}]
        )
        text = "\n".join(result["lines"])
        self.assertIn("remove  C:\\gone-machine", text)
        self.assertIn("needs an elevated run, such as this same command under gsudo", text)
        self.assertEqual(result["broadcasts"], 1)

    def test_elevated_as_the_session_user_cleans_both_halves(self) -> None:
        result = self.clean(elevated=True, session_user="same")
        self.assertEqual(result["outcome"], "ok")
        self.assertEqual(
            [(write["scope"], write["value"]) for write in result["writes"]],
            [("Machine", "C:\\keep"), ("User", "%T3862%\\bin")],
        )
        self.assertEqual(result["broadcasts"], 1)
        self.assertNotIn("elevated run", "\n".join(result["lines"]))

    def test_elevated_as_another_account_leaves_the_user_half_alone(self) -> None:
        for match, reason in (("other", "another account's"), ("unknown", "No Explorer runs")):
            with self.subTest(match=match):
                result = self.clean(elevated=True, session_user=match)
                self.assertEqual(result["outcome"], "ok")
                self.assertEqual([write["scope"] for write in result["writes"]], ["Machine"])
                text = "\n".join(result["lines"])
                self.assertIn("remove  C:\\gone-user", text)
                self.assertIn(reason, text)

    def test_a_half_changed_while_the_prompt_waited_is_not_written(self) -> None:
        for changed in (["User"], ["Machine"]):
            with self.subTest(changed=changed):
                result = self.clean(elevated=True, changed_on_reread=changed)
                self.assertIn("Path changed after it was read", result["outcome"])
                self.assertEqual(result["writes"], [])
                self.assertEqual(result["broadcasts"], 0)

    def test_a_machine_change_stops_an_unelevated_user_write(self) -> None:
        result = self.clean(elevated=False, changed_on_reread=["Machine"])
        self.assertIn("machine Path changed after it was read", result["outcome"])
        self.assertEqual(result["writes"], [])

    def test_a_kind_changed_while_the_prompt_waited_is_not_written(self) -> None:
        result = self.clean(elevated=False, kind_changed_on_reread=["User"])
        self.assertIn("user Path changed after it was read", result["outcome"])
        self.assertEqual(result["writes"], [])

    def test_a_failed_second_write_names_the_first_and_still_broadcasts(self) -> None:
        result = self.clean(elevated=True, fail_write="User")
        self.assertIn("but the machine Path was already written", result["outcome"])
        self.assertEqual([write["scope"] for write in result["writes"]], ["Machine"])
        self.assertEqual(result["broadcasts"], 1)

    def test_a_failed_first_write_says_nothing_was_written(self) -> None:
        result = self.clean(elevated=True, fail_write="Machine")
        self.assertIn("so nothing was written", result["outcome"])
        self.assertEqual(result["writes"], [])
        self.assertEqual(result["broadcasts"], 0)

    def test_the_previous_value_is_printed_before_its_write(self) -> None:
        result = self.clean(elevated=False)
        previous = [line for line in result["lines"] if "Previous user Path" in line]
        self.assertEqual(len(previous), 1)
        self.assertTrue(previous[0].endswith(self.USER), previous[0])

    def test_a_dry_run_writes_and_sends_nothing(self) -> None:
        result = self.clean(elevated=True, dry_run=True)
        self.assertEqual(result["outcome"], "ok")
        self.assertEqual(result["writes"], [])
        self.assertEqual(result["broadcasts"], 0)
        text = "\n".join(result["lines"])
        self.assertIn("[dry run] write the machine Path as: C:\\keep", text)
        self.assertIn("[dry run] write the user Path as: %T3862%\\bin", text)

    def test_a_declined_prompt_writes_nothing(self) -> None:
        result = self.clean(elevated=False, confirm=False)
        self.assertEqual(result["outcome"], "DIE Declined")
        self.assertEqual(result["writes"], [])

    def test_the_prompt_names_only_the_halves_this_run_writes(self) -> None:
        result = drive(
            "Invoke-PathCleanup",
            machine="C:\\keep;C:\\gone",
            user="C:\\keep\\",
            directories=self.LIVE,
        )
        self.assertEqual(result["confirms"], ["Remove these entries from the user Path?"])
        self.assertEqual([write["value"] for write in result["writes"]], [""])

    def test_nothing_to_remove_asks_nothing(self) -> None:
        result = drive("Invoke-PathCleanup", machine="C:\\keep", directories=self.LIVE)
        self.assertEqual(result["outcome"], "ok")
        self.assertEqual(result["confirms"], [])
        self.assertEqual(result["writes"], [])

    def test_only_machine_findings_unelevated_asks_nothing_and_succeeds(self) -> None:
        result = drive("Invoke-PathCleanup", machine="C:\\keep;C:\\gone", directories=self.LIVE)
        self.assertEqual(result["outcome"], "ok")
        self.assertEqual(result["confirms"], [])
        self.assertEqual(result["writes"], [])
        self.assertIn("needs an elevated run", "\n".join(result["lines"]))

    def test_status_lists_what_a_cleanup_removes(self) -> None:
        status = drive(
            "Show-Status",
            machine=self.MACHINE,
            user=self.USER,
            directories=self.LIVE,
            environment={"T3862": "C:\\home"},
        )
        self.assertEqual(status["writes"], [])
        text = "\n".join(status["lines"])
        self.assertIn("Path      : 3 entries that -CleanPath removes", text)
        self.assertIn("remove  C:\\gone-machine", text)
        self.assertIn("remove  C:\\gone-user", text)


def row(package: str, version: str, available: str) -> dict[str, str]:
    """One upgradable row, shaped as `Read-UpgradeTable` returns it."""
    return {"Id": package, "Version": version, "Available": available, "Source": ""}


def upgradable(
    ready: list[dict[str, str]],
    unknown: list[dict[str, str]] | None = None,
    truncated: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """The `Get-Upgradable` result a package upgrade test feeds the loop."""
    return {"Ready": ready, "Unknown": unknown or [], "Explicit": [], "Truncated": truncated or []}


def table(rows: list[tuple[str, str, str, str]]) -> str:
    """A winget upgrade table, with the column offsets the script reads by header."""
    lines = [f"{'Name':<20}{'Id':<24}{'Version':<12}{'Available':<12}Source", "-" * 78]
    lines += [f"{n:<20}{i:<24}{v:<12}{a:<12}winget" for n, i, v, a in rows]
    return "\n".join(lines)


@unittest.skipUnless(shutil.which("pwsh"), "needs pwsh to drive upgrade-host.ps1's own functions")
class TestPackageUpgrade(unittest.TestCase):
    """Which packages are held back or left alone, and what the per-package loop runs and reports."""

    ROOT_LOCAL = "C:\\Users\\someone\\AppData\\Local"
    ENVIRONMENT: ClassVar[dict[str, str]] = {
        "LOCALAPPDATA": "C:\\Users\\someone\\AppData\\Local",
        "ProgramFiles": "C:\\Program Files",
        "ProgramFiles(x86)": "C:\\Program Files (x86)",
    }

    def test_unknown_rows_are_split_from_the_ready_set(self) -> None:
        text = table(
            [
                ("Tool One", "Vendor.ToolOne", "1.0", "1.1"),
                ("Tool Two", "Vendor.ToolTwo", "Unknown", "2.0"),
                ("Tool Three", "Vendor.ToolThree", "3.0", "3.1"),
            ]
        )
        found = drive("upgradable", real=["Get-Upgradable", "Read-UpgradeTable"], winget_text=text)[
            "found"
        ]
        self.assertEqual([r["Id"] for r in found["Ready"]], ["Vendor.ToolOne", "Vendor.ToolThree"])
        self.assertEqual(
            [(r["Id"], r["Available"]) for r in found["Unknown"]], [("Vendor.ToolTwo", "2.0")]
        )

    def test_the_holder_check_matches_under_the_portable_root_and_ignores_the_rest(self) -> None:
        local = self.ROOT_LOCAL
        processes = [
            {
                "ProcessName": "tool",
                "Id": 10,
                "Path": f"{local}\\Microsoft\\WinGet\\Packages\\Vendor.Tool_abc\\tool.exe",
            },
            {
                "ProcessName": "lower",
                "Id": 11,
                "Path": f"{local.lower()}\\microsoft\\winget\\packages\\vendor.tool_abc\\x.exe",
            },
            {
                "ProcessName": "system",
                "Id": 12,
                "Path": "C:\\Program Files\\WinGet\\Packages\\Vendor.Tool_abc\\y.exe",
            },
            {
                "ProcessName": "x86",
                "Id": 13,
                "Path": "C:\\Program Files (x86)\\WinGet\\Packages\\Vendor.Tool_abc\\w.exe",
            },
            {
                "ProcessName": "other",
                "Id": 20,
                "Path": f"{local}\\Microsoft\\WinGet\\Packages\\Vendor.ToolExtra_abc\\z.exe",
            },
            {"ProcessName": "elsewhere", "Id": 21, "Path": "C:\\tools\\Vendor.Tool_abc\\tool.exe"},
            {
                "ProcessName": "installed",
                "Id": 22,
                "Path": "C:\\Program Files\\Vendor Tool\\tool.exe",
            },
        ]
        found = drive(
            "holder",
            real=["Get-PortableHolder", "Get-LinkItemTarget"],
            holder_id="Vendor.Tool",
            environment=self.ENVIRONMENT,
            processes=processes,
            parents={"10": "host", "11": "unknown", "12": "shell", "13": "shell"},
        )["found"]
        self.assertEqual(
            [(h["Name"], h["Id"], h["Parent"]) for h in found],
            [
                ("tool", 10, "host"),
                ("lower", 11, "unknown"),
                ("system", 12, "shell"),
                ("x86", 13, "shell"),
            ],
        )

    @unittest.skipUnless(sys.platform == "win32", "the script matches Windows path shapes")
    def test_a_process_started_through_a_links_shim_is_a_holder(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            local = Path(directory).resolve()
            package = local / "Microsoft" / "WinGet" / "Packages" / "Vendor.Tool_abc"
            links = local / "Microsoft" / "WinGet" / "Links"
            package.mkdir(parents=True)
            links.mkdir(parents=True)
            (package / "tool.exe").write_text("x", encoding="utf-8")
            try:
                (links / "tool.exe").symlink_to(package / "tool.exe")
            except OSError:
                self.skipTest("this host cannot create a symbolic link")
            found = drive(
                "holder",
                real=["Get-PortableHolder", "Get-LinkItemTarget"],
                holder_id="Vendor.Tool",
                environment={"LOCALAPPDATA": str(local)},
                processes=[{"ProcessName": "tool", "Id": 30, "Path": str(links / "tool.exe")}],
                parents={"30": "shell"},
            )["found"]
        # PowerShell's JSON writer unrolls a one-element array into the element itself.
        holders = [found] if isinstance(found, dict) else found
        self.assertEqual([(h["Name"], h["Id"]) for h in holders], [("tool", 30)])

    def test_a_package_with_a_holder_is_held_back_and_never_attempted(self) -> None:
        holders = [
            {"Name": "tool", "Id": 10, "Parent": "host"},
            {"Name": "tool", "Id": 11, "Parent": "host"},
        ]
        result = drive(
            "Invoke-PackageUpgrade",
            upgradable=upgradable(
                [
                    {**row("Vendor.Tool", "1.0", "1.1"), "Source": "msstore"},
                    row("Vendor.Other", "2.0", "2.1"),
                ]
            ),
            holders={"Vendor.Tool": holders},
        )
        text = "\n".join(result["lines"])
        self.assertEqual(len(result["commands"]), 1)
        self.assertIn("--id Vendor.Other --exact", result["commands"][0])
        self.assertIn("tool (process 10), started by host", text)
        self.assertIn("Stop-Process -Id 10, 11", text)
        self.assertIn("winget upgrade --id Vendor.Tool --exact --source msstore", text)
        self.assertIn("Held back (in use): 1  Vendor.Tool", text)

    def test_all_ready_packages_held_back_does_not_say_nothing_to_upgrade(self) -> None:
        result = drive(
            "Invoke-PackageUpgrade",
            upgradable=upgradable([row("Vendor.Tool", "1.0", "1.1")]),
            holders={"Vendor.Tool": [{"Name": "tool", "Id": 10, "Parent": "host"}]},
        )
        text = "\n".join(result["lines"])
        self.assertEqual(result["commands"], [])
        self.assertNotIn("Nothing to upgrade", text)
        self.assertIn("Held back (in use): 1  Vendor.Tool", text)

    def test_nothing_ready_and_nothing_held_says_nothing_to_upgrade(self) -> None:
        result = drive("Invoke-PackageUpgrade", upgradable=upgradable([]))
        self.assertIn("Nothing to upgrade", "\n".join(result["lines"]))

    def test_status_counts_unknown_version_rows_apart_from_the_ready_ones(self) -> None:
        status = drive(
            "Show-Status",
            upgradable=upgradable(
                [row("Vendor.Tool", "1.0", "1.1")], [row("Vendor.Mystery", "Unknown", "4.0")]
            ),
        )
        text = "\n".join(status["lines"])
        self.assertEqual(status["writes"], [])
        self.assertIn("Upgradable: 1 package(s)", text)
        self.assertIn("Unknown version: 1 package(s), which an upgrade leaves alone", text)

    def test_unknown_rows_are_listed_with_a_command_and_a_reason_and_not_upgraded(self) -> None:
        result = drive(
            "Invoke-PackageUpgrade",
            upgradable=upgradable(
                [], [{**row("Vendor.Mystery", "Unknown", "4.0"), "Source": "msstore"}]
            ),
        )
        text = "\n".join(result["lines"])
        self.assertEqual(result["commands"], [])
        self.assertIn(
            "winget upgrade --id Vendor.Mystery --exact --include-unknown --source msstore", text
        )
        self.assertIn("uninstalls the previous version first", text)
        self.assertIn(
            "Left alone (unknown version, shortened id or self-updating): 1  Vendor.Mystery", text
        )

    def test_each_upgrade_command_carries_the_source_its_row_was_listed_from(self) -> None:
        text = table([("Tool One", "Vendor.ToolOne", "1.0", "1.1")])
        found = drive("upgradable", real=["Get-Upgradable", "Read-UpgradeTable"], winget_text=text)[
            "found"
        ]
        found_rows = [found["Ready"]] if isinstance(found["Ready"], dict) else found["Ready"]
        self.assertEqual([r["Source"] for r in found_rows], ["winget"])
        result = drive(
            "Invoke-PackageUpgrade",
            upgradable=upgradable(
                [
                    {**row("Vendor.WithSource", "1.0", "1.1"), "Source": "msstore"},
                    row("Vendor.NoSource", "1.0", "1.1"),
                ]
            ),
        )
        with_source, no_source = result["commands"]
        self.assertTrue(with_source.endswith("--silent --source msstore"))
        self.assertNotIn("--source", no_source)

    def test_a_source_name_of_several_words_is_read_whole(self) -> None:
        text = table([("Tool One", "Vendor.ToolOne", "1.0", "1.1")]).replace(
            "winget", "Private Feed"
        )
        found = drive("upgradable", real=["Get-Upgradable", "Read-UpgradeTable"], winget_text=text)[
            "found"
        ]
        found_rows = [found["Ready"]] if isinstance(found["Ready"], dict) else found["Ready"]
        self.assertEqual([r["Source"] for r in found_rows], ["Private Feed"])

    def test_a_printed_command_quotes_a_source_name_that_holds_a_space(self) -> None:
        result = drive(
            "Invoke-PackageUpgrade",
            upgradable=upgradable(
                [], [{**row("Vendor.Mystery", "Unknown", "4.0"), "Source": "Private Feed"}]
            ),
        )
        text = "\n".join(result["lines"])
        self.assertIn("--include-unknown --source 'Private Feed'", text)

    def test_a_row_with_no_source_cell_is_read_without_a_source(self) -> None:
        text = "\n".join(
            line.rstrip()
            for line in table([("Tool One", "Vendor.ToolOne", "1.0", "1.1")])
            .replace("winget", "")
            .splitlines()
        )
        found = drive("upgradable", real=["Get-Upgradable", "Read-UpgradeTable"], winget_text=text)[
            "found"
        ]
        found_rows = [found["Ready"]] if isinstance(found["Ready"], dict) else found["Ready"]
        self.assertEqual([r["Id"] for r in found_rows], ["Vendor.ToolOne"])
        self.assertFalse(found_rows[0]["Source"])

    def test_the_loop_runs_one_command_per_id_and_summarizes_each_outcome_in_hex(self) -> None:
        result = drive(
            "Invoke-PackageUpgrade",
            upgradable=upgradable(
                [
                    row("Vendor.Good", "1.0", "1.1"),
                    {**row("Vendor.Store", "1.0", "1.1"), "Source": "msstore"},
                    row("Vendor.Blocked", "1.0", "1.1"),
                    row("Vendor.Odd", "1.0", "1.1"),
                ]
            ),
            exit_codes={
                "Vendor.Store": -2147009240,
                "Vendor.Blocked": -2145844845,
                "Vendor.Odd": 2,
            },
        )
        self.assertEqual(len(result["commands"]), 4)
        for command in result["commands"]:
            self.assertNotIn("--all", command)
            self.assertIn("--exact --disable-interactivity", command)
        text = "\n".join(result["lines"])
        self.assertIn("Upgraded: 1  Vendor.Good", text)
        self.assertIn("Failed: 3", text)
        self.assertIn("Vendor.Store  winget exited 0x80073D28", text)
        self.assertIn(
            "rerun it elevated: gsudo winget upgrade --id Vendor.Store --exact --source msstore",
            text,
        )
        self.assertIn("Vendor.Blocked  winget exited 0x80190193", text)
        self.assertIn("the upstream refused the download, so retry later", text)
        self.assertIn("Vendor.Odd  winget exited 0x00000002", text)
        self.assertEqual(text.count("rerun it elevated"), 1)
        self.assertEqual(text.count("retry later"), 1)
        self.assertIn("WARNING: 3 package(s) did not upgrade", text)

    def test_an_id_winget_shortened_is_set_apart_and_never_used_as_an_exact_id(self) -> None:
        text = table(
            [
                ("Tool One", "Vendor.ToolOne", "1.0", "1.1"),
                ("Long Tool", "Vendor.LongPortableTo\u2026", "1.0", "1.1"),
            ]
        )
        found = drive("upgradable", real=["Get-Upgradable", "Read-UpgradeTable"], winget_text=text)[
            "found"
        ]
        self.assertEqual([r["Id"] for r in found["Ready"]], ["Vendor.ToolOne"])
        self.assertEqual(len(found["Truncated"]), 1)
        self.assertTrue(found["Truncated"][0]["Id"].startswith("Vendor.LongPortableTo"))

    def test_a_shortened_id_is_set_apart_in_every_table_and_in_its_mangled_form(self) -> None:
        text = table(
            [
                ("Tool One", "Vendor.ToolOne", "1.0", "1.1"),
                ("Mystery", "Vendor.MysteryTool\u2026", "Unknown", "2.0"),
                ("Mangled", "Vendor.MangledTool\u0393\u00c7\u00aa", "1.0", "1.1"),
            ]
        )
        explicit = table([("Self One", "Vendor.SelfOneTool\u2026", "1.0", "1.1")])
        text += "\nThe following packages require explicit targeting for upgrade:\n" + explicit
        found = drive("upgradable", real=["Get-Upgradable", "Read-UpgradeTable"], winget_text=text)[
            "found"
        ]
        self.assertEqual([r["Id"] for r in found["Ready"]], ["Vendor.ToolOne"])
        self.assertEqual(found["Unknown"], [])
        self.assertEqual(found["Explicit"], [])
        self.assertEqual(len(found["Truncated"]), 3)

    def test_two_packages_shortened_to_the_same_text_are_both_counted(self) -> None:
        text = table(
            [
                ("Tool A", "Vendor.LongToolNameX\u2026", "1.0", "1.1"),
                ("Tool B", "Vendor.LongToolNameX\u2026", "2.0", "2.1"),
            ]
        )
        found = drive("upgradable", real=["Get-Upgradable", "Read-UpgradeTable"], winget_text=text)[
            "found"
        ]
        self.assertEqual(len(found["Truncated"]), 2)

    def test_status_counts_shortened_ids(self) -> None:
        status = drive(
            "Show-Status",
            upgradable=upgradable([], truncated=[row("Vendor.LongPortableTo", "1.0", "1.1")]),
        )
        self.assertIn("Shortened id: 1 package(s)", "\n".join(status["lines"]))

    def test_shortened_ids_are_named_not_upgraded_and_counted_as_left_alone(self) -> None:
        result = drive(
            "Invoke-PackageUpgrade",
            upgradable=upgradable([], truncated=[row("Vendor.LongPortableTo", "1.0", "1.1")]),
        )
        text = "\n".join(result["lines"])
        self.assertEqual(result["commands"], [])
        self.assertIn("whose id winget shortened", text)
        self.assertIn(
            "Left alone (unknown version, shortened id or self-updating): 1  Vendor.LongPortableTo",
            text,
        )

    def test_an_id_listed_twice_is_one_package_and_a_ready_row_outranks_an_unknown_one(
        self,
    ) -> None:
        text = table(
            [
                ("Tool One", "Vendor.ToolOne", "1.0", "1.1"),
                ("Tool One", "vendor.toolone", "1.0", "1.1"),
                ("Tool One", "Vendor.ToolOne", "Unknown", "1.1"),
                ("Tool Two", "Vendor.ToolTwo", "Unknown", "2.0"),
                ("Tool Two", "Vendor.ToolTwo", "Unknown", "2.0"),
                ("Self One", "Vendor.SelfOne", "Unknown", "1.1"),
            ]
        )
        explicit = table(
            [
                ("Self One", "Vendor.SelfOne", "1.0", "1.1"),
                ("Self One", "Vendor.SelfOne", "1.0", "1.1"),
                ("Tool One", "Vendor.ToolOne", "1.0", "1.1"),
            ]
        )
        text += "\nThe following packages require explicit targeting for upgrade:\n" + explicit
        found = drive("upgradable", real=["Get-Upgradable", "Read-UpgradeTable"], winget_text=text)[
            "found"
        ]
        self.assertEqual(len(found["Ready"]), 1)
        self.assertEqual([r["Id"] for r in found["Unknown"]], ["Vendor.ToolTwo"])
        self.assertEqual([r["Id"] for r in found["Explicit"]], ["Vendor.SelfOne"])

    def test_a_dry_run_prints_each_per_id_command(self) -> None:
        result = drive(
            "Invoke-PackageUpgrade",
            real=["run"],
            dry_run=True,
            upgradable=upgradable(
                [row("Vendor.One", "1.0", "1.1"), row("Vendor.Two", "2.0", "2.1")]
            ),
        )
        lines = [line for line in result["lines"] if "[dry run]" in line]
        self.assertEqual(len(lines), 2)
        self.assertIn("winget upgrade --id Vendor.One --exact", lines[0])
        self.assertIn("winget upgrade --id Vendor.Two --exact", lines[1])
        self.assertIn("Would upgrade: 2", "\n".join(result["lines"]))
        self.assertNotIn("WARNING", "\n".join(result["lines"]))


LOCAL = "C:\\Users\\someone\\AppData\\Local"
PACKAGES = f"{LOCAL}\\Microsoft\\WinGet\\Packages"
LINKS = f"{LOCAL}\\Microsoft\\WinGet\\Links"
SOURCE_SUFFIX = "Microsoft.Winget.Source_8wekyb3d8bbwe"


def package_folder(package: str) -> str:
    """The folder winget unpacks one portable package into."""
    return f"{PACKAGES}\\{package}_{SOURCE_SUFFIX}"


@unittest.skipUnless(shutil.which("pwsh"), "needs pwsh to drive upgrade-host.ps1's own functions")
class TestPackageRelink(unittest.TestCase):
    """Re-linking portable packages that sit on Path as a folder, and removing the entries that leaves redundant."""

    ENVIRONMENT: ClassVar[dict[str, str]] = {
        "LOCALAPPDATA": LOCAL,
        "ProgramFiles": "C:\\Program Files",
        "ProgramFiles(x86)": "C:\\Program Files (x86)",
    }
    ONE = package_folder("Vendor.One")
    TWO = package_folder("Vendor.Two")
    THREE = package_folder("Vendor.Three")

    def user_path(self, links_on_path: bool = True) -> str:
        entries = [self.ONE, f"{self.TWO}\\bin", self.THREE, "C:\\Tools", f"{PACKAGES}\\NotWinget"]
        return ";".join([*entries, LINKS] if links_on_path else entries)

    def drive(self, action: str, **options: Any) -> dict[str, Any]:
        directories = {
            self.ONE: "present",
            f"{self.TWO}\\bin": "present",
            self.THREE: "present",
            self.TWO: "present",
            "C:\\Tools": "present",
            LINKS: "present",
            f"{PACKAGES}\\NotWinget": "present",
            **options.pop("directories_override", {}),
        }
        return drive(
            action,
            user=options.pop("path_override", None)
            or self.user_path(options.pop("links_on_path", True)),
            directories=directories,
            environment={**self.ENVIRONMENT, **options.pop("environment", {})},
            **options,
        )

    def test_a_package_folder_on_the_user_path_maps_back_to_its_id(self) -> None:
        found = self.drive("candidates")["found"]
        self.assertEqual([c["Id"] for c in found], ["Vendor.One", "Vendor.Two", "Vendor.Three"])

    def test_a_package_with_every_program_linked_is_not_a_candidate_to_relink(self) -> None:
        found = self.drive(
            "candidates",
            folders={self.ONE: ["one.exe"]},
            links={f"{LINKS}\\one.exe": f"{self.ONE}\\one.exe"},
        )["found"]
        linked = {c["Id"]: c["Linked"] for c in found}
        self.assertTrue(linked["Vendor.One"])
        self.assertFalse(linked["Vendor.Two"])

    def test_a_modified_package_is_not_reinstalled_and_is_listed_apart(self) -> None:
        result = self.drive(
            "Invoke-PackageRelink",
            folders={self.ONE: ["one.exe"], f"{self.TWO}\\bin": ["two.exe"], self.THREE: ["t.exe"]},
            versions={"Vendor.One": "1.2.3", "Vendor.Two": "2.0", "Vendor.Three": "3.1"},
            modified={"Vendor.One": ["config.ini", "plugins\\a.dll"]},
        )
        commands = "\n".join(result["commands"])
        self.assertNotIn("Vendor.One", commands)
        self.assertIn("Vendor.Two", commands)
        text = "\n".join(result["lines"])
        self.assertIn(
            "modified since winget installed it, so a reinstall would overwrite its changed files",
            text,
        )
        self.assertIn("Changed: config.ini, plugins\\a.dll", text)
        self.assertIn(
            "winget install --id Vendor.One --exact --source winget --scope user --force --version 1.2.3",
            text,
        )
        self.assertEqual(len(result["checks"]), 3)

    def test_a_package_that_could_not_be_checked_is_skipped_with_the_reason(self) -> None:
        result = self.drive(
            "Invoke-PackageRelink",
            versions={"Vendor.One": "1.0", "Vendor.Two": "2.0", "Vendor.Three": "3.0"},
            uncheckable={
                "Vendor.One": "winget download exited 0x00000001",
                "Vendor.Two": "x",
                "Vendor.Three": "x",
            },
        )
        self.assertEqual(result["commands"], [])
        self.assertIn("Vendor.One (winget download exited 0x00000001)", "\n".join(result["lines"]))

    def test_a_dry_run_downloads_and_checks_nothing_and_says_the_check_comes_first(self) -> None:
        result = self.drive(
            "Invoke-PackageRelink",
            dry_run=True,
            versions={"Vendor.One": "1.0", "Vendor.Two": "2.0", "Vendor.Three": "3.0"},
            modified={"Vendor.One": ["config.ini"]},
        )
        self.assertEqual(result["checks"], [])
        self.assertEqual(result["downloads"], [])
        self.assertEqual(len(result["commands"]), 3)
        self.assertIn(
            "Before each reinstall, the package is downloaded and compared",
            "\n".join(result["lines"]),
        )

    def test_each_unlinked_package_is_reinstalled_in_place_at_its_installed_version(self) -> None:
        result = self.drive(
            "Invoke-PackageRelink",
            folders={
                self.ONE: ["one.exe"],
                f"{self.TWO}\\bin": ["two.exe"],
                self.THREE: ["three.exe"],
            },
            versions={"Vendor.One": "1.2.3", "Vendor.Two": "2.0", "Vendor.Three": "3.1"},
            holders={"Vendor.Two": [{"Name": "two", "Id": 7, "Parent": "pwsh"}]},
            exit_codes={"Vendor.Three": -1978335189},
            links_after={"one": f"{self.ONE}\\one.exe"},
        )
        self.assertEqual(len(result["commands"]), 2)
        first = result["commands"][0]
        self.assertTrue(
            first.startswith(
                "winget install --id Vendor.One --exact --source winget --scope user --version 1.2.3 --force"
            ),
            first,
        )
        for command in result["commands"]:
            self.assertNotIn("uninstall", command)
        text = "\n".join(result["lines"])
        self.assertIn("Re-linked: 1  Vendor.One", text)
        self.assertIn("Held back (in use): 1", text)
        self.assertIn("two (process 7), started by pwsh", text)
        self.assertIn("Vendor.Three  winget exited 0x8A15002B", text)
        self.assertIn("WARNING: 1 package(s) did not re-link", text)
        self.assertEqual(result["record"], {})

    def test_a_reinstall_whose_link_cannot_be_confirmed_leaves_the_record_alone(self) -> None:
        result = self.drive(
            "Invoke-PackageRelink",
            versions={"Vendor.One": "1.0", "Vendor.Two": "2.0", "Vendor.Three": "3.0"},
            record={"Vendor.One": "0.9"},
            links_unreadable_after=True,
        )
        self.assertEqual(len(result["commands"]), 3)
        self.assertIn(
            "Reinstalled, but the WinGet\\Links directory could not be read to confirm a link",
            "\n".join(result["lines"]),
        )
        self.assertEqual(result["record"], {"Vendor.One": "0.9"})

    def test_a_package_whose_version_cannot_be_read_is_left_alone(self) -> None:
        for shown in ("Unknown", "<1.0", ">2.0"):
            with self.subTest(shown=shown):
                result = self.drive("Invoke-PackageRelink", versions={"Vendor.One": shown})
                self.assertEqual(result["commands"], [])
                self.assertIn(
                    "Left alone (installed version could not be read): Vendor.One, Vendor.Two, Vendor.Three",
                    "\n".join(result["lines"]),
                )

    def test_a_recorded_package_whose_version_cannot_be_read_is_due_and_says_why(self) -> None:
        result = self.drive(
            "Invoke-PackageRelink",
            versions={"Vendor.Two": "2.0", "Vendor.Three": "3.0"},
            record={"Vendor.One": "1.0", "Vendor.Two": "2.0", "Vendor.Three": "3.0"},
        )
        text = "\n".join(result["lines"])
        self.assertEqual(result["commands"], [])
        self.assertIn("Left alone (installed version could not be read): Vendor.One", text)
        self.assertIn("): Vendor.Two, Vendor.Three", text)
        self.assertNotIn("Vendor.One, Vendor.Two", text)

    def test_a_package_whose_installer_type_is_not_portable_is_left_alone(self) -> None:
        result = self.drive(
            "Invoke-PackageRelink",
            versions={"Vendor.One": "1.0", "Vendor.Two": "1.0", "Vendor.Three": "1.0"},
            types={"Vendor.One": "exe", "Vendor.Two": "zip", "Vendor.Three": None},
            links_after={"x": f"{self.TWO}\\bin\\two.exe", "y": f"{self.THREE}\\three.exe"},
        )
        self.assertEqual(len(result["commands"]), 1)
        self.assertIn("--id Vendor.Two", result["commands"][0])
        text = "\n".join(result["lines"])
        self.assertIn(
            "Left alone (installer type is not portable or zip, or could not be read): "
            "Vendor.One (exe)",
            text,
        )
        self.assertNotIn("Vendor.Two (", text)

    def test_the_installer_type_is_read_from_the_show_output(self) -> None:
        rows = [
            "Found Tool One [Vendor.One]",
            "Version: 1.0",
            "Installer:",
            "  Installer Type: Portable (zip)",
            "  Installer Url: https://example.invalid/one.zip",
        ]
        result = drive(
            "type",
            real=["Get-InstallerType"],
            winget_text="\n".join(rows),
            holder_id="Vendor.One",
        )
        self.assertEqual(result["found"], "portable")

    def test_a_missing_package_folder_is_not_a_candidate(self) -> None:
        found = self.drive("candidates", directories_override={self.TWO: "missing"})["found"]
        self.assertEqual([c["Id"] for c in found], ["Vendor.One", "Vendor.Three"])

    def test_a_reinstall_that_leaves_no_link_is_reported_apart_from_a_relink(self) -> None:
        result = self.drive(
            "Invoke-PackageRelink",
            versions={"Vendor.One": "1.0", "Vendor.Two": "1.0", "Vendor.Three": "1.0"},
        )
        text = "\n".join(result["lines"])
        self.assertIn("Re-linked: 0", text)
        self.assertIn("Reinstalled but still not linked (a manifest may keep", text)
        self.assertIn(
            "so not reinstalled again at this version: Vendor.One, Vendor.Two, Vendor.Three", text
        )
        self.assertEqual(
            result["record"], {"Vendor.One": "1.0", "Vendor.Three": "1.0", "Vendor.Two": "1.0"}
        )

    def test_a_package_recorded_at_its_installed_version_is_not_reinstalled(self) -> None:
        result = self.drive(
            "Invoke-PackageRelink",
            versions={"Vendor.One": "1.0", "Vendor.Two": "2.0", "Vendor.Three": "3.0"},
            record={"Vendor.One": "1.0", "Vendor.Two": "2.0"},
        )
        self.assertEqual(len(result["commands"]), 1)
        self.assertIn("--id Vendor.Three ", result["commands"][0])
        self.assertEqual(len(result["checks"]), 1)
        self.assertIn(
            "Not re-linked (a reinstall at the installed version left its folder on Path before, "
            "and a new version gets one more attempt): Vendor.One, Vendor.Two",
            "\n".join(result["lines"]),
        )
        self.assertIn(
            "To reinstall one again at this version, remove its entry from ",
            "\n".join(result["lines"]),
        )
        self.assertEqual(
            result["record"], {"Vendor.One": "1.0", "Vendor.Three": "3.0", "Vendor.Two": "2.0"}
        )

    def test_a_new_version_of_a_recorded_package_gets_one_more_reinstall(self) -> None:
        result = self.drive(
            "Invoke-PackageRelink",
            versions={"Vendor.One": "1.1", "Vendor.Two": "2.0", "Vendor.Three": "3.0"},
            record={"Vendor.One": "1.0", "Vendor.Two": "2.0", "Vendor.Three": "3.0"},
        )
        self.assertEqual(len(result["commands"]), 1)
        self.assertIn(
            "--id Vendor.One --exact --source winget --scope user --version 1.1",
            result["commands"][0],
        )
        self.assertEqual(result["record"]["Vendor.One"], "1.1")

    def test_a_reinstall_that_links_drops_the_package_from_the_record(self) -> None:
        result = self.drive(
            "Invoke-PackageRelink",
            versions={"Vendor.One": "1.1", "Vendor.Two": "2.0", "Vendor.Three": "3.0"},
            record={"Vendor.One": "1.0", "Vendor.Two": "2.0", "Vendor.Three": "3.0"},
            links_after={"one": f"{self.ONE}\\one.exe"},
        )
        self.assertIn("Re-linked: 1  Vendor.One", "\n".join(result["lines"]))
        self.assertEqual(result["record"], {"Vendor.Three": "3.0", "Vendor.Two": "2.0"})

    def test_a_dry_run_writes_no_record(self) -> None:
        result = self.drive(
            "Invoke-PackageRelink",
            dry_run=True,
            versions={"Vendor.One": "1.0", "Vendor.Two": "2.0", "Vendor.Three": "3.0"},
        )
        self.assertEqual(len(result["commands"]), 3)
        self.assertIsNone(result["record"])

    def test_a_record_that_cannot_be_read_is_an_empty_one(self) -> None:
        for stored in ("not json", ""):
            with self.subTest(stored=stored):
                result = self.drive(
                    "Invoke-PackageRelink",
                    versions={"Vendor.One": "1", "Vendor.Two": "2.0", "Vendor.Three": "3.0"},
                    record=stored,
                )
                self.assertEqual(len(result["commands"]), 3)
                warned = [
                    line
                    for line in result["lines"]
                    if "could not be read, so every package" in line
                ]
                self.assertEqual(len(warned), 1 if stored else 0)
                self.assertEqual(
                    result["record"],
                    {"Vendor.One": "1", "Vendor.Three": "3.0", "Vendor.Two": "2.0"},
                )

    def test_any_link_into_the_package_folder_counts_whatever_it_is_named(self) -> None:
        found = self.drive(
            "candidates",
            links={
                "alias": f"{self.ONE}\\bin\\tool.exe",
                "sub": f"{self.TWO}\\bin\\two.exe",
                "elsewhere": "C:\\Elsewhere\\three.exe",
            },
        )["found"]
        linked = {c["Id"]: c["Linked"] for c in found}
        self.assertEqual(linked, {"Vendor.One": True, "Vendor.Two": True, "Vendor.Three": False})

    def assert_under_the_relink_heading(self, lines: list[str], start: str, heading: str) -> None:
        index = next(i for i, line in enumerate(lines) if line.lstrip().startswith(start))
        self.assertEqual([line for line in lines[:index] if line.startswith("==> ")][-1], heading)

    def test_every_relink_line_prints_under_its_heading(self) -> None:
        cases: dict[str, tuple[dict[str, Any], str, str]] = {
            "every package recorded": (
                {
                    "versions": {"Vendor.One": "1.0", "Vendor.Two": "2.0", "Vendor.Three": "3.0"},
                    "record": {"Vendor.One": "1.0", "Vendor.Two": "2.0", "Vendor.Three": "3.0"},
                },
                "Not re-linked (a reinstall at the installed version",
                "==> Re-linking portable packages on Path as a folder, none reinstalled",
            ),
            "links unreadable": (
                {"links_unreadable": True},
                "Not re-linked, since the WinGet\\Links directory could not be read",
                "==> Re-linking portable packages on Path as a folder, none reinstalled",
            ),
            "record unreadable": (
                {
                    "versions": {"Vendor.One": "1.0", "Vendor.Two": "2.0", "Vendor.Three": "3.0"},
                    "record": "not json",
                },
                "WARNING: The re-link record at ",
                "==> Re-linking 3 portable package(s) on Path as a folder",
            ),
            "upgraded in this run": (
                {
                    "action": "upgraderelink",
                    "upgradable": upgradable([row("Vendor.One", "1.0", "1.1")]),
                    "versions": {"Vendor.One": "1.1", "Vendor.Two": "1.0", "Vendor.Three": "1.0"},
                },
                "Upgraded but still not linked",
                "==> Re-linking 2 portable package(s) on Path as a folder",
            ),
        }
        for name, (options, start, heading) in cases.items():
            with self.subTest(case=name):
                options = dict(options)
                result = self.drive(options.pop("action", "Invoke-PackageRelink"), **options)
                self.assert_under_the_relink_heading(result["lines"], start, heading)

    def test_a_package_upgraded_in_this_run_is_not_reinstalled_to_relink_it(self) -> None:
        result = self.drive(
            "upgraderelink",
            upgradable=upgradable([row("Vendor.One", "1.0", "1.1")]),
            versions={"Vendor.One": "1.1", "Vendor.Two": "1.0", "Vendor.Three": "1.0"},
        )
        upgrades = [c for c in result["commands"] if c.startswith("winget upgrade")]
        installs = [c for c in result["commands"] if c.startswith("winget install")]
        self.assertEqual(len(upgrades), 1)
        self.assertIn("--id Vendor.One ", upgrades[0])
        self.assertEqual([c for c in installs if "--id Vendor.One " in c], [])
        self.assertEqual(len(installs), 2)
        text = "\n".join(result["lines"])
        self.assertIn(
            "Upgraded but still not linked (a manifest may keep its folder on Path by design): Vendor.One",
            text,
        )

    def test_an_upgraded_package_with_developer_mode_off_names_that_cause(self) -> None:
        result = self.drive(
            "upgraderelink",
            upgradable=upgradable([row("Vendor.One", "1.0", "1.1")]),
            developer_mode=False,
            folders={},
        )
        text = "\n".join(result["lines"])
        self.assertIn("Upgraded but still not linked", text)
        self.assertIn("Run install-tools.ps1 -Install, which turns it on", text)

    def test_a_dry_run_does_not_claim_a_package_was_upgraded_but_not_linked(self) -> None:
        result = self.drive(
            "upgraderelink",
            upgradable=upgradable([row("Vendor.One", "1.0", "1.1")]),
            dry_run=True,
        )
        text = "\n".join(result["lines"])
        self.assertIn("Upgraded in this dry run, so not re-linked", text)
        self.assertNotIn("Upgraded but still not linked", text)

    def test_nothing_is_relinked_while_developer_mode_is_off(self) -> None:
        for state in (False, None):
            with self.subTest(state=state):
                result = self.drive(
                    "Invoke-PackageRelink", developer_mode=state, versions={"Vendor.One": "1.0"}
                )
                self.assertEqual(result["commands"], [])
                self.assertIn("Developer Mode is not on", "\n".join(result["lines"]))

    def test_nothing_is_printed_where_no_package_needs_relinking(self) -> None:
        result = drive("Invoke-PackageRelink", user="C:\\Tools", environment=self.ENVIRONMENT)
        self.assertEqual(result["lines"], [])
        self.assertEqual(result["commands"], [])

    # Another copy of one of the package's commands, on a Path folder of its own.
    OTHER = "C:\\Other"

    def shadow(self, action: str, path: list[str], **options: Any) -> dict[str, Any]:
        """Drive `action` with `path` as the user Path, every entry present, and the package's program in it."""
        options.setdefault("folders", {self.ONE: ["one.exe"], self.OTHER: ["one.exe"]})
        options.setdefault("versions", {"Vendor.One": "1.0"})
        entries = dict.fromkeys([*path, self.OTHER, LINKS], "present")
        return self.drive(
            action, path_override=";".join(path), directories_override=entries, **options
        )

    def reinstalled(self, result: dict[str, Any]) -> bool:
        return any("--id Vendor.One " in command for command in result["commands"])

    def test_a_command_another_copy_runs_today_is_not_relinked_and_is_listed(self) -> None:
        result = self.shadow(
            "Invoke-PackageRelink",
            [self.OTHER, self.ONE, LINKS],
            folders={self.ONE: ["one.exe", "only.exe"], self.OTHER: ["one.exe"]},
        )
        self.assertFalse(self.reinstalled(result))
        text = "\n".join(result["lines"])
        self.assertIn("1 package(s) with another copy of a command:", text)
        self.assertIn(f"Runs today as one: {self.OTHER}\\one.exe", text)
        self.assertIn(f"This package's: {self.ONE}\\one.exe", text)
        self.assertIn("winget uninstall --id Vendor.One --exact", text)
        self.assertIn("removes the whole package, so first check that the other copy works", text)
        self.assertIn("No other copy was found on Path for: only", text)

    def test_a_relink_is_held_back_by_a_copy_ahead_of_the_folder_or_links(self) -> None:
        for label, path, lead in (
            ("between the folder and Links", [self.ONE, self.OTHER, LINKS], "Would run as one"),
            ("between Links and the folder", [LINKS, self.OTHER, self.ONE], "Runs today as one"),
            ("Links not on Path", [self.ONE, self.OTHER], "Would run as one"),
        ):
            with self.subTest(label=label):
                result = self.shadow("Invoke-PackageRelink", path)
                self.assertFalse(self.reinstalled(result))
                self.assertIn(lead, "\n".join(result["lines"]))

    def test_the_machine_path_is_searched_before_the_user_path(self) -> None:
        result = self.shadow("Invoke-PackageRelink", [self.ONE, LINKS], machine=self.OTHER)
        self.assertFalse(self.reinstalled(result))

    def test_another_copy_is_any_pathext_file_and_the_first_in_its_order_is_named(self) -> None:
        for files, named in (
            (["ONE.CMD"], "ONE.CMD"),
            (["one.ps1", "one.exe"], "one.ps1"),
            (["one.cmd", "one.bat"], "one.bat"),
        ):
            with self.subTest(files=files):
                result = self.shadow(
                    "Invoke-PackageRelink",
                    [self.OTHER, self.ONE, LINKS],
                    folders={self.ONE: ["one.exe"], self.OTHER: files},
                    target_variables={"Process": {"PATHEXT": ".COM;.EXE;.BAT;.CMD"}},
                )
                self.assertFalse(self.reinstalled(result))
                self.assertIn(f"{self.OTHER}\\{named}", "\n".join(result["lines"]))

    def test_the_user_pathext_outranks_the_machine_one_and_that_the_process_one(self) -> None:
        first, last = ".CMD;.BAT", ".BAT;.CMD"
        for label, values in (
            ("user over machine", {"User": first, "Machine": last, "Process": last}),
            ("machine over process", {"Machine": first, "Process": last}),
            ("process where none is stored", {"Process": first}),
        ):
            with self.subTest(label=label):
                result = self.shadow(
                    "Invoke-PackageRelink",
                    [self.OTHER, self.ONE, LINKS],
                    folders={self.ONE: ["one.exe"], self.OTHER: ["one.cmd", "one.bat"]},
                    target_variables={k: {"PATHEXT": v} for k, v in values.items()},
                )
                self.assertIn(f"{self.OTHER}\\one.cmd", "\n".join(result["lines"]))

    def test_one_shadowed_program_skips_the_whole_package(self) -> None:
        result = self.shadow(
            "Invoke-PackageRelink",
            [self.OTHER, self.ONE, LINKS],
            folders={self.ONE: ["free.exe", "one.exe"], self.OTHER: ["one.exe"]},
        )
        self.assertFalse(self.reinstalled(result))

    def test_a_command_with_no_copy_ahead_of_the_folder_or_links_is_relinked(self) -> None:
        upper = self.ONE.upper()
        for label, path, folders in (
            ("other copy behind both", [self.ONE, LINKS, self.OTHER], {self.ONE: ["one.exe"]}),
            (
                "own folder again in another case with a separator",
                [f"{upper}\\", self.ONE, LINKS, self.OTHER],
                {upper: ["one.exe"], self.ONE: ["one.exe"]},
            ),
            ("another name", [self.OTHER, self.ONE, LINKS], {self.ONE: ["two.exe"]}),
        ):
            with self.subTest(label=label):
                result = self.shadow(
                    "Invoke-PackageRelink",
                    path,
                    folders={**folders, self.OTHER: ["one.exe"]},
                )
                self.assertTrue(self.reinstalled(result), result["lines"])

    def test_a_command_named_like_a_table_property_is_still_looked_up(self) -> None:
        for name in ("keys", "count", "values"):
            with self.subTest(name=name):
                result = self.shadow(
                    "Invoke-PackageRelink",
                    [self.OTHER, self.ONE, LINKS],
                    folders={self.ONE: [f"{name}.exe", "one.exe"], self.OTHER: [f"{name}.exe"]},
                )
                self.assertFalse(self.reinstalled(result))

    def test_a_broken_shortcut_into_the_package_is_not_another_copy(self) -> None:
        # Such a package counts as linked, so no run reaches this through a re-link, and the lookup is driven directly.
        for target, expected in (
            (f"{self.ONE}\\removed\\one.exe", None),
            ("C:\\Elsewhere\\one.exe", f"{LINKS}\\one.exe"),
        ):
            with self.subTest(target=target):
                found = self.shadow(
                    "othercopy",
                    [LINKS, self.ONE],
                    holder_id=self.ONE,
                    links={f"{LINKS}\\one.exe": target},
                )["found"]
                self.assertEqual(found and found["Shortcut"], expected)

    def test_a_links_shortcut_of_another_program_is_another_copy(self) -> None:
        result = self.shadow(
            "Invoke-PackageRelink",
            [LINKS, self.ONE],
            links={f"{LINKS}\\one.exe": "C:\\Elsewhere\\one.exe"},
        )
        self.assertFalse(self.reinstalled(result))
        text = "\n".join(result["lines"])
        self.assertIn(
            f"The shortcut {LINKS}\\one.exe leads to C:\\Elsewhere\\one.exe, so it belongs to another",
            text,
        )
        self.assertIn("Two packages provide one, so decide which of them to keep", text)
        self.assertNotIn("winget uninstall", text)

    def test_a_shortcut_of_another_package_stops_a_relink_wherever_links_sits(self) -> None:
        for path in ([self.ONE, LINKS], [self.OTHER, self.ONE, LINKS], [self.ONE]):
            with self.subTest(path=path):
                result = self.shadow(
                    "Invoke-PackageRelink",
                    path,
                    links={f"{LINKS}\\one.exe": "C:\\Elsewhere\\one.exe"},
                )
                self.assertFalse(self.reinstalled(result))
                text = "\n".join(result["lines"])
                self.assertIn("belongs to another package", text)
                self.assertNotIn("winget uninstall", text)

    def test_a_file_in_links_that_is_no_shortcut_stops_a_relink(self) -> None:
        result = self.shadow(
            "Invoke-PackageRelink",
            [self.ONE, LINKS],
            folders={self.ONE: ["one.exe"], LINKS: ["one.exe"]},
        )
        self.assertFalse(self.reinstalled(result))
        self.assertIn("is not a shortcut of this package", "\n".join(result["lines"]))

    def test_another_command_file_in_links_behind_the_folder_skips_the_package(self) -> None:
        result = self.shadow(
            "Invoke-PackageRelink",
            [self.ONE, LINKS],
            folders={self.ONE: ["one.exe"], LINKS: ["one.ps1"]},
        )
        self.assertFalse(self.reinstalled(result))
        self.assertIn(f"{LINKS}\\one.ps1", "\n".join(result["lines"]))

    def test_the_first_of_several_other_copies_decides(self) -> None:
        first, last = "C:\\X", "C:\\Y"
        result = self.shadow(
            "Invoke-PackageRelink",
            [first, self.ONE, LINKS, last],
            folders={self.ONE: ["one.exe"], first: ["one.exe"], last: ["one.exe"]},
        )
        self.assertFalse(self.reinstalled(result))
        self.assertIn(f"Runs today as one: {first}\\one.exe", "\n".join(result["lines"]))

    def test_a_package_folder_that_cannot_be_read_skips_the_package(self) -> None:
        result = self.shadow(
            "Invoke-PackageRelink", [self.ONE, LINKS], unreadable_folders=[self.ONE]
        )
        self.assertFalse(self.reinstalled(result))
        self.assertIn("its folder", "\n".join(result["lines"]))

    def test_an_unreadable_links_folder_of_the_other_scope_counts_as_any_folder(self) -> None:
        machine = "C:\\Program Files\\WinGet\\Links"
        for label, path, relinked in (
            ("ahead of both", [machine, self.ONE, LINKS], True),
            ("behind both", [self.ONE, LINKS, machine], True),
            ("between", [self.ONE, machine, LINKS], False),
        ):
            with self.subTest(label=label):
                result = self.shadow("Invoke-PackageRelink", path, unreadable_folders=[machine])
                self.assertEqual(self.reinstalled(result), relinked, result["lines"])

    def test_an_entry_of_nothing_but_quotes_is_skipped_by_a_relink(self) -> None:
        result = self.shadow("Invoke-PackageRelink", ['""', self.ONE, LINKS])
        self.assertTrue(self.reinstalled(result), result["lines"])

    def test_cleanup_names_every_program_of_the_package_with_no_other_copy(self) -> None:
        a, b = f"{self.ONE}\\a", f"{self.ONE}\\b"
        plan = self.cleanup(
            [a, b, self.OTHER, LINKS],
            folders={a: ["one.exe"], b: ["two.exe"], self.OTHER: ["one.exe"]},
            links={"one.exe": f"{a}\\one.exe", "two.exe": f"{b}\\two.exe"},
        )
        reasons = {row["Entry"]: row["Reason"] for row in plan["User"]["Unjudged"]}
        self.assertIn("No other copy was found on Path for: two", reasons[a])
        # A program the other folder lists is reported, and never decides about this one.
        self.assertIn(b, [entry for entry, _ in removed(plan, "User")])

    def test_a_dead_entry_between_the_folder_and_links_is_ignored(self) -> None:
        result = self.drive(
            "Invoke-PackageRelink",
            path_override=f"{self.ONE};C:\\Gone;{LINKS}",
            folders={self.ONE: ["one.exe"]},
            versions={"Vendor.One": "1.0"},
        )
        self.assertTrue(self.reinstalled(result), result["lines"])

    def test_every_folder_of_a_package_on_path_is_looked_up(self) -> None:
        a, b = f"{self.ONE}\\a", f"{self.ONE}\\b"
        result = self.shadow(
            "Invoke-PackageRelink",
            [a, b, self.OTHER, LINKS],
            folders={a: ["one.exe"], b: ["two.exe"], self.OTHER: ["two.exe"]},
        )
        self.assertFalse(self.reinstalled(result))
        self.assertIn("Would run as two", "\n".join(result["lines"]))

    def test_an_entry_of_nothing_but_quotes_is_removed_as_empty(self) -> None:
        for action in ("plan", "Show-Status"):
            with self.subTest(action=action):
                result = self.shadow(action, ['""', self.ONE, LINKS])
                if action == "plan":
                    self.assertIn(
                        ('""', "holds nothing but quotes"), removed(result["plan"], "User")
                    )
                else:
                    self.assertIn("holds nothing but quotes", "\n".join(result["lines"]))

    def test_cleanup_of_a_machine_entry_says_only_the_machine_path_was_searched(self) -> None:
        folder = f"C:\\Program Files\\WinGet\\Packages\\Vendor.Mach_{SOURCE_SUFFIX}"
        links = "C:\\Program Files\\WinGet\\Links"
        plan = drive(
            "plan",
            machine=f"{folder};{self.OTHER};{links}",
            directories=dict.fromkeys([folder, self.OTHER, links], "present"),
            environment=self.ENVIRONMENT,
            folders={folder: ["one.exe", "two.exe"], self.OTHER: ["one.exe"]},
            links={f"{links}\\{name}": f"{folder}\\{name}" for name in ("one.exe", "two.exe")},
        )["plan"]
        self.assertIn(
            "No other copy was found on the machine Path for: two",
            plan["Machine"]["Unjudged"][0]["Reason"],
        )

    def test_a_path_entry_that_changed_since_the_terminal_started_skips_the_package(self) -> None:
        result = self.shadow(
            "Invoke-PackageRelink",
            [self.ONE, "%TOOL_HOME%", LINKS],
            environment={"TOOL_HOME": self.OTHER},
            stored_variables={"TOOL_HOME": "C:\\Moved"},
        )
        self.assertFalse(self.reinstalled(result))
        self.assertIn("changed after this terminal started", "\n".join(result["lines"]))

    def test_an_unreadable_folder_counts_only_between_the_folder_and_links(self) -> None:
        for label, path, relinked in (
            ("between, folder first", [self.ONE, self.OTHER, LINKS], False),
            ("between, Links first", [LINKS, self.OTHER, self.ONE], False),
            ("ahead of both", [self.OTHER, self.ONE, LINKS], True),
            ("behind both", [self.ONE, LINKS, self.OTHER], True),
        ):
            with self.subTest(label=label):
                result = self.shadow("Invoke-PackageRelink", path, unreadable_folders=[self.OTHER])
                self.assertEqual(self.reinstalled(result), relinked, result["lines"])
                if not relinked:
                    self.assertIn(
                        f"Vendor.One: the Path folder {self.OTHER} could not be read. Make it",
                        "\n".join(result["lines"]),
                    )

    def test_status_counts_a_skipped_package_apart(self) -> None:
        text = "\n".join(self.shadow("Show-Status", [self.OTHER, self.ONE, LINKS])["lines"])
        self.assertIn(
            "Re-link   : 1 portable package(s) on Path as a folder with no link in WinGet\\Links\n",
            text + "\n",
        )
        self.assertIn("Re-link   : 1 of them skipped by -Packages", text)

    def cleanup(self, path: list[str], **options: Any) -> dict[str, Any]:
        options.setdefault("links", {"one.exe": f"{self.ONE}\\one.exe"})
        plan: dict[str, Any] = self.shadow("plan", path, **options)["plan"]
        return plan

    def test_an_entry_is_kept_where_another_copy_is_ahead_of_its_shortcut(self) -> None:
        for label, path, lead in (
            ("between", [self.ONE, self.OTHER, LINKS], "would run without this entry"),
            ("ahead of the folder", [self.OTHER, self.ONE, LINKS], "already runs today"),
        ):
            with self.subTest(label=label):
                plan = self.cleanup(path)
                self.assertEqual(removed(plan, "User"), [])
                [kept] = plan["User"]["Unjudged"]
                self.assertEqual(kept["Entry"], self.ONE)
                self.assertIn(
                    f"another copy of one {lead}: {self.OTHER}\\one.exe, in place of ",
                    kept["Reason"],
                )
                self.assertIn("winget uninstall --id Vendor.One --exact", kept["Reason"])
                self.assertIn("removes the whole package", kept["Reason"])

    def test_an_entry_is_removed_where_its_shortcut_still_runs_first(self) -> None:
        upper = f"{self.ONE.upper()}\\"
        for label, path, unreadable in (
            ("other copy behind Links", [self.ONE, LINKS, self.OTHER], []),
            ("shortcut ahead of the folder", [LINKS, self.ONE, self.OTHER], []),
            ("other copy between Links and the folder", [LINKS, self.OTHER, self.ONE], []),
            ("own folder listed twice", [self.ONE, upper, LINKS], []),
            ("unreadable ahead of both", [self.OTHER, self.ONE, LINKS], [self.OTHER]),
            ("unreadable after the shortcut", [LINKS, self.OTHER, self.ONE], [self.OTHER]),
        ):
            with self.subTest(label=label):
                plan = self.cleanup(path, unreadable_folders=unreadable)
                self.assertIn(self.ONE, [entry for entry, _ in removed(plan, "User")])

    def test_an_entry_is_kept_where_an_unreadable_folder_is_between_it_and_links(self) -> None:
        plan = self.cleanup([self.ONE, self.OTHER, LINKS], unreadable_folders=[self.OTHER])
        self.assertEqual(removed(plan, "User"), [])
        self.assertIn("could not be ruled out", plan["User"]["Unjudged"][0]["Reason"])

    def test_the_installed_version_is_read_from_the_row_for_that_id(self) -> None:
        rows = [
            "Name        Id            Version  Source",
            "--------------------------------------------",
            "Other       Vendor.Other  9.9      winget",
            "Tool One    Vendor.One    1.2.3    winget",
        ]
        text = "\n".join(rows)
        result = drive(
            "version", real=["Get-InstalledVersion"], winget_text=text, holder_id="Vendor.One"
        )
        self.assertEqual(result["found"], "1.2.3")

    def test_a_linked_entry_is_removed_and_a_dll_or_missing_link_keeps_it(self) -> None:
        folders = {
            self.ONE: ["one.exe", "other.exe"],
            f"{self.TWO}\\bin": ["two.exe", "two.dll"],
            self.THREE: ["three.exe"],
        }
        links = {
            f"{LINKS}\\one.exe": f"{self.ONE}\\one.exe",
            f"{LINKS}\\other.exe": f"{self.ONE}\\other.exe",
            f"{LINKS}\\two.exe": f"{self.TWO}\\bin\\two.exe",
            f"{LINKS}\\three.exe": "C:\\Elsewhere\\three.exe",
        }
        plan = self.drive("plan", folders=folders, links=links)["plan"]
        self.assertEqual(
            removed(plan, "User"),
            [
                (
                    self.ONE,
                    "every program in it has a shortcut in WinGet\\Links, so the folder no longer needs to be on Path",
                )
            ],
        )

    def test_a_folder_holding_a_command_from_the_hosts_pathext_is_kept(self) -> None:
        for name in ("run.cmd", "tool.PY", "panel.cpl", "x.dll"):
            with self.subTest(name=name):
                plan = self.drive(
                    "plan",
                    folders={self.ONE: ["one.exe", name]},
                    links={"one.exe": f"{self.ONE}\\one.exe"},
                    target_variables={"Process": {"PATHEXT": ".COM;.EXE;.PY"}},
                )["plan"]
                self.assertEqual(removed(plan, "User"), [])

    def test_a_command_named_by_the_pathext_of_any_target_keeps_the_folder(self) -> None:
        for target in (None, "Process", "User", "Machine"):
            with self.subTest(target=target):
                plan = self.drive(
                    "plan",
                    folders={self.ONE: ["one.exe", "tool.py"]},
                    links={"one.exe": f"{self.ONE}\\one.exe"},
                    target_variables={target: {"PATHEXT": ".PY"}} if target else {},
                )["plan"]
                self.assertEqual(
                    [e for e, _ in removed(plan, "User")], [] if target else [self.ONE]
                )

    def test_the_real_read_returns_a_process_variable_for_that_target_alone(self) -> None:
        name = "UPGRADE_HOST_TEST_5457_PROCESS_ONLY"
        found = drive(
            "targetvariable",
            real=["Get-TargetVariable"],
            holder_id=name,
            environment={name: "set here"},
        )["found"]
        self.assertEqual(found, {"Process": "set here", "User": None, "Machine": None})

    def test_an_entry_is_kept_while_its_links_directory_is_not_on_path(self) -> None:
        plan = self.drive(
            "plan",
            folders={self.ONE: ["one.exe"]},
            links={"one.exe": f"{self.ONE}\\one.exe"},
            links_on_path=False,
        )["plan"]
        self.assertEqual(removed(plan, "User"), [])

    def test_an_unreadable_links_directory_reinstalls_nothing_and_removes_nothing(self) -> None:
        found = self.drive("candidates", links_unreadable=True)["found"]
        self.assertTrue(all(c["Linked"] is None for c in found))
        plan = self.drive(
            "plan",
            folders={self.ONE: ["one.exe"]},
            links={"one.exe": f"{self.ONE}\\one.exe"},
            links_unreadable=True,
        )["plan"]
        self.assertEqual(removed(plan, "User"), [])

    def test_a_folder_holding_a_script_is_kept(self) -> None:
        plan = self.drive(
            "plan",
            folders={self.ONE: ["one.exe", "run.cmd"]},
            links={"one.exe": f"{self.ONE}\\one.exe"},
        )["plan"]
        self.assertEqual(removed(plan, "User"), [])

    @unittest.skipUnless(os.name == "nt", "builds real links, which needs Windows")
    def test_the_real_link_and_folder_reads_see_a_link_whatever_it_is_named(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / "Packages" / "Vendor.One_x"
            links = root / "Links"
            folder.mkdir(parents=True)
            links.mkdir()
            (folder / "tool-windows-amd64.exe").write_text("", encoding="utf-8")
            try:
                (links / "tool.exe").symlink_to(folder / "tool-windows-amd64.exe")
            except OSError:
                self.skipTest("this account cannot create symbolic links")
            script = (
                f"$ast = [System.Management.Automation.Language.Parser]::ParseFile('{UPGRADER}', [ref]$null, [ref]$null);"
                "foreach ($d in $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] "
                "-and @('Get-FolderFile','Get-LinkItemTarget','Get-LinkEntryList','Get-LinkTargetList','Get-DirectoryState') -contains $n.Name }, $true)) { . ([scriptblock]::Create($d.Extent.Text)) };"
                f"$f = Get-FolderFile -Path '{folder}'; $t = Get-LinkTargetList -Links '{links}';"
                "[ordered]@{ files = $f; targets = $t } | ConvertTo-Json"
            )
            result = subprocess.run(
                ["pwsh", "-NoProfile", "-Command", script],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
                timeout=60,
            )
            unless_crashed("harness", "pwsh", result)
            self.assertEqual(result.returncode, 0, result.stderr)
            seen: dict[str, Any] = json.loads(result.stdout)
            self.assertEqual(seen["files"], ["tool-windows-amd64.exe"])
            self.assertEqual(seen["targets"], [str(folder / "tool-windows-amd64.exe")])

    def test_an_entry_with_a_trailing_dot_segment_or_separator_is_judged_as_its_folder(
        self,
    ) -> None:
        folders = {self.ONE: ["one.exe"]}
        links = {"one.exe": f"{self.ONE}\\one.exe"}
        for suffix in ("\\.", "\\", "\\.\\", "\\\\."):
            with self.subTest(suffix=suffix):
                entry = f"{self.ONE}{suffix}"
                plan = self.drive(
                    "plan",
                    folders=folders,
                    links=links,
                    directories_override={entry: "present"},
                    path_override=f"{entry};{LINKS}",
                )["plan"]
                # The entry is removed exactly as it was written.
                self.assertEqual([found for found, _ in removed(plan, "User")], [entry])
                self.assertEqual(plan["User"]["Value"], LINKS)

    def test_a_link_under_another_name_does_not_make_the_entry_redundant(self) -> None:
        folders = {self.ONE: ["tool-windows-amd64.exe"]}
        other_name = {"tool.exe": f"{self.ONE}\\tool-windows-amd64.exe"}
        plan = self.drive("plan", folders=folders, links=other_name)["plan"]
        self.assertEqual(removed(plan, "User"), [])
        same_name = {"tool-windows-amd64.exe": f"{self.ONE}\\tool-windows-amd64.exe"}
        plan = self.drive("plan", folders=folders, links=same_name)["plan"]
        self.assertEqual([entry for entry, _ in removed(plan, "User")], [self.ONE])

    def test_a_machine_entry_needs_machine_links_and_a_user_link_never_justifies_it(self) -> None:
        pf = "C:\\Program Files\\WinGet"
        machine_folder = f"{pf}\\Packages\\Vendor.Mach_{SOURCE_SUFFIX}"
        machine_links = f"{pf}\\Links"
        user_folder = package_folder("Vendor.One")
        directories = {
            machine_folder: "present",
            machine_links: "present",
            LINKS: "present",
            user_folder: "present",
        }
        # Each case holds the machine entry, the Links directory with the link.
        # Then the other machine entry, the user half, and whether the entry goes.
        cases: list[tuple[str, str, str, str, str, bool]] = [
            ("user link", machine_folder, LINKS, machine_links, LINKS, False),
            (
                "machine links on the user half only",
                machine_folder,
                machine_links,
                "",
                machine_links,
                False,
            ),
            ("machine links", machine_folder, machine_links, machine_links, "", True),
            ("user package root", user_folder, LINKS, LINKS, "", False),
        ]
        for label, folder, link_dir, machine_extra, user, gone in cases:
            with self.subTest(label=label):
                plan = drive(
                    "plan",
                    machine=";".join(x for x in (folder, machine_extra) if x),
                    user=user,
                    directories=directories,
                    environment=self.ENVIRONMENT,
                    folders={folder: ["mach.exe"]},
                    links={f"{link_dir}\\mach.exe": f"{folder}\\mach.exe"},
                )["plan"]
                self.assertEqual(
                    [entry for entry, _ in removed(plan, "Machine")], [folder] if gone else []
                )

    def test_a_links_directory_named_by_a_stale_variable_is_not_counted_as_on_path(self) -> None:
        for stored, expected in (
            ({"TOOL_LINKS": "C:\\Elsewhere"}, []),
            ({"TOOL_LINKS": LINKS}, [self.ONE]),
        ):
            with self.subTest(stored=stored):
                plan = drive(
                    "plan",
                    user=f"{self.ONE};%TOOL_LINKS%",
                    directories={self.ONE: "present", LINKS: "present"},
                    environment={**self.ENVIRONMENT, "TOOL_LINKS": LINKS},
                    stored_variables=stored,
                    folders={self.ONE: ["one.exe"]},
                    links={"one.exe": f"{self.ONE}\\one.exe"},
                )["plan"]
                self.assertEqual([entry for entry, _ in removed(plan, "User")], expected)

    def test_a_link_target_is_read_on_a_powershell_7_that_has_no_linktarget(self) -> None:
        body = r"""
        function Get-DirectoryState { param($Path) 'present' }
        $script:items = @()
        function Get-ChildItem { param($LiteralPath, [switch]$Force, $ErrorAction) $script:items }
        $old = [pscustomobject]@{ Name = 'a.exe'; Target = @('C:\Pkg\a.exe', 'C:\Other\a.exe') }
        $modern = [pscustomobject]@{ Name = 'b.exe'; LinkTarget = 'C:\Pkg\b.exe' }
        $script:items = @($old, $modern)
        $first = Get-LinkEntryList -Links 'C:\Links'
        $names = @($first | ForEach-Object { "$($_.Name)=$($_.Target)" })
        $unknown = [pscustomobject]@{ Name = 'c.exe'; Attributes = [IO.FileAttributes]::ReparsePoint }
        $script:items = @($old, $unknown)
        $second = Get-LinkEntryList -Links 'C:\Links'
        $plain = [pscustomobject]@{ Name = 'notes.txt'; Attributes = [IO.FileAttributes]::Archive }
        $script:items = @($old, $plain)
        $third = (Get-LinkTargetList -Links 'C:\Links')
        [ordered]@{ names = $names; unreadable = ($null -eq $second); targets = $third } | ConvertTo-Json
        """
        script = (
            f"$ast = [System.Management.Automation.Language.Parser]::ParseFile('{UPGRADER}', [ref]$null, [ref]$null);"
            "foreach ($d in $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] "
            "-and @('Get-LinkItemTarget','Get-LinkEntryList','Get-LinkTargetList') -contains $n.Name }, $true)) { . ([scriptblock]::Create($d.Extent.Text)) };"
            + body
        )
        result = subprocess.run(
            ["pwsh", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=60,
        )
        unless_crashed("harness", "pwsh", result)
        self.assertEqual(result.returncode, 0, result.stderr)
        seen: dict[str, Any] = json.loads(result.stdout)
        self.assertEqual(seen["names"], ["a.exe=C:\\Pkg\\a.exe", "b.exe=C:\\Pkg\\b.exe"])
        self.assertTrue(seen["unreadable"])
        self.assertEqual(seen["targets"], ["C:\\Pkg\\a.exe"])

    def test_a_folder_with_no_program_or_one_that_cannot_be_read_is_kept(self) -> None:
        for options in (
            {"folders": {self.ONE: ["readme.txt"]}},
            {"unreadable_folders": [self.ONE]},
        ):
            with self.subTest(options=options):
                plan = self.drive("plan", **options)["plan"]
                self.assertEqual(removed(plan, "User"), [])

    def test_status_reports_developer_mode_and_both_counts(self) -> None:
        result = self.drive(
            "Show-Status",
            folders={self.ONE: ["one.exe"], f"{self.TWO}\\bin": ["two.exe"]},
            links={f"{LINKS}\\one.exe": f"{self.ONE}\\one.exe"},
        )
        text = "\n".join(result["lines"])
        self.assertIn("Dev Mode  : on", text)
        self.assertIn(
            "Re-link   : 2 portable package(s) on Path as a folder with no link in WinGet\\Links, "
            "which -Packages reinstalls, and a reinstall may still leave no link",
            text,
        )
        self.assertIn(
            "Redundant : 1 Path entry whose programs all have a WinGet\\Links shortcut", text
        )

    def test_status_counts_a_recorded_package_apart_from_one_still_due(self) -> None:
        result = self.drive(
            "Show-Status",
            versions={"Vendor.One": "1.0", "Vendor.Two": "2.1"},
            record={"Vendor.One": "1.0", "Vendor.Two": "2.0"},
        )
        text = "\n".join(result["lines"])
        self.assertIn(
            "Re-link   : 3 portable package(s) on Path as a folder with no link in WinGet\\Links, "
            "2 of which -Packages reinstalls, and a reinstall may still leave no link",
            text,
        )
        self.assertIn(
            "Re-link   : 1 of them left unlinked by a reinstall at the installed version, "
            "which -Packages leaves alone until a new version or until its entry is removed from ",
            text,
        )

    def test_status_warns_once_where_the_record_cannot_be_read(self) -> None:
        result = self.drive(
            "Show-Status",
            versions={"Vendor.One": "1.0", "Vendor.Two": "2.0", "Vendor.Three": "3.0"},
            record="not json",
        )
        warned = [
            line for line in result["lines"] if line.startswith("WARNING: The re-link record at ")
        ]
        self.assertEqual(len(warned), 1)
        self.assertEqual(result["record"], "not json")

    def test_status_names_no_reinstall_where_every_unlinked_package_is_recorded(self) -> None:
        result = self.drive(
            "Show-Status",
            versions={"Vendor.One": "1.0", "Vendor.Two": "2.0", "Vendor.Three": "3.0"},
            record={"Vendor.One": "1.0", "Vendor.Two": "2.0", "Vendor.Three": "3.0"},
        )
        text = "\n".join(result["lines"])
        self.assertIn(
            "Re-link   : 3 portable package(s) on Path as a folder with no link in WinGet\\Links\n",
            text + "\n",
        )
        self.assertNotIn("-Packages reinstalls", text)

    def test_status_says_a_relink_waits_for_developer_mode(self) -> None:
        text = "\n".join(self.drive("Show-Status", developer_mode=False)["lines"])
        self.assertIn("Dev Mode  : off", text)
        self.assertIn("once Developer Mode is on", text)


@unittest.skipUnless(shutil.which("pwsh"), "needs pwsh to drive upgrade-host.ps1's own functions")
class TestPowerShellHandoff(unittest.TestCase):
    """PowerShell is handed to a helper and never upgraded in process."""

    CODE = MSI_CODE

    def run_upgrade(self, **options: Any) -> dict[str, Any]:
        rows = [row("Vendor.Tool", "1.0", "1.1"), row("Microsoft.PowerShell", "7.6.1", "7.7.1")]
        return drive("upgradeflow", upgradable=upgradable(rows), **options)

    def test_powershell_is_never_upgraded_in_process(self) -> None:
        result = self.run_upgrade(ps_kind="msi", product_code=self.CODE)
        self.assertEqual(len(result["commands"]), 1)
        self.assertIn("--id Vendor.Tool", result["commands"][0])
        self.assertNotIn("Microsoft.PowerShell", "\n".join(result["commands"]))

    def test_an_msi_install_launches_the_helper_in_msi_mode_with_its_product_code(self) -> None:
        result = self.run_upgrade(ps_kind="msi", product_code=self.CODE)
        self.assertEqual(len(result["helpers"]), 1)
        line = result["helpers"][0]
        self.assertTrue(line.startswith("-NoProfile -ExecutionPolicy Bypass -File "))
        self.assertIn('-File "C:\\temp\\upgrade-host-pwsh-test.ps1"', line)
        self.assertIn("-Mode MsiToMsix", line)
        self.assertIn(f'-ProductCode "{self.CODE}"', line)
        self.assertIn('-LogPath "C:\\logs\\powershell-helper.json"', line)
        self.assertIn("-WaitSeconds 900", line)
        self.assertIn('-Winget "winget"', line)
        self.assertIn(
            "up to 15 minutes at a time for the PowerShell 7 processes to exit",
            "\n".join(result["lines"]),
        )
        text = "\n".join(result["lines"])
        self.assertIn(
            "Will hand to the PowerShell helper after the other actions: Microsoft.PowerShell", text
        )
        self.assertIn("-TargetVersion 7.7.1", line)
        self.assertLess(text.index("Upgraded: 1"), text.index("Handing PowerShell to a helper"))
        self.assertIn(
            "Once this run and any bootstrap or menu run that started it have ended, close every PowerShell 7 window, including this one",
            text,
        )
        self.assertIn("Upgraded: 1  Vendor.Tool", text)

    def test_an_msi_host_is_handed_off_only_for_an_offer_of_7_7_0_or_later(self) -> None:
        for offered, handed in (("7.6.9", False), ("7.7", True), ("7.7.0", True), ("7.8.1", True)):
            with self.subTest(offered=offered):
                result = drive(
                    "upgradeflow",
                    upgradable=upgradable([row("Microsoft.PowerShell", "7.5.0", offered)]),
                    ps_kind="msi",
                    product_code=self.CODE,
                )
                self.assertEqual(len(result["helpers"]), 1 if handed else 0)
                if not handed:
                    text = "\n".join(result["lines"])
                    self.assertIn("is left alone", text)
                    self.assertIn("below 7.7.0", text)
                    self.assertNotIn("Handing PowerShell to a helper", text)

    def test_an_msix_install_launches_the_helper_in_msix_mode_without_a_product_code(self) -> None:
        line = self.run_upgrade(ps_kind="msix")["helpers"][0]
        self.assertIn("-Mode MsixToMsix", line)
        self.assertNotIn("-ProductCode", line)

    def test_a_dry_run_prints_the_plan_and_launches_nothing(self) -> None:
        result = self.run_upgrade(ps_kind="msi", product_code=self.CODE, dry_run=True)
        self.assertEqual(result["helpers"], [])
        text = "\n".join(result["lines"])
        self.assertIn(
            "[dry run] powershell.exe -NoProfile -ExecutionPolicy Bypass -File <helper>", text
        )
        self.assertIn(
            "installs the MSIX, checks that it starts, and only then removes the MSI", text
        )
        self.assertIn(
            "Would hand to the PowerShell helper after the other actions: Microsoft.PowerShell",
            text,
        )

    def move_log(self, **fields: Any) -> dict[str, Any]:
        """The log a helper leaves when its move installed the MSIX and did not remove the MSI."""
        return {
            "started": "2026-01-02T03:04:05",
            "finished": "2026-01-02T03:19:05",
            "outcome": "partial",
            "detail": "the MSI was left in place",
            "settings": [],
            "moving": self.CODE,
            "owner": MOVE_OWNER,
            **fields,
        }

    def finish_run(self, rows: list[dict[str, str]], **options: Any) -> dict[str, Any]:
        options.setdefault("ps_kind", "msi")
        options.setdefault("product_code", self.CODE)
        if "helper_log" not in options:
            options.setdefault("helper_outcome", self.move_log())
        return drive("upgradeflow", upgradable=upgradable(rows), **options)

    def assert_msi_left_alone(self, result: dict[str, Any]) -> str:
        """Nothing was started that could remove the MSI, and the run says so and is not a failure."""
        self.assertEqual([line for line in result["helpers"] if "-Mode MsixToMsix" not in line], [])
        self.assertNotIn("-ProductCode", "\n".join(result["helpers"]))
        self.assertEqual(result["outcome"], "ok")
        text = "\n".join(result["lines"])
        self.assertIn("are both installed, and this script has no record", text)
        self.assertIn(f'msiexec.exe /x "{self.CODE}"', text)
        self.assertIn("Failed: 0", text)
        self.assertNotIn("Nothing to upgrade", text)
        return text

    def test_an_msi_beside_an_msix_with_no_record_of_a_move_is_left_alone(self) -> None:
        def offer(version: str) -> list[dict[str, str]]:
            return [row("Microsoft.PowerShell", "7.6.1", version)]

        # The last value is the version of the command to upgrade the MSIX, printed only where the MSIX is behind.
        cases: dict[str, tuple[list[dict[str, str]], str, bool, str]] = {
            "nothing offered": ([], "7.7.1.0", False, ""),
            "the MSIX meets the offer": (offer("7.7.1"), "7.7.1.0", False, ""),
            "the MSIX meets the offer, pinned": (offer("7.7.1"), "7.7.1.0", True, ""),
            "the MSIX is above the offer, pinned": (offer("7.7.1"), "7.8.0.0", True, ""),
            "the MSIX is behind the offer": (offer("7.8.0"), "7.7.1.0", False, "7.8.0"),
        }
        for label, (rows, msix, pinned, by_hand) in cases.items():
            with self.subTest(label=label):
                result = self.finish_run(
                    rows, msix_registered=msix, pinned=pinned, helper_outcome=None
                )
                self.assertEqual(result["helpers"], [])
                text = self.assert_msi_left_alone(result)
                self.assertIn("Microsoft.PowerShell is not upgraded.", text)
                self.assertIn("Not moved, see above: Microsoft.PowerShell", text)
                command = "winget install --id Microsoft.PowerShell --exact --source winget"
                if by_hand:
                    self.assertIn(f"{command} --version {by_hand} --force", text)
                else:
                    self.assertNotIn("winget install", text)

    def test_an_offer_for_the_msix_upgrades_it_and_never_the_msi_beside_it(self) -> None:
        rows = [row("Microsoft.PowerShell", "7.7.1.0", "7.8.0")]
        result = self.finish_run(rows, msix_registered="7.7.1.0", helper_outcome=None)
        self.assertEqual(len(result["helpers"]), 1)
        self.assertIn("-Mode MsixToMsix", result["helpers"][0])
        self.assertIn("Only the MSIX is upgraded.", self.assert_msi_left_alone(result))

    def test_an_offer_whose_version_is_that_of_both_installs_starts_nothing(self) -> None:
        rows = [row("Microsoft.PowerShell", "7.7.1", "7.8.0")]
        result = self.finish_run(
            rows, msix_registered="7.7.1.0", running_version="7.7.1", helper_outcome=None
        )
        self.assertEqual(result["helpers"], [])
        self.assert_msi_left_alone(result)

    def test_a_recorded_move_behind_a_newer_offer_is_a_normal_move(self) -> None:
        rows = [row("Microsoft.PowerShell", "7.7.1.0", "7.8.0")]
        line = self.finish_run(rows, msix_registered="7.7.1.0")["helpers"][0]
        self.assertIn("-Mode MsiToMsix", line)
        self.assertIn(f'-Moving "{self.CODE}" -Owner "{MOVE_OWNER}"', line)

    def test_only_a_whole_log_of_this_msi_user_and_machine_finishes_a_move(self) -> None:
        whole = json.dumps(self.move_log())
        cases = {
            "whole": (whole, True),
            "the case of the code differs": (whole.replace(self.CODE, self.CODE.upper()), True),
            "half written": (whole[: len(whole) // 2], False),
            "cut before its end": (whole[:-1], False),
            "empty": ("", False),
            "another MSI": (
                json.dumps(self.move_log(moving=OTHER_CODE)),
                False,
            ),
            "a move that is done": (json.dumps(self.move_log(moving="", outcome="moved")), False),
            "another machine": (
                json.dumps(self.move_log(owner=MOVE_OWNER.replace("EXAMPLE-HOST", "OTHER-HOST"))),
                False,
            ),
            "another user": (json.dumps(self.move_log(owner=f"{MOVE_OWNER}9")), False),
            "a log from before the record": (
                json.dumps(
                    {k: v for k, v in self.move_log().items() if k not in ("moving", "owner")}
                ),
                False,
            ),
        }
        for label, (log, finished) in cases.items():
            with self.subTest(label=label):
                result = self.finish_run(
                    [],
                    msix_registered="7.7.1.0",
                    installed_msis=[MSI_CODE, OTHER_CODE],
                    helper_log=log,
                    real=["Read-HelperOutcome"],
                )
                if finished:
                    self.assertIn("-Mode FinishMsiMove", result["helpers"][0])
                else:
                    self.assertEqual(result["helpers"], [])
                    self.assert_msi_left_alone(result)

    def test_the_log_a_cut_short_helper_leaves_makes_the_next_run_finish(self) -> None:
        cases: dict[str, dict[str, Any]] = {
            "the MSI stayed in use": {"stuck": ["msi"]},
            "the administrator prompt was declined": {"codes": {"uninstall": 1602}},
            "the registration came too late": {"no_package": True},
            "winget failed after the MSIX registered": {"codes": {"install": 1}},
        }
        for label, options in cases.items():
            with self.subTest(label=label):
                state = run_helper("pwsh", "MsiToMsix", **options)["state"]
                self.assertIn(state["outcome"], ("partial", "failed"))
                result = self.finish_run(
                    [],
                    msix_registered="7.7.1.0",
                    helper_log=json.dumps(state),
                    real=["Read-HelperOutcome"],
                )
                self.assertIn("-Mode FinishMsiMove", result["helpers"][0])

    def test_an_msix_upgrade_passes_the_record_of_an_unfinished_move_on(self) -> None:
        line = self.run_upgrade(ps_kind="msix", helper_outcome=self.move_log())["helpers"][0]
        self.assertIn("-Mode MsixToMsix", line)
        self.assertIn(f'-Moving "{self.CODE}"', line)
        self.assertNotIn("-Moving", self.run_upgrade(ps_kind="msix")["helpers"][0])

    def test_the_record_of_an_msi_removed_by_hand_does_not_outlive_it(self) -> None:
        result = self.run_upgrade(ps_kind="msix", helper_outcome=self.move_log(), installed_msis=[])
        self.assertIn("-Mode MsixToMsix", result["helpers"][0])
        self.assertNotIn("-Moving", result["helpers"][0])

    def test_a_pinned_msi_is_not_moved_by_an_offer(self) -> None:
        rows = [row("Microsoft.PowerShell", "7.6.1", "7.7.1")]
        for label, options in {
            "the MSI alone": {},
            "a recorded move, the MSIX at the offer": {"msix_registered": "7.7.1.0"},
            "a recorded move, the MSIX behind the offer": {"msix_registered": "7.7.0.0"},
        }.items():
            with self.subTest(label=label):
                result = self.finish_run(rows, pinned=True, **options)
                self.assertEqual(result["helpers"], [])
                self.assertEqual(result["outcome"], "ok")
                text = "\n".join(result["lines"])
                self.assertIn("because winget holds a pin on it", text)
                self.assertIn(
                    "winget pin remove --id Microsoft.PowerShell --exact, with --installed added for a pin that was made with it",
                    text,
                )

    def test_a_pin_is_read_from_the_whole_id_in_the_list_winget_prints(self) -> None:
        def pins(
            *ids: str, name: str = "PowerShell", name_header: str = "Name", source: str = "winget"
        ) -> str:
            head = f"{name_header:<22}{'Id':<44}Version  Source  Pin type  Pinned version"
            rows = [f"{name:<22}{i:<44}7.6.1.0  {source:<6}  Gating    7.*" for i in ids]
            return "\r\n".join([head, "-" * 100, *rows])

        # A name winget cut inside a word that begins as the stable id does.
        cut = "Contoso Suite for M\u2026"

        cases: dict[str, tuple[str, int, bool]] = {
            "no pin": ("There are no pins configured.", 0, False),
            "pinned": (pins("Vendor.Tool", "Microsoft.PowerShell"), 0, True),
            "only the preview": (pins("Microsoft.PowerShell.Preview"), 0, False),
            "the installed preview": (
                pins("Microsoft.PowerShellPreview_8wekyb3d8bbwe", OTHER_CODE),
                0,
                False,
            ),
            "the installed MSI": (pins(MSI_CODE.lower()), 0, True),
            "the installed MSI, shortened": (pins(f"{MSI_CODE[:9]}\u2026"), 0, True),
            "the installed MSIX": (pins("Microsoft.PowerShell_8wekyb3d8bbwe"), 0, True),
            "the installed MSIX, shortened": (pins("Microsoft.PowerShell_8w\u2026"), 0, True),
            "shortened": (pins("Microsoft.Power\u2026"), 0, True),
            "another id shortened": (pins("Microsoft.Visual\u2026"), 0, False),
            "another package with its name cut": (pins("Contoso.Suite", name=cut), 0, False),
            "pinned beside a name that was cut": (pins("Microsoft.Pow\u2026", name=cut), 0, True),
            "another package with its source cut": (
                pins("Contoso.Suite", source="Micro\u2026"),
                0,
                False,
            ),
            "a name cut in a table with no known header": (
                pins("Contoso.Suite", name=cut, name_header="Navn"),
                0,
                True,
            ),
            "unreadable": ("An unexpected error occurred", 1, True),
        }
        for label, (text, code, expected) in cases.items():
            with self.subTest(label=label):
                result = drive(
                    "pinned",
                    real=["Test-PackagePinned"],
                    holder_id="Microsoft.PowerShell",
                    product_code=MSI_CODE,
                    winget_text=text,
                    winget_code=code,
                )
                self.assertEqual(result["found"], expected)

    def test_a_helper_no_one_can_answer_is_started_without_its_closing_pause(self) -> None:
        for kind in ("msi", "msix"):
            for answered in (True, False):
                with self.subTest(kind=kind, answered=answered):
                    line = self.run_upgrade(
                        ps_kind=kind, product_code=self.CODE, can_prompt=answered
                    )["helpers"][0]
                    self.assertEqual("-NoPause" in line, not answered)

    def test_a_half_done_move_is_finished_with_no_upgrade_row_from_winget(self) -> None:
        result = self.finish_run([], msix_registered="7.7.1.0")
        self.assertEqual(len(result["helpers"]), 1)
        line = result["helpers"][0]
        self.assertIn("-Mode FinishMsiMove", line)
        self.assertIn("-TargetVersion 7.7.1.0", line)
        self.assertIn(f'-ProductCode "{self.CODE}"', line)
        self.assertEqual(result["commands"], [])
        text = "\n".join(result["lines"])
        self.assertIn("skips the install", text)
        self.assertIn("Will hand to the PowerShell helper after the other actions", text)

    def test_a_half_done_move_is_finished_where_the_msix_reaches_the_offered_version(self) -> None:
        rows = [row("Microsoft.PowerShell", "7.6.1", "7.7.1")]
        result = self.finish_run(rows, msix_registered="7.7.1.0")
        self.assertIn("-Mode FinishMsiMove", result["helpers"][0])
        self.assertIn("-TargetVersion 7.7.1 ", result["helpers"][0] + " ")

    def test_an_offer_below_7_7_0_is_left_alone_even_with_an_msix_registered(self) -> None:
        rows = [row("Microsoft.PowerShell", "7.5.0", "7.6.9")]
        result = self.finish_run(rows, msix_registered="7.7.1.0")
        self.assertEqual(result["helpers"], [])
        self.assertIn("is left alone", "\n".join(result["lines"]))

    def test_a_pinned_package_with_an_offer_row_is_not_finished(self) -> None:
        rows = [row("Microsoft.PowerShell", "7.6.1", "7.7.1")]
        result = self.finish_run(rows, msix_registered="7.7.1.0", pinned=True)
        self.assertEqual(result["helpers"], [])

    def test_an_msix_below_the_offered_version_is_a_normal_move(self) -> None:
        rows = [row("Microsoft.PowerShell", "7.6.1", "7.8.0")]
        result = self.finish_run(rows, msix_registered="7.7.1.0")
        self.assertIn("-Mode MsiToMsix", result["helpers"][0])

    def test_no_finish_without_an_msi_host_or_a_registered_msix_ahead_of_it(self) -> None:
        cases: dict[str, dict[str, Any]] = {
            "msix host": {"ps_kind": "msix", "msix_registered": "7.7.1.0"},
            "no msix": {"msix_registered": None},
            "unreadable msix version": {"msix_registered": ""},
            "msix not ahead of the msi": {"msix_registered": "7.6.1.0"},
            "no product code": {"msix_registered": "7.7.1.0", "product_code": None},
            "pinned package": {"msix_registered": "7.7.1.0", "pinned": True},
            "msix below 7.7.0": {"msix_registered": "7.6.2.0", "running_version": "7.4.0"},
        }
        for label, options in cases.items():
            with self.subTest(label=label):
                result = self.finish_run([], **options)
                self.assertEqual(result["helpers"], [])

    def test_a_finish_dry_run_prints_the_plan_and_starts_nothing(self) -> None:
        result = self.finish_run([], msix_registered="7.7.1.0", dry_run=True)
        self.assertEqual(result["helpers"], [])
        text = "\n".join(result["lines"])
        self.assertIn("[dry run] powershell.exe", text)
        self.assertIn("-Mode FinishMsiMove", text)

    def test_status_reports_a_half_done_move(self) -> None:
        log = self.move_log()
        kept = "PowerShell: Microsoft.PowerShell is not upgraded. The MSI 7.6.1 and the MSIX build 7.7.1.0 are both installed"
        finishes = "MSI and MSIX both installed; the next run finishes the move"
        cases: dict[str, tuple[str, dict[str, Any], str]] = {
            "a recorded move": ("", {"helper_outcome": log}, finishes),
            "no record": ("", {}, kept),
            "no MSIX": ("", {"helper_outcome": log, "msix_registered": None}, ""),
            "a recorded move that meets the offer": ("7.7.1", {"helper_outcome": log}, finishes),
            "no record, the MSIX meets the offer": ("7.7.1", {}, kept),
            "no record, pinned": ("7.7.1", {"pinned": True}, ""),
            "a recorded move behind the offer": ("7.8.0", {"helper_outcome": log}, ""),
            "no record, the MSIX behind the offer": ("7.8.0", {}, ""),
        }
        for label, (offered, options, expected) in cases.items():
            with self.subTest(label=label):
                rows = [row("Microsoft.PowerShell", "7.6.1", offered)] if offered else []
                result = drive(
                    "Show-Status",
                    upgradable=upgradable(rows),
                    ps_kind="msi",
                    product_code=self.CODE,
                    **{"msix_registered": "7.7.1.0", **options},
                )
                text = "\n".join(result["lines"])
                self.assertEqual(
                    [s for s in (kept, finishes) if s in text], [expected] * bool(expected)
                )

    def test_the_install_kind_follows_where_pwsh_runs_from(self) -> None:
        env = {"ProgramFiles": "C:\\Program Files"}
        kinds = {
            "C:\\Program Files\\PowerShell\\7": "msi",
            "C:\\Program Files\\PowerShell\\7\\": "msi",
            "C:\\Program Files\\PowerShell\\7-preview": "other",
            "C:\\Program Files\\WindowsApps\\Microsoft.PowerShellPreview_7.8.0.0_x64__abc": "other",
            "C:\\Program Files\\WindowsApps\\Microsoft.PowerShell_7.7.1.0_x64__abc": "msix",
            "C:\\Tools\\pwsh": "other",
        }
        for path, expected in kinds.items():
            with self.subTest(path=path):
                result = drive(
                    "kind", real=["Get-PowerShellInstallKind"], holder_id=path, environment=env
                )
                self.assertEqual(result["found"], expected)

    def test_the_product_code_is_the_stable_msi_and_never_a_preview_or_an_ambiguous_one(
        self,
    ) -> None:
        stable = {"key": "{11111111-2222-3333-4444-555555555555}", "name": "PowerShell 7-x64"}
        second = {**stable, "key": "{bbbbbbbb-2222-3333-4444-555555555555}"}
        preview = {
            "key": OTHER_CODE,
            "name": "PowerShell 7-preview-x64",
        }
        other = {"key": "{aaaaaaaa-2222-3333-4444-555555555555}", "name": "Some Other Tool"}
        cases = {
            "among others": ([stable, preview, other], stable["key"]),
            "only a preview": ([preview], None),
            "two stable": ([stable, second], None),
        }
        for label, (registry, expected) in cases.items():
            with self.subTest(label=label):
                result = drive("productcode", real=["Get-MsiProductCode"], registry=registry)
                self.assertEqual(result["found"], expected)

    def test_a_helper_that_is_still_alive_is_not_started_twice_however_long_it_has_run(
        self,
    ) -> None:
        started = datetime.now() - timedelta(hours=3)
        stamp = started.strftime("%Y-%m-%dT%H:%M:%S")
        outcome = {"started": stamp, "finished": None, "outcome": "running", "pid": 4242}
        live = {"id": 4242, "name": "powershell", "start": stamp}
        result = self.run_upgrade(ps_kind="msix", helper_outcome=outcome, live_process=live)
        self.assertEqual(result["helpers"], [])
        self.assertIn("is still running, so another is not started", "\n".join(result["lines"]))

    def test_a_running_log_whose_helper_is_gone_does_not_block_a_new_one(self) -> None:
        stamp = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        base = {"started": stamp, "finished": None, "outcome": "running"}
        cases = {
            "no such process": ({**base, "pid": 4242}, None),
            "no pid recorded": (base, {"id": 4242, "name": "powershell", "start": stamp}),
            "pid reused by another program": (
                {**base, "pid": 4242},
                {"id": 4242, "name": "pwsh", "start": stamp},
            ),
            "pid reused later by a Windows PowerShell": (
                {**base, "pid": 4242},
                {"id": 4242, "name": "powershell", "start": "2999-01-01T00:00:00"},
            ),
        }
        for label, (outcome, live) in cases.items():
            with self.subTest(label=label):
                result = self.run_upgrade(ps_kind="msix", helper_outcome=outcome, live_process=live)
                self.assertEqual(len(result["helpers"]), 1)

    def test_a_helper_whose_start_time_or_process_table_cannot_be_read_is_taken_to_be_alive(
        self,
    ) -> None:
        stamp = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        outcome = {"started": stamp, "finished": None, "outcome": "running", "pid": 4242}
        cases = {
            "no start time": {"id": 4242, "name": "powershell", "start": None},
            "table unreadable": {"id": 4242, "name": "powershell", "unreadable": True},
        }
        for label, live in cases.items():
            with self.subTest(label=label):
                result = self.run_upgrade(ps_kind="msix", helper_outcome=outcome, live_process=live)
                self.assertEqual(result["helpers"], [])
                self.assertIn(
                    "is still running, so another is not started", "\n".join(result["lines"])
                )

    def test_an_msi_move_is_refused_where_the_run_is_elevated_as_another_account(self) -> None:
        result = self.run_upgrade(ps_kind="msi", product_code=self.CODE, session_user="other")
        self.assertEqual(result["helpers"], [])
        self.assertIn("elevated as another account", "\n".join(result["lines"]))

    def test_an_unreadable_log_is_reported_as_unreadable_and_not_as_unfinished(self) -> None:
        outcome = {
            "outcome": "unreadable",
            "detail": "the log could not be read",
            "started": "",
            "finished": "",
            "settings": [],
        }
        text = "\n".join(drive("Show-HelperOutcome", helper_outcome=outcome)["lines"])
        self.assertIn("the log could not be read", text)
        self.assertNotIn("did not finish", text)

    def test_a_missing_product_code_is_said_before_the_helper_runs(self) -> None:
        text = "\n".join(self.run_upgrade(ps_kind="msi", product_code=None)["lines"])
        self.assertIn("The MSI product code was not found, so the MSI would be kept.", text)

    def test_an_offered_version_that_cannot_be_compared_is_not_handed_over(self) -> None:
        rows = [row("Microsoft.PowerShell", "7.6.1", "Unknown")]
        result = drive(
            "upgradeflow", upgradable=upgradable(rows), ps_kind="msi", product_code=self.CODE
        )
        self.assertEqual(result["helpers"], [])
        self.assertIn("cannot be compared", "\n".join(result["lines"]))

    def test_another_install_kind_is_said_to_be_left_to_its_owner(self) -> None:
        result = self.run_upgrade(ps_kind="other")
        self.assertEqual(result["helpers"], [])
        text = "\n".join(result["lines"])
        self.assertIn("was not installed by winget as an MSI or an MSIX", text)
        self.assertNotIn("close every PowerShell 7 window, including this one", text)
        self.assertNotIn("Will hand to the PowerShell helper", text)
        self.assertIn("Not moved, see above: Microsoft.PowerShell", text)

    def test_the_handoff_runs_after_the_relink_and_the_wsl_update_even_where_one_fails(
        self,
    ) -> None:
        rows = [row("Microsoft.PowerShell", "7.6.1", "7.7.1")]
        for throws in (False, True):
            with self.subTest(relink_throws=throws):
                result = drive(
                    "upgrade",
                    upgradable=upgradable(rows),
                    mode="all",
                    ps_kind="msix",
                    relink_throws=throws,
                )
                self.assertEqual(len(result["helpers"]), 1)
                lines = result["lines"]
                started = next(i for i, line in enumerate(lines) if "Handing PowerShell" in line)
                self.assertLess(lines.index("relink"), started)
                self.assertEqual("wsl update" in lines, not throws)
                if not throws:
                    self.assertLess(lines.index("wsl update"), started)
                self.assertEqual(result["outcome"], "DIE relink failed" if throws else "ok")

    def test_a_helper_that_cannot_start_is_a_warning_and_asks_for_no_windows_to_close(self) -> None:
        result = self.run_upgrade(ps_kind="msix", helper_fails=True)
        text = "\n".join(result["lines"])
        self.assertIn("WARNING: The PowerShell helper did not start: no powershell.exe", text)
        self.assertNotIn("close every PowerShell 7 window, including this one", text)
        self.assertEqual(result["removed"], ["C:\\temp\\upgrade-host-pwsh-test.ps1"])

    def test_powershell_alone_does_not_say_nothing_to_upgrade(self) -> None:
        result = drive(
            "Invoke-PackageUpgrade",
            upgradable=upgradable([row("Microsoft.PowerShell", "7.6.1", "7.7.1")]),
        )
        self.assertNotIn("Nothing to upgrade", "\n".join(result["lines"]))

    def test_the_different_install_technology_code_gets_its_hint(self) -> None:
        result = drive(
            "Invoke-PackageUpgrade",
            upgradable=upgradable([row("Vendor.Tool", "1.0", "1.1")]),
            exit_codes={"Vendor.Tool": -1978335212},
        )
        text = "\n".join(result["lines"])
        self.assertIn("winget exited 0x8A150014", text)
        self.assertIn(
            "uses a different install technology, so check: winget show --id Vendor.Tool", text
        )

    def test_the_last_helper_outcome_is_reported_with_the_settings_it_found(self) -> None:
        outcome = {
            "started": "2026-01-02T03:04:05",
            "finished": "2026-01-02T03:09:05",
            "outcome": "moved",
            "detail": "PowerShell moved from the MSI to the MSIX build 7.7.1",
            "settings": ["C:\\Users\\someone\\settings.json"],
        }
        text = "\n".join(drive("Show-HelperOutcome", helper_outcome=outcome)["lines"])
        self.assertIn("Last PowerShell helper run, started 2026-01-02T03:04:05", text)
        self.assertIn("moved: PowerShell moved from the MSI to the MSIX build 7.7.1", text)
        self.assertIn("C:\\Users\\someone\\settings.json", text)

    def test_a_helper_that_never_finished_is_reported_as_unfinished(self) -> None:
        outcome: dict[str, Any] = {
            "started": "2026-01-02T03:04:05",
            "finished": None,
            "outcome": "running",
            "detail": "",
            "settings": [],
        }
        text = "\n".join(drive("Show-HelperOutcome", helper_outcome=outcome)["lines"])
        self.assertIn("It did not finish", text)

    def test_no_helper_log_prints_nothing(self) -> None:
        self.assertEqual(drive("Show-HelperOutcome")["lines"], [])


def zip_text(files: dict[str, str]) -> str:
    """A zip of the named text files, as the base64 the harness writes into a download."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def text64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


@unittest.skipUnless(shutil.which("pwsh"), "needs pwsh to drive upgrade-host.ps1's own functions")
class TestPackageModified(unittest.TestCase):
    """Comparing a portable package's install folder with a fresh download of the same version."""

    def check(
        self,
        installed: dict[str, str],
        files: dict[str, str] | None = None,
        **options: Any,
    ) -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory, "package")
            for name, text in installed.items():
                target = folder / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
            folder.mkdir(parents=True, exist_ok=True)
            return drive(
                "check",
                real=["Test-PackageModified", "Format-ExitCode"],
                folder_path=str(folder),
                download_files=files if files is not None else {},
                **options,
            )

    def zipped(self, files: dict[str, str]) -> dict[str, str]:
        return {"Vendor.One_1.0_zip_en-US.zip": zip_text(files), "Vendor.One_1.0.yaml": text64("x")}

    def test_identical_files_are_clean_and_a_user_added_file_does_not_count(self) -> None:
        packaged = {"tool.exe": "program", "data/a.dat": "data"}
        result = self.check(
            {**packaged, "settings.ini": "mine", "plugins/extra.dll": "mine"},
            self.zipped({"tool.exe": "program", "data/a.dat": "data"}),
        )
        self.assertEqual(result["found"]["State"], "clean")

    def test_a_changed_file_is_modified_and_named_by_its_relative_path(self) -> None:
        result = self.check(
            {"tool.exe": "program", "data/a.dat": "edited"},
            self.zipped({"tool.exe": "program", "data/a.dat": "data"}),
        )
        self.assertEqual(result["found"]["State"], "modified")
        self.assertEqual(result["found"]["Files"], [os.sep.join(["data", "a.dat"])])

    def test_a_changed_hidden_file_is_modified(self) -> None:
        result = self.check(
            {"tool.exe": "program", ".hidden.cfg": "edited"},
            self.zipped({"tool.exe": "program", ".hidden.cfg": "packaged"}),
        )
        self.assertEqual(result["found"]["State"], "modified")
        self.assertEqual(result["found"]["Files"], [".hidden.cfg"])

    def test_a_failed_download_is_unknown_and_the_temp_directory_is_removed(self) -> None:
        result = self.check({"tool.exe": "program"}, download_code=1)
        self.assertEqual(result["found"]["State"], "unknown")
        self.assertIn("winget download exited", result["found"]["Reason"])
        self.assertEqual(len(result["downloads"]), 1)
        self.assertIn(
            "--version 1.0 --source winget --scope user --skip-dependencies --download-directory",
            result["downloads"][0],
        )
        self.assertIn("--disable-interactivity --accept-source-agreements", result["downloads"][0])
        self.assertTrue(result["removed"])
        self.assertFalse(Path(result["removed"][0]).exists())

    def test_a_package_sharing_no_file_with_the_folder_is_unknown(self) -> None:
        result = self.check({"other.exe": "x"}, self.zipped({"tool.exe": "program"}))
        self.assertEqual(result["found"]["State"], "unknown")
        self.assertIn("nothing could be compared", result["found"]["Reason"])

    def test_an_unreadable_zip_is_unknown_and_the_temp_directory_is_removed(self) -> None:
        result = self.check({"tool.exe": "x"}, {"Vendor.One_1.0.zip": text64("not a zip")})
        self.assertEqual(result["found"]["State"], "unknown")
        self.assertIn("comparison failed", result["found"]["Reason"])
        self.assertFalse(Path(result["removed"][0]).exists())

    def test_a_single_program_is_not_comparable_and_so_is_unknown(self) -> None:
        result = self.check(
            {"tool.exe": "program"}, {"Vendor.One_1.0_portable.exe": text64("program")}
        )
        self.assertEqual(result["found"]["State"], "unknown")
        self.assertIn("rather than a zip", result["found"]["Reason"])

    def test_an_installer_that_cannot_be_compared_is_unknown(self) -> None:
        result = self.check({"tool.exe": "x"}, {"Vendor.One_1.0.msi": text64("x")})
        self.assertEqual(result["found"]["State"], "unknown")


HELPER_HARNESS = r"""
param([string]$Helper, [string]$Cases)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$case = Get-Content -Raw -LiteralPath $Cases | ConvertFrom-Json
. $Helper -NoPause -Moving $case.moving -Owner $case.owner
$CALLS = New-Object System.Collections.ArrayList
$LOGGED = $null
$PROBES = New-Object System.Collections.ArrayList
function Invoke-Winget {
    param([string[]]$Arguments)
    [void]$script:CALLS.Add(($Arguments -join ' '))
    $script:LOGGED = (Get-Content -Raw -LiteralPath $script:case.logPath | ConvertFrom-Json).moving
    if ($script:case.wingetThrows) { throw 'winget could not start' }
    $property = $script:case.codes.PSObject.Properties[$Arguments[0]]
    if ($property) { return [int]$property.Value }
    return 0
}
if ($case.appxSequence) {
    $APPX_READS = 0
    function Get-AppxPackage {
        param($Name, $ErrorAction)
        $sequence = @($script:case.appxSequence)
        $entry = $sequence[[Math]::Min($script:APPX_READS, $sequence.Count - 1)]
        $script:APPX_READS++
        if ($null -ne $entry) { [pscustomobject]@{ Version = [string]$entry } }
    }
} else {
function Get-MsixPackage {
    if ($script:case.packageThrows -and $script:CALLS.Count -gt 0) { throw 'the package list could not be read' }
    if ($script:case.noPackage) { return $null }
    if ($script:case.preinstalled -or @($script:CALLS | Where-Object { $_ -like 'install *' }).Count -gt 0) { return [pscustomobject]@{ Version = [string]$(if ($script:case.packageVersionAfter -and @($script:CALLS | Where-Object { $_ -like 'install *' }).Count -gt 0) { $script:case.packageVersionAfter } else { $script:case.packageVersion }) } }
    return $null
}
}
$PROBED = 0
if (-not $case.aliasDirectory) { function Get-MsixPowerShellVersion { $script:PROBED++; if ($script:PROBED -gt 1 -and $script:case.msixVersionLater -ne $null) { return [string]$script:case.msixVersionLater } return [string]$script:case.msixVersion } } else { $env:LOCALAPPDATA = $case.aliasDirectory }
function Invoke-MsiUninstall {
    param([string]$ProductCode)
    [void]$script:CALLS.Add('uninstall ' + ((Get-MsiUninstallArgument -ProductCode $ProductCode) -join ' '))
    $property = $script:case.codes.PSObject.Properties['uninstall']
    if ($property) { return [int]$property.Value }
    return 0
}
function Test-MsiRegistered {
    param([string]$ProductCode)
    if ($null -ne $script:case.msiRemains) { return [bool]$script:case.msiRemains }
    $property = $script:case.codes.PSObject.Properties['uninstall']
    return ($property -and @(0, 3010) -notcontains [int]$property.Value)
}
$STOPPED = New-Object System.Collections.ArrayList
$READS = 0
$DETAILS = 0
if ($case.cimParent) {
    function Get-CimInstance {
        param($ClassName, $Filter, $ErrorAction)
        if ($Filter -eq 'ProcessId = 41') { return [pscustomobject]@{ CreationDate = [datetime]'2026-01-01T10:00:00'; CommandLine = 'pwsh -NoLogo'; ParentProcessId = 40; Name = 'pwsh.exe' } }
        if ($script:case.cimParent -eq 'older') { return [pscustomobject]@{ CreationDate = [datetime]'2026-01-01T09:00:00'; Name = 'herdr.exe' } }
        if ($script:case.cimParent -eq 'newer') { return [pscustomobject]@{ CreationDate = [datetime]'2026-01-01T11:00:00'; Name = 'notepad.exe' } }
    }
} elseif (-not $case.realDetail) {
    function Get-ProcessDetail {
        param([int]$Id)
        $script:DETAILS++
        $started = if (@($script:case.startUnreadable) -contains $Id) { $null } elseif (($script:case.restartAfter -and $script:READS -gt $script:case.restartAfter) -or ($script:case.restartOnDetail -and $script:DETAILS -ge $script:case.restartOnDetail)) { [datetime]'2026-01-01T10:05:00' } else { [datetime]'2026-01-01T10:00:00' }
        [pscustomobject]@{ Started = $started; Parent = [string]$script:case.parent; Command = [string]$script:case.command }
    }
}
function Test-HelperInteractive { return [bool]$script:case.interactive }
$KEYS = 0
function Read-StopRequest { $script:KEYS++; return ([bool]$script:case.stopKey -and $script:KEYS -eq $(if ($script:case.stopKeyOn) { $script:case.stopKeyOn } else { 2 })) }
function Stop-Process {
    param([int]$Id, [switch]$Force, $ErrorAction)
    if ($script:case.stopFails) { throw 'Access is denied' }
    [void]$script:STOPPED.Add($Id)
}
if ($case.unreadablePath) {
    function Get-Process { param($Name, $ErrorAction) [pscustomobject]@{ Id = 7; Path = $null } }
} else {
    function Get-PwshProcess {
        param([string]$Scope)
        [void]$script:PROBES.Add($Scope)
        $script:READS++
        if ($script:case.stuckReads -and $script:READS -gt $script:case.stuckReads) { return }
        if (@($script:case.stuck) -notcontains $Scope) { return }
        if ($script:case.realDetail) { return [pscustomobject]@{ Id = $PID } }
        if ($script:STOPPED -notcontains 41) { [pscustomobject]@{ Id = 41 } }
        if ($script:case.newcomerAfter -and $script:READS -gt $script:case.newcomerAfter -and $script:STOPPED -notcontains 42) { [pscustomobject]@{ Id = 42 } }
    }
}
$SLEEPS = 0
function Start-Sleep { param($Seconds) $script:SLEEPS++ }
if ($case.settingsDirectory) { $env:LOCALAPPDATA = $case.settingsDirectory; $env:APPDATA = $case.settingsDirectory } else { function Find-StaleSetting { @($script:case.stale) } }
$script:Mode = $case.mode
$script:LogPath = $case.logPath
$script:ProductCode = $case.productCode
$script:WaitSeconds = $case.waitSeconds
$script:TargetVersion = $case.targetVersion
Invoke-HelperMain
$state = Get-Content -Raw -LiteralPath $case.logPath | ConvertFrom-Json
Write-Host '===RESULT==='
[ordered]@{ calls = @($CALLS); probes = @($PROBES); sleeps = $SLEEPS; stopped = @($STOPPED); logged = $LOGGED; state = $state } | ConvertTo-Json -Depth 6
"""


def run_helper(shell: str, mode: str, **options: Any) -> dict[str, Any]:
    """Load the helper text out of upgrade-host.ps1 and run one mode of it against stubs."""
    case = {
        "mode": mode,
        "productCode": options.get("product_code", MSI_CODE),
        "codes": options.get("codes", {}),
        "moving": options.get("moving", MSI_CODE if mode == "FinishMsiMove" else ""),
        "owner": MOVE_OWNER,
        "wingetThrows": options.get("winget_throws", False),
        "noPackage": options.get("no_package", False),
        "packageThrows": options.get("package_throws", False),
        "msixVersion": options.get("msix_version", "7.7.1"),
        "msixVersionLater": options.get("msix_version_later"),
        "stuck": options.get("stuck", []),
        "stale": options.get("stale", []),
        "preinstalled": options.get("preinstalled", False),
        "packageVersion": options.get("package_version", "7.7.1.0"),
        "packageVersionAfter": options.get("package_version_after", ""),
        "targetVersion": options.get("target_version", "7.7.1.0"),
        "unreadablePath": options.get("unreadable_path", False),
        "appxSequence": options.get("appx_sequence"),
        "aliasDirectory": "",
        "settingsDirectory": "",
        "msiRemains": options.get("msi_remains"),
        "waitSeconds": options.get("wait_seconds", 0),
        "stuckReads": options.get("stuck_reads", 0),
        "interactive": options.get("interactive", False),
        "stopKey": options.get("stop_key", False),
        "stopFails": options.get("stop_fails", False),
        "newcomerAfter": options.get("newcomer_after", 0),
        "realDetail": options.get("real_detail", False),
        "cimParent": options.get("cim_parent", ""),
        "restartAfter": options.get("restart_after", 0),
        "restartOnDetail": options.get("restart_on_detail", 0),
        "startUnreadable": options.get("start_unreadable", []),
        "stopKeyOn": options.get("stop_key_on", 0),
        "parent": options.get("parent", "herdr (pid 40)"),
        "command": options.get("command", "pwsh -NoLogo"),
    }
    with tempfile.TemporaryDirectory() as directory:
        case["logPath"] = str(Path(directory, "logs", "powershell-helper.json"))
        if options.get("setting"):
            profile = Path(directory, "profile")
            setting = Path(profile, "Code", "User", "settings.json")
            setting.parent.mkdir(parents=True)
            setting.write_text(
                '{"path": "C:\\\\Program Files\\\\PowerShell\\\\7"}', encoding="utf-8"
            )
            if options["setting"] == "unreadable":
                setting.chmod(0)
            case["settingsDirectory"] = str(profile)
        if options.get("real_probe"):
            alias = Path(directory, "alias", "Microsoft", "WindowsApps")
            alias.mkdir(parents=True)
            shutil.copy(options["real_probe"], alias / "pwsh.exe")
            case["aliasDirectory"] = str(Path(directory, "alias"))
        extract = Path(directory, "extract.ps1")
        extract.write_text(
            "param([string]$Script, [string]$Out)\n"
            "$ast = [System.Management.Automation.Language.Parser]::ParseFile($Script, [ref]$null, [ref]$null)\n"
            "$f = $ast.Find({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Get-HelperScriptText' }, $true)\n"
            ". ([scriptblock]::Create($f.Extent.Text))\n"
            "Get-HelperScriptText | Set-Content -LiteralPath $Out -Encoding Ascii\n",
            encoding="utf-8",
        )
        helper = Path(directory, "helper.ps1")
        subprocess.run(
            [
                "pwsh",
                "-NoProfile",
                "-File",
                str(extract),
                "-Script",
                str(UPGRADER),
                "-Out",
                str(helper),
            ],
            check=True,
            capture_output=True,
            timeout=120,
        )
        harness = Path(directory, "harness.ps1")
        harness.write_text(HELPER_HARNESS, encoding="utf-8")
        data = Path(directory, "case.json")
        data.write_text(json.dumps(case), encoding="utf-8")
        result = subprocess.run(
            [
                shell,
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(harness),
                "-Helper",
                str(helper),
                "-Cases",
                str(data),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=120,
        )
    if result.returncode != 0:
        raise AssertionError(failure_message("helper harness", shell, result))
    shown, _, data_text = result.stdout.partition("===RESULT===")
    output: dict[str, Any] = json.loads(data_text)
    output["shown"] = shown
    return output


@unittest.skipUnless(shutil.which("pwsh"), "needs pwsh to run the helper against stubs")
class TestPowerShellHelper(unittest.TestCase):
    """What the helper runs, in what order, and what it leaves in place when a step fails."""

    def verbs(self, result: dict[str, Any]) -> list[str]:
        return [call.split()[0] for call in result["calls"]]

    @unittest.skipIf(
        os.name == "nt" or RUNNING_AS_ROOT, "needs a file mode that denies this user a read"
    )
    def test_an_unreadable_settings_file_leaves_a_finished_move_reported_as_moved(self) -> None:
        result = run_helper("pwsh", "MsiToMsix", setting="unreadable")
        self.assertEqual(result["state"]["outcome"], "moved", result["state"])
        settings = result["state"]["settings"]
        self.assertEqual(len(settings), 1, settings)
        self.assertTrue(
            settings[0].endswith("settings.json (could not be read, so it was not checked)"),
            settings,
        )

    def test_a_settings_file_naming_the_msi_is_listed_after_a_move(self) -> None:
        result = run_helper("pwsh", "MsiToMsix", setting="readable")
        self.assertEqual(result["state"]["outcome"], "moved", result["state"])
        settings = result["state"]["settings"]
        self.assertEqual(len(settings), 1, settings)
        self.assertTrue(settings[0].endswith("settings.json"), settings)

    def test_an_msi_host_installs_the_msix_first_and_removes_the_msi_last(self) -> None:
        result = run_helper("pwsh", "MsiToMsix")
        self.assertEqual(self.verbs(result), ["install", "uninstall"])
        self.assertGreater(result["state"]["pid"], 0)
        self.assertIn("--id Microsoft.PowerShell --exact --source winget", result["calls"][0])
        self.assertEqual(
            result["calls"][1],
            f"uninstall /x {MSI_CODE} /passive /norestart MSIRESTARTMANAGERCONTROL=Disable",
        )
        self.assertEqual(result["state"]["outcome"], "moved")
        self.assertEqual(result["state"]["version"], "7.7.1")
        self.assertTrue(result["state"]["finished"])
        self.assertEqual(result["probes"], ["msi"])

    def test_the_msix_install_is_forced_so_the_installed_msi_is_not_seen(self) -> None:
        result = run_helper("pwsh", "MsiToMsix")
        self.assertIn("--force", result["calls"][0])

    def test_the_helper_leaves_an_msi_beside_an_unrecorded_msix_alone(self) -> None:
        for mode in ("MsiToMsix", "FinishMsiMove"):
            for version in ("7.4.0.0", "7.7.1.0"):
                for moving in ("", OTHER_CODE):
                    with self.subTest(mode=mode, version=version, moving=moving):
                        result = run_helper(
                            "pwsh", mode, preinstalled=True, package_version=version, moving=moving
                        )
                        self.assertEqual(result["calls"], [])
                        self.assertEqual(result["state"]["outcome"], "skipped")

    def test_the_record_names_the_msi_from_before_the_install_until_it_is_gone(self) -> None:
        cases: dict[str, tuple[dict[str, Any], str]] = {
            "moved": ({}, ""),
            "the MSI stayed in use": ({"stuck": ["msi"]}, MSI_CODE),
            "msiexec failed": ({"codes": {"uninstall": 1603}}, MSI_CODE),
            "winget failed": ({"codes": {"install": 1}, "no_package": True}, ""),
            "winget failed over an earlier record": (
                {"codes": {"install": 1}, "no_package": True, "moving": OTHER_CODE},
                OTHER_CODE,
            ),
            "winget failed after the MSIX registered": ({"codes": {"install": 1}}, MSI_CODE),
            "winget failed and another version is registered": (
                {"codes": {"install": 1}, "package_version": "7.7.0.0"},
                "",
            ),
            "winget failed and the package list cannot be read": (
                {"codes": {"install": 1}, "package_throws": True},
                "",
            ),
            "winget did not start": ({"winget_throws": True}, ""),
        }
        for label, (options, left) in cases.items():
            with self.subTest(label=label):
                result = run_helper("pwsh", "MsiToMsix", **options)
                self.assertEqual(result["logged"], MSI_CODE)
                self.assertEqual(result["state"]["moving"], left)
                self.assertEqual(result["state"]["owner"], MOVE_OWNER)

    def test_an_msix_upgrade_keeps_the_record_it_was_given(self) -> None:
        result = run_helper("pwsh", "MsixToMsix", moving=MSI_CODE)
        self.assertEqual(result["state"]["moving"], MSI_CODE)

    def test_an_msix_that_is_already_installed_skips_the_install_and_removes_the_msi(self) -> None:
        result = run_helper("pwsh", "MsiToMsix", preinstalled=True, moving=MSI_CODE)
        self.assertEqual(self.verbs(result), ["uninstall"])
        self.assertEqual(result["state"]["outcome"], "moved")

    def test_an_older_msix_left_in_place_by_the_install_keeps_the_msi(self) -> None:
        result = run_helper(
            "pwsh", "MsiToMsix", preinstalled=True, package_version="7.4.0.0", moving=MSI_CODE
        )
        self.assertEqual(self.verbs(result), ["install"])
        self.assertEqual(result["state"]["outcome"], "failed")
        self.assertIn("still older", result["state"]["detail"])
        self.assertEqual(result["probes"], ["msix"])

    def test_an_older_msix_replaced_by_the_install_lets_the_msi_go(self) -> None:
        result = run_helper(
            "pwsh",
            "MsiToMsix",
            preinstalled=True,
            package_version="7.4.0.0",
            package_version_after="7.7.1.0",
            moving=MSI_CODE,
        )
        self.assertEqual(self.verbs(result), ["install", "uninstall"])
        self.assertEqual(result["state"]["outcome"], "moved")
        self.assertEqual(result["probes"], ["msix", "msi"])

    def test_a_registration_that_lags_the_install_is_waited_for(self) -> None:
        result = run_helper("pwsh", "MsiToMsix", appx_sequence=[None, "", "7.7.1.0"])
        self.assertEqual(self.verbs(result), ["install", "uninstall"])
        self.assertEqual(result["state"]["outcome"], "moved")
        self.assertEqual(result["sleeps"], 1)

    def test_a_wait_that_runs_out_records_the_version_it_observed(self) -> None:
        cases = {
            "not-a-version": ("could not be read as a version", "older"),
            "7.6.1.0": ("is still older than", "could not be read"),
        }
        for observed, (present, absent) in cases.items():
            with self.subTest(observed=observed):
                result = run_helper("pwsh", "MsiToMsix", appx_sequence=[None, observed])
                self.assertEqual(self.verbs(result), ["install"])
                self.assertEqual(result["state"]["outcome"], "failed")
                self.assertIn(observed, result["state"]["detail"])
                self.assertIn(present, result["state"]["detail"])
                self.assertNotIn(absent, result["state"]["detail"])
                self.assertEqual(result["sleeps"], 30)

    def test_an_msix_upgrade_waits_for_the_registration_before_it_probes(self) -> None:
        result = run_helper("pwsh", "MsixToMsix", appx_sequence=["7.6.1.0", "7.7.1.0"])
        self.assertEqual(result["state"]["outcome"], "upgraded")
        self.assertEqual(result["sleeps"], 1)

    def test_the_finish_mode_never_installs_and_removes_the_msi(self) -> None:
        result = run_helper("pwsh", "FinishMsiMove", preinstalled=True)
        self.assertEqual(self.verbs(result), ["uninstall"])
        self.assertEqual(result["state"]["outcome"], "moved")
        self.assertEqual(result["probes"], ["msi"])

    def test_the_finish_mode_with_no_current_msix_installs_nothing(self) -> None:
        for options in ({"no_package": True}, {"preinstalled": True, "package_version": "7.4.0.0"}):
            with self.subTest(options=options):
                result = run_helper("pwsh", "FinishMsiMove", **options)
                self.assertEqual(result["calls"], [])
                self.assertEqual(result["state"]["outcome"], "failed")

    def test_the_finish_mode_keeps_the_msi_while_its_processes_run(self) -> None:
        result = run_helper("pwsh", "FinishMsiMove", preinstalled=True, stuck=["msi"])
        self.assertEqual(result["calls"], [])
        self.assertEqual(result["state"]["outcome"], "partial")

    def test_an_older_msix_in_use_is_not_installed_over(self) -> None:
        result = run_helper(
            "pwsh",
            "MsiToMsix",
            preinstalled=True,
            package_version="7.4.0.0",
            stuck=["msix"],
            moving=MSI_CODE,
        )
        self.assertEqual(result["calls"], [])
        self.assertEqual(result["state"]["outcome"], "failed")

    def test_a_pwsh_whose_path_cannot_be_read_is_waited_for(self) -> None:
        for mode, verbs in (("MsiToMsix", ["install"]), ("MsixToMsix", [])):
            with self.subTest(mode=mode):
                result = run_helper("pwsh", mode, unreadable_path=True)
                self.assertEqual(self.verbs(result), verbs)
                self.assertNotIn(result["state"]["outcome"], ("moved", "upgraded"))

    def test_a_failed_msix_install_leaves_the_msi_alone(self) -> None:
        result = run_helper("pwsh", "MsiToMsix", codes={"install": -1978335212})
        self.assertEqual(self.verbs(result), ["install"])
        self.assertEqual(result["state"]["outcome"], "failed")
        self.assertIn("0x8A150014", result["state"]["detail"])
        self.assertEqual(result["probes"], [])

    def test_an_msix_that_does_not_start_leaves_the_msi_alone(self) -> None:
        result = run_helper("pwsh", "MsiToMsix", msix_version="")
        self.assertEqual(self.verbs(result), ["install"])
        self.assertEqual(result["state"]["outcome"], "failed")
        self.assertIn("did not start", result["state"]["detail"])

    def test_an_install_that_registered_no_package_leaves_the_msi_alone(self) -> None:
        result = run_helper("pwsh", "MsiToMsix", no_package=True)
        self.assertEqual(self.verbs(result), ["install"])
        self.assertEqual(result["state"]["outcome"], "failed")

    def test_msi_processes_still_running_keep_the_msi(self) -> None:
        result = run_helper("pwsh", "MsiToMsix", stuck=["msi"])
        self.assertEqual(self.verbs(result), ["install"])
        self.assertEqual(result["state"]["outcome"], "partial")
        self.assertIn("still running", result["state"]["detail"])

    def test_a_failed_msi_removal_is_reported_and_the_msix_stays(self) -> None:
        result = run_helper(
            "pwsh", "MsiToMsix", codes={"uninstall": 1603}, stale=["C:\\x\\settings.json"]
        )
        self.assertEqual(self.verbs(result), ["install", "uninstall"])
        self.assertEqual(result["state"]["outcome"], "partial")
        self.assertIn("the MSI is still installed", result["state"]["detail"])
        self.assertEqual(result["state"]["settings"], [])

    def test_the_outcome_follows_whether_the_msi_is_still_registered(self) -> None:
        cases = {
            "exit 0 but still registered": ({"uninstall": 0}, True, "partial", "exited 0 but"),
            "declined prompt": ({"uninstall": 1602}, None, "partial", "prompt was declined"),
            "another install": ({"uninstall": 1618}, None, "partial", "another installation"),
            "other code": ({"uninstall": 1603}, None, "partial", "msiexec exited 1603"),
            "restart needed": ({"uninstall": 3010}, None, "moved", "asks for a restart"),
            "code but gone": ({"uninstall": 1605}, False, "moved", "moved from the MSI"),
        }
        for label, (codes, remains, outcome, text) in cases.items():
            with self.subTest(label=label):
                result = run_helper(
                    "pwsh", "FinishMsiMove", preinstalled=True, codes=codes, msi_remains=remains
                )
                self.assertEqual(result["state"]["outcome"], outcome, result["state"])
                self.assertIn(text, result["state"]["detail"])

    def test_a_wait_lists_each_blocking_process_and_its_parent(self) -> None:
        result = run_helper(
            "pwsh",
            "FinishMsiMove",
            preinstalled=True,
            stuck=["msi"],
            stuck_reads=3,
            wait_seconds=60,
        )
        self.assertEqual(result["state"]["outcome"], "moved", result["state"])
        self.assertIn("pwsh 41, started 10:00:00, by herdr (pid 40): pwsh -NoLogo", result["shown"])
        self.assertEqual(result["shown"].count("Waiting for these PowerShell 7 processes"), 1)
        self.assertNotIn("Press Y", result["shown"])
        self.assertEqual(result["stopped"], [])

    def test_a_wait_that_runs_out_names_the_blockers_in_the_outcome(self) -> None:
        result = run_helper("pwsh", "FinishMsiMove", preinstalled=True, stuck=["msi"])
        self.assertEqual(result["state"]["outcome"], "partial")
        self.assertIn("still running after 0 seconds: pwsh 41", result["state"]["detail"])
        self.assertIn("by herdr (pid 40)", result["state"]["detail"])

    def test_pressing_y_stops_the_listed_processes_and_the_move_finishes(self) -> None:
        result = run_helper(
            "pwsh",
            "FinishMsiMove",
            preinstalled=True,
            stuck=["msi"],
            wait_seconds=60,
            interactive=True,
            stop_key=True,
        )
        self.assertIn("Press Y to stop the processes listed above now", result["shown"])
        self.assertEqual(result["stopped"], [41])
        self.assertIn("Stopped pwsh 41 at the operator's request", result["state"]["steps"])
        self.assertEqual(result["state"]["outcome"], "moved", result["state"])

    def test_a_process_id_reused_before_y_is_not_stopped(self) -> None:
        result = run_helper(
            "pwsh",
            "FinishMsiMove",
            preinstalled=True,
            stuck=["msi"],
            stuck_reads=4,
            wait_seconds=60,
            interactive=True,
            stop_key=True,
            restart_on_detail=3,
        )
        self.assertEqual(result["stopped"], [])
        self.assertIn("pwsh 41 is no longer the process listed", result["shown"])

    def test_no_y_is_offered_where_no_start_time_could_be_read(self) -> None:
        result = run_helper(
            "pwsh",
            "FinishMsiMove",
            preinstalled=True,
            stuck=["msi"],
            stuck_reads=4,
            wait_seconds=60,
            interactive=True,
            stop_key=True,
            start_unreadable=[41],
        )
        self.assertEqual(result["stopped"], [])
        self.assertNotIn("Press Y", result["shown"])
        self.assertNotIn("could not be confirmed", result["shown"])
        self.assertIn("Close them, and the helper waits until", result["shown"])

    def test_y_stops_only_a_process_whose_start_time_was_read(self) -> None:
        result = run_helper(
            "pwsh",
            "FinishMsiMove",
            preinstalled=True,
            stuck=["msi"],
            stuck_reads=6,
            newcomer_after=1,
            wait_seconds=60,
            interactive=True,
            stop_key=True,
            stop_key_on=3,
            start_unreadable=[42],
        )
        self.assertEqual(result["stopped"], [41])
        self.assertIn("listed above that show a start time", result["shown"])
        self.assertIn("pwsh 42 could not be confirmed as the process listed", result["shown"])

    def test_no_key_stops_nothing(self) -> None:
        result = run_helper(
            "pwsh",
            "FinishMsiMove",
            preinstalled=True,
            stuck=["msi"],
            stuck_reads=3,
            wait_seconds=60,
            interactive=True,
        )
        self.assertIn("Press Y", result["shown"])
        self.assertEqual(result["stopped"], [])
        self.assertEqual(result["state"]["outcome"], "moved", result["state"])

    def test_a_y_pressed_before_the_list_changed_is_dropped(self) -> None:
        result = run_helper(
            "pwsh",
            "FinishMsiMove",
            preinstalled=True,
            stuck=["msi"],
            stuck_reads=4,
            newcomer_after=1,
            wait_seconds=60,
            interactive=True,
            stop_key=True,
        )
        self.assertEqual(result["stopped"], [])
        self.assertEqual(result["shown"].count("Waiting for these PowerShell 7 processes"), 2)
        self.assertIn("pwsh 42,", result["shown"])

    def test_a_reused_id_shows_the_list_again_and_drops_a_pending_y(self) -> None:
        result = run_helper(
            "pwsh",
            "FinishMsiMove",
            preinstalled=True,
            stuck=["msi"],
            stuck_reads=4,
            restart_after=1,
            wait_seconds=60,
            interactive=True,
            stop_key=True,
        )
        self.assertEqual(result["stopped"], [])
        self.assertEqual(result["shown"].count("Waiting for these PowerShell 7 processes"), 2)
        self.assertIn("pwsh 41, started 10:05:00", result["shown"])

    def test_a_parent_is_named_only_where_it_started_before_the_process(self) -> None:
        cases = {
            "older": "by herdr (pid 40): pwsh -NoLogo",
            "newer": "by pid 40, which has exited: pwsh -NoLogo",
            "none": "by pid 40, which has exited: pwsh -NoLogo",
        }
        for parent, text in cases.items():
            with self.subTest(parent=parent):
                result = run_helper(
                    "pwsh",
                    "FinishMsiMove",
                    preinstalled=True,
                    stuck=["msi"],
                    stuck_reads=1,
                    wait_seconds=60,
                    cim_parent=parent,
                )
                self.assertIn(f"pwsh 41, started 10:00:00, {text}", result["shown"])

    def test_a_stop_that_fails_is_reported_and_the_wait_goes_on(self) -> None:
        result = run_helper(
            "pwsh",
            "FinishMsiMove",
            preinstalled=True,
            stuck=["msi"],
            stuck_reads=4,
            wait_seconds=60,
            interactive=True,
            stop_key=True,
            stop_fails=True,
        )
        self.assertEqual(result["stopped"], [])
        self.assertIn("pwsh 41 could not be stopped: Access is denied", result["shown"])
        self.assertEqual(result["state"]["outcome"], "moved", result["state"])

    @unittest.skipUnless(
        os.name == "nt" and shutil.which("powershell.exe"), "needs the Windows process table"
    )
    def test_the_process_table_names_the_start_time_and_parent(self) -> None:
        for shell in ("pwsh", "powershell.exe"):
            with self.subTest(shell=shell):
                result = run_helper(
                    shell,
                    "FinishMsiMove",
                    preinstalled=True,
                    stuck=["msi"],
                    stuck_reads=1,
                    wait_seconds=60,
                    real_detail=True,
                )
                self.assertRegex(
                    result["shown"],
                    r"pwsh \d+, started \d\d:\d\d:\d\d, by python[\w.]* \(pid \d+\): ",
                )

    def test_an_unknown_product_code_installs_the_msix_and_keeps_the_msi(self) -> None:
        result = run_helper("pwsh", "MsiToMsix", product_code="")
        self.assertEqual(self.verbs(result), ["install"])
        self.assertEqual(result["state"]["outcome"], "partial")
        self.assertIn("product code was not found", result["state"]["detail"])

    def test_a_move_lists_the_settings_that_still_name_the_msi_path(self) -> None:
        stale = ["C:\\Users\\someone\\Code\\User\\settings.json"]
        result = run_helper("pwsh", "MsiToMsix", stale=stale)
        self.assertEqual(result["state"]["settings"], stale)

    def test_an_msix_host_waits_for_its_processes_then_upgrades(self) -> None:
        result = run_helper("pwsh", "MsixToMsix", preinstalled=True)
        self.assertEqual(
            result["calls"],
            [
                "upgrade --id Microsoft.PowerShell --exact --source winget --disable-interactivity --accept-source-agreements --accept-package-agreements --silent"
            ],
        )
        self.assertEqual(result["probes"], ["msix"])
        self.assertEqual(result["state"]["outcome"], "upgraded")

    def test_an_msix_upgrade_that_cannot_be_verified_is_not_reported_as_upgraded(self) -> None:
        cases = {
            "pwsh does not start": {"msix_version": ""},
            "package still older": {"package_version": "7.6.1.0"},
        }
        for label, options in cases.items():
            with self.subTest(label=label):
                result = run_helper("pwsh", "MsixToMsix", preinstalled=True, **options)
                self.assertEqual(result["state"]["outcome"], "partial")
                self.assertIn("unverified", result["state"]["detail"])

    def test_the_forced_install_is_pinned_to_the_offered_version(self) -> None:
        result = run_helper("pwsh", "MsiToMsix")
        self.assertIn("--version 7.7.1.0", result["calls"][0])

    def test_the_msi_stays_where_the_msix_stops_starting_before_the_uninstall(self) -> None:
        result = run_helper("pwsh", "MsiToMsix", msix_version_later="")
        self.assertNotIn("uninstall", self.verbs(result))
        self.assertEqual(result["state"]["outcome"], "partial")

    def test_the_msi_stays_where_the_last_probe_is_not_a_version_at_the_target(self) -> None:
        for later in ("7.x", "7.6.0", "7.7.0"):
            with self.subTest(later=later):
                result = run_helper("pwsh", "MsiToMsix", msix_version_later=later)
                self.assertNotIn("uninstall", self.verbs(result))
                self.assertEqual(result["state"]["outcome"], "partial")
        result = run_helper("pwsh", "MsiToMsix", msix_version_later="7.7.1")
        self.assertEqual(self.verbs(result), ["install", "uninstall"])
        self.assertEqual(result["state"]["outcome"], "moved")

    def test_a_failed_detached_upgrade_with_the_technology_code_carries_the_lookup_hint(
        self,
    ) -> None:
        result = run_helper("pwsh", "MsixToMsix", codes={"upgrade": -1978335212})
        self.assertIn("winget show --id", result["state"]["detail"])

    def test_an_msix_host_with_processes_still_running_changes_nothing(self) -> None:
        result = run_helper("pwsh", "MsixToMsix", stuck=["msix"])
        self.assertEqual(result["calls"], [])
        self.assertEqual(result["state"]["outcome"], "failed")

    def test_a_failed_msix_upgrade_is_reported_with_its_code(self) -> None:
        result = run_helper("pwsh", "MsixToMsix", codes={"upgrade": 1})
        self.assertEqual(result["state"]["outcome"], "failed")
        self.assertIn("0x00000001", result["state"]["detail"])

    def test_an_unknown_mode_changes_nothing(self) -> None:
        result = run_helper("pwsh", "Other")
        self.assertEqual(result["calls"], [])
        self.assertEqual(result["state"]["outcome"], "failed")

    @unittest.skipUnless(
        os.name == "nt" and shutil.which("powershell.exe"), "needs Windows PowerShell 5.1"
    )
    def test_the_version_probe_runs_a_native_executable_named_pwsh_under_windows_powershell(
        self,
    ) -> None:
        result = run_helper(
            "powershell.exe",
            "MsiToMsix",
            real_probe=shutil.which("powershell.exe"),
            target_version="",
        )
        self.assertEqual(result["state"]["outcome"], "moved")
        self.assertTrue(result["state"]["version"].startswith("5."))

    def test_the_helper_file_started_with_no_pause_ends_and_keeps_its_record(self) -> None:
        shells = ["pwsh", *(["powershell.exe"] if os.name == "nt" else [])]
        text = drive("helpertext", real=["Get-HelperScriptText"])["found"]
        for shell in shells:
            with self.subTest(shell=shell), tempfile.TemporaryDirectory() as directory:
                helper = Path(directory, "helper.ps1")
                helper.write_text(text, encoding="ascii")
                log = Path(directory, "logs", "powershell-helper.json")
                # A mode the helper does not know reaches its entry and its end, and runs nothing on the host.
                command = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(helper)]
                command += ["-Mode", "Other", "-LogPath", str(log), "-Moving", MSI_CODE]
                command += ["-Owner", MOVE_OWNER, "-NoPause"]
                ended = subprocess.run(
                    command,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    check=False,
                    timeout=120,
                )
                unless_crashed("helper file", shell, ended)
                self.assertEqual(ended.returncode, 0, ended.stderr)
                self.assertNotIn("Press Enter", ended.stdout)
                state: dict[str, Any] = json.loads(log.read_text(encoding="utf-8-sig"))
                self.assertEqual((state["moving"], state["owner"]), (MSI_CODE, MOVE_OWNER))
                self.assertFalse(helper.exists())

    @unittest.skipUnless(os.name == "nt", "needs a Windows account")
    def test_the_record_names_this_machine_and_a_user_sid(self) -> None:
        found = drive("owner", real=["Get-MoveOwner"])["found"]
        self.assertRegex(found, r"^[^/ ]+/S-1-[0-9-]+$")

    @unittest.skipUnless(
        os.name == "nt" and shutil.which("powershell.exe"), "needs Windows PowerShell 5.1"
    )
    def test_the_helper_loads_and_runs_under_windows_powershell(self) -> None:
        result = run_helper("powershell.exe", "MsiToMsix")
        self.assertEqual(self.verbs(result), ["install", "uninstall"])
        self.assertEqual(result["state"]["outcome"], "moved")


KILLED_CHILD = (
    "import os, signal, sys\n"
    "print('printed before', flush=True)\n"
    "print('warned before', file=sys.stderr, flush=True)\n"
    "os.kill(os.getpid(), signal.SIGKILL)\n"
)


@unittest.skipIf(sys.platform == "win32", "Windows does not end a process by a signal")
class TestHarnessCrashIsNamed(unittest.TestCase):
    """A harness whose shell dies by a signal is reported as a crash, never as a script failure."""

    def assert_named(self, run: Callable[[], object], harness: str) -> None:
        real_run = subprocess.run

        def killed(command: list[str], **options: Any) -> subprocess.CompletedProcess[Any]:
            if options.get("check"):
                return subprocess.CompletedProcess(command, 0)
            return real_run([sys.executable, "-c", KILLED_CHILD], **options)

        with (
            mock.patch.object(subprocess, "run", killed),
            self.assertRaises(AssertionError) as raised,
        ):
            run()
        message = str(raised.exception)
        self.assertIn(f"{harness} failed: pwsh crashed, killed by SIGKILL (-9)", message)
        self.assertIn("stdout before it died: printed before", message)
        self.assertIn("stderr before it died: warned before", message)

    def test_drive(self) -> None:
        self.assert_named(lambda: drive("status"), "harness")

    def test_the_helper_harness(self) -> None:
        self.assert_named(lambda: run_helper("pwsh", "MsiToMsix"), "helper harness")


class TestHarnessFailureIsNotACrash(unittest.TestCase):
    def test_an_exit_status_keeps_the_plain_message(self) -> None:
        result = subprocess.CompletedProcess(["pwsh"], 1, "printed", "it threw")
        self.assertEqual(failure_message("harness", "pwsh", result), "harness failed (1): it threw")
        self.assertIs(unless_crashed("harness", "pwsh", result), result)

    def test_a_signal_death_never_reaches_a_case_that_expects_a_refusal(self) -> None:
        result = subprocess.CompletedProcess(["pwsh"], -9, "", "")
        with self.assertRaisesRegex(AssertionError, "pwsh crashed"):
            unless_crashed("harness", "pwsh", result)


if __name__ == "__main__":
    unittest.main()
