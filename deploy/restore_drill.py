"""Restore the nine local rentagent-check tables into a disposable offline MySQL."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import time
from datetime import UTC, datetime
from hashlib import sha256
from uuid import uuid4

if __package__:
    from . import manage
else:
    import manage

REPORT = manage.ROOT / "reports" / "restore.json"
LABEL = "rentagent.restore.drill"
# Column order from backend/storage.py. The first column is the primary key,
# except for the two composite keys below. Never interpolate database metadata.
TABLES = {
    "sessions": "id,owner,state",
    "session_history": "sid,owner,profile,title,body,touched",
    "turns": "sid,msgid,text,action",
    "bookings": "id,owner,sid,unit,slot,result",
    "booking_history": "id,owner,sid,unit,slot,result",
    "active_runs": "sid,run_id,msgid,expires_at",
    "preferences": "owner,pref_key,pref_value,version",
    "booking_ops": "id,request_id,sid,owner,token_hash,snapshot,checkpoint,status,detail",
    "booking_holds": "id,owner,unit,slot",
}
CONNECTION = (
    "--no-defaults",
    "--protocol=TCP",
    "--host=127.0.0.1",
    "--port=3306",
    "--user=rent",
    "--default-character-set=utf8mb4",
)
MYSQL = (
    "mysql",
    *CONNECTION,
    "--connect-timeout=4",
    "--batch",
    "--skip-column-names",
    "--binary-mode",
    "--local-infile=0",
    "rent_agent",
)
DUMP = (
    "mysqldump",
    *CONNECTION,
    "--single-transaction",
    "--quick",
    "--skip-lock-tables",
    "--skip-add-locks",
    "--skip-add-drop-table",
    "--skip-triggers",
    "--no-tablespaces",
    "--set-gtid-purged=OFF",
    "--skip-comments",
    "rent_agent",
    *TABLES,
)
SOURCE_AUTH = 'export MYSQL_PWD="${MYSQL_PASSWORD:?}"; exec "$@"'
TARGET_AUTH = 'MYSQL_PWD=$(cat "$MYSQL_PASSWORD_FILE"); export MYSQL_PWD; exec "$@"'
# No host-side password, published port, persistent data directory or image pull.
BOOT = """
umask 077
cat /proc/sys/kernel/random/uuid > "$MYSQL_PASSWORD_FILE"
cat /proc/sys/kernel/random/uuid > "$MYSQL_ROOT_PASSWORD_FILE"
chown mysql "$MYSQL_PASSWORD_FILE" "$MYSQL_ROOT_PASSWORD_FILE"
exec docker-entrypoint.sh mysqld --skip-log-bin --bind-address=127.0.0.1 \
    --character-set-server=utf8mb4 --collation-server=utf8mb4_bin --innodb-buffer-pool-size=128M
