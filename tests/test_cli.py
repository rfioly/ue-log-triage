import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from ue_log_triage import make_report, read_log


ROOT = Path(__file__).resolve().parents[1]


def run_cli(*arguments, input_bytes=None):
    return subprocess.run(
        [sys.executable, "-m", "ue_log_triage", *arguments],
        input=input_bytes,
        capture_output=True,
        cwd=ROOT,
        timeout=10,
    )


class CliTests(unittest.TestCase):
    def analyze(self, lines, *options, expected_code=0):
        result = run_cli(
            "-",
            "--format",
            "json",
            *options,
            input_bytes=("\n".join(lines) + "\n").encode("utf-8"),
        )
        self.assertEqual(result.returncode, expected_code, result.stderr)
        return json.loads(result.stdout)["findings"]

    def test_wrapped_repeats_keep_first_location_and_raw_context(self):
        diagnostic = (
            r"C:\Project\Source\Main.cpp(42): error C2065: "
            "'Value': undeclared identifier"
        )
        lines = [
            "UATHelper: Packaging (Windows): Building Demo...",
            f"UATHelper: Packaging (Windows): {diagnostic}",
            "UATHelper: Packaging (Windows): Compile job ended",
            "UATHelper: Packaging (Windows): Other work completed",
            f"UATHelper: Packaging (Windows): LogInit: Display: {diagnostic}",
            "UATHelper: Packaging (Windows): Packaging finished",
        ]

        findings = self.analyze(lines, "--context", "1")

        self.assertEqual(len(findings), 1)
        finding = findings[0]
        self.assertEqual(finding["category"], "compile")
        self.assertEqual(finding["severity"], "error")
        self.assertIn("C2065", finding["message"])
        self.assertEqual(finding["line"], 2)
        self.assertEqual(finding["count"], 2)
        self.assertEqual(
            finding["context"],
            [{"line": number, "text": line} for number, line in enumerate(lines[:3], 1)],
        )

    def test_reports_compiler_cook_and_missing_package_diagnostics(self):
        lines = [
            "c1xx: fatal error C1083: Cannot open include file: 'Missing.h'",
            "/Project/Source/Demo.cpp:10:4: error: use of undeclared identifier 'Value'",
            "UATHelper: Cooking (Windows): LogCook: Error: "
            "Failed to save package /Game/Maps/Demo",
            "LogLinker: Warning: VerifyImport: Failed to load package for import object "
            "'Package /Game/Missing'",
            "PackagingResults: Error: Unknown Cook Failure",
            "AutomationTool exiting with ExitCode=25 (Error_UnknownCookFailure)",
        ]

        findings = self.analyze(
            lines, "--context", "0", "--fail-on-findings", expected_code=1
        )

        self.assertEqual(
            {(item["line"], item["category"], item["severity"]) for item in findings},
            {
                (1, "compile", "error"),
                (2, "compile", "error"),
                (3, "cook", "error"),
                (4, "missing_asset", "warning"),
            },
        )
        for item in findings:
            line = item["line"]
            self.assertEqual(item["context"], [{"line": line, "text": lines[line - 1]}])

    def test_multiline_asset_diagnostics_group_only_identical_references(self):
        prefix = "UATHelper: Packaging (Windows): "
        body = "Content is missing from cook. Source package referenced an object in target package."
        details_a = [
            "Source package: /Game/Maps/Demo",
            "Target package: /Game/Assets/A",
            "Referenced object: /Game/Assets/A.A",
        ]
        details_b = [
            "Source package: /Game/Maps/Demo",
            "Target package: /Game/Assets/B",
            "Referenced object: /Game/Assets/B.B",
        ]
        lines = [
            prefix + "LogCook: Error: " + body,
            *(prefix + line for line in details_a),
            prefix + "LogCook: Error: " + body,
            *(prefix + line for line in details_b),
            prefix + "LogInit: Display: LogCook: Error: " + body,
            *(prefix + "LogInit: Display: " + line for line in details_a),
        ]

        findings = self.analyze(lines, "--context", "0")

        self.assertEqual(len(findings), 2)
        by_line = {item["line"]: item for item in findings}
        self.assertEqual(set(by_line), {1, 5})
        self.assertEqual({item["category"] for item in findings}, {"missing_asset"})
        self.assertEqual((by_line[1]["count"], by_line[1]["details"]), (2, details_a))
        self.assertEqual((by_line[5]["count"], by_line[5]["details"]), (1, details_b))

    def test_nonzero_uat_exit_is_reported_alongside_warnings(self):
        findings = self.analyze(
            [
                "LogCook: Warning: Unable to find package for cooking /Game/Missing",
                "AutomationTool exiting with ExitCode=25 (Error_UnknownCookFailure)",
            ]
        )

        self.assertEqual(
            {(item["category"], item["severity"]) for item in findings},
            {("missing_asset", "warning"), ("packaging", "error")},
        )

    def test_interleaved_packaging_results_echoes_keep_asset_details(self):
        header = "Content is missing from cook. The referenced package is marked NeverCook."
        details = [
            "Source package: /Game/Maps/Demo",
            "Target package: /Game/Assets/A",
            "Referenced object: /Game/Assets/A.A",
        ]
        lines = [
            "LogInit: Display: LogCook: Error: " + header,
            "PackagingResults: Error: " + header,
        ]
        for detail in details:
            lines.extend(["LogInit: Display: " + detail, "PackagingResults: Error: " + detail])

        findings = self.analyze(lines)

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["details"], details)
        self.assertEqual(findings[0]["count"], 2)

    def test_cook_asset_fields_preserve_package_roles_and_subobject_path(self):
        findings = self.analyze(
            [
                "LogCook: Error: Content is missing from cook. Source package referenced an "
                "object in target package but the object was stripped out of the target package when saved.",
                "    Source package: /Game/Maps/Demo",
                "    Target package: /MyPlugin/VFX/NS_Sparks",
                "    Referenced object: /MyPlugin/VFX/NS_Sparks.NS_Sparks:NiagaraDataInterface_0.Overrides",
            ],
            "--context", "0",
        )

        self.assertEqual(
            findings[0]["assets"],
            {
                "paths": ["/Game/Maps/Demo", "/MyPlugin/VFX/NS_Sparks"],
                "source_package": "/Game/Maps/Demo",
                "target_package": "/MyPlugin/VFX/NS_Sparks",
                "referenced_object": "/MyPlugin/VFX/NS_Sparks.NS_Sparks:NiagaraDataInterface_0.Overrides",
            },
        )

    def test_only_recognizes_package_paths_in_asset_messages(self):
        findings = self.analyze(
            [
                "LogLinker: Warning: Failed to load package '/MyPlugin/Props/Tray.Tray' referenced by "
                "StaticMesh'/Engine/BasicShapes/Cube.Cube' from /game/道具/灯.灯 and /Game/道具/灯.灯. "
                "Disk paths: C:/Game/Project/Source/Main.cpp, /tmp/Editor/Content/Tray.uasset, "
                "//server/share/Content/Tree, https://example.com/Game/NotAnAsset, /Script/Engine.Actor.",
            ]
        )

        self.assertEqual(
            findings[0]["assets"],
            {
                "paths": ["/MyPlugin/Props/Tray", "/Engine/BasicShapes/Cube", "/Game/道具/灯"],
                "source_package": None,
                "target_package": None,
                "referenced_object": None,
            },
        )

    def test_python_report_matches_versioned_cli_report(self):
        log = ROOT / "examples" / "packaging.log"
        result = run_cli(str(log), "--format", "json", "--context", "0")

        self.assertEqual(result.returncode, 0, result.stderr)
        with log.open("rb") as buffer:
            report = make_report(read_log(buffer, encoding=None, context_size=0), str(log))

        self.assertEqual(report, json.loads(result.stdout))
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(report["source"], str(log))
        self.assertEqual(report["findings"][0]["assets"]["paths"], [])

    def test_successful_log_returns_no_findings(self):
        findings = self.analyze(
            [
                "LogCook: Display: Cooking complete, 0 errors",
                "LogTemp: Warning: The word error appears in this unrelated warning",
                "AutomationTool exiting with ExitCode=0 (Success)",
            ],
            "--fail-on-findings",
        )

        self.assertEqual(findings, [])

    def test_reads_utf16_with_bom_from_a_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "Packaging Output.log"
            log = (
                "Packaging started\r\n"
                "LogCook: Error: Failed to save package /Game/Maps/Demo\r\n"
            )
            path.write_bytes(log.encode("utf-16"))
            result = run_cli(str(path), "--format", "json")

        self.assertEqual(result.returncode, 0, result.stderr)
        findings = json.loads(result.stdout)["findings"]
        self.assertEqual(
            [(item["line"], item["category"]) for item in findings], [(2, "cook")]
        )

    def test_reports_unreadable_input_as_cli_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "missing.log"
            result = run_cli(str(path))

        self.assertEqual(result.returncode, 2)
        self.assertIn(b"missing.log", result.stderr)

    def test_rejects_negative_context(self):
        result = run_cli("-", "--context", "-1", input_bytes=b"")

        self.assertEqual(result.returncode, 2)
        self.assertIn(b"--context", result.stderr)


if __name__ == "__main__":
    unittest.main()
