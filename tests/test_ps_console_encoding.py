#!/usr/bin/env python3
"""Tests that every PowerShell entry point runs with its console in UTF-8.

Tools such as docker, claude, and codex write UTF-8 whatever the console's code page.
PowerShell decodes what it captures by that code page, so an OEM console garbles it.
The scripts share no file, so each carries its own copy of the switch, held identical here.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

import no_live_gh  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent
HOST_SETUP = ROOT / "host-setup"
AGENTS = HOST_SETUP / "windows" / "install-agents.ps1"
PWSH = shutil.which("pwsh")

# Launchers that hand the console straight to Python, which decodes nothing for them.
THIN_LAUNCHERS = {
    "host-setup/agent-safety/claude/install.ps1",
    "scripts/skills_install.ps1",
}

BLOCK = re.compile(
    r"^# --- Console encoding ---\n.*?(?=^function main \{)", re.MULTILINE | re.DOTALL
)
ENTRY = "\nInvoke-WithUtf8Console { main }\n"

LOAD = r"""
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Script, [ref]$tokens, [ref]$errors)
$wanted = @('Test-OutputToConsole', 'Invoke-WithUtf8Console', 'Invoke-Captured')
foreach ($definition in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $wanted -contains $node.Name }, $true)) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
"""

SWITCH_HARNESS = (
    "param([string]$Script)"
    + LOAD
    + r"""
$before = [Console]::OutputEncoding
$switchable = $true
try { [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); [Console]::OutputEncoding = $before } catch { $switchable = $false }
$results = [ordered]@{ switchable = $switchable; before = $before.WebName }
foreach ($console in @($true, $false)) {
    $script:CONSOLE = $console
    function Test-OutputToConsole { return $script:CONSOLE }
    $inside = Invoke-WithUtf8Console { [Console]::OutputEncoding.WebName }
    $after = [Console]::OutputEncoding.WebName
    $thrown = $false
    try { Invoke-WithUtf8Console { throw 'stop' } } catch { $thrown = $true }
    $results["console=$console"] = [ordered]@{
        inside = $inside
        after = $after
        thrown = $thrown
        after_throw = [Console]::OutputEncoding.WebName
    }
}
$results | ConvertTo-Json -Depth 4
"""
)

OEM_CONSOLE_HARNESS = (
    "param([string]$Script, [string]$Python, [string]$Emit, [string]$Installer, [string]$Shim, [string]$Accented, [string]$Out)"
    + LOAD
    + r"""
[Console]::OutputEncoding = [Text.Encoding]::GetEncoding(437)
$results = [ordered]@{ redirected = [Console]::IsOutputRedirected }
$results['bare'] = (Invoke-Captured -Command $Python -Arguments @($Emit)).Output
$results['captured'] = Invoke-WithUtf8Console { (Invoke-Captured -Command $Python -Arguments @($Emit)).Output }
$results['captured_error'] = Invoke-WithUtf8Console { (Invoke-Captured -Command $Python -Arguments @($Emit)).Error }
$results['piped'] = Invoke-WithUtf8Console { (& $Python $Emit 2>$null | Out-String).Trim() }
$pwsh = (Get-Process -Id $PID).Path
$fromInstaller = Invoke-WithUtf8Console { Invoke-Captured -Command $pwsh -Arguments @('-NoProfile', '-File', $Installer) }
$results['installer'] = $fromInstaller.Output.Trim()
$results['installer_code'] = $fromInstaller.ExitCode
$fromShim = Invoke-WithUtf8Console { Invoke-Captured -Command $Shim -Arguments @('two words') }
$results['shim'] = $fromShim.Output.Trim()
$results['shim_code'] = $fromShim.ExitCode
# Redirected output leaves the console unswitched, and a child's text still has to match the page it is decoded by.
$results['unswitched_installer'] = (Invoke-Captured -Command $pwsh -Arguments @('-NoProfile', '-File', $Accented)).Output.Trim()
$results['after'] = [Console]::OutputEncoding.CodePage
[IO.File]::WriteAllText($Out, ($results | ConvertTo-Json))
"""
)

TEXT = "done\u2026 \u2714 \U0001f389"


def scripts() -> list[Path]:
    """Every PowerShell script git tracks or would track, less the thin launchers."""
    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.ps1"],
        cwd=ROOT,
        capture_output=True,
        encoding="utf-8",
        check=True,
    ).stdout.splitlines()
    return [ROOT / name for name in listed if name not in THIN_LAUNCHERS]


def run_in_own_console(command: list[str]) -> subprocess.CompletedProcess[bytes]:
    """Runs a command in a hidden console that is neither captured nor the caller's."""
    if sys.platform != "win32":
        raise NotImplementedError("only Windows gives a process a console of its own")
    else:
        hidden = subprocess.STARTUPINFO()
        hidden.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        return subprocess.run(
            command,
            startupinfo=hidden,
            creationflags=subprocess.CREATE_NEW_CONSOLE,
            check=False,
            timeout=120,
        )


