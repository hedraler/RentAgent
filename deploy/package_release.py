"""Build or verify runtime/delivery/RentAgent.zip using only Python 3.11+."""

import argparse
import hashlib
import re
import stat
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo
from zlib import error as ZlibError

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = "RentAgent.zip"
MANIFEST = "SHA256SUMS"
ROOT_FILES = """
.dockerignore .env.example .gitattributes .gitignore compose.yaml Dockerfile pyproject.toml
README.md requirements-dev.txt requirements-vectors.txt requirements.txt run_local.py run_enjoy.py
setup.cmd start-cloud.cmd start-docker.cmd start.cmd stop-docker.cmd stop.cmd
""".split()
REQUIRED = {
    *ROOT_FILES,
    "backend/app.py",
    "backend/enjoy.py",
    "backend/messages.py",
    "backend/booking/platform.py",
    "backend/graph.py",
    "backend/catalog.py",
    "backend/booking/service.py",
    "backend/retrieval/__init__.py",
    "deploy/manage.py",
    "deploy/find-python.cmd",
    "deploy/Dockerfile.web",
    "deploy/nginx.conf",
    "deploy/audit_reports.py",
    "deploy/package_release.py",
    "web/src/main.ts",
    "web/src/App.vue",
    "web/src/Conversation.vue",
    "web/src/useConversation.ts",
    "web/src/conversation.css",
    "web/e2e/chat.ts",
    "web/package.json",
    "web/package-lock.json",
    "web/index.html",
    "fixtures/rules.json",
    "fixtures/units.json",
    "docs/demo.md",
    "docs/openapi-enjoyrent.json",
    "docs/deployment.md",
    "docs/delivery.md",
    "docs/resources.md",
    "docs/showcase.html",
    "docs/parsing.html",
    "evals/diagnostics/view.html",
    "evals/diagnostics/view.py",
    "docs/resume.md",
    "docs/interview.md",
    "reports/acceptance.json",
    "reports/load.json",
    "reports/cost.json",
    "reports/tests.json",
    "reports/diagnostics.json",
    "reports/verified/agent-delivery-http.json",
    "reports/verified/agent-delivery-local.json",
    "reports/verified/from-freeze.patch",
    "reports/retrieval-final.json",
    "docs/demo/rentagent.webm",
    "docs/demo/rentagent-qwen.webm",
}
REPORT = r"[a-z0-9][a-z0-9_-]*\.(?:md|json)"
PYTHON = r"[a-z_][a-z_0-9]*\.py"
# Match a single filename in each listed directory. Never glob the checkout.
RULES = {
    "": "|".join(map(re.escape, ROOT_FILES)),
    "backend": PYTHON,
    "backend/booking": PYTHON,
    "backend/retrieval": PYTHON,
    "deploy": r"(?:manage|package_release|restore_drill|rollback_drill|evidence|audit_reports)\.py|"
    r"compose\.(?:cloud|dev)\.yaml|Dockerfile\.web|nginx\.conf|find-python\.cmd",
    "docs": r"[a-z0-9_-]+\.(?:md|svg|png)|(?:mcp|openapi|openapi-enjoyrent)\.json|(?:review|showcase|parsing)\.html",
    "docs/demo": r"(?:desktop|mobile|qwen-evidence)\.png|rentagent(?:-qwen)?\.webm",
    "evals": PYTHON + r"|[a-z0-9_-]+\.json|showcase\.template\.html",
    "evals/diagnostics": r"(?:__init__|__main__|view)\.py|view\.html",
    "evals/retrieval": PYTHON + r"|[a-z0-9_-]+\.(?:jsonl?|html)",
    "fixtures": r"(?:rules|units|public-places\.example)\.json",
    "tests": r"(?:__init__|conftest|ui_server|test_[a-z_0-9]+)\.py",
    "web": r"index\.html|(?:package(?:-lock)?|tsconfig)\.json|"
    r"(?:vite|playwright(?:\.(?:cloud|compose))?)\.config\.ts",
    "web/src": r"[A-Za-z0-9_-]+\.(?:ts|vue|css)",
    "web/e2e": r"[a-z0-9_-]+\.(?:spec|standalone)\.ts|chat\.ts",
    "reports": REPORT,
    "reports/final": REPORT,
    "reports/release": REPORT,
    "reports/release/parsing": REPORT,
    "reports/variants": REPORT,
    "reports/variants-release": REPORT,
    "reports/verified": REPORT + r"|from-freeze\.patch",
    "reports/verified/parsing": REPORT,
    "reports/pre-delivery": REPORT + r"|from-freeze\.patch",
}
PRIVATE = re.compile(
    r"(?:^|[-_.])(?:private|secrets?|credentials|test-results|trace|raw|junit|playwright-report)"
    r"(?:[-_.]|$)",
    re.I,
)
SKILL = re.compile(r"evals/skills/(?!runtime$|dist$|node_modules$)[a-z0-9_-]+")
SENSITIVE = re.compile(r"(?:^|_)(?:KEY|SECRET|TOKEN|PASSWORD|PASS|PWD|DSN|URL)$", re.I)
TOKEN = re.compile(
    rb"\b(?:sk-|pk-lf-|gh[pousr]_|github_pat_|xox[baprs]-|Bearer[ \t]+)[\w.-]{18,}"
    rb"|\bAKIA[0-9A-Z]{16}\b|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"
    rb"|\b(?:mysql(?:\+\w+)?|rediss?|postgres(?:ql)?)://[^\s/:]*:[^\s${<@/]+@"
    rb"""|(?:API_KEY|SECRET_KEY|WEB_SERVICE_KEY|DB_(?:ROOT_)?PASSWORD|ACCESS_TOKEN)["']?"""
    rb"""[ \t]*[:=][ \t]*["']?[A-Za-z0-9_-]{20,}""",
    re.I,
)


