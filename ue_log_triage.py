"""Find likely causes of an Unreal Engine packaging failure in a saved log."""

import argparse
import codecs
import io
import json
import re
import sys
from collections import deque
from dataclasses import asdict, dataclass
from itertools import islice
from typing import Iterable


TIMESTAMP = re.compile(r"^\s*\[\d{4}[.\-]\d{2}[.\-]\d{2}[^\]]*\]\s*(?:\[\s*\d+\s*\]\s*)?")
UAT_PREFIX = re.compile(r"^UATHelper:\s*[^:]+:\s*", re.IGNORECASE)
SUMMARY_PREFIX = re.compile(r"^LogInit:\s*(?:Display|Log):\s*", re.IGNORECASE)
UE_MESSAGE = re.compile(r"^(Log\w+|PackagingResults):\s*(Fatal|Error|Warning):\s*(.+)$", re.IGNORECASE)
COMPILER_ERROR = re.compile(
    r"\b(?:fatal )?error\s+(?:C|CS|LNK|MSB|NETSDK)\d{3,5}\s*:"
    r"|:\d+(?::\d+)?:\s*(?:fatal )?error\s*:"
    r"|^(?:clang(?:\+\+)?(?:\.exe)?|ld(?:\.lld)?|lld-link(?:\.exe)?):\s*(?:fatal )?error\s*:",
    re.IGNORECASE,
)
MISSING_ASSET = re.compile(
    r"(?:can't|cannot|could not|unable to) (?:find|load) (?:the )?(?:file|asset|package|object)\b"
    r"|failed to (?:find|load) (?:package|asset)\b"
    r"|failed to load .+?(?:can't find file|cannot find file|does not exist)"
    r"|content is missing from cook\b",
    re.IGNORECASE,
)
ASSET_DETAIL = re.compile(r"^(Source package|Target package|Referenced object):\s*(?=\S)", re.IGNORECASE)
ASSET_DETAIL_LOOKAHEAD = 7
ASSET_PATH = re.compile(
    r"(?<![\w./:\\-])(?P<package>/(?P<mount>[\w-]+)(?:/[\w-]+)+)"
    r"(?P<object>\.[\w-]+(?::[\w-]+(?:[.:][\w-]+)*)?)?"
    r"(?![\w/\\-]|[.:][\w-])"
)
ASSET_PATH_HINT = re.compile(r"\b(?:package(?: for cooking)?|asset|object)(?:\s+|:\s*)['\"]?$", re.IGNORECASE)
EXPORT_PATH_HINT = re.compile(r"\b[\w-]+'$")
BUILTIN_ASSET_MOUNTS = {"game": "/Game", "engine": "/Engine"}
NON_ASSET_MOUNTS = {"script", "memory", "temp"}
PHYSICAL_EXTENSIONS = {"uasset", "umap", "uexp", "ubulk", "uptnl", "pak", "ucas", "utoc"}
ASSET_DETAIL_KEYS = {
    "source package": "source_package",
    "target package": "target_package",
    "referenced object": "referenced_object",
}
UAT_EXIT = re.compile(r"^(?:AutomationTool exiting with )?ExitCode\s*=\s*(-?\d+)\b", re.IGNORECASE)
WRAPPER_ERROR = re.compile(
    r"^(?:Unknown (?:Cook Failure|Error)|Cook failed|Build failed|AutomationTool was unable to run(?: successfully)?)[.!]?$",
    re.IGNORECASE,
)
COMPILE_CHANNELS = {"logshadercompilers", "logblueprint", "logk2compiler", "logubt"}
ASSET_CHANNELS = {
    "loglinker", "loguobjectglobals", "logstreaming", "logassetregistry", "logcook", "logsavepackage", "packagingresults",
}


@dataclass(frozen=True)
class LogLine:
    line: int
    text: str


@dataclass
class Finding:
    category: str
    severity: str
    message: str
    line: int
    count: int
    context: list[LogLine]
    details: list[str]


def normalize(text: str) -> str:
    text = TIMESTAMP.sub("", text.strip(), count=1)
    text = UAT_PREFIX.sub("", text, count=1)
    return SUMMARY_PREFIX.sub("", text, count=1).strip()


def classify(text: str) -> tuple[str, str, str] | None:
    match = UE_MESSAGE.match(text)
    channel, level, message = match.groups() if match else ("", "", text)
    channel = channel.lower()
    severity = "warning" if level.lower() == "warning" else "error"

    # The editor echoes multiline Cook errors as separate PackagingResults lines.
    if ASSET_DETAIL.match(message):
        return None
    if severity == "error" and (channel in COMPILE_CHANNELS or COMPILER_ERROR.search(message)):
        return "compile", severity, message
    if channel in ASSET_CHANNELS and MISSING_ASSET.search(message):
        return "missing_asset", severity, message
    if channel == "logcook" and severity == "error":
        return "cook", severity, message

    exit_code = UAT_EXIT.match(text)
    wrapper_message = re.sub(r"^ERROR:\s*", "", message, flags=re.IGNORECASE)
    if (exit_code and int(exit_code[1]) != 0) or (
        severity == "error" and WRAPPER_ERROR.fullmatch(wrapper_message)
    ):
        return "packaging", severity, wrapper_message
    return None


def missing_asset_details(message: str, ahead: Iterable[LogLine]) -> list[str]:
    if not message.lower().startswith("content is missing from cook"):
        return []

    details = []
    for record in islice(ahead, ASSET_DETAIL_LOOKAHEAD):
        text = normalize(record.text)
        match = UE_MESSAGE.match(text)
        detail = match[3] if match else text
        if not details and detail == message and match and match[1].lower() == "packagingresults":
            continue
        if not ASSET_DETAIL.match(detail):
            break
        if detail in details:
            continue
        details.append(detail)
        if len(details) == 3:
            break
    return details


