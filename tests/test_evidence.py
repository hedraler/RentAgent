import json

import pytest

from deploy import evidence


def run(root, command):
    return evidence.main([command, "--runtime", str(root), "--reports", str(root / "reports")])


def test_evidence_limits_exports_to_test_reports(tmp_path):
    with pytest.raises(SystemExit):
        run(tmp_path, "cost")
    assert not list(tmp_path.iterdir())


def junit_files(root):
    (root / "final-pytest.xml").write_text(
        """<testsuites><testsuite tests="4" errors="1" skipped="1" failures="1"
          time="3" hostname="private-host" name="/private-path">
          <testcase classname="/private-class" name="test_evidence_limits_exports_to_test_reports[private-param]"
            time="0.12"><system-out>private-stdout</system-out></testcase>
          <testcase name="test_private_name" time="0"><skipped message="private-skip"/></testcase>
          <testcase name="private-username" time="0"><error>Exception</error></testcase>
          <testcase name="private-address" time="2"><failure>private-data</failure></testcase>
        </testsuite></testsuites>""",
        encoding="utf-8",
    )
    for name in ("ui-release.xml", "ui-cloud.xml", "ui-standalone.xml"):
        (root / name).write_text(
            """<testsuites tests="1" time="0.8"><testsuite tests="1" time="0.6">
            <testcase time="0.5" name="desktop • change filters, compare and reset">
              <system-err>private-trace</system-err>
            </testcase></testsuite></testsuites>""",
            encoding="utf-8",
        )


def test_junit_whitelist_and_overlapping_runs(tmp_path):
    junit_files(tmp_path)
    assert run(tmp_path, "tests") == 0
    data = (tmp_path / "reports/tests.json").read_text("utf-8")
    md = (tmp_path / "reports/tests.md").read_text("utf-8")
    for secret in ("private", "Exception", "hostname", "system-err"):
        assert secret not in data + md
    report = json.loads(data)
    assert "total" not in report and "不跨套件合计" in md
    suite, *browser = report["suites"]
    assert suite["tests"] == 4
    assert suite["passed"] == suite["errors"] == suite["skipped"] == suite["failures"] == 1
    assert suite["cases"][0] == {
        "name": "test_evidence_limits_exports_to_test_reports",
        "result": "passed",
        "seconds": 0.12,
    }
    assert len(browser) == 3
    assert all(s["tests"] == 1 and s["seconds"] == 0.8 for s in browser)
    assert all(s["cases"][0]["name"].startswith("desktop •") for s in browser)


@pytest.mark.parametrize(
    "xml",
    [
        None,
        "<testsuite>",
        '<testsuite tests="0" time="0"/>',
        '<testsuite tests="1" failures="1" time="1"><testcase time="1"/></testsuite>',
    ],
)
def test_invalid_or_missing_suite_preserves_history(tmp_path, xml):
    junit_files(tmp_path)
    path = tmp_path / "ui-release.xml"
    if xml is None:
        path.unlink()
    else:
        path.write_text(xml, encoding="utf-8")
    reports = tmp_path / "reports"
    reports.mkdir()
    for name in ("tests.json", "tests.md"):
        (reports / name).write_text("previous", encoding="utf-8")
    assert run(tmp_path, "tests") == 1
    assert all(p.read_text("utf-8") == "previous" for p in reports.iterdir())
