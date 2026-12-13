"""Validate the test evidence emitted by the acceptance runners."""

import sys
from pathlib import Path
from xml.etree import ElementTree


path = Path(sys.argv[1])
expected = int(sys.argv[2]) if len(sys.argv) > 2 else None
try:
    report = ElementTree.parse(path)
    cases = list(report.iter("testcase"))
    failure_tags = ("skipped", "failure", "error")
    failure_attributes = ("skipped", "failures", "errors", "disabled", "pending")
    invalid = any(next(report.iter(tag), None) is not None for tag in failure_tags)
    invalid |= any(
        int(suite.get(attribute, 0))
        for tag in ("testsuites", "testsuite")
        for suite in report.iter(tag)
        for attribute in failure_attributes
    )
except (OSError, ElementTree.ParseError, ValueError) as error:
    raise SystemExit(f"Invalid acceptance report {path.name}: {error}") from error

if invalid or not cases or (expected is not None and len(cases) != expected):
    raise SystemExit(f"Acceptance report {path.name} has incomplete or failing tests ({len(cases)} cases).")
print(f"Acceptance report {path.name} contains {len(cases)} passing tests.")
