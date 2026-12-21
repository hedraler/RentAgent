"""Exercise-only import of a new synthetic conversation and two booking states."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import HTTPException

from backend.pg_storage import install
from backend.storage import DemoStore, postgres_options


def sample(tmp_path):
    file = tmp_path / "platform.sqlite"
    if file.exists():
        raise ValueError("Synthetic snapshot must be new")
    confirmation = secrets.token_urlsafe(32)
    store = DemoStore(file)
    store.initialize()
    owner = "enjoyrent:300:"
    session = store.new(owner, "enjoyrent")
    sid = session["sessionId"]
    session["messages"] = [{"id": "4", "role": "user", "text": "测试消息"}]
    with store.transaction() as db:
        store.put_preference(db, owner + "enjoyrent", "quiet", True)
        store.claim(db, sid, "1", "测试消息", "run")
        store.finish(db, sid, "1", "测试消息", "run", "find")
        for oid, status in [("earlier", "COMPLETED"), ("current", "WAITING")]:
            draft = dict(
                draftVersion=1,
                draftId=oid,
                operationId=oid,
                requestId="r" + oid,
                simulated=False,
                name="测试整租",
                slot="2026-12-21T10:00:00+08:00",
                unitId="3",
                monthlyRentFen=140000,
                feeFen=0,
                feeNote="无",
                expiresAt="2026-12-20T20:00:00+08:00",
            )
            receipt = dict(operationId=oid, requestId="r" + oid, simulated=False, status=status)
            if status == "WAITING":
                session["draft"] = dict(draft, confirmationToken=confirmation)
                receipt = {}
            db.execute(
                "INSERT INTO booking_ops VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    oid,
                    "r" + oid,
                    sid,
                    owner + "enjoyrent",
                    hashlib.sha256(confirmation.encode()).hexdigest(),
                    json.dumps(draft),
                    None,
                    status,
                    json.dumps(receipt),
                ),
            )
        store.save(db, session)
    return file


def exercise():
    from backend.booking.platform import read_operation

    if os.environ.get("RENT_ENV") != "exercise" or os.environ.get("RENT_VECTORS") != "offline":
        raise RuntimeError("Only available in an offline exercise")
    for key, owner in (("RENT_AGENT_OWNER_URL", True), ("RENT_AGENT_POSTGRES_URL", False)):
        options = postgres_options(os.environ[key], owner=owner)
        if (options["host"], options["port"]) != ("127.0.0.1", 25532):
            raise RuntimeError("Only the disposable local pilot is supported")
    with TemporaryDirectory() as path:
        snapshot = sample(Path(path))
        manifest = install(
            snapshot=snapshot,
            source_env="exercise",
            sha256=hashlib.sha256(snapshot.read_bytes()).hexdigest(),
        )
    store = DemoStore(os.environ["RENT_AGENT_POSTGRES_URL"])
    store.initialize()
    owner, other = "enjoyrent:300:", "enjoyrent:301:"
    if (
        not store.history(owner, "enjoyrent", "测试消息", 0, 10)["items"]
        or store.history(other, "enjoyrent", "测试消息", 0, 10)["items"]
    ):
        raise RuntimeError("Imported history did not preserve tenant ownership")
    with store.transaction() as db:
        view, current, draft = read_operation(store, db, owner, "current")
        if (
            view["draft"]["draftId"] != draft["draftId"]
            or current["status"] != "WAITING"
            or hashlib.sha256(view["draft"]["confirmationToken"].encode()).hexdigest()
            != current["token_hash"]
        ):
            raise RuntimeError("Cannot resume imported booking draft")
        if store.repeat(db, view["sessionId"], "1", "测试消息") != "find":
            raise RuntimeError("Missing turn receipt")
        if store.preferences(db, owner + "enjoyrent")["quiet"]["value"] is not True:
            raise RuntimeError("Preference mismatch")
        _, completed, _ = read_operation(store, db, owner, "earlier")
        if (
            json.loads(completed["detail"])["requestId"] != completed["request_id"]
            or completed["status"] != "COMPLETED"
        ):
            raise RuntimeError("Missing booking receipt")
        try:
            read_operation(store, db, other, "earlier")
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
        else:
            raise RuntimeError("Cross-tenant receipt visible")
    return {
        "tables": len(manifest),
        "rows": sum(v["count"] for v in manifest.values()),
        "draft": "WAITING",
        "receipt": "COMPLETED",
        "crossTenantStatus": 404,
    }


if __name__ == "__main__":
    print(json.dumps(exercise()))
