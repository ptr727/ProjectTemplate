#!/usr/bin/env python3
"""Exercise repo-config/configure.sh's workflow-model read, and its registry lookups, by running its own lines.

A native Windows jq ends each raw output line with a carriage return. The shell is lifted out
of the file, and a stand-in jq appends that carriage return.
An edit that stops stripping it therefore fails here with "Unknown workflow model" instead of passing on a reimplementation.
"""

from __future__ import annotations

import json
import shlex
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar

import no_live_gh  # noqa: F401
from test_configure_archived import lift, run_bash
from test_configure_interaction import HELPERS, JQR, function

MODEL_RESOLUTION = lift(r'(if \[ -z "\$model" \]; then\n.*?\nesac\n)(?=settings_file=)')
LOOKUPS = lift(r'^(name="\$\{repo##\*/\}"\n.*?)(?=^# A collaborators repo is public)')


class WorkflowModelCase(unittest.TestCase):
    """With no --model, the registry's model is the one resolved."""

    def run_region(self, tmp: str, registry_text: str, crlf: bool) -> tuple[int, str, str]:
        registry = Path(tmp) / "repos.json"
        registry.write_text(registry_text, encoding="utf-8")
        path_line = ":"
        if crlf:
            real_jq = shutil.which("jq")
            if real_jq is None:
                raise unittest.SkipTest("no jq on PATH, so the script's own lines cannot be run")
            bin_dir = Path(tmp) / "bin"
            bin_dir.mkdir()
            shim = bin_dir / "jq"
            if Path(real_jq).resolve() == shim.resolve():
                raise AssertionError("the stand-in would call itself")
            shim.write_text(
                f'#!/bin/sh\n{shlex.quote(real_jq)} "$@" | awk \'{{printf "%s\\r\\n", $0}}\'\n',
                encoding="utf-8",
            )
            shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
            path_line = f'PATH={shlex.quote(str(bin_dir))}:"$PATH"'
        script = (
            f"{path_line}\nregistry={shlex.quote(str(registry))}\nname=Fixture\n"
            f"model=''\nscript_dir=/x\n{JQR}{MODEL_RESOLUTION}echo \"$model\"\n"
        )
        result = run_bash(script, "jq", "sed", "awk")
        return result.returncode, result.stdout, result.stderr

    def entry(self) -> str:
        return json.dumps({"repos": [{"name": "Fixture", "workflowModel": "operational"}]})

    def test_a_crlf_jq_output_still_resolves_the_registry_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err = self.run_region(tmp, self.entry(), True)
            self.assertEqual(code, 0, err)
            self.assertNotIn("Unknown workflow model", err)
            self.assertEqual(out, "operational\n")

    def test_plain_lf_output_resolves_the_same(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err = self.run_region(tmp, self.entry(), False)
            self.assertEqual(code, 0, err)
            self.assertEqual(out, "operational\n")

    def test_a_repo_the_registry_does_not_list_resolves_to_release(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err = self.run_region(tmp, json.dumps({"repos": [{"name": "Other"}]}), False)
            self.assertEqual(code, 0, err)
            self.assertEqual(out, "release\n")

    def test_a_registry_that_will_not_parse_fails_with_the_guards_own_message(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code, _, err = self.run_region(tmp, "not json", False)
            self.assertEqual(code, 1)
            self.assertIn("Failed to read workflowModel", err)


class NameInAnotherCaseCase(unittest.TestCase):
    """Every registry lookup of a run finds the entry whatever letter case the repository was typed in."""

    ENTRY: ClassVar[dict[str, object]] = {
        "name": "Acme-Config",
        "status": "cataloged",
        "workflowModel": "operational",
        "publicInteraction": "issues",
        "environments": [{"name": "release", "branchPolicy": "none"}],
    }

    def resolve(
        self, typed: str, entry: dict[str, object], cmd: str = "apply", then: str = ""
    ) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as tmp:
            registry = Path(tmp) / "repos.json"
            registry.write_text(json.dumps({"repos": [{"name": "Other"}, entry]}), encoding="utf-8")
            return run_bash(
                f"repo={shlex.quote(typed)}\ncmd={cmd}\nmodel=''\nscript_dir=/x\n"
                f"registry={shlex.quote(str(registry))}\n{LOOKUPS}"
                f'echo "$name $archived_status $model $interaction"\n{then}',
                "jq",
                "sed",
            )

    def test_each_lookup_reads_the_entry(self) -> None:
        for typed in ("acme/Acme-Config", "acme/acme-config", "ACME/ACME-CONFIG"):
            with self.subTest(typed=typed):
                result = self.resolve(typed, self.ENTRY)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "Acme-Config cataloged operational issues\n")

    def test_an_archived_entry_still_stops_the_run(self) -> None:
        result = self.resolve("acme/acme-config", {**self.ENTRY, "status": "archived"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("acme/acme-config is archived", result.stdout)
        self.assertNotIn("operational", result.stdout)

    def test_the_declared_environments_are_checked(self) -> None:
        then = f"{HELPERS}{function('check_environments')}gh() {{ :; }}\ncheck_environments\n"
        result = self.resolve("acme/acme-config", self.ENTRY, "check", then)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("environment 'release' missing", result.stdout)

    def test_an_unlisted_name_is_kept_as_typed(self) -> None:
        result = self.resolve("acme/Widget", self.ENTRY, "check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "Widget  release collaborators\n")


if __name__ == "__main__":
    unittest.main()
