#!/usr/bin/env python3
"""The suite never reaches the live `gh`, per `no_live_gh`."""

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


class RefusalTests(unittest.TestCase):
    def assert_refused(self, result: subprocess.CompletedProcess[str]) -> None:
        self.assertEqual(no_live_gh.EXIT_STATUS, result.returncode, result.stderr)
        self.assertIn("refused a live call: gh api repos/example/widget", result.stderr)

    def run_text(
        self, command: list[str], env: dict[str, str] | None = None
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

    def test_a_direct_call_is_refused_and_names_its_arguments(self) -> None:
        self.assert_refused(self.run_text(["gh", "api", "repos/example/widget"]))

    def test_a_script_started_as_a_subprocess_is_refused(self) -> None:
        script = (
            "import subprocess, sys;"
            "sys.exit(subprocess.run(['gh', 'api', 'repos/example/widget']).returncode)"
        )
        self.assert_refused(self.run_text([sys.executable, "-c", script]))

    def test_a_shell_is_refused(self) -> None:
        self.assert_refused(self.run_text([bash_or_skip(), "-c", "gh api repos/example/widget"]))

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
        result = self.run_text([sys.executable, "-c", script], env)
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
            result = self.run_text([sys.executable, "-c", script], {**os.environ, "PATH": path})
        self.assertEqual(path, result.stdout.strip(), result.stderr)

    def test_the_login_is_withheld_from_a_real_gh(self) -> None:
        self.assertEqual(no_live_gh.TOKEN, os.environ["GH_TOKEN"])
        self.assertEqual(os.devnull, os.environ["GH_CONFIG_DIR"])
        found = shutil.which("gh")
        assert found is not None
        self.assertTrue(os.path.samefile(Path(found).parent, no_live_gh.STUB_DIR), found)


if __name__ == "__main__":
    unittest.main()
