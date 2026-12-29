#!/usr/bin/env python3
"""Self-test for model-tier-guard.py, running the hook as Claude Code does, over stdin.

Each case copies the hook beside a synthetic model-tiers.json in a throwaway directory. The hub's
real mapping is never read, so a model release does not break the suite.
"""

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
HOOK = HERE / "model-tier-guard.py"

TIERS: dict[str, Any] = {
    "maintainerOnly": "highest",
    "defaultTier": "frontier",
    "tools": {
        "claude-code": {
            "models": {"highest": "fable", "frontier": "opus", "standard": "sonnet"},
            "inheritingAgentTypes": ["Explore", "Plan"],
        }
    },
}


class TestModelTierGuard(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        shutil.copyfile(HOOK, self.dir / "model-tier-guard.py")
        self.write_config(TIERS)

    def write_config(self, cfg: dict[str, Any]) -> None:
        (self.dir / "model-tiers.json").write_text(json.dumps(cfg), encoding="utf-8")

    def run_hook(
        self,
        tool: str,
        tool_input: dict[str, Any],
        allow: str | None = None,
        cwd: str | None = None,
    ) -> dict[str, Any] | None:
        env = {k: v for k, v in os.environ.items() if k != "FLEET_ALLOW_HIGHEST"}
        env["PYTHONIOENCODING"] = "utf-8"
        if allow is not None:
            env["FLEET_ALLOW_HIGHEST"] = allow
        done = subprocess.run(
            [sys.executable, str(self.dir / "model-tier-guard.py")],
            input=json.dumps({"tool_name": tool, "tool_input": tool_input, "cwd": cwd}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=60,
            check=False,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        out: dict[str, Any] | None = json.loads(done.stdout) if done.stdout.strip() else None
        return out

    def assertDenied(self, out: dict[str, Any] | None, *fragments: str) -> None:
        assert out is not None, "the call was allowed"
        spec = out["hookSpecificOutput"]
        self.assertEqual(spec["permissionDecision"], "deny")
        for fragment in fragments:
            self.assertIn(fragment, spec["permissionDecisionReason"])

    def test_the_selftest_passes(self) -> None:
        done = subprocess.run(
            [sys.executable, str(HOOK), "--selftest"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            timeout=60,
            check=False,
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("SELFTEST PASS", done.stdout)

    def test_an_agent_at_the_blocked_model_is_denied(self) -> None:
        out = self.run_hook("Agent", {"model": "fable", "prompt": "x"})
        self.assertDenied(out, "maintainer-only", "`opus`")

    def test_the_comparison_ignores_case(self) -> None:
        self.assertDenied(self.run_hook("Agent", {"model": "FABLE"}))

    def test_other_models_and_no_model_are_allowed(self) -> None:
        for tool_input in ({"model": "opus"}, {"model": "sonnet"}, {"prompt": "x"}):
            with self.subTest(tool_input=tool_input):
                self.assertIsNone(self.run_hook("Agent", tool_input))

    def test_the_launch_allowance_lets_the_blocked_model_through(self) -> None:
        self.assertIsNone(self.run_hook("Agent", {"model": "fable"}, allow="1"))

    def test_only_the_exact_value_one_is_an_allowance(self) -> None:
        for value in ("true", "yes", "0", ""):
            with self.subTest(value=value):
                self.assertDenied(self.run_hook("Agent", {"model": "fable"}, allow=value))

    def test_the_deny_text_never_tells_the_agent_to_set_the_allowance(self) -> None:
        out = self.run_hook("Agent", {"model": "fable"})
        assert out is not None
        self.assertNotIn(
            "FLEET_ALLOW_HIGHEST", out["hookSpecificOutput"]["permissionDecisionReason"]
        )

    def test_a_workflow_script_naming_the_blocked_model_is_denied(self) -> None:
        for script in (
            "agent('x', { model: 'fable' })",
            'agent("x", {model:"fable"})',
            "agent(`x`, { model : `fable` })",
            'agent("x", {"model": "fable"})',
            "agent('x', {'model': 'fable'})",
            "agent('x', { model: 'claude-fable-5-1' })",
            "agent('x', { model: 'claude-Fable-5-1' })",
        ):
            with self.subTest(script=script):
                self.assertDenied(self.run_hook("Workflow", {"script": script}))

    def test_a_workflow_script_file_is_read(self) -> None:
        path = self.dir / "flow.js"
        path.write_text("agent('x', { model: 'fable' })", encoding="utf-8")
        self.assertDenied(self.run_hook("Workflow", {"scriptPath": str(path)}))

    def test_a_relative_script_path_resolves_against_the_session_cwd(self) -> None:
        (self.dir / "flow.js").write_text("agent('x', { model: 'fable' })", encoding="utf-8")
        self.assertDenied(self.run_hook("Workflow", {"scriptPath": "flow.js"}, cwd=str(self.dir)))

    def test_an_unreadable_script_path_is_denied(self) -> None:
        missing = str(self.dir / "absent.js")
        self.assertDenied(self.run_hook("Workflow", {"scriptPath": missing}))

    def test_a_script_file_is_read_even_beside_an_inline_script(self) -> None:
        path = self.dir / "flow.js"
        path.write_text("agent('x', { model: 'fable' })", encoding="utf-8")
        tool_input = {"script": "agent('x', { model: 'opus' })", "scriptPath": str(path)}
        self.assertDenied(self.run_hook("Workflow", tool_input))

    def test_a_workflow_model_merely_containing_the_blocked_alias_is_allowed(self) -> None:
        for script in (
            "agent('x', { model: 'fableX' })",
            "agent('x', { model: 'Xfable' })",
            "agent('x', { model: 'FABLEX' })",
        ):
            with self.subTest(script=script):
                self.assertIsNone(self.run_hook("Workflow", {"script": script}))

    def test_a_workflow_at_another_model_or_saved_by_name_is_allowed(self) -> None:
        self.assertIsNone(self.run_hook("Workflow", {"script": "agent('x', { model: 'opus' })"}))
        self.assertIsNone(self.run_hook("Workflow", {"name": "saved-flow"}))

    def test_another_tool_is_allowed(self) -> None:
        self.assertIsNone(
            self.run_hook("Bash", {"command": "echo model: 'fable'", "model": "fable"})
        )

    def test_a_missing_config_denies_a_named_model_and_allows_none(self) -> None:
        (self.dir / "model-tiers.json").unlink()
        self.assertDenied(self.run_hook("Agent", {"model": "opus"}), "installer")
        self.assertIsNone(self.run_hook("Agent", {"prompt": "x"}))

    def test_a_config_lacking_the_keys_is_treated_as_missing(self) -> None:
        self.write_config({"tools": {}})
        self.assertDenied(self.run_hook("Agent", {"model": "opus"}), "installer")
        self.assertIsNone(self.run_hook("Agent", {}))

    def test_an_inheriting_type_naming_no_model_is_denied(self) -> None:
        for tool_input in (
            {"subagent_type": "Explore", "prompt": "x"},
            {"subagent_type": "Plan", "prompt": "x"},
            {"subagent_type": "explore", "model": ""},
            {"subagent_type": "PLAN", "model": None},
        ):
            with self.subTest(tool_input=tool_input):
                self.assertDenied(self.run_hook("Agent", tool_input), "naming no model")

    def test_the_inheriting_deny_lists_each_dispatchable_tier_and_marks_the_default(self) -> None:
        out = self.run_hook("Agent", {"subagent_type": "Explore"})
        self.assertDenied(out, "`frontier` (`opus`, the default)", "`standard` (`sonnet`)")
        assert out is not None
        reason = out["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertNotIn("fable", reason)
        self.assertNotIn("FLEET_ALLOW_HIGHEST", reason)
        self.assertNotIn("CLAUDE_CODE_SUBAGENT_MODEL", reason)

    def test_an_inheriting_type_naming_a_model_is_allowed(self) -> None:
        for model in ("opus", "sonnet"):
            with self.subTest(model=model):
                self.assertIsNone(
                    self.run_hook("Agent", {"subagent_type": "Explore", "model": model})
                )

    def test_an_inheriting_type_naming_the_blocked_model_is_still_denied(self) -> None:
        self.assertDenied(
            self.run_hook("Agent", {"subagent_type": "Plan", "model": "fable"}), "maintainer-only"
        )

    def test_the_launch_allowance_lets_an_inheriting_type_through(self) -> None:
        self.assertIsNone(self.run_hook("Agent", {"subagent_type": "Explore"}, allow="1"))

    def test_another_type_naming_no_model_is_allowed(self) -> None:
        for agent_type in ("general-purpose", "Explorer", ""):
            with self.subTest(agent_type=agent_type):
                self.assertIsNone(self.run_hook("Agent", {"subagent_type": agent_type}))

    def test_a_mapping_without_the_key_allows_an_inheriting_type(self) -> None:
        cfg: dict[str, Any] = json.loads(json.dumps(TIERS))
        del cfg["tools"]["claude-code"]["inheritingAgentTypes"]
        self.write_config(cfg)
        self.assertIsNone(self.run_hook("Agent", {"subagent_type": "Explore"}))
        self.assertDenied(self.run_hook("Agent", {"model": "fable"}))

    def test_a_malformed_inheriting_list_is_treated_as_missing(self) -> None:
        for value in (["Explore", 1], [None], "Explore", {"Explore": True}, 7):
            with self.subTest(value=value):
                cfg: dict[str, Any] = json.loads(json.dumps(TIERS))
                cfg["tools"]["claude-code"]["inheritingAgentTypes"] = value
                self.write_config(cfg)
                self.assertDenied(
                    self.run_hook("Agent", {"model": "fable"}), "missing or unreadable"
                )
                self.assertDenied(
                    self.run_hook("Agent", {"model": "opus"}), "missing or unreadable"
                )
                self.assertIsNone(self.run_hook("Agent", {}))

    def test_unparseable_input_is_allowed(self) -> None:
        done = subprocess.run(
            [sys.executable, str(self.dir / "model-tier-guard.py")],
            input="not json",
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            timeout=60,
            check=False,
        )
        self.assertEqual((done.returncode, done.stdout), (0, ""))


if __name__ == "__main__":
    unittest.main(verbosity=1)
