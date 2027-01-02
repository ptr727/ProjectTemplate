#!/usr/bin/env python3
"""Drive the audit's `workspace.fragments` check over `.devcontainer/` files with constructed repositories.

Run as `uv run --no-project --with-requirements tests/requirements.txt python tests/test_audit_devcontainer.py`,
or under `-m unittest discover -s tests` the same way.
"""

from __future__ import annotations

import json
import sys
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

import no_live_gh  # noqa: F401

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "spec"))
import audit
import audit_markdown as md
import fidelity_text

sys.path.remove(str(REPO / "spec"))

CATALOG = REPO / "catalog" / "snippets" / "devcontainer"


def recommendations(*names: str) -> list[str]:
    """The extension recommendations the named workspace fragments ask for, in order."""
    out: list[str] = []
    for name in names:
        text = md.checkout_fragment(f"catalog/snippets/vscode/{name}")
        assert text is not None, name
        out.extend(md.fragment_requirements(text)[1])
    return out


def devcontainer(extensions: list[str], **extra: Any) -> str:
    """A devcontainer.json text carrying `extensions` as its VS Code extension list."""
    return json.dumps({"customizations": {"vscode": {"extensions": extensions}}, **extra})


class FakeRun:
    """The slice of an audit run the workspace check reads: a tree, file texts, and selectors."""

    def __init__(self, texts: dict[str, str | None], sel: set[str], tree: Any = True) -> None:
        self.texts = texts
        self.sel = sel
        self.tree = set(texts) if tree is True else tree
        self.workspace_names = sorted(
            p for p in texts if "/" not in p and p.endswith(".code-workspace")
        )

    def read_text(self, path: str) -> str | None:
        return self.texts.get(path)

    def unread(self, family: str, path: str, purpose: str) -> tuple[str, str]:
        return ("DRIFT", f"{family}: could not read {path}")


BASE_WORKSPACE = md.checkout_fragment("catalog/snippets/vscode/base.jsonc") or ""


class DevcontainerCheckCase(unittest.TestCase):
    def check(
        self, texts: dict[str, str | None], *sel: str, tree: Any = True
    ) -> list[tuple[str, str]]:
        """The registered check's findings for a constructed repository, fragments read from this checkout."""
        run = FakeRun({"X.code-workspace": BASE_WORKSPACE, **texts}, set(sel), tree)
        with unittest.mock.patch.object(audit, "canonical_current_text", md.checkout_fragment):
            return audit.check_function(audit.registered_check("workspace.fragments"))(run)

    def test_a_devcontainer_lacking_a_base_extension_is_a_letter_on_a_readable_tree(self) -> None:
        texts: dict[str, str | None] = {
            ".devcontainer/devcontainer.json": devcontainer(recommendations("python.jsonc"))
        }
        self.assertEqual([], self.check(texts, "docs", tree=None))
        got = self.check(texts, "docs")
        self.assertIn(
            (
                "LETTER",
                (
                    "markdown: .devcontainer/devcontainer.json: customizations.vscode.extensions "
                    "must list yzhang.markdown-all-in-one (from base.jsonc)"
                ),
            ),
            got,
        )

    def test_a_devcontainer_workspace_is_held_to_the_fragments_like_the_root_one(self) -> None:
        got = self.check({".devcontainer/devcontainer.code-workspace": "{}"}, "docs")
        self.assertIn(
            (
                "LETTER",
                (
                    "markdown: .devcontainer/devcontainer.code-workspace: "
                    'settings["markdown.extension.toc.levels"] must be "2..3" (from base.jsonc)'
                ),
            ),
            got,
        )
        self.assertEqual([], self.check({".devcontainer/a.code-workspace": BASE_WORKSPACE}, "docs"))

    def test_every_devcontainer_location_is_read_and_nothing_else(self) -> None:
        empty = devcontainer([])
        read = [
            ".devcontainer.json",
            ".devcontainer/devcontainer.json",
            ".devcontainer/x/devcontainer.json",
            ".devcontainer/y.code-workspace",
        ]
        ignored = [
            ".devcontainer/x/y/devcontainer.json",
            "sub/.devcontainer/devcontainer.json",
            ".devcontainer/x/y.code-workspace",
            "sub/y.code-workspace",
        ]
        got = self.check(dict.fromkeys(read + ignored, empty), "docs")
        self.assertEqual(set(read), {g[1].split(": ")[1] for g in got})

    def test_an_unreadable_devcontainer_file_is_a_drift(self) -> None:
        got = self.check({".devcontainer/devcontainer.json": None}, "docs")
        self.assertEqual(
            [("DRIFT", "markdown: could not read .devcontainer/devcontainer.json")], got
        )

    def test_an_unreadable_fragment_is_reported_once_across_both_shapes(self) -> None:
        run = FakeRun(
            {"X.code-workspace": "{}", ".devcontainer/devcontainer.json": devcontainer([])},
            {"docs"},
        )
        got = md.workspace_check_findings(
            run, unittest.mock.Mock(), audit.applies, lambda rel_path: None
        )
        self.assertEqual(
            [
                (
                    "DRIFT",
                    "markdown: the base.jsonc workspace fragment is unreadable from the hub (spec error?)",
                )
            ],
            got,
        )


