"""Offline subprocess transcripts. No Docker, external services or app imports."""

import ast
import io
import json
import os
import sqlite3
import subprocess
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from deploy import restore_drill as drill

SRC, DST = "a" * 64, "b" * 64
IMAGE = "sha256:" + "c" * 64
ROW = "d" * 64
PRIVATE = b"private-content\x00\n"


def snapshot():
    lines = []
    for name, columns in drill.TABLES.items():
        lines.extend(
            [
                "InnoDB\t" + columns,
                f"{name}\tCREATE TABLE `{name}` (private-ddl)",
            ]
        )
        lines.extend(["0"] if name == "booking_holds" else ["1", ROW])
    return ("\n".join([*lines, "done"]) + "\n").encode()


class RestoreDrill(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.path = root / "reports" / "restore.json"
        self.enterContext(patch.object(drill, "REPORT", self.path))
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "DOCKER_CONTEXT": "private-context",
                    "DOCKER_HOST": "private-host",
                    "RENT_MYSQL_URL": "private-url",
                    "MYSQL_PWD": "private-password",
                },
                clear=True,
            )
        )
        self.enterContext(patch.object(subprocess, "run", side_effect=self.run_docker))
        self.enterContext(patch.object(drill.time, "sleep"))
        self.calls = []
        self.responses = {}
        self.inspects = 0
        self.source_reads = 0

    def run_docker(self, cmd, *, cwd, env, input, stdout, stderr, timeout, check):
        prefix = drill.manage.docker_cli()
        self.assertEqual(cmd[: len(prefix)], prefix)
        self.assertEqual(cwd, drill.manage.ROOT)
        self.assertNotIn("private", repr((cmd, env)))
        self.assertEqual((stdout, stderr), (subprocess.PIPE, subprocess.DEVNULL))
        self.assertGreater(timeout, 0)
        self.assertFalse(check)
        args = cmd[len(prefix) :]
        action = args[0]
        if action == "ps":
            if "--all" in args:
                self.assertIn("id=" + DST, args)
                action, output = "confirm", b""
            else:
                self.assertIn("label=com.docker.compose.project=rentagent-check", args)
                self.assertIn("label=com.docker.compose.service=mysql", args)
                self.assertIn("--no-trunc", args)
                output = SRC.encode()
        elif action == "inspect":
            self.assertIn("--format", args)
            self.assertNotIn("Env", str(args))
            if args[-1] == SRC:
                action, output = "image", ("mysql:8.4 " + IMAGE).encode()
            else:
                self.assertEqual(args[-1], DST)
                self.inspects += 1
                action = f"owner{self.inspects}"
                output = (
                    f"{DST} /rentagent-restore-{self.token} {self.token} {IMAGE} none false tmpfs"
                ).encode()
        elif action == "create":
            self.token = args[args.index("--label") + 1].split("=")[1]
            self.assertRegex(self.token, r"^[0-9a-f]{32}$")
            self.assertIn(f"rentagent-restore-{self.token}", args)
            for arg in (IMAGE, "--pull=never", "--network=none", "--log-driver=none", "--tmpfs"):
                self.assertIn(arg, args)
            for arg in ("-p", "-P", "--publish", "--mount", "-v", "--volume", "--volumes-from"):
                self.assertNotIn(arg, args)
            output = DST.encode()
        elif action in ("start", "rm"):
            self.assertEqual(args[-1], DST)
            if action == "rm":
                self.assertEqual(args, ["rm", "--force", "--volumes", DST])
            output = DST.encode()
        elif action == "exec":
            self.assertIn("--host=127.0.0.1", args)
            self.assertIn("--port=3306", args)
            if "mysqldump" in args:
                self.assertEqual(args[1], SRC)
                self.assertEqual(args[args.index("rent_agent") + 1 :], list(drill.TABLES))
                for arg in (
                    "--single-transaction",
                    "--skip-lock-tables",
                    "--skip-add-drop-table",
                    "--skip-triggers",
                    "--no-tablespaces",
                    "--set-gtid-purged=OFF",
                ):
                    self.assertIn(arg, args)
                action, output = "dump", PRIVATE
            elif input == drill.verification_sql():
                if args[2] == SRC:
                    self.source_reads += 1
                    action = f"source{self.source_reads}"
                else:
                    self.assertEqual(args[2], DST)
                    action = "restored"
                output = snapshot()
            else:
                self.assertEqual(args[1:3], ["-i", DST])
                if input == PRIVATE:
                    action, output = "import", b""
                else:
                    self.assertTrue(input.startswith(b"SELECT COUNT(*)"))
                    action, output = "ready", b"0\n"
        else:
            self.fail("Unexpected Docker action")
        self.calls.append(action)
        override = self.responses.get(action, output)
        if isinstance(override, BaseException):
            raise override
        return subprocess.CompletedProcess(cmd, int(override is None), override or b"", PRIVATE)

    def check_run(self, failure=None, cleanup="REMOVED"):
        stream = io.StringIO()
        with redirect_stdout(stream), redirect_stderr(stream):
            result = drill.main([])
        self.assertEqual(result, int(failure is not None))
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        raw = self.path.read_text(encoding="utf-8")
        for secret in ("private", ROW, SRC, DST, IMAGE):
            self.assertNotIn(secret, raw + stream.getvalue())
        report = json.loads(raw)
        self.assertEqual(report["ok"], failure is None)
        self.assertEqual(report["failure"], failure)
        self.assertEqual(report["cleanup"], cleanup)
        self.assertIn("startedAt", report)
        self.assertIn("endedAt", report)
        self.assertGreaterEqual(report["elapsedSeconds"], 0)
        return report

    def test_round_trip(self):
        report = self.check_run()
        self.assertEqual(
            self.calls,
            [
                "ps",
                "image",
                "create",
                "owner1",
                "start",
                "ready",
                "source1",
                "dump",
                "source2",
                "owner2",
                "import",
                "restored",
                "owner3",
                "rm",
                "confirm",
            ],
        )
        self.assertEqual(set(report["tables"]), set(drill.TABLES))
        for name, table in report["tables"].items():
            count = int(name != "booking_holds")
            self.assertEqual(table["sourceRows"], count)
            self.assertEqual(table["restoredRows"], count)
            self.assertTrue(table["schemaMatches"] and table["countMatches"])
            self.assertIs(table["contentMatches"], True if count else None)

    def test_refuse_ambiguous_source(self):
        self.responses["ps"] = f"{SRC}\n{DST}\n".encode()
        self.check_run("SOURCE_NOT_UNIQUE", "NOT_CREATED")
        self.assertEqual(self.calls, ["ps"])

    def test_refuse_other_image(self):
        self.responses["image"] = b"unrelated"
        self.check_run("SOURCE_IMAGE", "NOT_CREATED")
        self.assertNotIn("create", self.calls)

    def test_refuse_reused_id(self):
        self.responses["create"] = SRC.encode()
        self.check_run("CREATE_ID", "UNCONFIRMED")
        self.assertEqual(self.calls[-1], "create")

    def test_refuse_wrong_label_or_unsafe_mounts(self):
        self.responses.update(owner1=b"unsafe", owner2=b"unsafe")
        self.check_run("TARGET_IDENTITY_OR_ISOLATION", "TARGET_IDENTITY_OR_ISOLATION")
        self.assertNotIn("start", self.calls)
        self.assertNotIn("rm", self.calls)

    def test_refuse_nonempty_target(self):
        self.responses["ready"] = b"1"
        self.check_run("TARGET_NOT_EMPTY")
        self.assertNotIn("dump", self.calls)

    def test_changed_source(self):
        self.responses["source2"] = snapshot().replace(ROW.encode(), b"e" * 64, 1)
        self.check_run("SOURCE_CHANGED")
        self.assertNotIn("import", self.calls)

    def test_refuse_invalid_source_schema(self):
        self.responses["source1"] = snapshot().replace(b"InnoDB", b"MyISAM")
        self.check_run("SOURCE_CHECK_SCHEMA")
        self.assertNotIn("dump", self.calls)

    def test_equal_count_different_content(self):
        self.responses["restored"] = snapshot().replace(ROW.encode(), b"e" * 64, 1)
        session = self.check_run("RESTORE_MISMATCH")["tables"]["sessions"]
        self.assertTrue(session["countMatches"])
        self.assertFalse(session["contentMatches"])

    def test_missing_row_and_changed_ddl(self):
        self.responses["restored"] = (
            snapshot()
            .replace(b"private-ddl", b"another-ddl", 1)
            .replace(b"1\n" + ROW.encode(), b"0", 1)
        )
        session = self.check_run("RESTORE_MISMATCH")["tables"]["sessions"]
        self.assertFalse(session["schemaMatches"])
        self.assertFalse(session["countMatches"])

    def test_private_subprocess_errors(self):
        self.responses["dump"] = subprocess.TimeoutExpired("private-cmd", 1, output=PRIVATE)
        self.check_run("DUMP_TIMEOUT")
        self.assertNotIn("import", self.calls)

    def test_client_failure_and_cleanup_failure(self):
        self.responses.update({"import": None, "rm": None})
        self.check_run("IMPORT", "REMOVE")

    def test_cleanup_cannot_be_assumed(self):
        self.responses["confirm"] = DST.encode()
        self.check_run("CLEANUP", "TARGET_REMAINS")

    def test_changed_ownership_blocks_deletion(self):
        self.responses["owner3"] = b"unrelated"
        self.check_run("CLEANUP", "TARGET_IDENTITY_OR_ISOLATION")
        self.assertNotIn("rm", self.calls)

    def test_interrupt_during_import(self):
        self.responses["import"] = KeyboardInterrupt()
        self.check_run("INTERRUPTED")
        self.assertIn("rm", self.calls)


