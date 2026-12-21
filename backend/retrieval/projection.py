"""Explicit public-index job. No model calls in the FastAPI startup or refresh path."""

from __future__ import annotations

import asyncio
import math
import sqlite3
import struct
import time
from contextlib import closing, contextmanager
from pathlib import Path

from .. import budget
from ..enjoy import Published
from .documents import INDEX_VERSION, document, sha
from .index import DIM, MODEL
from .standalone import Connection, Standalone, chunks


class Projection:
    """Stores public IDs, opaque inputs and vectors only. The active generation switches atomically."""

    def __init__(self, directory, cfg: Connection, *, model=MODEL, dim=DIM, template=INDEX_VERSION):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "public-vectors.sqlite3"
        self.cfg = cfg
        self.format = struct.Struct(f"<{dim}f")
        self.template, self.model, self.dim = template, model, dim
        self.tag = sha(f"{cfg.db}:{cfg.namespace}:{model}:{dim}:{template}")
        with self.connection() as db:
            db.executescript("""
              PRAGMA journal_mode=WAL;
              CREATE TABLE IF NOT EXISTS metadata(environment TEXT PRIMARY KEY, active TEXT, tag TEXT);
              CREATE TABLE IF NOT EXISTS checkpoints(
                collection TEXT PRIMARY KEY, cursor INTEGER NOT NULL, completed INTEGER NOT NULL, changed REAL);
              CREATE TABLE IF NOT EXISTS documents(
                collection TEXT NOT NULL,uid INTEGER NOT NULL, revision INTEGER NOT NULL,
                doc_key TEXT, cache_key TEXT, city TEXT, district TEXT, PRIMARY KEY(collection,uid));
              CREATE INDEX IF NOT EXISTS location ON documents(collection,city,district);
              CREATE UNIQUE INDEX IF NOT EXISTS public_key ON documents(collection,doc_key);
              CREATE TABLE IF NOT EXISTS vectors(cache_key TEXT PRIMARY KEY, data BLOB NOT NULL);
              CREATE TABLE IF NOT EXISTS hard_fields(doc_key TEXT PRIMARY KEY, mode TEXT, rent INTEGER);
              CREATE TABLE IF NOT EXISTS writer(id INTEGER PRIMARY KEY CHECK(id=1), token TEXT, deadline REAL);
            """)
            db.execute(
                "INSERT INTO metadata(environment) SELECT ? WHERE NOT EXISTS (SELECT 1 FROM metadata)",
                (cfg.db,),
            )
            if db.execute("SELECT environment FROM metadata").fetchone()[0] != cfg.db:
                raise ValueError("projection path belongs to another environment")

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=FULL")
            yield db

    def backend(self, generation):
        return Standalone(self.cfg, self.model, self.dim, self.template, generation)

    def active(self):
        with self.connection() as db:
            row = db.execute(
                "SELECT active FROM metadata WHERE environment=? AND tag=?", (self.cfg.db, self.tag)
            ).fetchone()
            return row[0] if row else None

    def regions(self):
        generation = self.active()
        if not generation:
            return {}
        collection = self.backend(generation).name("units")
        with self.connection() as db:
            rows = db.execute(
                """SELECT DISTINCT city,district FROM documents WHERE collection=?
                AND city IS NOT NULL AND district IS NOT NULL""",
                (collection,),
            ).fetchall()
        return {i: dict(r) for i, r in enumerate(rows)}

    def keys(self, collection, ids):
        if not ids:
            return {}
        if len(ids) > 512:
            raise ValueError("bounded key lookup required")
        marks = ",".join("?" for _ in ids)
        with self.connection() as db:
            rows = db.execute(
                "SELECT uid,doc_key FROM documents WHERE collection=? AND uid IN (" + marks + ")",
                (collection, *list(ids)),
            ).fetchall()
        return {str(r[0]): r[1] for r in rows if r[1]}

    @staticmethod
    def decode(change):
        uid, rev, raw = change["unitId"], change["revision"], change.get("unit")
        if type(uid) is not int or uid < 1 or type(rev) is not int or rev < 0:
            raise ValueError("invalid snapshot position")
        if raw is None:
            return document({"unitId": str(uid), "revision": rev, "tombstone": True})
        u = Published.model_validate(raw)
        if (u.unitId, u.revision) != (uid, rev):
            raise ValueError("snapshot version mismatch")
        return document(u.public())

    def vector_key(self, doc):
        # A source version change does not imply a billable content change.
        return sha(f"{self.tag}:{doc.uid}:{sha(doc.text)}")

    def cached(self, docs):
        available = {}
        with self.connection() as db:
            for doc in docs:
                key = self.vector_key(doc)
                row = db.execute("SELECT data FROM vectors WHERE cache_key=?", (key,)).fetchone()
                if row:
                    v = list(self.format.unpack(row[0]))
                    if any(v) and all(map(math.isfinite, v)):
                        available[key] = v
        return available

    def save(self, batch, embeddings):
        if len(batch) != len(embeddings):
            raise ValueError("incomplete cloud embedding response")
        with self.connection() as db:
            for d, v in zip(batch, embeddings, strict=True):
                if len(v) != self.dim or not any(v) or not all(map(math.isfinite, v)):
                    raise ValueError("invalid cloud embedding")
                db.execute(
                    "INSERT OR REPLACE INTO vectors VALUES(?,?)",
                    (self.vector_key(d), self.format.pack(*v)),
                )

    @contextmanager
    def writer(self):
        import secrets

        token = secrets.token_hex(16)
        with self.connection() as db:
            result = db.execute(
                """INSERT INTO writer VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET
                  token=excluded.token,deadline=excluded.deadline WHERE writer.deadline<?""",
                (token, time.time() + 240, time.time()),
            )
            if result.rowcount != 1:
                raise RuntimeError("projection job already running")

        def heartbeat():
            budget.check()
            with self.connection() as db:
                if (
                    db.execute(
                        "UPDATE writer SET deadline=? WHERE token=?", (time.time() + 240, token)
                    ).rowcount
                    != 1
                ):
                    raise RuntimeError("projection job lost its lease")

        try:
            yield heartbeat
        finally:
            with self.connection() as db:
                db.execute("DELETE FROM writer WHERE token=?", (token,))

    async def sync(self, source, provider, generation="main", *, resume=True, checkpoint=None):
        """Fetch only via the authorized public snapshot. Never accept a conversation as a source."""
        ix = self.backend(generation)
        name = ix.name("units")
        stats = dict(
            collection=name, pages=0, documents=0, updated=0, removed=0, embedded=0, stale=0
        )
        start = time.perf_counter()
        try:
            with self.writer() as guard:
                guard()
                await asyncio.to_thread(ix.ensure, "units", create=True)
                with self.connection() as db:
                    row = db.execute(
                        "SELECT * FROM checkpoints WHERE collection=?", (name,)
                    ).fetchone()
                    after = row["cursor"] if row and resume and not row["completed"] else 0
                    db.execute(
                        "INSERT OR REPLACE INTO checkpoints VALUES(?,?,0,?)",
                        (name, after, time.time()),
                    )
                stats["resumedAt"] = after
                while True:
                    guard()
                    page = await source(after)
                    if not isinstance(page.get("items"), list) or len(page["items"]) > 250:
                        raise ValueError("malformed public snapshot")
                    docs = list(map(self.decode, page["items"]))
                    cursor = page.get("next")
                    ids = [int(d.uid) for d in docs]
                    if (ids and (ids != sorted(set(ids)) or ids[0] <= after)) or (
                        cursor is not None
                        and (not ids or type(cursor) is not int or cursor != ids[-1])
                    ):
                        raise ValueError("unstable public cursor")
                    stats["pages"] += 1
                    stats["documents"] += len(docs)
                    await self._apply(ix, name, docs, provider, stats, guard)
                    guard()
                    after = ids[-1] if ids else after
                    with self.connection() as db:
                        db.execute(
                            "UPDATE checkpoints SET cursor=?,changed=? WHERE collection=?",
                            (after, time.time(), name),
                        )
                    if checkpoint:
                        checkpoint(after)
                    if cursor is None:
                        break

                # Reconcile the *entire* remote key set, including data left at a crash boundary.
                with self.connection() as db:
                    refs = dict(
                        db.execute(
                            "SELECT doc_key,cache_key FROM documents WHERE collection=? AND doc_key IS NOT NULL",
                            (name,),
                        )
                    )
                remote = await asyncio.to_thread(ix.keys, "units")
                missing = refs.keys() - remote
                stats["repaired"] = 0
                if missing:
                    # Repair a lost Milvus row from the last *committed* projection only.
                    # This path must never initiate another provider call or lower a version.
                    for batch in chunks(sorted(missing), 128):
                        guard()
                        repair = []
                        with self.connection() as db:
                            for key in batch:
                                item = db.execute(
                                    """SELECT d.uid,d.city,d.district,h.mode,h.rent,v.data
                                    FROM documents d JOIN hard_fields h ON d.doc_key=h.doc_key
                                    JOIN vectors v ON d.cache_key=v.cache_key
                                    WHERE d.collection=? AND d.doc_key=?""",
                                    (name, key),
                                ).fetchone()
                                if not item:
                                    raise RuntimeError(
                                        "incomplete recovery cache; resync public snapshot"
                                    )
                                uid, city, district, mode, rent, data = item
                                repair.append(
                                    ix.row(
                                        key,
                                        list(self.format.unpack(data)),
                                        dict(
                                            unitId=str(uid),
                                            city=city,
                                            district=district,
                                            rentalMode=mode,
                                            monthlyRentFen=rent,
                                        ),
                                    )
                                )
                        await asyncio.to_thread(ix.mutate, "units", repair)
                        stats["repaired"] += len(repair)
                    remote = await asyncio.to_thread(ix.keys, "units")
                    if refs.keys() - remote:
                        raise RuntimeError("incomplete remote repair")
                if remote - refs.keys():
                    guard()
                    await asyncio.to_thread(ix.mutate, "units", [], remote - refs.keys())
                    if await asyncio.to_thread(ix.keys, "units") != refs.keys():
                        raise RuntimeError("unmatched projection keys")
                guard()
                with self.connection() as db:
                    db.execute(
                        "UPDATE checkpoints SET completed=1,changed=? WHERE collection=?",
                        (time.time(), name),
                    )
                    db.execute(
                        "UPDATE metadata SET active=?,tag=? WHERE environment=?",
                        (generation, self.tag, self.cfg.db),
                    )
                stats.update(
                    total=len(refs),
                    lastId=after,
                    elapsedMs=round((time.perf_counter() - start) * 1000, 2),
                )
                return stats
        finally:
            await asyncio.to_thread(ix.close)

    async def _apply(self, ix, name, docs, provider, stats, guard):
        changed = []
        delete = []
        with self.connection() as db:
            for d in docs:
                old = db.execute(
                    "SELECT revision,doc_key FROM documents WHERE collection=? AND uid=?",
                    (name, int(d.uid)),
                ).fetchone()
                if old:
                    if (
                        old[0] > d.revision
                        or old[0] == d.revision
                        and old[1] is None
                        and not d.deleted
                    ):
                        stats["stale"] += 1
                        continue
                    if old[0] == d.revision and old[1] == (None if d.deleted else d.key):
                        continue
                    if old[0] == d.revision and not d.deleted:
                        raise ValueError("conflicting public revision")
                    if old[1]:
                        delete.append(old[1])
                changed.append(d)
            db.executemany(
                "INSERT OR IGNORE INTO hard_fields VALUES(?,?,?)",
                [
                    (d.key, d.original["rentalMode"], d.original["monthlyRentFen"])
                    for d in docs
                    if not d.deleted
                ],
            )
        if not changed:
            return
        active = [d for d in changed if not d.deleted]
        known = self.cached(active)
        missing = [d for d in active if self.vector_key(d) not in known]
        for batch in chunks(missing, 10):
            guard()
            vectors = await provider.embed([d.text for d in batch], kind="document")
            self.save(batch, vectors)
            stats["embedded"] += len(batch)
            known.update(self.cached(batch))
        rows = [ix.row(d.key, known[self.vector_key(d)], d.original) for d in active]
        guard()
        await asyncio.to_thread(ix.mutate, "units", rows, delete)
        if rows or delete:
            current = await asyncio.to_thread(
                ix.client.get,
                name,
                ids=[d.key for d in active] + delete,
                output_fields=["id"],
                consistency_level="Strong",
                timeout=12,
            )
            if {r["id"] for r in current} != {d.key for d in active}:
                raise RuntimeError("vector batch did not commit")
        guard()
        with self.connection() as db:
            db.executemany(
                "INSERT OR REPLACE INTO documents VALUES(?,?,?,?,?,?,?)",
                [
                    (
                        name,
                        int(d.uid),
                        d.revision,
                        None if d.deleted else d.key,
                        None if d.deleted else self.vector_key(d),
                        d.original.get("city"),
                        d.original.get("district"),
                    )
                    for d in changed
                ],
            )
        stats["updated"] += len(active)
        stats["removed"] += sum(d.deleted for d in changed)
