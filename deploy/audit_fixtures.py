"""Recover ignored offline QA inputs exactly as committed before the report cleanup.
No application settings or remote inputs. Never use as new HK benchmark results.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

REV = "8c1c7bb1720c59b762a03d5c41a01b1d04444cbe"
FILES = (
    "reports/verified/agent-delivery-http.json",
    "reports/verified/freeze.json",
    "reports/verified/prospective-review.json",
    "reports/verified/parsing-prospective.json",
    "reports/langfuse-business.json",
    "reports/diagnostics.json",
    "reports/load.json",
    "reports/langfuse.json",
    "reports/retrieval-final.json",
    "reports/acceptance.json",
    "docs/review.html",
    "docs/architecture.svg",
    "docs/workflow.svg",
)


def write_verified(here, name, data, previous=None):
    dest = here / name
    if dest.resolve() != dest or subprocess.run(["git", "check-ignore", "-q", name]).returncode:
        raise RuntimeError("Only ignored QA fixtures are supported")
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as out:
            out.write(data)
    elif dest.read_bytes() != data:
        if previous is None or dest.read_bytes() != previous:
            raise RuntimeError(f"Refusing to replace {name}")
        # Upgrade only the exact ignored historical template exported by this tool.
        write_verified(here, "reports/verified/archive-" + dest.name, previous)
        dest.write_bytes(data)
    print(hashlib.sha256(data).hexdigest(), name)


def prepare() -> None:
    here = Path.cwd()
    if not (here / "tests/test_audit_reports.py").is_file():
        raise SystemExit("Run in the RentAgent project root")
    for name in FILES:
        write_verified(here, name, subprocess.check_output(["git", "show", REV + ":" + name]))
    source = b"".join(
        subprocess.check_output(["git", "show", REV + ":backend/" + name])
        for name in ("parse.py", "constraints.py")
    )
    write_verified(here, "reports/verified/archived-parser.bin", source)
    sys.path.insert(0, str(here))
    from evals.diagnostics.view import render as parser
    from evals.showcase import render as showcase

    # Rebuild offline views with current presentation templates. Preserve the
    # old pages separately when present. The source runs and scores never change.
    for name, render in [("docs/parsing.html", parser), ("docs/showcase.html", showcase)]:
        write_verified(
            here,
            name,
            render().encode(),
            subprocess.check_output(["git", "show", REV + ":" + name]),
        )


if __name__ == "__main__":
    prepare()
