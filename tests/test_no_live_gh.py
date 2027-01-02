#!/usr/bin/env python3
"""The suite never reaches the live `gh` or the account's PowerShell startup profile, per `no_live_gh`."""

from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import no_live_gh
from host_capability import bash_or_skip

TESTS = Path(__file__).resolve().parent
# A `PATH` or a bare directory written out with a system directory, which is where a real `gh` is.
SYSTEM_PATH = re.compile(
    r"""(?i:path\b).*[:="'{}]/(usr/)?(local/)?bin\b|["']/(usr/)?(local/)?bin["']"""
)
# Each is a string a case hands to a function or expects back from it, and no `gh` runs under them.
INERT_PATHS = {"test_bootstrap.py": 5, "test_install_agents.py": 1, "test_install_tools.py": 6}


def imports_the_guard(source: str) -> bool:
    """Whether a module imports the guard at its top level, so every way of loading it runs it."""
    return any(
        isinstance(node, ast.Import) and any(alias.name == "no_live_gh" for alias in node.names)
        for node in ast.parse(source).body
    )


class EveryModuleTests(unittest.TestCase):
    def test_every_test_module_imports_the_guard(self) -> None:
        modules = sorted(TESTS.rglob("test*.py"))
        self.assertGreater(len(modules), 90)
        bypassing = [m.name for m in modules if not imports_the_guard(m.read_text("utf-8"))]
        self.assertEqual([], bypassing, "add `import no_live_gh` to each")

    def test_an_import_inside_a_function_does_not_count(self) -> None:
        self.assertFalse(imports_the_guard("def late():\n    import no_live_gh\n"))

    def test_a_path_built_from_scratch_holds_the_stub(self) -> None:
        bare: dict[str, int] = {}
        for module in sorted(TESTS.rglob("*.py")):
            if module == Path(__file__).resolve():
                continue
            for line in module.read_text("utf-8").splitlines():
                if SYSTEM_PATH.search(line) and "no_live_gh.STUB_DIR" not in line:
                    bare[module.name] = bare.get(module.name, 0) + 1
        self.assertEqual(
            INERT_PATHS, bare, "put no_live_gh.STUB_DIR ahead of the system directories"
        )


def run_text(
    command: list[str], env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        capture_output=True,
        check=False,
        text=True,
        encoding="utf-8",
        timeout=180,
        env={**(os.environ if env is None else env), "PYTHONIOENCODING": "utf-8"},
    )


class RefusalTests(unittest.TestCase):
    def assert_refused(self, result: subprocess.CompletedProcess[str]) -> None:
        self.assertEqual(no_live_gh.EXIT_STATUS, result.returncode, result.stderr)
        self.assertIn("refused a live call: gh api repos/example/widget", result.stderr)

    def test_a_direct_call_is_refused_and_names_its_arguments(self) -> None:
        self.assert_refused(run_text(["gh", "api", "repos/example/widget"]))

    def test_a_script_started_as_a_subprocess_is_refused(self) -> None:
        script = (
            "import subprocess, sys;"
            "sys.exit(subprocess.run(['gh', 'api', 'repos/example/widget']).returncode)"
        )
        self.assert_refused(run_text([sys.executable, "-c", script]))

    def test_a_shell_is_refused(self) -> None:
        self.assert_refused(run_text([bash_or_skip(), "-c", "gh api repos/example/widget"]))

    def test_a_process_started_without_the_guard_installs_it(self) -> None:
        """One module run alone starts from the caller's own `PATH` and login."""
        env = {
            key: value
            for key, value in os.environ.items()
            if key not in (no_live_gh.MARKER, "GH_TOKEN", "GH_CONFIG_DIR")
        }
        env["PATH"] = os.pathsep.join(
            d for d in os.environ["PATH"].split(os.pathsep) if d != no_live_gh.STUB_DIR
        )
        script = (
            f"import sys; sys.path.insert(0, {str(TESTS)!r}); import no_live_gh, os, subprocess;"
            "print(os.environ['GH_TOKEN'], file=sys.stderr);"
            "sys.exit(subprocess.run(['gh', 'api', 'repos/example/widget']).returncode)"
        )
        result = run_text([sys.executable, "-c", script], env)
        self.assert_refused(result)
        self.assertIn(no_live_gh.TOKEN, result.stderr)

    def test_a_fake_put_ahead_on_path_wins_in_a_child_that_imports_the_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "gh"
            fake.write_text("", encoding="utf-8")
            fake.chmod(0o755)
            path = f"{tmp}{os.pathsep}{os.environ['PATH']}"
            script = (
                f"import sys; sys.path.insert(0, {str(TESTS)!r}); import no_live_gh, os;"
                "print(os.environ['PATH'])"
            )
            result = run_text([sys.executable, "-c", script], {**os.environ, "PATH": path})
        self.assertEqual(path, result.stdout.strip(), result.stderr)

    def test_the_login_is_withheld_from_a_real_gh(self) -> None:
        self.assertEqual(no_live_gh.TOKEN, os.environ["GH_TOKEN"])
        self.assertEqual(os.devnull, os.environ["GH_CONFIG_DIR"])
        found = shutil.which("gh")
        assert found is not None
        self.assertTrue(os.path.samefile(Path(found).parent, no_live_gh.STUB_DIR), found)