"""


class Failure(Exception):
    """Only constant diagnostic codes may reach the report."""


def docker(code, *args, data=None, timeout=60):
    env = {
        k: v
        for k, v in manage.environment().items()
        if not k.startswith(("MYSQL_", "DOCKER_", "AMAP_", "LANGCHAIN_", "LANGSMITH_"))
    }
    try:
        result = subprocess.run(
            [*manage.docker_cli(), *args],
            cwd=manage.ROOT,
            env=env,
            input=data if data is not None else b"",
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise Failure(code + "_TIMEOUT") from None
    except OSError:
        raise Failure("DOCKER_UNAVAILABLE") from None
    if result.returncode:
        raise Failure(code)
    return result.stdout


def source():
    cid = docker(
        "SOURCE_LOOKUP",
        "ps",
        "--no-trunc",
        "--format",
        "{{.ID}}",
        "--filter",
        "label=com.docker.compose.project=rentagent-check",
        "--filter",
        "label=com.docker.compose.service=mysql",
        "--filter",
        "label=com.docker.compose.oneoff=False",
    ).strip()
    if not re.fullmatch(rb"[0-9a-f]{64}", cid):
        raise Failure("SOURCE_NOT_UNIQUE")
    cid = cid.decode()
    image = docker(
        "SOURCE_INSPECT",
        "inspect",
        "--type=container",
        "--format",
        "{{.Config.Image}} {{.Image}}",
        cid,
    ).strip()
    if not re.fullmatch(rb"mysql:8\.4 sha256:[0-9a-f]{64}", image):
        raise Failure("SOURCE_IMAGE")
    return cid, image.split()[1].decode()


def client(code, cid, sql, *, target=False, timeout=90):
    auth = TARGET_AUTH if target else SOURCE_AUTH
    return docker(
        code,
        "exec",
        "-i",
        cid,
        "sh",
        "-ec",
        auth,
        "drill",
        *MYSQL,
        data=sql,
        timeout=timeout,
    )


def verification_sql():
    queries = ["START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY"]
    for name, columns in TABLES.items():
        fields = [f"`{c}`" for c in columns.split(",")]
        pk = fields[:2] if name in ("turns", "preferences") else fields[:1]
        queries.extend(
            [
                "SELECT t.ENGINE,GROUP_CONCAT(c.COLUMN_NAME ORDER BY c.ORDINAL_POSITION) "
                "FROM information_schema.TABLES t JOIN information_schema.COLUMNS c "
                "USING(TABLE_SCHEMA,TABLE_NAME) WHERE t.TABLE_SCHEMA=DATABASE() "
                f"AND t.TABLE_NAME='{name}' GROUP BY t.ENGINE "
                "HAVING SUM(CASE WHEN c.CHARACTER_SET_NAME IS NOT NULL AND "
                "(c.CHARACTER_SET_NAME <> 'utf8mb4' OR c.COLLATION_NAME <> 'utf8mb4_0900_bin') "
                "THEN 1 ELSE 0 END)=0",
                f"SHOW CREATE TABLE `{name}`",
                f"SELECT COUNT(*) FROM `{name}`",
                f"SELECT SHA2(CAST(JSON_ARRAY({','.join(fields)}) AS BINARY),256) "
                f"FROM `{name}` ORDER BY {','.join(pk)}",
            ]
        )
    return (";\n".join([*queries, "COMMIT", "SELECT 'done'"]) + ";\n").encode()


def canonical_ddl(ddl):
    # MySQL 8.4 includes the redundant column charset after a dump/reload.
    # Metadata above independently verifies charset and collation per column.
    if b"DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin" not in ddl:
        return ddl
    return re.sub(
        rb"( (?:varchar\([0-9]+\)|longtext|text)) CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin\b",
        rb"\1 COLLATE utf8mb4_0900_bin",
        ddl,
    )


def snapshot(cid, *, target=False):
    code = "TARGET_CHECK" if target else "SOURCE_CHECK"
    lines = iter(client(code, cid, verification_sql(), target=target).splitlines())
    result = {}
    for name, columns in TABLES.items():
        if next(lines, None) != f"InnoDB\t{columns}".encode():
            raise Failure(code + "_SCHEMA")
        ddl = next(lines, b"")
        count = next(lines, b"")
        if not ddl.startswith(f"{name}\tCREATE TABLE `{name}` (".encode()) or not re.fullmatch(
            rb"[0-9]{1,20}", count
        ):
            raise Failure(code + "_FORMAT")
        digest = sha256()
        for _ in range(int(count)):
            row = next(lines, b"")
            if not re.fullmatch(rb"[0-9a-f]{64}", row):
                raise Failure(code + "_ROWS")
            digest.update(row)
        result[name] = (canonical_ddl(ddl), int(count), digest.digest())
    if next(lines, None) != b"done" or next(lines, None) is not None:
        raise Failure(code + "_FORMAT")
    return result


def create(run_id, image):
    cid = docker(
        "CREATE",
        "create",
        "--pull=never",
        "--name",
        f"rentagent-restore-{run_id}",
        "--label",
        f"{LABEL}={run_id}",
        "--network=none",
        "--log-driver=none",
        "--memory=1g",
        "--tmpfs",
        "/var/lib/mysql:rw,nosuid,nodev,size=512m",
        "-e",
        "MYSQL_DATABASE=rent_agent",
        "-e",
        "MYSQL_USER=rent",
        "-e",
        "MYSQL_ROOT_HOST=localhost",
        "-e",
        "MYSQL_PASSWORD_FILE=/dev/shm/rent",
        "-e",
        "MYSQL_ROOT_PASSWORD_FILE=/dev/shm/root-pass",
        "--entrypoint",
        "sh",
        image,
        "-ec",
        BOOT,
    ).strip()
    if not re.fullmatch(rb"[0-9a-f]{64}", cid):
        raise Failure("CREATE_ID")
    return cid.decode()


def verify_owner(cid, run_id, image):
    # Inspect only the fields needed to prove ownership and isolation.
    fmt = (
        '{{.Id}} {{.Name}} {{index .Config.Labels "' + LABEL + '"}} {{.Image}} '
        "{{.HostConfig.NetworkMode}} {{.HostConfig.PublishAllPorts}} "
        "{{if or .HostConfig.PortBindings .HostConfig.Binds .HostConfig.VolumesFrom}}unsafe{{end}}"
        '{{if index .HostConfig.Tmpfs "/var/lib/mysql"}}tmpfs{{end}}'
        '{{range .Mounts}}{{if ne .Type "tmpfs"}}unsafe{{end}}{{end}}'
    )
    expected = f"{cid} /rentagent-restore-{run_id} {run_id} {image} none false tmpfs"
    actual = docker("VERIFY_OWNER", "inspect", "--type=container", "--format", fmt, cid)
    if actual.strip() != expected.encode():
        raise Failure("TARGET_IDENTITY_OR_ISOLATION")


def wait_empty(cid):
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            rows = client(
                "NOT_READY",
                cid,
                b"SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE();",
                target=True,
                timeout=10,
            )
        except Failure as exc:
            if str(exc) not in ("NOT_READY", "NOT_READY_TIMEOUT"):
                raise
            time.sleep(2)
            continue
        if rows.strip() != b"0":
            raise Failure("TARGET_NOT_EMPTY")
        return
    raise Failure("TARGET_READY_TIMEOUT")


def exercise(report):
    src, image = source()
    run_id = uuid4().hex
    report.update(cleanup="UNCONFIRMED", runId=run_id)
    dst = create(run_id, image)
    if dst == src:
        raise Failure("CREATE_ID")
    try:
        verify_owner(dst, run_id, image)
        docker("START", "start", dst)
        wait_empty(dst)
        before = snapshot(src)
        report["tables"] = {
            name: {"columns": columns.split(","), "sourceRows": before[name][1]}
            for name, columns in TABLES.items()
        }
        dump = docker(
            "DUMP",
            "exec",
            src,
            "sh",
            "-ec",
            SOURCE_AUTH,
            "drill",
            *DUMP,
            timeout=180,
        )
        if not dump:
            raise Failure("EMPTY_DUMP")
        if snapshot(src) != before:
            raise Failure("SOURCE_CHANGED")
        verify_owner(dst, run_id, image)
        client("IMPORT", dst, dump, target=True, timeout=180)
        del dump
        after = snapshot(dst, target=True)
        for name, details in report["tables"].items():
            ddl, count, digest = after[name]
            details.update(
                restoredRows=count,
                schemaMatches=ddl == before[name][0],
                countMatches=count == before[name][1],
                contentMatches=digest == before[name][2] if count or before[name][1] else None,
            )
        if before != after:
            raise Failure("RESTORE_MISMATCH")
    finally:
        try:
            verify_owner(dst, run_id, image)
            docker("REMOVE", "rm", "--force", "--volumes", dst)
            if docker(
                "CONFIRM_REMOVE",
                "ps",
                "--all",
                "--no-trunc",
                "--filter",
                f"id={dst}",
                "--format",
                "{{.ID}}",
            ).strip():
                raise Failure("TARGET_REMAINS")
            report["cleanup"] = "REMOVED"
        except Failure as exc:
            report["cleanup"] = str(exc)


def main(argv=None):
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    start = time.monotonic()
    report = {
        "startedAt": datetime.now(UTC).isoformat(),
        "source": "rentagent-check/mysql/rent_agent",
        "cleanup": "NOT_CREATED",
        "failure": None,
    }
    try:
        exercise(report)
        if report["cleanup"] != "REMOVED":
            raise Failure("CLEANUP")
    except Failure as exc:
        report["failure"] = str(exc)
    except KeyboardInterrupt:
        report["failure"] = "INTERRUPTED"
    report.update(
        endedAt=datetime.now(UTC).isoformat(),
        elapsedSeconds=round(time.monotonic() - start, 3),
        ok=report["failure"] is None,
    )
    try:
        REPORT.parent.mkdir(exist_ok=True)
        REPORT.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    except OSError:
        print("REPORT_WRITE", report["failure"] or "OK", report["cleanup"])
        return 1
    print("reports/restore.json", report["failure"] or "OK", report["cleanup"])
    return int(not report["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