class TestEveryScriptSwitches(unittest.TestCase):
    def test_every_script_enters_through_the_same_switch(self) -> None:
        found = scripts()
        self.assertIn(AGENTS, found)
        blocks: dict[str, list[str]] = {}
        for path in found:
            name = path.relative_to(ROOT).as_posix()
            with self.subTest(script=name):
                text = path.read_text(encoding="utf-8")
                match = BLOCK.search(text)
                if match is None:
                    self.fail(f"{name} carries no console encoding block ahead of main")
                blocks.setdefault(match.group(), []).append(name)
                self.assertTrue(text.endswith(ENTRY), f"{name} does not end by entering the switch")
                self.assertNotRegex(text.replace(match.group(), ""), r"OutputEncoding\s*=")
        self.assertEqual(len(blocks), 1, f"the copies differ: {list(blocks.values())}")


@unittest.skipUnless(PWSH, "needs pwsh")
class TestSwitch(unittest.TestCase):
    def test_a_console_is_switched_and_restored_and_a_redirect_is_left_alone(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            harness = Path(directory, "harness.ps1")
            harness.write_text(SWITCH_HARNESS, encoding="utf-8")
            result = subprocess.run(
                [str(PWSH), "-NoProfile", "-NonInteractive", "-File", str(harness), str(AGENTS)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
                timeout=120,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        results: dict[str, Any] = json.loads(result.stdout)
        for name in ("console=True", "console=False"):
            self.assertEqual(results[name]["after"], results["before"])
            self.assertTrue(results[name]["thrown"])
            self.assertEqual(results[name]["after_throw"], results["before"])
        self.assertEqual(results["console=False"]["inside"], results["before"])
        if results["switchable"]:
            self.assertEqual(results["console=True"]["inside"], "utf-8")

    @unittest.skipUnless(sys.platform == "win32", "only Windows has a console code page")
    def test_utf8_output_survives_an_oem_console(self) -> None:
        """A tool's UTF-8 reads back intact in a real code page 437 console, on every capture path."""
        with tempfile.TemporaryDirectory() as directory:
            harness = Path(directory, "harness.ps1")
            harness.write_text(OEM_CONSOLE_HARNESS, encoding="utf-8")
            emit = Path(directory, "emit.py")
            emit.write_text(
                f"import sys\ndata = {TEXT.encode()!r}\n"
                "sys.stdout.buffer.write(data)\nsys.stderr.buffer.write(data)\n",
                encoding="utf-8",
            )
            # A script writing its own text, which follows the console it runs in, unlike the raw bytes above.
            installer = Path(directory, "vendor installer.ps1")
            installer.write_text(f"Write-Output '{TEXT}'\nexit 7\n", encoding="utf-8-sig")
            shim = Path(directory, "a shim.cmd")
            shim.write_text(f'@"{sys.executable}" "{emit}"\n@echo  %1\n@exit /b 9\n', "utf-8")
            accented = Path(directory, "accented.ps1")
            accented.write_text("Write-Output 'caf\u00e9'\n", encoding="utf-8-sig")
            out = Path(directory, "out.json")
            command = [str(PWSH), "-NoProfile", "-NonInteractive", "-File", str(harness)]
            command += [str(AGENTS), sys.executable, str(emit), str(installer), str(shim)]
            command += [str(accented), str(out)]
            result = run_in_own_console(command)
            self.assertEqual(result.returncode, 0)
            results: dict[str, Any] = json.loads(out.read_text(encoding="utf-8"))
        self.assertFalse(results["redirected"])
        self.assertEqual(results["bare"], TEXT.encode().decode("cp437"))
        for name in ("captured", "captured_error", "piped"):
            self.assertEqual(results[name], TEXT, name)
        self.assertEqual((results["installer"], results["installer_code"]), (TEXT, 7))
        self.assertEqual((results["shim"], results["shim_code"]), (f'{TEXT} "two words"', 9))
        self.assertEqual(results["unswitched_installer"], "caf\u00e9")
        self.assertEqual(results["after"], 437)


if __name__ == "__main__":
    unittest.main()