class DevcontainerFindingsCase(unittest.TestCase):
    def findings(self, path: str, extensions: list[str], *sel: str) -> list[str]:
        return md.devcontainer_findings(path, devcontainer(extensions), set(sel), audit.applies)

    def test_the_catalog_devcontainers_conform_for_their_own_language_with_docker(self) -> None:
        selectors = {"dotnet": "csharp", "python": "python"}
        for directory in sorted(p.name for p in CATALOG.iterdir() if p.is_dir()):
            with self.subTest(directory=directory):
                text = (CATALOG / directory / "devcontainer.json").read_text(encoding="utf-8")
                got = md.devcontainer_findings(
                    f".devcontainer/{directory}/devcontainer.json",
                    text,
                    {selectors[directory], "docker"},
                    audit.applies,
                )
                self.assertEqual([], got)

    def test_the_container_language_table_names_the_catalog_containers_and_fragments(self) -> None:
        self.assertEqual(
            {p.name for p in CATALOG.iterdir() if p.is_dir()}, set(md.CONTAINER_LANGUAGES)
        )
        names = {n for n, _ in md.WORKSPACE_FRAGMENTS}
        self.assertLessEqual(set(md.CONTAINER_LANGUAGES.values()), names)

    def test_a_language_container_takes_its_own_language_alone(self) -> None:
        own = recommendations("base.jsonc", "python.jsonc")
        sel = ("csharp", "python")
        self.assertEqual([], self.findings(".devcontainer/python/devcontainer.json", own, *sel))
        got = self.findings(".devcontainer/devcontainer.json", own, *sel)
        self.assertEqual(
            [
                f"customizations.vscode.extensions must list {ext} (from dotnet.jsonc)"
                for ext in recommendations("dotnet.jsonc")
            ],
            got,
        )

    def test_a_container_named_for_no_language_takes_each_language_its_types_apply(self) -> None:
        got = self.findings(
            ".devcontainer/tools/devcontainer.json", recommendations("base.jsonc"), "python"
        )
        self.assertEqual(len(recommendations("python.jsonc")), len(got))
        self.assertTrue(all(g.endswith("(from python.jsonc)") for g in got))

    def test_the_docker_extension_is_owed_only_where_the_repo_ships_docker(self) -> None:
        own = recommendations("base.jsonc", "python.jsonc")
        path = ".devcontainer/python/devcontainer.json"
        self.assertEqual(
            [
                (
                    "customizations.vscode.extensions must list ms-azuretools.vscode-docker "
                    "(from docker.jsonc)"
                )
            ],
            self.findings(path, own, "python", "docker"),
        )
        self.assertEqual([], self.findings(path, own, "python"))

    def test_extensions_compare_without_case_and_settings_are_not_compared(self) -> None:
        text = devcontainer(
            [ext.upper() for ext in recommendations("base.jsonc")],
            settings={"files.encoding": "latin1"},
        )
        self.assertEqual(
            [], md.devcontainer_findings(".devcontainer.json", text, {"docs"}, audit.applies)
        )

    def test_a_file_that_does_not_parse_or_lacks_the_list_is_a_finding(self) -> None:
        got = md.devcontainer_findings(".devcontainer.json", "{{", {"docs"}, audit.applies)
        self.assertEqual(["the devcontainer file does not parse as JSON with comments"], got)
        for text in ("{}", '{"customizations": {"vscode": {"extensions": "x"}}}', "[]"):
            with self.subTest(text=text):
                got = md.devcontainer_findings(".devcontainer.json", text, {"docs"}, audit.applies)
                self.assertTrue(got)


class LeftoverKeyCase(unittest.TestCase):
    """A workspace keeping the plain `source.organizeImports` key beside Ruff's scoped one is flagged."""

    LEFTOVER = (
        'settings["[python]"]["editor.codeActionsOnSave"]["source.organizeImports"] '
        "must be removed (from python.jsonc)"
    )

    def workspace(self, actions: dict[str, Any]) -> str:
        base: dict[str, Any] | None = fidelity_text.toc_core().workspace_settings(BASE_WORKSPACE)
        doc: dict[str, Any] = json.loads(json.dumps(base))
        text = md.checkout_fragment("catalog/snippets/vscode/python.jsonc") or ""
        python: dict[str, Any] = fidelity_text.toc_core().workspace_settings(text) or {}
        doc["settings"]["[python]"] = json.loads(json.dumps(python["settings"]["[python]"]))
        doc["settings"]["[python]"]["editor.codeActionsOnSave"].update(actions)
        doc["extensions"]["recommendations"] += python["extensions"]["recommendations"]
        return json.dumps(doc)

    def test_a_leftover_plain_key_is_flagged_whatever_its_value(self) -> None:
        self.assertEqual(
            [], md.workspace_fragment_findings(self.workspace({}), {"python"}, audit.applies)
        )
        for value in ("explicit", "never", None):
            with self.subTest(value=value):
                text = self.workspace({"source.organizeImports": value})
                got = md.workspace_fragment_findings(text, {"python"}, audit.applies)
                self.assertEqual([self.LEFTOVER], got)

    def test_the_leftover_is_judged_only_where_the_python_fragment_applies(self) -> None:
        text = self.workspace({"source.organizeImports": "explicit"})
        self.assertEqual(
            [self.LEFTOVER], md.workspace_fragment_findings(text, {"python"}, audit.applies)
        )
        self.assertEqual([], md.workspace_fragment_findings(text, {"docs"}, audit.applies))


if __name__ == "__main__":
    unittest.main()