def checked(root: Path, name: str) -> Path:
    """Reject links, including Windows junctions, before descending into a directory."""
    path = root
    for part in name.split("/") if name else ():
        if part in ("", ".", "..") or ":" in part or "\\" in part:
            raise ValueError("unsafe path")
        path /= part
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError("link in release path")
        if not stat.S_ISDIR(info.st_mode) and (
            not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
        ):
            raise ValueError("unsafe file")
    return path


def allowed(name: str) -> bool:
    folder, _, filename = name.rpartition("/")
    if name.startswith("/") or PRIVATE.search(filename):
        return False
    if SKILL.fullmatch(folder):
        return filename == "SKILL.md"
    return bool(re.fullmatch(RULES.get(folder, r"(?!)"), filename))


def sources(root: Path):
    folders = list(RULES)
    skills = checked(root, "evals/skills")
    if skills.exists():
        folders.extend(
            f"evals/skills/{p.name}"
            for p in skills.iterdir()
            if SKILL.fullmatch(f"evals/skills/{p.name}")
        )
    for folder in folders:
        directory = checked(root, folder)
        if directory.is_dir():
            for path in directory.iterdir():
                name = path.relative_to(root).as_posix()
                if allowed(name) and checked(root, name).is_file():
                    yield name


def sensitive_values(data: bytes):
    for line in data.decode("utf-8-sig").splitlines():
        line = line.strip().removeprefix("export ").strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep:
            raise ValueError("invalid environment assignment")
        if SENSITIVE.search(key.strip().strip("'")):
            value = value.strip()
            if value.startswith(("'", '"')):
                value, sep, _ = value[1:].partition(value[0])
                if not sep:
                    raise ValueError("invalid environment quoting")
            else:
                value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
            if value:
                yield value.encode()
                if "://" in value and (password := urlsplit(value).password):
                    yield unquote(password).encode()


def secrets(root: Path) -> set[bytes]:
    values = set()
    for name in (".env", "runtime/compose.env", "runtime/stack.env"):
        path = checked(root, name)
        if path.exists():
            values.update(sensitive_values(path.read_bytes()))
    return values


def inspect(name: str, data: bytes, values: set[bytes]):
    if any(v in data or v in name.encode() for v in values):
        raise ValueError("private value detected")
    if name == ".env.example" and any(sensitive_values(data)):
        raise ValueError("populated environment template")
    # Search printable metadata in demo media too, without interpreting binary as text.
    chunks = (
        (m[0] for m in re.finditer(rb"[\t -~]{12,}", data))
        if name.endswith((".png", ".webm"))
        else (data,)
    )
    for chunk in chunks:
        for match in TOKEN.finditer(chunk):
            if not re.search(
                rb"(?i)\b(?:example|placeholder|dummy|fake|mock|your|test)(?:[_-]|$)", match[0]
            ):
                raise ValueError("possible credential")


def digest_line(name: str, data: bytes) -> bytes:
    return f"{hashlib.sha256(data).hexdigest()}  {name}\n".encode()


def checksum_line(target: Path) -> bytes:
    with target.open("rb") as stream:
        return f"{hashlib.file_digest(stream, 'sha256').hexdigest()}  {ARCHIVE}\n".encode()


def build(root: Path, target: Path, values: set[bytes]):
    names = sorted(sources(root))
    if not REQUIRED.issubset(names):
        raise ValueError("incomplete checkout")
    manifest = bytearray()
    with ZipFile(target, "x") as archive:
        for name in names:
            data = checked(root, name).read_bytes()
            inspect(name, data, values)
            manifest.extend(digest_line(name, data))
            method = ZIP_STORED if name.endswith((".webm", ".png")) else ZIP_DEFLATED
            archive.writestr(ZipInfo(name), data, compress_type=method)
        archive.writestr(ZipInfo(MANIFEST), manifest)
    target.with_suffix(".zip.sha256").write_bytes(checksum_line(target))


def verify(target: Path, values: set[bytes]) -> int:
    if target.with_suffix(".zip.sha256").read_bytes() != checksum_line(target):
        raise ValueError("archive checksum mismatch")
    with ZipFile(target) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or not REQUIRED.union({MANIFEST}).issubset(names):
            raise ValueError("duplicate or missing entries")
        names.remove(MANIFEST)
        manifest = bytearray()
        for name in sorted(names):
            if not allowed(name):
                raise ValueError("unexpected entry")
            data = archive.read(name)  # Full reads also validate the CRC of every entry.
            inspect(name, data, values)
            manifest.extend(digest_line(name, data))
        if archive.read(MANIFEST) != manifest:
            raise ValueError("manifest mismatch")
        return len(names)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true", help="check the existing release only")
    args = parser.parse_args(argv)
    try:
        values = secrets(ROOT)
        target = checked(ROOT, f"runtime/delivery/{ARCHIVE}")
        checksum = checked(ROOT, f"runtime/delivery/{ARCHIVE}.sha256")
        if args.verify:
            count = verify(target, values)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=target.parent) as tmp:
                staged = Path(tmp) / ARCHIVE
                build(ROOT, staged, values)
                count = verify(staged, values)
                staged.replace(target)
                staged.with_suffix(".zip.sha256").replace(checksum)
    except (OSError, ValueError, BadZipFile, RuntimeError, EOFError, ZlibError):
        print("Release failed. Check input files, credentials and checksums.", file=sys.stderr)
        return 1
    print(f"Verified runtime/delivery/{ARCHIVE} and {ARCHIVE}.sha256 ({count} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
