"""Small public source manifest and two replaceable index projections."""

from __future__ import annotations

import json
import sqlite3
import struct
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .documents import Document, document, sha

DIM = 1024
MODEL = "text-embedding-v4"
VECTOR = struct.Struct(f"<{DIM}f")


class Manifest:
    """Single writer, used only by the owning app. The durable rows win over any search hit."""

    def __init__(self, path: Path | None):
        if path:
            path.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(
            path / "manifest.sqlite3" if path else ":memory:", check_same_thread=False
        )
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS units(
                id TEXT PRIMARY KEY, revision INTEGER, digest TEXT, original TEXT
            );
            CREATE TABLE IF NOT EXISTS embeddings(
                key TEXT PRIMARY KEY, data BLOB
            );
        """)
        self.units = {
            uid: document(json.loads(raw))
            for uid, raw in self.db.execute("SELECT id,original FROM units ORDER BY id")
        }

    def apply(self, changes) -> dict:
        pending = {}
        ignored = 0
        for row in changes:
            item = document(row)
            old = pending.get(item.uid, self.units.get(item.uid))
            if old and (
                item.revision < old.revision
                or item.revision == old.revision
                and (item.digest == old.digest or old.deleted or not item.deleted)
            ):
                ignored += 1
                continue
            pending[item.uid] = item
        with self.db:
            self.db.executemany(
                "INSERT OR REPLACE INTO units VALUES(?,?,?,?)",
                [
                    (
                        d.uid,
                        d.revision,
                        d.digest,
                        json.dumps(d.original, ensure_ascii=False),
                    )
                    for d in pending.values()
                ],
            )
        self.units.update(pending)
        return {"changed": len(pending), "ignored": ignored}

    def vectors(self, keys) -> dict:
        return {
            k: list(VECTOR.unpack(raw))
            for k, raw in self.db.execute("SELECT key,data FROM embeddings")
            if k in keys
        }

    def save_vectors(self, values: dict):
        with self.db:
            self.db.executemany(
                "INSERT OR REPLACE INTO embeddings VALUES(?,?)",
                [(k, VECTOR.pack(*v)) for k, v in values.items()],
            )

    def prune(self, keys: set[str]):
        with self.db:
            obsolete = [
                (k,) for (k,) in self.db.execute("SELECT key FROM embeddings") if k not in keys
            ]
            self.db.executemany("DELETE FROM embeddings WHERE key=?", obsolete)


class Ngram:
    def __init__(self, url: str, namespace: str):
        self.table = "rent_retrieval_" + sha(namespace)[:16]
        self.url = url

    def connect(self):
        import pymysql

        url = urlsplit(self.url)
        if url.scheme.split("+")[0] != "mysql" or not url.hostname or not url.path.strip("/"):
            raise ValueError("missing MySQL database")
        return pymysql.connect(
            host=url.hostname,
            port=url.port or 3306,
            user=unquote(url.username or ""),
            password=unquote(url.password or ""),
            database=unquote(url.path.lstrip("/")),
            charset="utf8mb4",
            connect_timeout=3,
            read_timeout=5,
            write_timeout=5,
        )

    def sync(self, docs: list[Document]):
        with self.connect() as db, db.cursor() as cursor:
            cursor.execute(f"""
                CREATE TABLE IF NOT EXISTS {self.table} (
                    doc_key CHAR(64) CHARACTER SET ascii NOT NULL,
                    content TEXT NOT NULL,
                    PRIMARY KEY(doc_key), FULLTEXT (content) WITH PARSER ngram
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """)
            cursor.execute(f"SELECT doc_key FROM {self.table}")
            existing = {key for (key,) in cursor.fetchall()}
            desired = {d.key: d.text for d in docs}
            cursor.executemany(
                f"DELETE FROM {self.table} WHERE doc_key=%s",
                [(k,) for k in existing - desired.keys()],
            )
            cursor.executemany(
                f"INSERT INTO {self.table} VALUES(%s,%s)",
                [(k, desired[k]) for k in sorted(desired.keys() - existing)],
            )
            db.commit()

    def search(self, query: str, keys: list[str]) -> list[str]:
        marks = ",".join(["%s"] * len(keys))
        with self.connect() as db, db.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT doc_key, MATCH(content) AGAINST (%s IN NATURAL LANGUAGE MODE) AS score
                FROM {self.table}
                WHERE doc_key IN ({marks})
                  AND MATCH(content) AGAINST (%s IN NATURAL LANGUAGE MODE)
                ORDER BY score DESC, doc_key LIMIT 20
            """,
                (query, *keys, query),
            )
            return [key for key, _ in cursor.fetchall()]


class Milvus:
    def __init__(self, path: Path, model: str):
        self.uri = str(path / "rent.db")
        self.client = None
        self.profile = sha(f"flat:{model}:{DIM}")[:12]

    def sync(self, kind: str, vectors: dict[str, list[float]]):
        from pymilvus import DataType, MilvusClient

        if self.client is None:
            self.client = MilvusClient(uri=self.uri)
        client = self.client
        name = f"rent_{kind}_{self.profile}"
        if not client.has_collection(collection_name=name):
            # Small demo corpora benefit from exact search. FLAT also avoids FAISS's
            # native filename encoding on Windows with a non-ASCII project path.
            schema = client.create_schema(auto_id=False)
            schema.add_field("id", DataType.VARCHAR, is_primary=True, max_length=64)
            schema.add_field("vector", DataType.FLOAT_VECTOR, dim=DIM)
            client.create_collection(
                collection_name=name,
                schema=schema,
                consistency_level="Strong",
            )
        if not client.list_indexes(collection_name=name):
            params = client.prepare_index_params()
            params.add_index("vector", index_type="FLAT", metric_type="COSINE")
            # Lite implements index creation locally, but not the optional
            # AllocTimestamp RPC used by PyMilvus's synchronous server poller.
            client.create_index(collection_name=name, index_params=params, sync=False)
        # A persistent Lite collection may be released after a process restart.
        # load_collection is idempotent for a newly created collection too.
        client.load_collection(collection_name=name)
        existing = {
            row["id"]
            for row in client.query(
                collection_name=name, filter="", output_fields=["id"], limit=10000
            )
        }
        obsolete = sorted(existing - vectors.keys())
        if obsolete:
            client.delete(collection_name=name, ids=obsolete)
        new = sorted(vectors.keys() - existing)
        if new:
            client.upsert(
                collection_name=name,
                data=[{"id": k, "vector": vectors[k]} for k in new],
            )
        if obsolete or new:
            client.flush(collection_name=name)

    def search(self, kind: str, query: list[float], keys: list[str]) -> list[str]:
        rows = self.client.search(
            collection_name=f"rent_{kind}_{self.profile}",
            data=[query],
            filter="id in " + json.dumps(keys),
            limit=min(20, len(keys)),
            search_params={"metric_type": "COSINE"},
            timeout=5,
        )
        return [row["id"] for row in rows[0]]

    def close(self):
        if self.client is not None:
            self.client.close()
            self.client = None
