import hashlib
import secrets
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import pytest

from deploy import package_release as release


def put(root, name, data=b"public"):
    path = root / name
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(data)
    return path


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "project"
    monkeypatch.setattr(release, "ROOT", root)
    for name in release.REQUIRED:
        put(root, name)
    put(root, ".env.example", b"RENT_SOURCE=demo\nDASHSCOPE_API_KEY=\nRENT_MYSQL_URL=\n")
    return root


def archive_path(root):
    return root / "runtime/delivery/RentAgent.zip"


def test_allowlist_and_repeatable_from_extracted_copy(project, tmp_path, monkeypatch):
    included = """
    start-cloud.cmd setup.cmd stop.cmd backend/booking/service.py backend/retrieval/index.py
    web/src/App.vue web/e2e/demo.spec.ts web/package-lock.json deploy/package_release.py
    tests/test_package_release.py fixtures/units.json docs/workflow.svg docs/demo/desktop.png
    docs/resources.md docs/interview.md docs/resume.md docs/delivery.md docs/openapi.json
    evals/release_holdout.json evals/retrieval/queries.jsonl evals/retrieval/review.html
    evals/showcase.template.html evals/skills/compare-rentals/SKILL.md reports/usage.md
    reports/release/parsing/summary.json reports/variants-release/comparison.json
    reports/verified/parsing/parsing-dev.json reports/verified/tests.md reports/verified/from-freeze.patch
    """.split()
    ignored = """
    runtime/keys.json .git/config .venv/main.py .env.local backend/__pycache__/cache.py
    web/node_modules/src/App.vue web/dist/index.html web/test-results/trace.json
    web/playwright-report/index.html tests/output.xml reports/private.json reports/trace.json
    reports/tests.xml reports/verified/unknown.patch reports/release/parsing/.env docs/demo/recording.webm docs/archive.zip
    deploy/app.log .npm-cache/test.json tests/test_foo.py.bak unknown.cmd
    evals/skills/node_modules/SKILL.md evals/skills/runtime/SKILL.md reports/junit.json
    """.split()
    for name in included + ignored:
        put(project, name)
    assert release.main([]) == 0
    path = archive_path(project)
    original = path.read_bytes()
    assert (
        path.with_suffix(".zip.sha256").read_bytes()
        == (hashlib.sha256(original).hexdigest() + "  RentAgent.zip\n").encode()
    )
    copy = tmp_path / "copy"
    with ZipFile(path) as archive:
        expected = set(included) | release.REQUIRED
        assert set(archive.namelist()) == expected | {"SHA256SUMS"}
        assert archive.testzip() is None
        assert archive.read("SHA256SUMS") == b"".join(
            f"{hashlib.sha256(archive.read(name)).hexdigest()}  {name}\n".encode()
            for name in sorted(expected)
        )
        archive.extractall(copy)
    monkeypatch.setattr(release, "ROOT", copy)
    assert release.main([]) == release.main(["--verify"]) == 0
    assert original == archive_path(copy).read_bytes()


@pytest.mark.parametrize("config", [".env", "runtime/stack.env", "runtime/compose.env"])
def test_local_secrets_even_in_binary_preserve_previous_release(project, config, capsys):
    value = secrets.token_hex(24).encode()
    put(project, config, b"\xef\xbb\xbfexport RENT_DB_PASSWORD = '" + value + b"' # note\n")
    assert release.main([]) == 0
    target = archive_path(project)
    before = target.read_bytes()
    put(project, "docs/demo/desktop.png", b"\0" + value)
    assert release.main([]) == 1
    assert target.read_bytes() == before
    assert release.main(["--verify"]) == 0
    assert value.decode() not in str(capsys.readouterr())