def analyze(lines: Iterable[str], context_size: int) -> list[Finding]:
    records = (LogLine(number, text.rstrip("\r\n")) for number, text in enumerate(lines, start=1))
    # Keep enough lookahead for multiline diagnostics even when context is disabled.
    ahead = deque(islice(records, max(context_size, ASSET_DETAIL_LOOKAHEAD) + 1))
    before: deque[LogLine] = deque(maxlen=context_size)
    groups: dict[tuple[str, str, str, tuple[str, ...]], Finding] = {}

    while ahead:
        record = ahead.popleft()
        diagnostic = classify(normalize(record.text))
        if diagnostic:
            category, severity, message = diagnostic
            details = missing_asset_details(message, ahead) if category == "missing_asset" else []
            key = (category, severity, message, tuple(details))
            if key in groups:
                groups[key].count += 1
            else:
                nearby = [*before, record, *islice(ahead, context_size)]
                groups[key] = Finding(category, severity, message, record.line, 1, nearby, details)

        before.append(record)
        following = next(records, None)
        if following is not None:
            ahead.append(following)

    findings = list(groups.values())
    if any(finding.category != "packaging" and finding.severity == "error" for finding in findings):
        findings = [finding for finding in findings if finding.category != "packaging"]
    return sorted(findings, key=lambda finding: (finding.severity != "error", finding.line))


def read_log(raw: io.BufferedReader, encoding: str | None, context_size: int) -> list[Finding]:
    if encoding is None:
        prefix = raw.peek(4)[:4]
        if prefix.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
            encoding = "utf-32"
        elif prefix.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            encoding = "utf-16"
        else:
            encoding = "utf-8-sig"

    stream = io.TextIOWrapper(raw, encoding=encoding)
    try:
        return analyze(stream, context_size)
    finally:
        stream.detach()


def asset_fields(finding: Finding) -> dict[str, str | list[str] | None]:
    paths: dict[str, str] = {}
    fields: dict[str, str | list[str] | None] = dict.fromkeys(ASSET_DETAIL_KEYS.values())

    for text in (finding.message, *finding.details):
        detail = ASSET_DETAIL.match(text)
        for match in ASSET_PATH.finditer(text):
            mount = match["mount"].lower()
            object_suffix = match["object"] or ""
            if mount in NON_ASSET_MOUNTS or object_suffix[1:].lower() in PHYSICAL_EXTENSIONS:
                continue

            prefix = text[max(0, match.start() - 80):match.start()]
            if mount not in BUILTIN_ASSET_MOUNTS and not (
                ASSET_PATH_HINT.search(prefix) or EXPORT_PATH_HINT.search(prefix)
            ):
                continue

            package = match["package"]
            if mount in BUILTIN_ASSET_MOUNTS:
                package = BUILTIN_ASSET_MOUNTS[mount] + package[len(mount) + 1:]
            paths.setdefault(package.casefold(), package)
            if detail:
                key = ASSET_DETAIL_KEYS[detail[1].lower()]
                if fields[key] is None:
                    fields[key] = package + object_suffix if key == "referenced_object" else package

    fields["paths"] = list(paths.values())
    return fields


def make_report(findings: Iterable[Finding], source: str) -> dict[str, object]:
    """Serialize analyzed findings using the JSON CLI report schema."""
    return {
        "schema_version": 1,
        "source": source,
        "findings": [{**asdict(finding), "assets": asset_fields(finding)} for finding in findings],
    }


def print_report(findings: list[Finding], source: str) -> None:
    if not findings:
        print(f"{source}: no recognized packaging diagnostics")
        return

    print(f"{source}: {len(findings)} unique diagnostic(s)")
    for finding in findings:
        print(f"\n[{finding.severity}] {finding.category}, line {finding.line} (x{finding.count})")
        print(f"  {finding.message}")
        for detail in finding.details:
            print(f"  {detail}")
        for record in finding.context:
            marker = ">" if record.line == finding.line else " "
            print(f" {marker} {record.line:>6} | {record.text}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", help="path to the log file, or - to read stdin")
    parser.add_argument("--format", choices=("text", "json"), default="text", help="output format (default: text)")
    parser.add_argument("--context", type=int, default=2, metavar="N", help="lines before and after each diagnostic (default: 2)")
    parser.add_argument("--encoding", help="override log encoding (default: UTF-8 or UTF BOM detection)")
    parser.add_argument("--fail-on-findings", action="store_true", help="exit 1 if any diagnostics are reported")
    args = parser.parse_args(argv)
    if args.context < 0:
        parser.error("--context must be non-negative")
    if args.context >= sys.maxsize:
        parser.error("--context is too large")

    source = "stdin" if args.log == "-" else args.log
    try:
        if args.log == "-":
            findings = read_log(sys.stdin.buffer, args.encoding, args.context)
        else:
            with open(args.log, "rb") as raw:
                findings = read_log(raw, args.encoding, args.context)
    except UnicodeDecodeError as error:
        parser.exit(2, f"{parser.prog}: cannot decode {source}: {error.reason}; specify --encoding\n")
    except (OSError, LookupError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")

    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    if args.format == "json":
        print(json.dumps(make_report(findings, source), indent=2))
    else:
        print_report(findings, source)
    return int(args.fail_on_findings and bool(findings))


if __name__ == "__main__":
    raise SystemExit(main())
