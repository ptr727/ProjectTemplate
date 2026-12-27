#!/usr/bin/env python3
"""Exercise carry.py's manifest inventory, safety checks, and apply behavior."""

from __future__ import annotations

import contextlib
import io
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from typing import Any, ClassVar
from unittest import mock

import no_live_gh  # noqa: F401
from host_capability import requires_symlink
from import_probe import import_delta

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "spec"))
import audit
import audit_markdown
import carry


def git_repository(root: pathlib.Path) -> Callable[..., None]:
    """Initialize a repository at `root` that commits unsigned as a constructed identity, and return a git runner for it."""

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)

    git("init", "-q")
    git("config", "commit.gpgsign", "false")
    git("config", "user.name", "Example")
    git("config", "user.email", "example@example.invalid")
    return git


class CarryInventoryTests(unittest.TestCase):
    def test_compare_reports_missing_modified_extra_and_directories(self) -> None:
        source = carry.Inventory(
            {"same.txt": b"same", "changed.txt": b"new", "missing.txt": b"missing"},
            frozenset({"empty", "nested"}),
            "source",
        )
        target = carry.Inventory(
            {"same.txt": b"same", "changed.txt": b"old", "extra.txt": b"extra"},
            frozenset({"nested", "extra-dir"}),
            "target",
        )

        result = carry.compare(source, target)

        self.assertEqual(result["missing"], ["missing.txt"])
        self.assertEqual(result["modified"], ["changed.txt"])
        self.assertEqual(result["extra"], ["extra.txt"])
        self.assertEqual(result["missingDirectories"], ["empty"])
        self.assertEqual(result["extraDirectories"], ["extra-dir"])

    def test_apply_leaves_a_repository_file_under_a_tree_that_does_not_prune(self) -> None:
        """The post-apply comparison reads ownership as the check does, so it accepts what apply kept."""
        with tempfile.TemporaryDirectory() as temp:
            # Resolved as `main` resolves its target, since a Windows temp path can be an 8.3 short name that `run` resolves to its long form.
            root = pathlib.Path(temp).resolve()
            hub = root / "hub"
            (hub / "src").mkdir(parents=True)
            (hub / "src" / "carried.txt").write_text("hub", encoding="utf-8")
            (hub / "registry").mkdir()
            (hub / "registry" / "repos.json").write_text("{}", encoding="utf-8")
            (hub / "spec").mkdir()
            shutil.copytree(carry.ROOT / "catalog/snippets/vscode", hub / "catalog/snippets/vscode")
            tree = {
                "source": "src",
                "target": "dst",
                "fidelity": "verbatim-tree",
                "appliesTo": "*",
                "include": ["**/*"],
                "prune": False,
            }
            (hub / "spec" / "files.json").write_text(
                json.dumps({"trees": [tree]}), encoding="utf-8"
            )
            target = root / "repo"
            (target / "dst").mkdir(parents=True)
            (target / "dst" / "own.txt").write_text("mine", encoding="utf-8")
            with (
                mock.patch.object(carry, "verify_hub", return_value="0" * 40),
                mock.patch.object(
                    carry, "resolve_repo", return_value={"name": "Demo", "types": ["docs"]}
                ),
                mock.patch.object(carry, "verify_target"),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(carry.run("apply", "Demo", target, hub), 0)
            self.assertTrue((target / "Demo.code-workspace").is_file())
            self.assertEqual((target / "dst" / "carried.txt").read_text(encoding="utf-8"), "hub")
            self.assertEqual((target / "dst" / "own.txt").read_text(encoding="utf-8"), "mine")

    def test_a_pruned_declaration_owns_everything_under_its_target(self) -> None:
        self.assertEqual(carry.target_patterns({"prune": True, "include": ["*.txt"]}), ["**/*"])
        self.assertEqual(carry.target_patterns({"prune": False, "include": ["*.txt"]}), ["*.txt"])

    def test_only_a_pruned_declaration_reports_extras(self) -> None:
        source = carry.Inventory({"kept.txt": b"hub"}, frozenset(), "source")
        target = carry.Inventory(
            {"kept.txt": b"hub", "own.txt": b"repo"}, frozenset({"own-dir"}), "target"
        )
        pruned = carry.compare_declaration({"prune": True}, source, target)
        self.assertEqual((pruned["extra"], pruned["extraDirectories"]), (["own.txt"], ["own-dir"]))
        kept = carry.compare_declaration({"prune": False}, source, target)
        self.assertEqual((kept["extra"], kept["extraDirectories"]), ([], []))

    def test_empty_source_requires_target_root(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            source = root / "source"
            source.mkdir()

            result = carry.compare(carry.inventory(source, ["**/*"]), None)

        self.assertTrue(result["missingRoot"])
        self.assertEqual(result["missing"], [])

    def test_inventory_detects_same_size_modification(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            left = root / "left"
            right = root / "right"
            left.mkdir()
            right.mkdir()
            (left / "value.txt").write_bytes(b"left")
            (right / "value.txt").write_bytes(b"rite")

            result = carry.compare(
                carry.inventory(left, ["**/*"]), carry.inventory(right, ["**/*"])
            )

        self.assertEqual(result["modified"], ["value.txt"])

    def test_inventory_digest_includes_empty_directories(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            left = root / "left"
            right = root / "right"
            (left / "left-empty").mkdir(parents=True)
            (right / "right-empty").mkdir(parents=True)

            left_inventory = carry.inventory(left, ["**/*"])
            right_inventory = carry.inventory(right, ["**/*"])

        self.assertNotEqual(left_inventory.digest, right_inventory.digest)

    @requires_symlink
    def test_inventory_rejects_source_and_target_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            tree = root / "tree"
            tree.mkdir()
            (tree / "real.txt").write_text("real", encoding="utf-8")
            (tree / "link.txt").symlink_to("real.txt")

            with self.assertRaisesRegex(carry.CarryError, "symlink is not allowed"):
                carry.inventory(tree, ["**/*"])

    def test_inventory_read_failure_is_not_clean(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            missing = pathlib.Path(temp) / "missing"
            with self.assertRaisesRegex(carry.CarryError, "does not exist"):
                carry.inventory(missing, ["**/*"])

    def test_apply_is_idempotent_and_preserves_unrelated_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            source_root = root / "source"
            target_root = root / "repo" / "owned"
            unrelated = root / "repo" / "keep.txt"
            source_root.mkdir()
            (source_root / "empty").mkdir()
            target_root.mkdir(parents=True)
            (source_root / "current.txt").write_text("current", encoding="utf-8")
            (target_root / "retired.txt").write_text("retired", encoding="utf-8")
            unrelated.write_text("keep", encoding="utf-8")
            source = carry.inventory(source_root, ["**/*"])
            first = carry.compare(source, carry.inventory(target_root, ["**/*"]))

            changes = carry.apply_tree(source, target_root, root / "repo", first)
            final = carry.compare(source, carry.inventory(target_root, ["**/*"]))
            second_changes = carry.apply_tree(source, target_root, root / "repo", final)
            unrelated_content = unrelated.read_text(encoding="utf-8")
            empty_directory_exists = (target_root / "empty").is_dir()

        self.assertEqual(
            changes,
            ["create owned/empty", "write owned/current.txt", "remove owned/retired.txt"],
        )
        self.assertEqual(second_changes, [])
        self.assertEqual(unrelated_content, "keep")
        self.assertTrue(empty_directory_exists)

    def test_apply_reports_empty_target_root_creation(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            repository = root / "repo"
            source_root = root / "source"
            repository.mkdir()
            source_root.mkdir()
            source = carry.inventory(source_root, ["**/*"])
            target_root = repository / "owned"

            changes = carry.apply_tree(source, target_root, repository, carry.compare(source, None))

        self.assertEqual(changes, ["create owned"])

    def test_pruned_target_with_narrow_include_keeps_structural_directories(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            source_root = root / "source"
            target_root = root / "target"
            (source_root / "nested").mkdir(parents=True)
            (target_root / "nested").mkdir(parents=True)
            (source_root / "nested/value.txt").write_text("same", encoding="utf-8")
            (target_root / "nested/value.txt").write_text("same", encoding="utf-8")

            result = carry.compare(
                carry.inventory(source_root, ["*.txt"]),
                carry.inventory(target_root, ["**/*"]),
            )

        self.assertEqual(result["extraDirectories"], [])
        self.assertEqual(result["modified"], [])

    def test_apply_prunes_empty_extra_directory_ancestors(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            source_root = root / "source"
            repository = root / "repo"
            target_root = repository / "owned"
            source_root.mkdir()
            (target_root / "extra/empty").mkdir(parents=True)
            source = carry.inventory(source_root, ["**/*"])
            result = carry.compare(source, carry.inventory(target_root, ["**/*"]))

            changes = carry.apply_tree(source, target_root, repository, result)

        self.assertEqual(changes, ["remove owned/extra/empty", "remove owned/extra"])

    def test_apply_prunes_directories_emptied_by_extra_file_removal(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            source_root = root / "source"
            repository = root / "repo"
            target_root = repository / "owned"
            source_root.mkdir()
            (target_root / "extra").mkdir(parents=True)
            (target_root / "extra/file.txt").write_text("extra", encoding="utf-8")
            source = carry.inventory(source_root, ["**/*"])
            result = carry.compare(source, carry.inventory(target_root, ["**/*"]))

            changes = carry.apply_tree(source, target_root, repository, result)
            final = carry.compare(source, carry.inventory(target_root, ["**/*"]))

        self.assertEqual(changes, ["remove owned/extra/file.txt", "remove owned/extra"])
        self.assertEqual(final["extra"], [])
        self.assertEqual(final["extraDirectories"], [])


class CarryManifestTests(unittest.TestCase):
    def test_only_a_types_lists_string_elements_become_selectors(self) -> None:
        for value in ("python", {"python": 1}, None, ["python", 3]):
            with self.subTest(value=value):
                selectors = carry.selector_set({"types": value}, {})
                self.assertEqual(
                    selectors - {"release"},
                    {"python"} if isinstance(value, list) else set(),
                )

    def test_the_release_trigger_is_the_entry_s_own_with_no_fleet_default(self) -> None:
        """spec/validate.py requires releaseTrigger on a cataloged entry, so a missing one adds no guessed selector."""
        defaults = {"workflowModel": "release", "releaseTrigger": "dispatch-only"}
        self.assertEqual(carry.selector_set({"types": ["python"]}, defaults), {"python", "release"})
        declared = {"types": ["python"], "releaseTrigger": "bot-push", "consumerModel": "pull"}
        self.assertEqual(
            carry.selector_set(declared, defaults), {"python", "release", "bot-push", "pull"}
        )

    def test_public_interaction_selects_only_where_declared(self) -> None:
        for declared, added in (({}, set()), ({"publicInteraction": "issues"}, {"issues"})):
            with self.subTest(declared=declared):
                selectors = carry.selector_set({"types": ["python"], **declared}, {})
                self.assertEqual(selectors, {"python", "release"} | added)

    def test_the_audit_resolves_the_same_selectors(self) -> None:
        entry = {
            "types": ["python"],
            "workflowModel": "operational",
            "releaseTrigger": "bot-push",
            "consumerModel": "pull",
            "publicInteraction": "community",
        }
        self.assertEqual(
            carry.selector_set(entry, {}),
            {"python", "operational", "bot-push", "pull", "community"},
        )
        self.assertEqual(carry.selector_set(entry, {}), audit.repo_selectors(entry, {}))

    def test_selector_excludes_inapplicable_declaration(self) -> None:
        self.assertFalse(carry.applicable(["python"], {"csharp", "release"}))

    def test_refuses_the_hub_as_a_tree_target_unless_every_declaration_opts_in(self) -> None:
        opted_in = {"target": "docs", "allowHubTarget": True}
        not_opted_in = {"target": "spec"}

        carry.refuse_hub_tree_target(carry.HUB_NAME, [opted_in])
        carry.refuse_hub_tree_target("PhotoCleaner", [not_opted_in])

        # Escaped and taken from the constant, since pinning the literal here would reintroduce the hard-coded name this guard's own message was changed to stop carrying.
        expected = f"does not allow {re.escape(carry.HUB_NAME)} as its target"
        with self.assertRaisesRegex(carry.CarryError, expected):
            carry.refuse_hub_tree_target(carry.HUB_NAME, [opted_in, not_opted_in])

    def test_rejects_overlapping_targets(self) -> None:
        declarations = [
            {
                "source": "source-a",
                "target": ".github",
                "fidelity": "verbatim-tree",
                "appliesTo": "*",
                "include": ["**/*"],
                "prune": False,
            },
            {
                "source": "source-b",
                "target": ".github/skills",
                "fidelity": "verbatim-tree",
                "appliesTo": "*",
                "include": ["**/*"],
                "prune": False,
            },
        ]

        with (
            tempfile.TemporaryDirectory() as temp,
            self.assertRaisesRegex(carry.CarryError, "overlapping tree declarations"),
        ):
            carry.validate_declarations(declarations, pathlib.Path(temp))

    def test_rejects_malformed_tree_declarations(self) -> None:
        valid = {
            "source": "source",
            "target": "target",
            "fidelity": "verbatim-tree",
            "appliesTo": "*",
            "include": ["**/*"],
            "prune": False,
        }
        malformed = [
            None,
            {key: value for key, value in valid.items() if key != "source"},
            {**valid, "unknown": True},
            {**valid, "include": []},
            {**valid, "prune": "false"},
        ]
        with tempfile.TemporaryDirectory() as temp:
            for declaration in malformed:
                with self.subTest(declaration=declaration), self.assertRaises(carry.CarryError):
                    carry.validate_declarations([declaration], pathlib.Path(temp))

    def test_rejects_target_outside_repository(self) -> None:
        with (
            tempfile.TemporaryDirectory() as temp,
            self.assertRaisesRegex(carry.CarryError, "repository-relative"),
        ):
            carry.relative_root(pathlib.Path(temp), "../outside")

    def test_rejects_normalized_parent_segment(self) -> None:
        with (
            tempfile.TemporaryDirectory() as temp,
            self.assertRaisesRegex(carry.CarryError, "repository-relative"),
        ):
            carry.relative_root(pathlib.Path(temp), "inside/../target")

    def test_rejects_repository_root(self) -> None:
        with (
            tempfile.TemporaryDirectory() as temp,
            self.assertRaisesRegex(carry.CarryError, "below the repository root"),
        ):
            carry.relative_root(pathlib.Path(temp), ".")

    def test_rejects_windows_drive_or_root_in_any_component(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            for value in ("C:x", "real/C:x", "real/sub/d:", "real/1:x"):
                with (
                    self.subTest(value=value),
                    self.assertRaisesRegex(carry.CarryError, "Windows drive or root"),
                ):
                    carry.relative_root(pathlib.Path(temp), value)

    def test_rejects_backslash_anywhere(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            for value in ("real/alias\\sub", "real/\\x", "a\\b", "real\\"):
                with (
                    self.subTest(value=value),
                    self.assertRaisesRegex(carry.CarryError, "backslash"),
                ):
                    carry.relative_root(pathlib.Path(temp), value)

    @requires_symlink
    def test_rejects_symlinked_declared_root(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            real = root / "real"
            real.mkdir()
            (root / "linked").symlink_to(real, target_is_directory=True)
            with self.assertRaisesRegex(carry.CarryError, "symlink is not allowed"):
                carry.relative_root(root, "linked/tree")

    def test_target_identity_and_unrelated_dirty_state(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            remote = root / "remote.git"
            clone = root / "clone"
            standalone = root / "standalone"
            worktree = root / "worktree"
            subprocess.run(["git", "init", "--bare", remote], check=True, capture_output=True)
            subprocess.run(["git", "clone", remote, clone], check=True, capture_output=True)
            for key, value in (("user.name", "Test"), ("user.email", "test@example.invalid")):
                subprocess.run(["git", "-C", clone, "config", key, value], check=True)
            (clone / "seed.txt").write_text("seed", encoding="utf-8")
            subprocess.run(["git", "-C", clone, "add", "seed.txt"], check=True)
            subprocess.run(
                ["git", "-C", clone, "commit", "-m", "Seed"], check=True, capture_output=True
            )
            subprocess.run(["git", "-C", clone, "branch", "-M", "develop"], check=True)
            subprocess.run(
                ["git", "-C", clone, "push", "-u", "origin", "develop"],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["git", "-C", clone, "worktree", "add", "-b", "feature/test", worktree, "develop"],
                check=True,
                capture_output=True,
            )
            owned = worktree / "owned"

            subprocess.run(
                ["git", "clone", "--branch", "develop", remote, standalone],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["git", "-C", standalone, "switch", "-c", "feature/standalone"],
                check=True,
                capture_output=True,
            )
            carry.verify_target(standalone, {"url": str(remote)}, [standalone / "owned"])

            git = carry.git

            def listing_with(
                target_rows: Callable[[str], list[str]],
            ) -> Callable[..., str]:
                def patched(root: pathlib.Path, *args: str) -> str:
                    output = git(root, *args)
                    if args != ("worktree", "list", "--porcelain"):
                        return output
                    return "\n".join(
                        listed
                        for row in output.splitlines()
                        for listed in (
                            target_rows(row) if row.endswith(f"/{worktree.name}") else [row]
                        )
                    )

                return patched

            with mock.patch.object(carry, "git", listing_with(lambda row: [f"{row}/."])):
                carry.verify_target(worktree, {"url": str(remote)}, [owned])
            for name, target_rows in (
                ("unlisted", lambda row: []),
                ("listed twice", lambda row: [row, f"{row}/."]),
            ):
                with (
                    self.subTest(name),
                    mock.patch.object(carry, "git", listing_with(target_rows)),
                    self.assertRaisesRegex(carry.CarryError, "not a registered git worktree"),
                ):
                    carry.verify_target(worktree, {"url": str(remote)}, [owned])

            with self.assertRaisesRegex(carry.CarryError, "origin does not match"):
                carry.verify_target(worktree, {"url": str(root / "other.git")}, [owned])

            (worktree / "unrelated.txt").write_text("dirty", encoding="utf-8")
            with self.assertRaisesRegex(carry.CarryError, "unrelated changes"):
                carry.verify_target(worktree, {"url": str(remote)}, [owned])
            (worktree / "unrelated.txt").unlink()

            workspace = worktree / "Demo.code-workspace"
            workspace.write_text("{}\n", encoding="utf-8")
            carry.verify_target(worktree, {"url": str(remote)}, [owned, workspace.resolve()])
            with self.assertRaisesRegex(carry.CarryError, "unrelated changes"):
                carry.verify_target(worktree, {"url": str(remote)}, [owned])
            workspace.unlink()

            owned.mkdir()
            subprocess.run(["git", "-C", worktree, "mv", "seed.txt", "owned/seed.txt"], check=True)
            with self.assertRaisesRegex(carry.CarryError, "unrelated changes"):
                carry.verify_target(worktree, {"url": str(remote)}, [owned])


HUB_DOC = """# Title

Preamble that the hub and the target share.

## Fleet Bootstrap

The hub's current wording.

```text
## Not A Heading
```

## Where the Rules Live

The hub's current table.
"""

TARGET_DOC = """# Title

Preamble that the hub and the target share.

## Fleet Bootstrap

A wording three revisions behind.

```text
## Not A Heading
```

## Local Addition

A rule this repository wrote after a fault the fleet has never seen.

## Where the Rules Live

The hub's current table.
"""


class CarryHubTests(unittest.TestCase):
    """Which hub commit a carry reads: `origin/main`, or `origin/develop` for an unpromoted entry."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = pathlib.Path(temp.name)
        remote = root / "remote.git"
        self.remote = remote
        self.hub = root / "hub"
        subprocess.run(["git", "init", "--bare", remote], check=True, capture_output=True)
        subprocess.run(["git", "clone", remote, self.hub], check=True, capture_output=True)
        for key, value in (
            ("user.name", "Test"),
            ("user.email", "test@example.invalid"),
            ("commit.gpgsign", "false"),
        ):
            subprocess.run(["git", "-C", self.hub, "config", key, value], check=True)
        self.hub_entry = {"name": carry.HUB_NAME, "url": str(remote)}
        self.commit({"repos": [self.hub_entry, {"name": "Promoted"}]}, "main")
        self.commit(
            {"repos": [self.hub_entry, {"name": "Promoted"}, {"name": "Unpromoted"}]}, "develop"
        )
        subprocess.run(
            ["git", "-C", self.hub, "push", "origin", "main", "develop"],
            check=True,
            capture_output=True,
        )

    def commit(self, registry: dict[str, Any], branch: str) -> None:
        subprocess.run(
            ["git", "-C", self.hub, "switch", "-C", branch], check=True, capture_output=True
        )
        (self.hub / "registry").mkdir(exist_ok=True)
        (self.hub / "registry" / "repos.json").write_text(json.dumps(registry), encoding="utf-8")
        subprocess.run(["git", "-C", self.hub, "add", "registry/repos.json"], check=True)
        subprocess.run(
            ["git", "-C", self.hub, "commit", "-m", branch], check=True, capture_output=True
        )

    def verify(self, branch: str, name: str) -> str:
        subprocess.run(["git", "-C", self.hub, "switch", branch], check=True, capture_output=True)
        return carry.verify_hub(self.hub, carry.load_json(self.hub / "registry/repos.json"), name)

    def head(self, ref: str) -> str:
        return carry.git(self.hub, "rev-parse", ref)

    def test_a_promoted_entry_carries_from_main(self) -> None:
        self.assertEqual(self.verify("main", "Promoted"), self.head("origin/main"))

    def test_an_unpromoted_entry_carries_from_develop(self) -> None:
        self.assertEqual(self.verify("develop", "Unpromoted"), self.head("origin/develop"))

    def test_a_promoted_entry_refuses_a_develop_checkout(self) -> None:
        with self.assertRaisesRegex(carry.CarryError, "registered on origin/main"):
            self.verify("develop", "Promoted")

    def test_an_unpromoted_entry_names_develop_from_a_main_checkout(self) -> None:
        with self.assertRaisesRegex(carry.CarryError, "registered on origin/develop only"):
            self.verify("main", "Unpromoted")

    def test_an_unregistered_name_still_refuses_from_main_at_resolve(self) -> None:
        self.assertEqual(self.verify("main", "Unknown"), self.head("origin/main"))
        with self.assertRaisesRegex(carry.CarryError, "not uniquely registered"):
            carry.resolve_repo("Unknown", carry.load_json(self.hub / "registry/repos.json"))

    def test_a_single_branch_main_clone_still_names_develop(self) -> None:
        """The menus clone main alone, so the fetch itself must create `origin/develop`."""
        self.hub = self.hub.parent / "single"
        subprocess.run(
            ["git", "clone", "--single-branch", "--branch", "main", self.remote, self.hub],
            check=True,
            capture_output=True,
        )
        with self.assertRaisesRegex(carry.CarryError, "registered on origin/develop only"):
            self.verify("main", "Unpromoted")

    def test_a_checkout_at_neither_branch_refuses(self) -> None:
        self.commit({"repos": [self.hub_entry, {"name": "Promoted"}]}, "feature/local")
        with self.assertRaisesRegex(carry.CarryError, "not at freshly fetched origin/main"):
            self.verify("feature/local", "Promoted")

    def test_an_untracked_file_refuses_whatever_the_status_setting(self) -> None:
        """The working-tree reader carries an untracked file, and the setting would hide it."""
        subprocess.run(
            ["git", "-C", self.hub, "config", "status.showUntrackedFiles", "no"], check=True
        )
        (self.hub / "stray.md").write_text("not committed\n", encoding="utf-8")
        with self.assertRaisesRegex(carry.CarryError, "hub checkout has local changes"):
            self.verify("main", "Promoted")


class CarrySectionTests(unittest.TestCase):
    """The verbatim-section re-vendor: what it replaces, what it must not touch, and what it refuses."""

    def span(self, lines: list[str], heading: str) -> tuple[int, int]:
        """The section's line range, failing the test rather than returning None, so a caller can unpack it."""
        found = carry.section_span(lines, heading)
        if found is None:
            self.fail(f"section '{heading}' was not found")
        return found

    def test_split_lines_round_trips_every_ending(self) -> None:
        for text in ("a\nb\n", "a\r\nb\r\n", "a\r\nb\n", "a\nb", "", "\n"):
            with self.subTest(text=text):
                self.assertEqual("".join(carry.split_lines(text)), text)

    def test_section_span_reads_a_fenced_heading_as_content(self) -> None:
        lines = carry.split_lines(HUB_DOC)

        start, end = self.span(lines, "Fleet Bootstrap")

        self.assertEqual(lines[start], "## Fleet Bootstrap\n")
        self.assertIn("## Not A Heading\n", lines[start:end])
        self.assertEqual(lines[end], "## Where the Rules Live\n")

    def test_section_span_folds_case_and_reports_an_absent_section(self) -> None:
        lines = carry.split_lines(HUB_DOC)

        self.assertEqual(
            carry.section_span(lines, "fleet bootstrap"),
            carry.section_span(lines, "Fleet Bootstrap"),
        )
        self.assertIsNone(carry.section_span(lines, "Release Model"))

    def test_replace_sections_leaves_every_other_byte_identical(self) -> None:
        """The pilot's own defect: a rebuild that drops the blank line before the first heading."""
        target = carry.split_lines(TARGET_DOC)
        source = carry.split_lines(HUB_DOC)

        result = "".join(carry.replace_sections(target, source, ["Fleet Bootstrap"], "AGENTS.md"))

        self.assertIn("The hub's current wording.", result)
        self.assertNotIn("A wording three revisions behind.", result)
        self.assertIn("A rule this repository wrote", result)
        self.assertEqual(
            carry.outside_sections(carry.split_lines(result), ["Fleet Bootstrap"], "AGENTS.md"),
            carry.outside_sections(target, ["Fleet Bootstrap"], "AGENTS.md"),
        )
        self.assertEqual(
            [key for key, _ in carry.h2_spans(carry.split_lines(result))],
            [key for key, _ in carry.h2_spans(target)],
        )

    def test_replace_sections_preserves_the_targets_line_endings(self) -> None:
        target = carry.split_lines(TARGET_DOC.replace("\n", "\r\n"))
        source = carry.split_lines(HUB_DOC)

        result = "".join(carry.replace_sections(target, source, ["Fleet Bootstrap"], "AGENTS.md"))

        self.assertNotIn("\n", result.replace("\r\n", ""))
        self.assertIn("The hub's current wording.\r\n", result)

    def test_replace_sections_reads_the_ending_from_a_file_whose_heading_ends_it(self) -> None:
        """A heading that is the last line of a file with no final newline carries no terminator.
        So the ending has to come from the file rather than defaulting to LF and leaving it mixed."""
        hub = carry.split_lines("# T\n\n## X\n\nhub body\n")
        target = carry.split_lines("# T\r\n\r\n## X")

        result = "".join(carry.replace_sections(target, hub, ["X"], "AGENTS.md"))

        crlf = result.count("\r\n")
        self.assertEqual(
            result.count("\n") - crlf, 0, f"bare LF written into a CRLF file: {result!r}"
        )
        self.assertEqual(result, "# T\r\n\r\n## X\r\n\r\nhub body\r\n")

    def test_file_ending_falls_back_to_lf_only_when_no_line_is_terminated(self) -> None:
        self.assertEqual(carry.file_ending(carry.split_lines("a\r\nb\r\n")), "\r\n")
        self.assertEqual(carry.file_ending(carry.split_lines("a\nb\n")), "\n")
        self.assertEqual(carry.file_ending(carry.split_lines("only line")), "\n")
        self.assertEqual(carry.file_ending([]), "\n")

    def test_replace_sections_terminates_a_region_the_hub_ended_unterminated(self) -> None:
        source = carry.split_lines(HUB_DOC.rstrip("\n"))
        target = carry.split_lines(
            "# Title\n\n## Where the Rules Live\n\nStale.\n\n## Local Addition\n\nKept.\n"
        )

        result = "".join(
            carry.replace_sections(target, source, ["Where the Rules Live"], "AGENTS.md")
        )

        self.assertIn("The hub's current table.\n\n## Local Addition\n", result)
        self.assertEqual(
            [key for key, _ in carry.h2_spans(carry.split_lines(result))],
            [key for key, _ in carry.h2_spans(target)],
        )

    def _unit(
        self, hub_text: str, target_text: str | None, sections: list[str]
    ) -> carry.SectionPlan:
        """Plan one AGENTS.md unit from two documents written to temporary hub and target trees."""
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            hub, target = root / "hub", root / "target"
            hub.mkdir()
            target.mkdir()
            (hub / "AGENTS.md").write_bytes(hub_text.encode("utf-8"))
            if target_text is not None:
                (target / "AGENTS.md").write_bytes(target_text.encode("utf-8"))
            return carry.plan_unit(hub, target, "AGENTS.md", sections)

    def test_plan_unit_refuses_a_file_the_target_does_not_carry(self) -> None:
        with self.assertRaisesRegex(carry.CarryError, "absent from the target, which is a standup"):
            self._unit(HUB_DOC, None, ["Fleet Bootstrap"])

    def test_plan_unit_refuses_a_section_absent_from_the_hub(self) -> None:
        with self.assertRaisesRegex(carry.CarryError, "absent from the hub's own copy"):
            self._unit(HUB_DOC, TARGET_DOC, ["Release Model"])

    def test_plan_unit_plans_a_section_absent_from_the_target_as_missing(self) -> None:
        hub = HUB_DOC + "\n## Release Model\n\nHub only.\n"
        plan = self._unit(hub, TARGET_DOC, ["Release Model"])
        self.assertEqual(plan.missing, ["Release Model"])
        self.assertEqual(plan.stale, ["Release Model"])

    def test_plan_unit_refuses_a_section_already_carried_under_another_heading(self) -> None:
        hub = "# T\n\n## New Name\n\nThe rule text.\n"
        target = "# T\n\n## Old Name\n\nThe rule text.\n"
        with self.assertRaisesRegex(carry.CarryError, "already appears in the target"):
            self._unit(hub, target, ["New Name"])

    def test_plan_unit_ignores_matching_text_outside_a_section_body(self) -> None:
        hub = "# T\n\n## New Name\n\nThe rule text.\n"
        target = "# T\n\nThe rule text.\n\n## Other\n\nLocal.\n"
        self.assertEqual(self._unit(hub, target, ["New Name"]).missing, ["New Name"])

    def test_plan_sections_refuses_an_insertion_into_an_unclosed_fence_and_names_it(self) -> None:
        """Refused while planning, so `check-sections` reports what `apply-sections` would refuse.

        The message names the open fence, not the section the fence hid.
        """
        hub = "# T\n\n## A\n\nHub.\n\n## B\n\nb\n"
        fenced = "# T\n\n## A\n\nOld.\n\n```\nunclosed fence\n"
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            (root / "hub").mkdir()
            (root / "target").mkdir()
            for name, target_text in (
                ("AGENTS.md", "# T\n\n## A\n\nOld.\n"),
                ("GOVERNANCE.md", fenced),
            ):
                (root / "hub" / name).write_bytes(hub.encode("utf-8"))
                (root / "target" / name).write_bytes(target_text.encode("utf-8"))
            before = (root / "target" / "AGENTS.md").read_bytes()
            with self.assertRaisesRegex(
                carry.CarryError,
                r"^GOVERNANCE\.md section 'B' would be inserted inside the code fence the target"
                r" leaves open at line 7, so its heading would read as code",
            ):
                carry.plan_sections(
                    root / "hub",
                    root / "target",
                    [("AGENTS.md", ["A"]), ("GOVERNANCE.md", ["A", "B"])],
                )
            self.assertEqual((root / "target" / "AGENTS.md").read_bytes(), before)

    def test_insert_sections_names_the_open_fence_a_fence_in_the_hub_region_closes(self) -> None:
        hub = carry.split_lines("# T\n\n## A\n\na\n\n## B\n\n```text\nx\n```\n")
        target = carry.split_lines("# T\n\n## A\n\n```\nopen\n")

        with self.assertRaisesRegex(
            carry.CarryError,
            r"^AGENTS\.md section 'B' would be inserted inside the code fence the target"
            r" leaves open at line 5, so its heading would read as code",
        ):
            carry.insert_sections(target, hub, ["B"], "AGENTS.md")

    def test_insert_sections_refuses_a_heading_that_lands_inside_another_block(self) -> None:
        hub = carry.split_lines("# T\n\n## A\n\na\n\n## B\n\nb\n")
        target = carry.split_lines("# T\n\n## A\n\n<!-- an open comment\n")

        with self.assertRaisesRegex(
            carry.CarryError,
            r"^AGENTS\.md section 'B' would be inserted at line 7,"
            r" where its heading does not read as a level-two heading$",
        ):
            carry.insert_sections(target, hub, ["B"], "AGENTS.md")

    def test_plan_record_reports_the_missing_sections_beside_the_stale_ones(self) -> None:
        hub = "# T\n\n## Fleet Bootstrap\n\nHub.\n\n## Release Model\n\nHub only.\n"
        target = "# T\n\n## Fleet Bootstrap\n\nOld.\n"
        plan = self._unit(hub, target, ["Fleet Bootstrap", "Release Model"])

        self.assertEqual(
            carry.plan_record(plan),
            {
                "missing": ["Release Model"],
                "path": "AGENTS.md",
                "sections": ["Fleet Bootstrap", "Release Model"],
                "stale": ["Fleet Bootstrap", "Release Model"],
            },
        )

    def test_plan_unit_does_not_read_a_section_the_hub_still_carries_as_a_rename(self) -> None:
        hub = "# T\n\n## Old\n\nMoved to New.\n\n## New\n\nThe rule text.\n"
        target = "# T\n\n## Old\n\nThe rule text.\n"
        plan = self._unit(hub, target, ["Old", "New"])
        self.assertEqual(plan.missing, ["New"])
        self.assertEqual(plan.stale, ["Old", "New"])

    def test_plan_unit_compares_every_target_section_even_when_a_name_repeats(self) -> None:
        hub = "# T\n\n## New Name\n\nThe rule text.\n"
        target = "# T\n\n## Dup\n\nOne.\n\n## Dup\n\nThe rule text.\n"
        with self.assertRaisesRegex(carry.CarryError, "already appears in the target"):
            self._unit(hub, target, ["New Name"])

    def test_insert_sections_keys_a_name_with_stray_whitespace_like_section_span(self) -> None:
        hub = carry.split_lines("# T\n\n## A\n\na\n\n## B\n\nb\n")
        target = carry.split_lines("# T\n\n## A\n\na\n")

        result = "".join(carry.insert_sections(target, hub, [" B "], "AGENTS.md"))

        self.assertEqual(result, "# T\n\n## A\n\na\n\n## B\n\nb\n")

    def test_insert_sections_follows_the_hub_order_and_keeps_local_sections(self) -> None:
        hub = carry.split_lines("# T\n\n## A\n\na\n\n## B\n\nb\n\n## C\n\nc\n")
        target = carry.split_lines("# T\n\n## A\n\na\n\n## Local\n\nmine\n\n## C\n\nc\n")

        result = "".join(carry.insert_sections(target, hub, ["B"], "AGENTS.md"))

        self.assertEqual(result, "# T\n\n## A\n\na\n\n## B\n\nb\n\n## Local\n\nmine\n\n## C\n\nc\n")

    def test_insert_sections_falls_back_to_the_following_section_then_the_end(self) -> None:
        hub = carry.split_lines("# T\n\n## A\n\na\n\n## B\n\nb\n")
        first = carry.split_lines("# T\n\n## B\n\nb\n")
        none = carry.split_lines("# T\n\n## Local\n\nmine")

        self.assertEqual(
            "".join(carry.insert_sections(first, hub, ["A"], "AGENTS.md")),
            "# T\n\n## A\n\na\n\n## B\n\nb\n",
        )
        self.assertEqual(
            "".join(carry.insert_sections(none, hub, ["A"], "AGENTS.md")),
            "# T\n\n## Local\n\nmine\n\n## A\n\na\n",
        )

    def test_insert_sections_keeps_a_crlf_file_crlf_and_inserts_several_in_order(self) -> None:
        hub = carry.split_lines("# T\n\n## A\n\na\n\n## B\n\nb\n\n## C\n\nc\n")
        target = carry.split_lines("# T\r\n\r\n## A\r\n\r\na\r\n")

        result = "".join(carry.insert_sections(target, hub, ["C", "B"], "AGENTS.md"))

        self.assertEqual(
            result, "# T\r\n\r\n## A\r\n\r\na\r\n\r\n## B\r\n\r\nb\r\n\r\n## C\r\n\r\nc\r\n"
        )

    def test_apply_plans_inserts_a_missing_section_and_updates_a_stale_one(self) -> None:
        hub = (
            "# T\n\n## Fleet Bootstrap\n\nThe hub's current wording.\n\n"
            "## Release Model\n\nHub only.\n"
        )
        target = "# T\n\n## Fleet Bootstrap\n\nOld wording.\n\n## Local\n\nMine.\n"
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            (root / "hub").mkdir()
            (root / "target").mkdir()
            (root / "hub" / "AGENTS.md").write_bytes(hub.encode("utf-8"))
            (root / "target" / "AGENTS.md").write_bytes(target.encode("utf-8"))
            plans = carry.plan_sections(
                root / "hub",
                root / "target",
                [("AGENTS.md", ["Fleet Bootstrap", "Release Model"])],
            )
            carry.apply_plans(root / "target", plans)
            written = (root / "target" / "AGENTS.md").read_text(encoding="utf-8")
        self.assertEqual(
            written,
            "# T\n\n## Fleet Bootstrap\n\nThe hub's current wording.\n\n"
            "## Release Model\n\nHub only.\n\n## Local\n\nMine.\n",
        )

    def test_a_section_ending_the_hub_file_keeps_a_blank_line_before_what_follows(self) -> None:
        """The hub's last section carries no blank line before a following heading, because it has
        none. `spec/audit.py` reads that and one blank line as the same content.
        So the boundary is reconciled to what the target document needs rather than copied byte-for-byte."""
        hub = carry.split_lines(HUB_DOC)
        target = carry.split_lines(
            TARGET_DOC + "\n## Repository Local Rule\n\nWritten after a local fault.\n"
        )

        result = "".join(carry.replace_sections(target, hub, ["Where the Rules Live"], "AGENTS.md"))

        self.assertIn("The hub's current table.\n\n## Repository Local Rule\n", result)
        self.assertIn("Written after a local fault.", result)
        self.assertEqual(
            audit.extract_section(result, "Where the Rules Live"),
            audit.extract_section(HUB_DOC, "Where the Rules Live"),
        )

    def test_a_section_ending_the_target_file_keeps_no_trailing_blank_line(self) -> None:
        """The mirror case: nothing follows the section downstream, so the hub's own trailing blank
        line would leave the file ending on one."""
        hub = carry.split_lines(HUB_DOC + "\n## Release Model\n\nHub only.\n")
        target = carry.split_lines("# Title\n\n## Where the Rules Live\n\nStale.\n")

        result = "".join(carry.replace_sections(target, hub, ["Where the Rules Live"], "AGENTS.md"))

        self.assertTrue(result.endswith("The hub's current table.\n"))
        self.assertEqual(
            audit.extract_section(result, "Where the Rules Live"),
            audit.extract_section(
                HUB_DOC + "\n## Release Model\n\nHub only.\n", "Where the Rules Live"
            ),
        )

    def test_comparable_region_matches_the_fidelity_check_across_the_file_boundary(self) -> None:
        """A region's raw bytes and `extract_section` differ by one newline exactly when one copy's
        section ends its file and the other's does not.
        This form reconciles that difference."""
        hub = "# T\n\n## X\n\nbody\n"
        padded = "# T\n\n## X\n\nbody\n\n## Y\n\nlocal\n"

        hub_span = self.span(carry.split_lines(hub), "X")
        padded_span = self.span(carry.split_lines(padded), "X")

        self.assertEqual(
            carry.comparable_region(carry.split_lines(hub), hub_span),
            carry.comparable_region(carry.split_lines(padded), padded_span),
        )
        self.assertEqual(
            audit.extract_section(hub, "X"),
            carry.comparable_region(carry.split_lines(hub), hub_span),
        )
        self.assertNotEqual(
            "".join(carry.split_lines(hub)[hub_span[0] : hub_span[1]]),
            "".join(carry.split_lines(padded)[padded_span[0] : padded_span[1]]),
        )

    def test_plan_sections_refuses_on_a_later_unit_before_anything_is_written(self) -> None:
        """Every refusal is reachable while planning, so a bad second unit stops the run with the
        first one still unwritten."""
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            hub, target = root / "hub", root / "target"
            hub.mkdir()
            target.mkdir()
            for tree, text in ((hub, HUB_DOC), (target, TARGET_DOC)):
                (tree / "AGENTS.md").write_bytes(text.encode("utf-8"))
            (hub / "GOVERNANCE.md").write_bytes(HUB_DOC.encode("utf-8"))
            before = (target / "AGENTS.md").read_bytes()

            with self.assertRaisesRegex(
                carry.CarryError, "absent from the target, which is a standup"
            ):
                carry.plan_sections(
                    hub,
                    target,
                    [("AGENTS.md", ["Fleet Bootstrap"]), ("GOVERNANCE.md", ["Fleet Bootstrap"])],
                )

            self.assertEqual((target / "AGENTS.md").read_bytes(), before)

    def test_apply_plans_writes_every_stale_unit_and_asserts_each(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            hub, target = root / "hub", root / "target"
            hub.mkdir()
            target.mkdir()
            for name in ("AGENTS.md", "GOVERNANCE.md"):
                (hub / name).write_bytes(HUB_DOC.encode("utf-8"))
                (target / name).write_bytes(TARGET_DOC.encode("utf-8"))
            units = [("AGENTS.md", ["Fleet Bootstrap"]), ("GOVERNANCE.md", ["Fleet Bootstrap"])]

            plans = carry.plan_sections(hub, target, units)
            carry.apply_plans(target, plans)

            for name in ("AGENTS.md", "GOVERNANCE.md"):
                written = (target / name).read_text(encoding="utf-8")
                self.assertIn("The hub's current wording.", written)
                self.assertIn("A rule this repository wrote", written)
            self.assertEqual([plan.stale for plan in plans], [["Fleet Bootstrap"]] * 2)

    def test_section_units_refuses_a_placeholder_declared_on_a_sibling_entry(self) -> None:
        """The two can sit on separate entries for one path, and the file is written once."""
        manifest = {
            "baseline": [
                {"path": "AGENTS.md", "placeholders": ["<owner>"]},
                {
                    "path": "AGENTS.md",
                    "sections": [{"name": "Fleet Bootstrap", "fidelity": "verbatim"}],
                },
            ]
        }

        with self.assertRaisesRegex(carry.CarryError, "placeholders and verbatim sections"):
            carry.section_units(manifest, {"dotnet"})

    def test_plan_unit_refuses_a_bare_carriage_return(self) -> None:
        with self.assertRaisesRegex(carry.CarryError, "bare carriage return"):
            self._unit(HUB_DOC, TARGET_DOC.replace("\n", "\r"), ["Fleet Bootstrap"])

    def test_plan_unit_reports_the_stale_sections_and_nothing_else(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            hub, target = root / "hub", root / "target"
            hub.mkdir()
            target.mkdir()
            (hub / "AGENTS.md").write_bytes(HUB_DOC.encode("utf-8"))
            (target / "AGENTS.md").write_bytes(TARGET_DOC.encode("utf-8"))

            plan = carry.plan_unit(
                hub, target, "AGENTS.md", ["Fleet Bootstrap", "Where the Rules Live"]
            )

        self.assertEqual(plan.stale, ["Fleet Bootstrap"])
        self.assertEqual(plan.declared, ["Fleet Bootstrap", "Where the Rules Live"])

    def test_replace_sections_refuses_two_names_resolving_to_one_region(self) -> None:
        target = carry.split_lines(TARGET_DOC)
        source = carry.split_lines(HUB_DOC)

        with self.assertRaisesRegex(carry.CarryError, "two regions that overlap"):
            carry.replace_sections(
                target, source, ["Fleet Bootstrap", "fleet bootstrap"], "AGENTS.md"
            )

    def test_verbatim_section_names_folds_case_when_deduplicating(self) -> None:
        item = {
            "sections": [
                {"name": "Fleet Bootstrap", "fidelity": "verbatim"},
                {"name": "fleet bootstrap ", "fidelity": "verbatim"},
            ]
        }

        self.assertEqual(carry.verbatim_section_names(item, {"dotnet"}), ["Fleet Bootstrap"])

    def test_assert_sections_accepts_a_heading_the_re_vendor_re_cased(self) -> None:
        """A re-cased heading is the drift this tool fixes, so the postcondition must not read the
        corrected casing as the section set having changed."""
        target = carry.split_lines(TARGET_DOC.replace("## Fleet Bootstrap", "## fleet bootstrap"))
        source = carry.split_lines(HUB_DOC)
        rewritten = carry.replace_sections(target, source, ["Fleet Bootstrap"], "AGENTS.md")

        with tempfile.TemporaryDirectory() as temp:
            path = self._write(pathlib.Path(temp), "".join(rewritten))
            carry.assert_sections(
                "AGENTS.md", path, source, ["Fleet Bootstrap"], ["Fleet Bootstrap"], target
            )
            self.assertIn("## Fleet Bootstrap\n", path.read_text(encoding="utf-8"))

    def _write(self, root: pathlib.Path, text: str) -> pathlib.Path:
        path = root / "AGENTS.md"
        path.write_bytes(text.encode("utf-8"))
        return path

    def test_assert_sections_passes_on_a_correct_re_vendor(self) -> None:
        target = carry.split_lines(TARGET_DOC)
        source = carry.split_lines(HUB_DOC)
        rewritten = carry.replace_sections(target, source, ["Fleet Bootstrap"], "AGENTS.md")

        with tempfile.TemporaryDirectory() as temp:
            path = self._write(pathlib.Path(temp), "".join(rewritten))
            carry.assert_sections(
                "AGENTS.md", path, source, ["Fleet Bootstrap"], ["Fleet Bootstrap"], target
            )

    def test_assert_sections_catches_a_dropped_blank_line(self) -> None:
        """Mutation test: the replacer's defect from the pilot, which review and the linters both miss."""
        target = carry.split_lines(TARGET_DOC)
        source = carry.split_lines(HUB_DOC)
        start, _ = self.span(target, "Fleet Bootstrap")
        dropped = list(carry.replace_sections(target, source, ["Fleet Bootstrap"], "AGENTS.md"))
        self.assertEqual(dropped[start - 1], "\n")
        del dropped[start - 1]

        with tempfile.TemporaryDirectory() as temp:
            path = self._write(pathlib.Path(temp), "".join(dropped))
            with self.assertRaisesRegex(carry.CarryError, "text outside the re-vendored sections"):
                carry.assert_sections(
                    "AGENTS.md", path, source, ["Fleet Bootstrap"], ["Fleet Bootstrap"], target
                )

    def test_assert_sections_catches_a_deleted_local_section(self) -> None:
        target = carry.split_lines(TARGET_DOC)
        source = carry.split_lines(HUB_DOC)

        with tempfile.TemporaryDirectory() as temp:
            path = self._write(pathlib.Path(temp), HUB_DOC)
            with self.assertRaisesRegex(carry.CarryError, "heading sequence changed"):
                carry.assert_sections(
                    "AGENTS.md", path, source, ["Fleet Bootstrap"], ["Fleet Bootstrap"], target
                )

    def test_assert_sections_catches_a_region_that_did_not_take(self) -> None:
        target = carry.split_lines(TARGET_DOC)
        source = carry.split_lines(HUB_DOC)

        with tempfile.TemporaryDirectory() as temp:
            path = self._write(pathlib.Path(temp), TARGET_DOC)
            with self.assertRaisesRegex(carry.CarryError, "does not match the hub's canonical"):
                carry.assert_sections("AGENTS.md", path, source, [], ["Fleet Bootstrap"], target)

    def test_verbatim_section_names_skips_bare_strings_and_intent(self) -> None:
        item = {
            "sections": [
                "A bare string is intent",
                {"name": "Verbatim Everywhere", "fidelity": "verbatim"},
                {"name": "Intent Section", "fidelity": "intent"},
                {"name": "Verbatim Elsewhere", "fidelity": "verbatim", "appliesTo": ["python"]},
            ]
        }

        self.assertEqual(carry.verbatim_section_names(item, {"dotnet"}), ["Verbatim Everywhere"])

    def test_section_units_refuses_a_placeholder_file(self) -> None:
        manifest = {
            "baseline": [
                {
                    "path": "COPILOT.md",
                    "placeholders": ["<owner>"],
                    "sections": [{"name": "Runbook", "fidelity": "verbatim"}],
                }
            ]
        }

        with self.assertRaisesRegex(carry.CarryError, "placeholders and verbatim sections"):
            carry.section_units(manifest, {"dotnet"})

    def test_section_units_refuses_a_non_markdown_file(self) -> None:
        manifest = {
            "baseline": [
                {
                    "path": ".vscode/tasks.json",
                    "sections": [{"name": "Tasks", "fidelity": "verbatim"}],
                }
            ]
        }

        with self.assertRaisesRegex(carry.CarryError, "cannot be declared on"):
            carry.section_units(manifest, {"dotnet"})

    def test_section_units_merges_one_path_declared_twice(self) -> None:
        manifest = {
            "baseline": [
                {
                    "path": "AGENTS.md",
                    "appliesTo": ["dotnet"],
                    "sections": [{"name": "Fleet Bootstrap", "fidelity": "verbatim"}],
                },
                {
                    "path": "AGENTS.md",
                    "appliesTo": ["dotnet"],
                    "sections": [{"name": "Where the Rules Live", "fidelity": "verbatim"}],
                },
            ]
        }

        self.assertEqual(
            carry.section_units(manifest, {"dotnet"}),
            [("AGENTS.md", ["Fleet Bootstrap", "Where the Rules Live"])],
        )

    def test_guard_refuses_a_region_the_fidelity_comparison_normalizes(self) -> None:
        region = "## Job\n\n```yaml\nuses: actions/checkout@" + "a" * 40 + " # v4\n```\n"

        with self.assertRaisesRegex(carry.CarryError, "normalizes away"):
            carry.guard_governed_drift("AGENTS.md", "Job", region, "hub")

        carry.guard_governed_drift("AGENTS.md", "Fleet Bootstrap", HUB_DOC, "hub")

    def test_run_sections_refuses_the_hub_as_a_target(self) -> None:
        with (
            tempfile.TemporaryDirectory() as temp,
            self.assertRaisesRegex(carry.CarryError, "never a re-vendor target"),
        ):
            carry.run_sections("check-sections", carry.HUB_NAME, pathlib.Path(temp), carry.ROOT)

    def test_the_manifest_declares_sections_this_hub_actually_carries(self) -> None:
        """The tool reads the real manifest, so a renamed heading must surface here rather than downstream."""
        manifest = carry.load_json(carry.ROOT / "spec/files.json")

        units = carry.section_units(manifest, {"dotnet", "release", "bot-push"})

        self.assertTrue(units)
        for path, names in units:
            lines = carry.split_lines(carry.decode_text(carry.ROOT / path, path))
            for name in names:
                with self.subTest(path=path, section=name):
                    self.assertIsNotNone(carry.section_span(lines, name))


class CarryWorkspaceTests(unittest.TestCase):
    """The root workspace file a carry creates once and then leaves to the repository."""

    SELECTIONS: ClassVar[dict[str, set[str]]] = {
        "csharp": {"csharp", "release"},
        "python": {"python", "release"},
        "docker": {"docker", "release"},
        "untyped": {"release"},
        "mixed": {"csharp", "python", "docker", "release"},
    }

    def target(self) -> pathlib.Path:
        return pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))

    def carry_into(self, root: pathlib.Path, selectors: set[str], mode: str = "apply") -> bool:
        with contextlib.redirect_stdout(io.StringIO()):
            plan = carry.plan_workspace(carry.ROOT, root, {"name": "ExampleRepo"}, selectors)
            return carry.carry_workspace(mode, root, plan)

    def test_apply_creates_a_conforming_file_for_each_selection(self) -> None:
        for label, selectors in self.SELECTIONS.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as raw:
                root = pathlib.Path(raw)
                self.assertFalse(self.carry_into(root, selectors))
                data = (root / "ExampleRepo.code-workspace").read_bytes()
                self.assertNotIn(b"\r", data)
                self.assertTrue(data.endswith(b"}\n"))
                text = data.decode("utf-8")
                document = json.loads(text)
                self.assertEqual([{"path": "."}], document["folders"])
                self.assertEqual(
                    [],
                    audit_markdown.workspace_fragment_findings(text, selectors, audit.applies),
                )

    def test_a_typed_selection_adds_its_fragment_and_an_untyped_one_does_not(self) -> None:
        python = json.loads(carry.workspace_text(carry.ROOT, self.SELECTIONS["python"]))
        plain = json.loads(carry.workspace_text(carry.ROOT, self.SELECTIONS["untyped"]))
        self.assertIn("ms-python.python", python["extensions"]["recommendations"])
        self.assertNotIn("ms-python.python", plain["extensions"]["recommendations"])
        self.assertIn("[python]", python["settings"])
        self.assertNotIn("[python]", plain["settings"])

    def test_check_reports_a_missing_file_without_writing_it(self) -> None:
        root = self.target()
        self.assertFalse(self.carry_into(root, set(), "check"))
        self.assertEqual([], list(root.iterdir()))

    def test_an_existing_workspace_is_left_byte_identical(self) -> None:
        for mode in ("apply", "check"):
            with self.subTest(mode):
                root = self.target()
                existing = root / "Other.code-workspace"
                original = b'{ "settings": {} }\r\n'
                existing.write_bytes(original)
                self.assertTrue(self.carry_into(root, self.SELECTIONS["mixed"], mode))
                self.assertEqual(original, existing.read_bytes())
                self.assertEqual(["Other.code-workspace"], [p.name for p in root.iterdir()])

    def test_the_record_names_the_workspace_files_found(self) -> None:
        root = self.target()
        (root / "Other.code-workspace").write_bytes(b"{}")
        (root / "Second.code-workspace").write_bytes(b"{}")
        plan = carry.plan_workspace(carry.ROOT, root, {"name": "ExampleRepo"}, set())
        self.assertEqual(["Other.code-workspace", "Second.code-workspace"], plan["existing"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            carry.carry_workspace("check", root, plan)
        record = json.loads(out.getvalue())["rootWorkspace"]
        self.assertEqual(["Other.code-workspace", "Second.code-workspace"], record["existing"])
        self.assertFalse(record["missing"])

    def test_check_exits_one_naming_the_missing_workspace_when_only_it_is_missing(self) -> None:
        root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        hub = root / "hub"
        (hub / "registry").mkdir(parents=True)
        (hub / "registry" / "repos.json").write_text("{}", encoding="utf-8")
        (hub / "spec").mkdir()
        (hub / "spec" / "files.json").write_text(json.dumps({"trees": []}), encoding="utf-8")
        shutil.copytree(carry.ROOT / "catalog/snippets/vscode", hub / "catalog/snippets/vscode")
        target = root / "repo"
        target.mkdir()
        out = io.StringIO()
        with (
            mock.patch.object(carry, "verify_hub", return_value="0" * 40),
            mock.patch.object(carry, "resolve_repo", return_value={"name": "Demo", "types": []}),
            mock.patch.object(carry, "verify_target"),
            contextlib.redirect_stdout(out),
        ):
            code = carry.run("check", "Demo", target, hub)
        self.assertEqual(1, code)
        self.assertIn('"rootWorkspace"', out.getvalue())
        self.assertEqual([], list(target.iterdir()))

    URL = "https://example.invalid/owner/Demo"

    def git_target(self) -> tuple[pathlib.Path, pathlib.Path, Callable[..., None]]:
        """A hub declaring no tree, with the workspace snippets, and a git target holding one committed `notes.txt`."""
        root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        hub = root / "hub"
        (hub / "registry").mkdir(parents=True)
        (hub / "registry" / "repos.json").write_text("{}", encoding="utf-8")
        (hub / "spec").mkdir()
        (hub / "spec" / "files.json").write_text(json.dumps({"trees": []}), encoding="utf-8")
        shutil.copytree(carry.ROOT / "catalog/snippets/vscode", hub / "catalog/snippets/vscode")
        target = root / "repo"
        target.mkdir()
        git = git_repository(target)
        (target / "notes.txt").write_text("notes\n", encoding="utf-8")
        git("add", "notes.txt")
        git("commit", "-q", "-m", "Example")
        return hub, target, git

    def check(self, hub: pathlib.Path, target: pathlib.Path) -> int:
        """Run `check` through the real unrelated-changes refusal, the identity and ancestry checks before it stubbed."""
        answers = {
            ("rev-parse", "--show-toplevel"): str(target),
            ("config", "--get", "remote.origin.url"): self.URL,
            ("branch", "--show-current"): "feature/example",
            ("worktree", "list", "--porcelain"): f"worktree {target}",
        }
        entry = {"name": "Demo", "types": [], "url": self.URL}
        with (
            mock.patch.object(carry, "verify_hub", return_value="0" * 40),
            mock.patch.object(carry, "resolve_repo", return_value=entry),
            mock.patch.object(carry, "git", side_effect=lambda _root, *args: answers.get(args, "")),
            mock.patch.object(carry, "git_is_ancestor", return_value=True),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            return carry.run("check", "Demo", target, hub)

    def test_an_uncommitted_existing_workspace_file_is_an_owned_root(self) -> None:
        hub, target, git = self.git_target()
        (target / "Other.code-workspace").write_text("{}", encoding="utf-8")
        self.assertEqual(0, self.check(hub, target))
        git("add", "Other.code-workspace")
        self.assertEqual(0, self.check(hub, target))
        (target / "Other.code-workspace").write_text('{"folders": []}', encoding="utf-8")
        self.assertEqual(0, self.check(hub, target))

    def test_an_edit_to_a_tracked_workspace_file_is_an_unrelated_change(self) -> None:
        hub, target, git = self.git_target()
        workspace = target / "Other.code-workspace"
        workspace.write_text("{}", encoding="utf-8")
        git("add", workspace.name)
        git("commit", "-q", "-m", "Workspace")
        self.assertEqual(0, self.check(hub, target))
        workspace.write_text('{"folders": []}', encoding="utf-8")
        with self.assertRaisesRegex(carry.CarryError, r"unrelated changes: Other\.code-workspace$"):
            self.check(hub, target)

    def test_untracking_a_committed_workspace_file_is_an_unrelated_change(self) -> None:
        hub, target, git = self.git_target()
        (target / "Other.code-workspace").write_text("{}", encoding="utf-8")
        git("add", "Other.code-workspace")
        git("commit", "-q", "-m", "Workspace")
        git("rm", "-q", "--cached", "Other.code-workspace")
        with self.assertRaisesRegex(carry.CarryError, r"unrelated changes: Other\.code-workspace"):
            self.check(hub, target)

    def test_a_both_added_conflict_on_a_workspace_file_is_an_unrelated_change(self) -> None:
        hub, target, git = self.git_target()
        workspace = target / "Other.code-workspace"
        git("checkout", "-q", "-b", "theirs")
        workspace.write_text('{"folders": []}', encoding="utf-8")
        git("add", workspace.name)
        git("commit", "-q", "-m", "Theirs")
        git("checkout", "-q", "-")
        workspace.write_text("{}", encoding="utf-8")
        git("add", workspace.name)
        git("commit", "-q", "-m", "Ours")
        merge = subprocess.run(
            ["git", "-C", str(target), "merge", "-q", "theirs"], capture_output=True, check=False
        )
        self.assertNotEqual(0, merge.returncode)
        self.assertIn(("AA", workspace.name), carry.git_status_records(target))
        with self.assertRaisesRegex(carry.CarryError, r"unrelated changes: Other\.code-workspace$"):
            self.check(hub, target)

    def test_a_deleted_by_us_conflict_on_a_workspace_file_is_an_unrelated_change(self) -> None:
        hub, target, git = self.git_target()
        workspace = target / "Other.code-workspace"
        workspace.write_text("{}", encoding="utf-8")
        git("add", workspace.name)
        git("commit", "-q", "-m", "Workspace")
        git("checkout", "-q", "-b", "theirs")
        workspace.write_text('{"folders": []}', encoding="utf-8")
        git("commit", "-q", "-a", "-m", "Theirs")
        git("checkout", "-q", "-")
        git("rm", "-q", workspace.name)
        git("commit", "-q", "-m", "Ours")
        merge = subprocess.run(
            ["git", "-C", str(target), "merge", "-q", "theirs"], capture_output=True, check=False
        )
        self.assertNotEqual(0, merge.returncode)
        self.assertIn(("DU", workspace.name), carry.git_status_records(target))
        self.assertTrue(workspace.is_file())
        with self.assertRaisesRegex(carry.CarryError, r"unrelated changes: Other\.code-workspace$"):
            self.check(hub, target)

    def test_an_intent_to_add_workspace_file_is_an_owned_root(self) -> None:
        hub, target, git = self.git_target()
        (target / "Other.code-workspace").write_text("{}", encoding="utf-8")
        git("add", "--intent-to-add", "Other.code-workspace")
        self.assertIn((" A", "Other.code-workspace"), carry.git_status_records(target))
        self.assertEqual(0, self.check(hub, target))

    def test_a_branch_with_no_commit_owns_its_workspace_file(self) -> None:
        target = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        git_repository(target)
        (target / "Other.code-workspace").write_text("{}", encoding="utf-8")
        plan = carry.plan_workspace(carry.ROOT, target, {"name": "Demo"}, set())
        self.assertEqual(
            [(target / "Other.code-workspace").resolve()], carry.owned_workspaces(target, plan)
        )

    @requires_symlink
    def test_a_symlinked_workspace_name_does_not_own_its_target(self) -> None:
        hub, target, _ = self.git_target()
        (target / "Other.code-workspace").symlink_to("notes.txt")
        (target / "notes.txt").write_text("edited\n", encoding="utf-8")
        self.assertEqual(["Other.code-workspace"], carry.root_workspaces(target))
        with self.assertRaisesRegex(carry.CarryError, r"unrelated changes: .*\bnotes\.txt$"):
            self.check(hub, target)

    @requires_symlink
    def test_a_directory_link_with_the_new_workspace_name_owns_nothing(self) -> None:
        hub, target, git = self.git_target()
        (target / "src").mkdir()
        (target / "src" / "code.txt").write_text("code\n", encoding="utf-8")
        git("add", "src/code.txt")
        git("commit", "-q", "-m", "Source")
        (target / "Demo.code-workspace").symlink_to("src", target_is_directory=True)
        (target / "src" / "code.txt").write_text("edited\n", encoding="utf-8")
        self.assertEqual([], carry.root_workspaces(target))
        with self.assertRaisesRegex(carry.CarryError, r"unrelated changes: .*\bsrc/code\.txt"):
            self.check(hub, target)

    def test_a_file_that_appears_after_the_plan_is_not_overwritten(self) -> None:
        root = self.target()
        plan = carry.plan_workspace(carry.ROOT, root, {"name": "ExampleRepo"}, set())
        (root / "ExampleRepo.code-workspace").write_bytes(b"mine")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(carry.carry_workspace("apply", root, plan))
        self.assertEqual(b"mine", (root / "ExampleRepo.code-workspace").read_bytes())

    def test_a_directory_in_the_way_of_the_new_file_is_refused(self) -> None:
        root = self.target()
        plan = carry.plan_workspace(carry.ROOT, root, {"name": "ExampleRepo"}, set())
        (root / "ExampleRepo.code-workspace").mkdir()
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(carry.CarryError):
            carry.carry_workspace("apply", root, plan)

    def test_a_directory_with_the_name_is_not_a_workspace_file(self) -> None:
        root = self.target()
        (root / "Dir.code-workspace").mkdir()
        self.assertEqual([], carry.root_workspaces(root))

    def test_run_refuses_an_unsafe_name_before_it_writes_any_tree(self) -> None:
        root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        hub = root / "hub"
        (hub / "src").mkdir(parents=True)
        (hub / "src" / "carried.txt").write_text("hub", encoding="utf-8")
        (hub / "registry").mkdir()
        (hub / "registry" / "repos.json").write_text("{}", encoding="utf-8")
        (hub / "spec").mkdir()
        tree = {
            "source": "src",
            "target": "dst",
            "fidelity": "verbatim-tree",
            "appliesTo": "*",
            "include": ["**/*"],
        }
        (hub / "spec" / "files.json").write_text(json.dumps({"trees": [tree]}), encoding="utf-8")
        target = root / "repo"
        target.mkdir()
        with (
            mock.patch.object(carry, "verify_hub", return_value="0" * 40),
            mock.patch.object(carry, "resolve_repo", return_value={"name": "a/b", "types": []}),
            mock.patch.object(carry, "verify_target"),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(carry.CarryError),
        ):
            carry.run("apply", "Demo", target, hub)
        self.assertEqual([], list(target.iterdir()))

    def test_an_unsafe_entry_name_is_refused(self) -> None:
        for name in ("../x", "a/b", "", None):
            with self.subTest(name=name), self.assertRaises(carry.CarryError):
                carry.plan_workspace(carry.ROOT, self.target(), {"name": name}, set())


class CarryStatusTests(unittest.TestCase):
    """The porcelain parser carry.py and the CLI usage gate share."""

    def repository(self) -> pathlib.Path:
        root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        git = git_repository(root)
        (root / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
        (root / "moved.txt").write_text("moved\n", encoding="utf-8")
        (root / "edited.txt").write_text("edited\n", encoding="utf-8")
        git("add", ".gitignore", "moved.txt", "edited.txt")
        git("commit", "-q", "-m", "Example")
        git("mv", "moved.txt", "renamed.txt")
        (root / "edited.txt").write_text("changed\n", encoding="utf-8")
        (root / "new.txt").write_text("new\n", encoding="utf-8")
        (root / "ignored.txt").write_text("ignored\n", encoding="utf-8")
        return root

    def test_records_pair_each_path_with_its_status(self) -> None:
        root = self.repository()
        self.assertEqual(
            sorted(carry.git_status_records(root)),
            [(" M", "edited.txt"), ("??", "new.txt"), ("R ", "moved.txt"), ("R ", "renamed.txt")],
        )
        records = carry.git_status_records(root)
        destination = records.index(("R ", "renamed.txt"))
        self.assertEqual(records[destination + 1], ("R ", "moved.txt"))

    def test_ignored_paths_are_listed_only_when_asked(self) -> None:
        root = self.repository()
        self.assertNotIn("ignored.txt", carry.git_status_paths(root))
        self.assertIn(("!!", "ignored.txt"), carry.git_status_records(root, ignored=True))

    def test_paths_keep_both_sides_of_a_rename(self) -> None:
        root = self.repository()
        self.assertEqual(
            sorted(carry.git_status_paths(root)),
            ["edited.txt", "moved.txt", "new.txt", "renamed.txt"],
        )

    def test_a_malformed_or_incomplete_record_is_refused(self) -> None:
        for output, message in (
            (b"?? \0", "malformed"),
            (b"??new.txt\0", "malformed"),
            (b"R  renamed.txt\0", "incomplete rename"),
        ):
            with self.subTest(output=output):
                listed = subprocess.CompletedProcess([], 0, stdout=output, stderr=b"")
                with (
                    mock.patch.object(carry.subprocess, "run", return_value=listed),
                    self.assertRaisesRegex(carry.CarryError, message),
                ):
                    carry.git_status_records(pathlib.Path("."))

    def test_a_failed_status_is_refused(self) -> None:
        failed = subprocess.CompletedProcess([], 128, stdout=b"", stderr=b"not a git repository")
        with (
            mock.patch.object(carry.subprocess, "run", return_value=failed),
            self.assertRaisesRegex(carry.CarryError, "not a git repository"),
        ):
            carry.git_status_paths(pathlib.Path("."))


class CarryImportTests(unittest.TestCase):
    def test_importing_handoff_imports_no_markdown_reader(self) -> None:
        """`scripts/handoff.py` runs under a plain python3 and imports carry for `normalize_eol` alone.

        So the region reader, and the markdown-it-py it imports, load only when a region is read.
        A name the interpreter already holds at startup is a boundary rather than a finding.
        """
        before, after = import_delta(pathlib.Path(carry.__file__).parent, "handoff")
        if before:
            self.skipTest(
                f"this interpreter imports {', '.join(before)} at startup, so the import delta cannot be read here"
            )
        self.assertEqual(after, [], "importing handoff pulled in a Markdown reader")


if __name__ == "__main__":
    unittest.main()