def test_schema():
    # Cross-check field coverage and deterministic ordering without loading application code.
    source = (drill.manage.ROOT / "backend/storage.py").read_text("utf-8")
    schema = next(
        ast.literal_eval(node.value)
        for node in ast.parse(source).body
        if isinstance(node, ast.Assign) and node.targets[0].id == "_TABLES"
    )
    assert len(schema) == 9 and set(schema) == set(drill.TABLES)
    sql = drill.verification_sql().decode()
    assert "READ ONLY" in sql
    with closing(sqlite3.connect(":memory:")) as db:
        for name, definition in schema.items():
            db.execute(f"CREATE TABLE {name} ({definition})")
            columns = list(db.execute(f"PRAGMA table_info({name})"))
            assert ",".join(row[1] for row in columns) == drill.TABLES[name]
            fields = ",".join(f"`{row[1]}`" for row in columns)
            primary = ",".join(f"`{row[1]}`" for row in columns if row[5])
            assert f"JSON_ARRAY({fields})" in sql
            assert f"FROM `{name}` ORDER BY {primary};" in sql


def test_show_create_normalizes_only_verified_redundant_charset():
    original = b"id varchar(64) COLLATE utf8mb4_0900_bin NOT NULL DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin"
    restored = original.replace(b") COLLATE", b") CHARACTER SET utf8mb4 COLLATE")
    assert drill.canonical_ddl(original) == drill.canonical_ddl(restored)
    for value, other in [
        (b"64", b"96"),
        (b"utf8mb4_0900_bin", b"utf8mb4_bin"),
        (b"SET utf8mb4 ", b"SET latin1 "),
        (b"NOT NULL", b"NULL"),
    ]:
        assert drill.canonical_ddl(original) != drill.canonical_ddl(
            restored.replace(value, other, 1)
        )
    assert b"CHARACTER SET" in drill.canonical_ddl(restored.split(b"DEFAULT")[0])