def test_url_password_and_template_are_protected(project, capsys):
    value = secrets.token_hex(16).encode()
    url = b"mysql" + b"://user:" + value + b"%21@db/db"
    put(project, ".env", b"RENT_MYSQL_URL=" + url)
    put(project, "reports/usage.md", value + b"!")
    assert release.main([]) == 1
    put(project, "reports/usage.md")
    put(project, ".env.example", b"DASHSCOPE_API_KEY=populated")
    assert release.main([]) == 1
    assert value.decode() not in str(capsys.readouterr())
    assert not archive_path(project).exists()


@pytest.mark.parametrize("prefix", [b"sk-", b"Bearer ", b"AMAP_WEB_SERVICE_KEY=", b"ghp_"])
def test_tokens_rejected_but_hashes_and_examples_allowed(project, prefix, capsys):
    random = secrets.token_hex(32).encode()
    put(project, "tests/test_demo.py", b"secrets.token_hex(24)\n# sha256=" + random)
    put(project, "README.md", b"sk-" + b"example-placeholder-value")
    assert release.main([]) == 0
    put(project, "docs/demo.md", prefix + random)
    assert release.main([]) == 1
    assert random.decode() not in str(capsys.readouterr())


@pytest.mark.parametrize("folder", ["evals", "evals/retrieval"])
def test_linked_parent_is_rejected(tmp_path, monkeypatch, folder):
    # Keep every required member available through the link. A missing input
    # must not be the reason the release is rejected.
    project = tmp_path / "project"
    monkeypatch.setattr(release, "ROOT", project)
    outside = tmp_path / "other"
    put(outside, "service.py")
    for name in release.REQUIRED:
        if name.startswith(folder + "/"):
            put(outside, name.removeprefix(folder + "/"))
        else:
            put(project, name)
    put(project, ".env.example", b"RENT_SOURCE=demo")
    link = project / folder
    link.parent.mkdir(exist_ok=True, parents=True)
    assert not link.exists()
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        # Windows without Developer Mode cannot create symlinks. Simulate a junction.
        link.mkdir()
        original = Path.lstat

        def lstat(path):
            if path == link:
                return type("Junction", (), {"st_mode": 0, "st_file_attributes": 1024})()
            return original(path)

        monkeypatch.setattr(Path, "lstat", lstat)
    with pytest.raises(ValueError, match="link"):
        list(release.sources(project))
    assert release.main([]) == 1
    assert not archive_path(project).exists()


@pytest.mark.parametrize(
    "required",
    [
        "start.cmd",
        "deploy/find-python.cmd",
        "docs/delivery.md",
        "web/src/App.vue",
        "backend/app.py",
    ],
)
def test_missing_core_member_aborts_release(project, required):
    (project / required).unlink()
    assert release.main([]) == 1
    assert not archive_path(project).exists()


@pytest.mark.parametrize("name", ["../README.md", "/README.md", "web/../README.md", r"..\x.py"])
def test_unsafe_names_rejected(project, name):
    assert not release.allowed(name)
    with pytest.raises(ValueError):
        release.checked(project, name)


def test_verify_checks_outer_digest_and_member_manifest(project):
    assert release.main([]) == 0
    path = archive_path(project)
    with ZipFile(path) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    entries["README.md"] = b"modified"
    with ZipFile(path, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    with pytest.raises(ValueError, match="archive checksum"):
        release.verify(path, set())
    path.with_suffix(".zip.sha256").write_bytes(release.checksum_line(path))
    with pytest.raises(ValueError, match="manifest"):
        release.verify(path, set())
    assert release.main(["--verify"]) == 1


def test_verify_detects_crc_error_even_if_sidecar_was_recomputed(project):
    marker = secrets.token_bytes(32)
    put(project, "docs/demo/rentagent.webm", marker)
    assert release.main([]) == 0
    path = archive_path(project)
    path.write_bytes(path.read_bytes().replace(marker, b"!" * len(marker)))
    path.with_suffix(".zip.sha256").write_bytes(release.checksum_line(path))
    with pytest.raises(BadZipFile, match="CRC"):
        release.verify(path, set())
    assert release.main(["--verify"]) == 1