class PowerShellTests(unittest.TestCase):
    """Each case starts from a stand-in account, as one module run alone does from the real one."""

    def setUp(self) -> None:
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        isolation = (no_live_gh.CACHE_MARKER, "XDG_CACHE_HOME", "UV_CACHE_DIR")
        withheld = {name.upper() for name in (*isolation, no_live_gh.PROFILE_SETTING)}
        self.account = {k: v for k, v in os.environ.items() if k.upper() not in withheld}
        self.account.update(
            HOME=str(self.home),
            USERPROFILE=str(self.home),
            LOCALAPPDATA=str(self.home / "AppData" / "Local"),
        )

    def run_guarded(self, body: str, **env: str) -> list[str]:
        """The lines `body` prints in a new interpreter that imported the guard."""
        script = (
            f"import sys; sys.path.insert(0, {str(TESTS)!r}); import no_live_gh, os, subprocess\n"
        )
        result = run_text([sys.executable, "-c", script + body], {**self.account, **env})
        self.assertEqual(0, result.returncode, result.stderr)
        return result.stdout.splitlines()

    @unittest.skipUnless(shutil.which("pwsh"), "needs pwsh to write its startup profile")
    def test_a_pwsh_run_leaves_the_accounts_startup_profile_alone(self) -> None:
        """The bare run writes one, which shows the check can fail, and .NET rewrites an emptied one."""
        command = ["pwsh", "-NoProfile", "-NonInteractive", "-Command", "'started'"]
        printed = self.run_guarded(
            f"subprocess.run({command!r}, check=True)\n"
            "for _, _, names in os.walk(os.environ.get('XDG_CACHE_HOME', '')):\n"
            "    print(*(name for name in names if name.startswith('StartupProfileData')), end='')"
        )
        self.assertEqual(["started"], printed)
        self.assertEqual([], list(self.home.rglob("StartupProfileData-*")))
        self.assertFalse((self.home / ".cache").exists())

        bare = run_text(command, self.account)
        self.assertEqual(0, bare.returncode, bare.stderr)
        [profile] = self.home.rglob("StartupProfileData-*")
        profile.write_bytes(b"")
        setting = {no_live_gh.PROFILE_SETTING: os.environ[no_live_gh.PROFILE_SETTING]}
        kept = run_text(command, {**self.account, **setting})
        self.assertEqual(0, kept.returncode, kept.stderr)
        self.assertEqual(b"", profile.read_bytes())

    @unittest.skipIf(os.name == "nt", "the cache directory moves only off Windows")
    def test_a_child_reuses_the_cache_directory_and_the_run_removes_it(self) -> None:
        show = "print(os.environ['XDG_CACHE_HOME'], flush=True)"
        child = f"import sys; sys.path.insert(0, {str(TESTS)!r}); import no_live_gh, os; {show}"
        own, childs, kept = self.run_guarded(
            f"{show}\n"
            f"subprocess.run([sys.executable, '-c', {child!r}], check=True)\n"
            "print(os.path.isdir(os.environ['XDG_CACHE_HOME']))"
        )
        self.assertEqual((own, "True"), (childs, kept))
        self.assertNotEqual(os.environ["XDG_CACHE_HOME"], own)
        self.assertFalse(Path(own).exists(), own)

    @unittest.skipIf(os.name == "nt", "the cache directory moves only off Windows")
    def test_uv_keeps_the_cache_it_had(self) -> None:
        default = str(self.home / ".cache" / "uv")
        cases: list[tuple[dict[str, str], str]] = [
            ({}, default),
            ({"XDG_CACHE_HOME": "/example/cache"}, "/example/cache/uv"),
            ({"XDG_CACHE_HOME": "/example/cache", "UV_CACHE_DIR": "/example/uv"}, "/example/uv"),
        ]
        for env, expected in cases:
            with self.subTest(env=env):
                self.assertEqual(
                    [expected], self.run_guarded("print(os.environ['UV_CACHE_DIR'])", **env)
                )


if __name__ == "__main__":
    unittest.main()
