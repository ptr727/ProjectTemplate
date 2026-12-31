#!/usr/bin/env python3
"""spec/audit_develop.py and its callers in spec/audit.py against a real git origin holding `main` and `develop`."""

from __future__ import annotations

import pathlib
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from typing import Any
from unittest import mock

import no_live_gh  # noqa: F401

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "spec"))
import audit
import audit_develop

CLEAN_DOC = "head\n---\nmain region\n---\ntail\n"
# Resolved at import, since the check list is cached from the first read and a case here points ROOT at a temporary checkout.
DRIFT_NOTES_CHECK = audit.check_function(audit.registered_check("registry.driftnotes"))


def region(text: str) -> str | None:
    parts = text.split("---\n")
    return parts[1] if len(parts) == 3 else None


class DevelopCase(unittest.TestCase):
    """A bare origin with `main` and a `develop` ahead of it, and a checkout that has fetched neither branch's tip."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = pathlib.Path(tmp.name)
        self.origin = base / "origin.git"
        work = base / "work"
        self.checkout = base / "checkout"
        self.git(base, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.git(base, "init", "-q", "-b", "main", str(work))
        for key, value in (
            ("user.name", "Example"),
            ("user.email", "example@example.invalid"),
            ("commit.gpgsign", "false"),
        ):
            self.git(work, "config", key, value)
        self.write(work, "src/kept.txt", "kept\n")
        self.write(work, "src/gone.txt", "gone\n")
        self.write(work, "doc.md", CLEAN_DOC)
        self.commit(work, "main one")
        self.git(work, "remote", "add", "origin", str(self.origin))
        self.git(work, "push", "-q", "origin", "main")
        self.git(work, "checkout", "-q", "-b", "develop")
        self.write(work, "doc.md", "head\n---\nintermediate\n---\ntail\n")
        self.commit(work, "develop step")
        self.write(work, "doc.md", "head\n---\ndevelop region\n---\ntail\n")
        self.write(work, "src/new.txt", "added on develop\n")
        self.write(work, "added-only.md", "head\n---\nonly develop\n---\ntail\n")
        (work / "src/gone.txt").unlink()
        self.git(work, "add", "-A")
        self.commit(work, "develop two")
        self.git(work, "push", "-q", "origin", "develop")
        self.git(base, "clone", "-q", str(self.origin), str(self.checkout))
        for cache in (audit_develop.rev, audit_develop.blob_sha, audit_develop.text):
            cache.cache_clear()
            self.addCleanup(cache.cache_clear)
        patch = mock.patch.object(audit, "ROOT", self.checkout)
        patch.start()
        self.addCleanup(patch.stop)

    @staticmethod
    def git(cwd: pathlib.Path, *args: str) -> str:
        done = subprocess.run(
            ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, encoding="utf-8"
        )
        return done.stdout.strip()

    def write(self, root: pathlib.Path, rel: str, text: str) -> None:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")

    def commit(self, root: pathlib.Path, message: str) -> None:
        self.git(root, "add", "-A")
        self.git(root, "commit", "-q", "-m", message)

    def blob(self, ref: str, path: str) -> str:
        return self.git(self.checkout, "rev-parse", f"{ref}:{path}")


class FetchCase(DevelopCase):
    def test_the_fetch_reads_the_named_ref_not_fetch_head(self) -> None:
        real_git = audit_develop._git
        interleaved = []

        def fetch_main_after_each_fetch(
            root: pathlib.Path, *args: str
        ) -> subprocess.CompletedProcess[str]:
            done = real_git(root, *args)
            if args[0] == "fetch":
                interleaved.append(real_git(root, "fetch", "-q", "origin", "main").returncode)
            return done

        with mock.patch.object(audit_develop, "_git", side_effect=fetch_main_after_each_fetch):
            sha, error = audit_develop.fetch(self.checkout, "develop")
        self.assertIsNone(error)
        self.assertEqual([0], interleaved)
        self.assertEqual(self.git(self.checkout, "rev-parse", "origin/develop"), sha)
        self.assertNotEqual(self.git(self.checkout, "rev-parse", "FETCH_HEAD"), sha)
        main, error = audit_develop.fetch(self.checkout, "main")
        self.assertIsNone(error)
        self.assertNotEqual(main, sha)

    def test_a_missing_branch_and_a_missing_remote_report_an_error(self) -> None:
        sha, error = audit_develop.fetch(self.checkout, "no-such-branch")
        self.assertIsNone(sha)
        assert error is not None
        self.assertIn("git fetch origin no-such-branch failed", error)
        bare = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.git(bare, "init", "-q")
        self.assertIsNone(audit_develop.fetch(bare, "develop")[0])
        self.assertIsNone(audit_develop.rev(bare))

    def test_blob_text_and_absence_reads(self) -> None:
        root = self.checkout
        self.assertEqual(
            self.blob("origin/develop", "src/new.txt"), audit_develop.blob_sha(root, "src/new.txt")
        )
        self.assertEqual("added on develop\n", audit_develop.text(root, "src/new.txt"))
        self.assertIsNone(audit_develop.blob_sha(root, "src/gone.txt"))
        self.assertIsNone(audit_develop.text(root, "src/gone.txt"))
        self.assertTrue(audit_develop.absent(root, "src/gone.txt"))
        self.assertFalse(audit_develop.absent(root, "src/new.txt"))
        self.assertIsNone(audit_develop.blob_sha(root, "src"))
        self.assertFalse(audit_develop.absent(root, "src"))

    def test_a_failed_develop_read_is_never_an_absence(self) -> None:
        bare = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.git(bare, "init", "-q")
        self.assertFalse(audit_develop.absent(bare, "anything"))
        self.assertIsNone(audit_develop.blob_sha(bare, "anything"))
        self.assertIsNone(audit_develop.text(bare, "anything"))


class VerbatimCase(DevelopCase):
    def verbatim(
        self, down: str, main: str | None, history: list[str], rel: str = "doc.md", **kw: Any
    ) -> list[tuple[str, str]]:
        with (
            mock.patch.object(audit, "canonical_current_text", return_value=main),
            mock.patch.object(audit, "git_file_history", return_value=history),
        ):
            return audit.check_verbatim("doc", down, rel, **kw)

    def test_a_region_matching_the_develop_tip_is_an_advisory(self) -> None:
        down = "mine\n---\ndevelop region\n---\nother\n"
        got = self.verbatim(down, CLEAN_DOC, [], extract=region)
        self.assertEqual(["ADVISORY"], [k for k, _ in got])
        self.assertIn("ahead of main", got[0][1])

    def test_a_region_absent_on_main_that_develop_added_is_an_advisory(self) -> None:
        down = "mine\n---\ndevelop region\n---\nother\n"
        got = self.verbatim(down, "head\nno region\n", [], extract=region)
        self.assertEqual(["ADVISORY"], [k for k, _ in got])
        self.assertIn("ahead of main", got[0][1])

    def test_a_region_absent_on_main_and_not_matched_on_develop_stays_drift(self) -> None:
        for down, rel in (
            ("mine\n---\ndevelop region\n---\nother\n", "src/new.txt"),
            ("mine\n---\ndevelop region\n---\nother\n", "nowhere.md"),
            ("mine\n---\nother region\n---\nother\n", "doc.md"),
            ("no region downstream\n", "doc.md"),
        ):
            with self.subTest(down=down, rel=rel):
                got = self.verbatim(down, "head\nno region\n", [], rel=rel, extract=region)
                self.assertEqual(["DRIFT"], [k for k, _ in got])
                self.assertIn("region absent in the canonical", got[0][1])

    def test_a_region_absent_on_main_matching_a_past_main_revision_and_develop_stays_stale(
        self,
    ) -> None:
        down = "mine\n---\ndevelop region\n---\nother\n"
        past = "head\n---\ndevelop region\n---\ntail\n"
        got = self.verbatim(down, "head\nno region\n", [past], extract=region)
        self.assertEqual(["DRIFT"], [k for k, _ in got])
        self.assertIn("past hub revision", got[0][1])

    def test_a_copy_matching_a_past_main_revision_and_the_develop_tip_stays_stale(self) -> None:
        develop = audit_develop.text(self.checkout, "doc.md")
        assert develop is not None
        got = self.verbatim(develop, CLEAN_DOC, [develop])
        self.assertEqual(["DRIFT"], [k for k, _ in got])
        self.assertIn("past hub revision", got[0][1])

    def test_develop_history_is_not_consulted(self) -> None:
        got = self.verbatim("head\n---\nintermediate\n---\ntail\n", CLEAN_DOC, [])
        self.assertEqual(["DRIFT"], [k for k, _ in got])
        self.assertIn("matches no past hub revision", got[0][1])

    def test_a_canonical_unreadable_on_main_that_develop_added_is_an_advisory(self) -> None:
        added = audit_develop.text(self.checkout, "added-only.md")
        assert added is not None
        for extract in (None, region):
            with self.subTest(extract=extract):
                got = self.verbatim(added, None, [], rel="added-only.md", extract=extract)
                self.assertEqual(["ADVISORY"], [k for k, _ in got])

    def test_a_canonical_unreadable_on_main_matching_a_past_main_revision_stays_stale(
        self,
    ) -> None:
        added = audit_develop.text(self.checkout, "added-only.md")
        assert added is not None
        for extract in (None, region):
            with self.subTest(extract=extract):
                got = self.verbatim(added, None, [added], rel="added-only.md", extract=extract)
                self.assertEqual(["DRIFT"], [k for k, _ in got])
                self.assertIn("past hub revision", got[0][1])

    def test_a_copy_absent_on_main_matching_only_a_past_main_revision_keeps_its_drift(
        self,
    ) -> None:
        for down, main, rel, extract, want in (
            ("other\n", None, "added-only.md", None, "unreadable from the hub"),
            (
                "a\n---\nold\n---\nb\n",
                "no region\n",
                "doc.md",
                region,
                "region absent in the canonical",
            ),
        ):
            with self.subTest(rel=rel):
                past = down if extract is None else "x\n---\nold\n---\ny\n"
                got = self.verbatim(down, main, [past], rel=rel, extract=extract)
                self.assertEqual(["DRIFT"], [k for k, _ in got])
                self.assertIn(want, got[0][1])

    def test_a_canonical_unreadable_everywhere_or_unequal_keeps_the_drift(self) -> None:
        for down, rel in (
            ("head\n---\nonly develop\n---\ntail\n", "nowhere.md"),
            ("other\n", "added-only.md"),
        ):
            with self.subTest(rel=rel):
                got = self.verbatim(down, None, [], rel=rel)
                self.assertEqual(["DRIFT"], [k for k, _ in got])
                self.assertIn("unreadable from the hub", got[0][1])

    def test_yet_in_a_drift_note_is_flagged_through_the_check(self) -> None:
        entry = {"name": "Widget", "driftNotes": ["Tracked here, yet unfinished."]}
        run = audit.Run(entry, {"types": {"types": {}}}, "o/r", "main", {}, None, None)
        run.findings = [("DRIFT", "x")]
        got = DRIFT_NOTES_CHECK(run)
        self.assertEqual(1, len(got))
        self.assertIn("says 'yet'", got[0][1])


class TreeCase(DevelopCase):
    def findings(
        self,
        entries: dict[str, str],
        include: tuple[str, ...] = ("**/*",),
        in_main_history: tuple[str, str] | None = None,
    ) -> list[tuple[str, str]]:
        declaration = {"source": "src", "target": "dst", "include": list(include), "prune": True}
        run: Any = SimpleNamespace(
            entries=entries,
            spec={"files": {"trees": [declaration]}},
            sel=set(),
            ground="main",
        )
        source = {"kept.txt": "src/kept.txt", "gone.txt": "src/gone.txt"}
        with (
            mock.patch.object(audit, "hub_paths_below", return_value=source),
            mock.patch.object(audit, "applies", return_value=True),
            mock.patch.object(audit, "canonical_blob_sha", return_value="main-blob"),
            mock.patch.object(
                audit,
                "git_blob_in_file_history",
                side_effect=lambda rel, blob, rev=None: (rel, blob) == in_main_history,
            ),
        ):
            return audit.check_tree_verbatim(run)

    def test_added_and_removed_on_develop_are_advisories(self) -> None:
        added = self.blob("origin/develop", "src/new.txt")
        got = self.findings({"dst/kept.txt": "main-blob", "dst/new.txt": added})
        self.assertEqual(
            [
                (
                    "ADVISORY",
                    "dst/gone.txt was removed on hub develop, ahead of main - it clears at the next hub promotion",
                ),
                (
                    "ADVISORY",
                    "dst/new.txt was added on hub develop, ahead of main - it clears at the next hub promotion",
                ),
            ],
            got,
        )

    def test_an_extra_matching_a_past_main_revision_and_develop_stays_stale(self) -> None:
        added = self.blob("origin/develop", "src/new.txt")
        entries = {"dst/kept.txt": "main-blob", "dst/new.txt": added}
        got = self.findings(entries, in_main_history=("src/new.txt", added))
        self.assertIn(
            ("DRIFT", "tree: dst/new.txt matches a past hub revision, not the current canonical"),
            got,
        )
        self.assertNotIn("dst/new.txt was added", " ".join(text for _, text in got))

    def test_an_extra_matching_only_a_past_main_revision_stays_extra(self) -> None:
        entries = {"dst/kept.txt": "main-blob", "dst/old.txt": "old-blob"}
        got = self.findings(entries, in_main_history=("src/old.txt", "old-blob"))
        self.assertIn(("DRIFT", "tree: dst/old.txt is extra under a pruned target"), got)

    def test_other_extras_and_unconfirmed_absences_keep_their_findings(self) -> None:
        got = self.findings({"dst/new.txt": "other-blob", "dst/stray.txt": "stray-blob"})
        self.assertEqual(
            [
                audit_develop.removed_advisory("dst/gone.txt"),
                ("LETTER", "tree: dst/kept.txt is absent on main"),
                ("DRIFT", "tree: dst/new.txt is extra under a pruned target"),
                ("DRIFT", "tree: dst/stray.txt is extra under a pruned target"),
            ],
            got,
        )

    def test_a_target_file_outside_the_include_is_not_an_added_advisory(self) -> None:
        added = self.blob("origin/develop", "src/new.txt")
        got = self.findings({"dst/new.txt": added}, include=("kept.txt", "gone.txt"))
        self.assertIn(("DRIFT", "tree: dst/new.txt is extra under a pruned target"), got)

    def test_a_failed_develop_read_keeps_the_letter(self) -> None:
        with mock.patch.object(audit_develop, "rev", return_value=None):
            got = self.findings({"dst/kept.txt": "main-blob"})
        self.assertIn(("LETTER", "tree: dst/gone.txt is absent on main"), got)


if __name__ == "__main__":
    unittest.main()
