#!/usr/bin/env python3
"""Drive the NuGet package consume check's pure logic against constructed packages.

Nothing here runs dotnet. The packages are zips holding only the entries the static shape check
reads, and the end-to-end proof is the hub's own self-test job in test-pull-request.yml.

Run as `python3 tests/test_package_consume_nuget.py`, or under `python3 -m unittest discover -s tests`.
"""

from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / ".github/actions/package-consume-nuget")
)
import package_consume_nuget as pcn

NUSPEC = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://schemas.microsoft.com/packaging/2013/05/nuspec.xsd">
  <metadata>
    <id>Contoso.Widget</id>
    <version>{version}</version>
    <dependencies>{groups}</dependencies>
  </metadata>
</package>
"""


def build_package(
    directory: Path,
    folders: tuple[str, ...] = ("net10.0", "net11.0"),
    version: str = "1.2.3",
    groups: tuple[str, ...] = ("net10.0", "net11.0"),
    symbols: bool = True,
) -> Path:
    package = directory / f"Contoso.Widget.{version}.nupkg"
    group_xml = "".join(f'<group targetFramework="{g}" />' for g in groups)
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("Contoso.Widget.nuspec", NUSPEC.format(version=version, groups=group_xml))
        for folder in folders:
            archive.writestr(f"lib/{folder}/Contoso.Widget.dll", b"dll")
    if symbols:
        (directory / f"Contoso.Widget.{version}.snupkg").write_bytes(b"symbols")
    return package


def shape(directory: Path, package: Path, **overrides: object) -> dict[str, bool]:
    report = pcn.Report()
    arguments: dict[str, object] = {
        "frameworks": ["net10.0", "net11.0"],
        "version": "1.2.3",
        "symbols_expected": True,
        "symbol_format": "snupkg",
    }
    arguments.update(overrides)
    with contextlib.redirect_stdout(io.StringIO()):
        pcn.static_shape(package, report=report, **arguments)  # type: ignore[arg-type]
    return {r.check: r.ok for r in report.results}


class NormalizeTests(unittest.TestCase):
    def test_spellings_meet_at_the_folder_name(self) -> None:
        cases = {
            "net10.0": "net10.0",
            "NET10.0": "net10.0",
            ".NETCoreApp,Version=v10.0": "net10.0",
            ".NETCoreApp,Version=v3.1": "netcoreapp3.1",
            ".NETStandard2.0": "netstandard2.0",
            ".NETStandard,Version=v2.1": "netstandard2.1",
            ".NETFramework4.8": "net48",
            "net10.0-windows7.0": "net10.0-windows",
            "net10.0-windows": "net10.0-windows",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(pcn.normalize_tfm(raw), expected)

    def test_declared_frameworks_prefers_the_plural_and_drops_duplicates(self) -> None:
        self.assertEqual(
            pcn.declared_frameworks(
                {"TargetFrameworks": "net10.0;net11.0;net10.0", "TargetFramework": ""}
            ),
            ["net10.0", "net11.0"],
        )
        self.assertEqual(pcn.declared_frameworks({"TargetFramework": "net10.0"}), ["net10.0"])
        self.assertEqual(pcn.declared_frameworks({}), [])

    def test_expected_attribute(self) -> None:
        self.assertEqual(pcn.expected_attribute("net11.0"), ".NETCoreApp,Version=v11.0")
        self.assertEqual(pcn.expected_attribute("netstandard2.0"), ".NETStandard,Version=v2.0")
        self.assertIsNone(pcn.expected_attribute("net48"))


class PlanTests(unittest.TestCase):
    def test_global_line_goes_first_and_the_rest_follow_newest_first(self) -> None:
        self.assertEqual(pcn.plan_versions(["net10.0", "net11.0"], "11.0"), ["11.0", "10.0"])
        self.assertEqual(pcn.plan_versions(["net10.0", "net11.0"], "10.0"), ["10.0", "11.0"])

    def test_a_global_line_the_project_does_not_declare_is_still_installed(self) -> None:
        self.assertEqual(pcn.plan_versions(["net10.0"], "11.0"), ["11.0", "10.0"])

    def test_without_a_global_json_the_newest_declared_line_leads(self) -> None:
        self.assertEqual(pcn.plan_versions(["net10.0", "net11.0"], None), ["11.0", "10.0"])

    def test_nothing_declared_and_no_global_json_leaves_the_fallback_to_the_action(self) -> None:
        self.assertEqual(pcn.plan_versions(["netstandard2.0", "net48"], None), [])

    def test_global_json_line_reads_comments_and_missing_versions(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "global.json"
            self.assertIsNone(pcn.global_json_line(path))
            path.write_text(
                '// pinned\n{"sdk": {"version": "10.0.404", "rollForward": "latestFeature"}}'
            )
            self.assertEqual(pcn.global_json_line(path), "10.0")
            path.write_text('{"sdk": {"rollForward": "latestMajor"}}')
            self.assertIsNone(pcn.global_json_line(path))
            path.write_text("{ not json")
            self.assertIsNone(pcn.global_json_line(path))


class StaticShapeTests(unittest.TestCase):
    def test_a_correct_package_passes_every_check(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            result = shape(directory, build_package(directory))
        self.assertEqual(len(result), 4)
        self.assertTrue(all(result.values()), result)

    def test_a_missing_lib_folder_fails(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            result = shape(directory, build_package(directory, folders=("net10.0",)))
        self.assertFalse(result["lib folders equal declared frameworks"])

    def test_an_extra_lib_folder_fails(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            result = shape(
                directory, build_package(directory, folders=("net10.0", "net11.0", "net9.0"))
            )
        self.assertFalse(result["lib folders equal declared frameworks"])

    def test_a_wrong_nuspec_version_fails_and_build_metadata_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            package = build_package(directory, version="1.2.4")
            self.assertFalse(shape(directory, package)["nuspec version equals the build version"])
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            package = build_package(directory, version="1.2.3-gabc123")
            result = shape(directory, package, version="1.2.3-gabc123+0f0f")
            self.assertTrue(result["nuspec version equals the build version"])

    def test_a_missing_dependency_group_fails(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            result = shape(directory, build_package(directory, groups=("net10.0",)))
        self.assertFalse(result["dependency group per framework"])

    def test_dependency_groups_in_the_long_spelling_count(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            package = build_package(
                directory, groups=(".NETCoreApp,Version=v10.0", ".NETCoreApp,Version=v11.0")
            )
            self.assertTrue(shape(directory, package)["dependency group per framework"])

    def test_a_missing_symbol_package_fails_only_where_symbols_are_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            package = build_package(directory, symbols=False)
            self.assertFalse(shape(directory, package)["symbol package exists"])
            self.assertNotIn(
                "symbol package exists", shape(directory, package, symbols_expected=False)
            )

    def test_the_symbol_package_name_follows_the_format(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            package = build_package(directory)
            self.assertFalse(
                shape(directory, package, symbol_format="symbols.nupkg")["symbol package exists"]
            )


class AssetsTests(unittest.TestCase):
    @staticmethod
    def assets(folder: str, extra: tuple[str, ...] = ()) -> dict[str, object]:
        runtime: dict[str, object] = {
            f"lib/{folder}/Contoso.Widget.dll": {},
            **{f"lib/{x}/Contoso.Widget.dll": {} for x in extra},
        }
        return {
            "targets": {
                ".NETCoreApp,Version=v10.0": {
                    "Contoso.Widget/1.2.3": {"compile": runtime, "runtime": runtime}
                }
            }
        }

    def test_the_resolved_folder_and_assembly_are_read(self) -> None:
        self.assertEqual(
            pcn.resolved_folder(self.assets("net10.0"), "contoso.widget"),
            ("net10.0", ["Contoso.Widget"]),
        )

    def test_an_ambiguous_or_missing_package_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            pcn.resolved_folder(self.assets("net10.0", ("net11.0",)), "Contoso.Widget")
        with self.assertRaises(ValueError):
            pcn.resolved_folder(self.assets("net10.0"), "Other.Package")
        with self.assertRaises(ValueError):
            pcn.resolved_folder({"targets": {}}, "Contoso.Widget")


class ReportTests(unittest.TestCase):
    def test_a_failure_is_an_escaped_annotation_and_a_table_row(self) -> None:
        report = pcn.Report()
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            report.add("net10.0", "check", False, "a|b\n::error::forged")
        lines = buffer.getvalue().splitlines()
        self.assertEqual(len([line for line in lines if line.startswith("::error::")]), 1)
        self.assertIn("%0A", lines[1])
        self.assertTrue(report.failed)
        self.assertIn("a\\|b", report.table())
        self.assertEqual(len(report.table().splitlines()), 3)


if __name__ == "__main__":
    unittest.main()
