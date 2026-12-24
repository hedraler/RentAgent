"""Remote, authenticated, environment-scoped Milvus. All data operations are bounded."""

from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock
from urllib.parse import urlsplit

from .documents import INDEX_VERSION, sha


def chunks(data, size):
    for start in range(0, len(data), size):
        yield data[start : start + size]


def identifier(value):
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", value):
        raise ValueError("invalid vector namespace")
    return value


@dataclass(frozen=True)
class Connection:
    uri: str
    db: str
    user: str
    password: str = field(repr=False)
    namespace: str = "demo"

    @classmethod
    def load(cls):
        path = os.getenv("RENT_MILVUS_PASSWORD_FILE")
        password = (
            Path(path).read_text("utf8").strip() if path else os.getenv("RENT_MILVUS_PASSWORD", "")
        )
        return cls(
            os.getenv("RENT_MILVUS_URI", ""),
            os.getenv("RENT_MILVUS_DB", ""),
            os.getenv("RENT_MILVUS_USER", ""),
            password,
            os.getenv("RENT_ENV", "demo"),
        )

    def __post_init__(self):
        uri = urlsplit(self.uri)
        if (
            not uri.hostname
            or uri.query
            or uri.fragment
            or uri.username
            or uri.password
            or uri.path not in ("", "/")
            or uri.scheme not in {"http", "https"}
            or (
                uri.scheme == "http"
                and uri.hostname not in {"127.0.0.1", "localhost", "::1", "milvus"}
            )
        ):
            raise ValueError("Milvus needs a trusted Standalone endpoint")
        if not self.password or not self.user or not self.db:
            raise ValueError("missing Milvus service credentials")
        identifier(self.namespace)
        identifier(self.db)
        if self.namespace in ("dev", "test") and self.db != "erms_" + self.namespace:
            raise ValueError("Milvus environment mismatch")

    def connect(self):
        from pymilvus import MilvusClient

        return MilvusClient(
            uri=self.uri, db_name=self.db, user=self.user, password=self.password, timeout=6
        )


class Standalone:
    """Single writer per environment. Hash keys identify a specific public document version."""

    def __init__(
        self, cfg: Connection, model: str, dimension=1024, template=INDEX_VERSION, generation="main"
    ):
        self.cfg = cfg
        self.model = model
        self.dimension = dimension
        if not 1 <= dimension <= 32768:
            raise ValueError("invalid vector dimension")
        self.profile = sha(
            f"flat-cosine:{cfg.namespace}:{model}:{dimension}:{template}:{identifier(generation)}"
        )[:16]
        self._client = None
        self._lock = RLock()

    def name(self, kind):
        return f"er_{self.cfg.namespace}_{identifier(kind)}_{self.profile}"

    @property
    def client(self):
        with self._lock:
            if self._client is None:
                self._client = self.cfg.connect()
            return self._client

    def ensure(self, kind, *, create=False):
        from pymilvus import DataType

        c, name = self.client, self.name(kind)
        if not c.has_collection(collection_name=name, timeout=6):
            if not create:
                raise RuntimeError("vector collection not initialized")
            schema = c.create_schema(auto_id=False, enable_dynamic_field=False)
            schema.add_field("id", DataType.VARCHAR, is_primary=True, max_length=64)
            schema.add_field("vector", DataType.FLOAT_VECTOR, dim=self.dimension)
            schema.add_field("uid", DataType.VARCHAR, max_length=80)
            for key in ("city", "district", "mode"):
                schema.add_field(key, DataType.VARCHAR, max_length=240)
            schema.add_field("rent", DataType.INT64)
            c.create_collection(
                collection_name=name, schema=schema, consistency_level="Strong", timeout=20
            )
        fields = {
            f["name"]: f for f in c.describe_collection(collection_name=name, timeout=6)["fields"]
        }
        if (
            set(fields) != {"id", "vector", "uid", "city", "district", "mode", "rent"}
            or int(fields["vector"]["params"]["dim"]) != self.dimension
            or not fields["id"].get("is_primary")
        ):
            raise RuntimeError("unexpected vector schema")
        if not c.list_indexes(collection_name=name, timeout=6):
            if not create:
                raise RuntimeError("vector projection incomplete")
            params = c.prepare_index_params()
            params.add_index("vector", index_type="FLAT", metric_type="COSINE")
            c.create_index(collection_name=name, index_params=params, timeout=60)
        c.load_collection(collection_name=name, timeout=60)
        return name

    def keys(self, kind) -> set[str]:
        it = self.client.query_iterator(
            collection_name=self.name(kind),
            filter="",
            batch_size=512,
            output_fields=["id"],
            consistency_level="Strong",
            timeout=25,
        )
        result = set()
        try:
            while batch := it.next():
                for row in batch:
                    result.add(row["id"])
        finally:
            it.close()
        return result

    def mutate(self, kind, rows, obsolete=(), checkpoint=None):
        """Apply upserts before removals. A crash is safe to replay from an earlier checkpoint."""
        c, name = self.client, self.name(kind)
        written = removed = 0
        for batch in chunks(rows, 192):
            for row in batch:
                v = row["vector"]
                if (
                    not re.fullmatch("[0-9a-f]{64}", row["id"])
                    or len(v) != self.dimension
                    or not all(map(math.isfinite, v))
                    or not any(v)
                ):
                    raise ValueError("invalid vector input")
            r = c.upsert(collection_name=name, data=batch, timeout=24)
            if r.get("upsert_count") != len(batch):
                raise RuntimeError("incomplete vector upsert")
            written += len(batch)
            if checkpoint:
                checkpoint("upsert", written)
        for batch in chunks(list(obsolete), 256):
            c.delete(collection_name=name, ids=batch, timeout=16)
            removed += len(batch)
            if checkpoint:
                checkpoint("delete", removed)
        if written or removed:
            c.flush(collection_name=name, timeout=70)
        return {"written": written, "removed": removed}

    @staticmethod
    def row(key, vector, unit=None):
        data = unit or {}
        return {
            "id": key,
            "vector": vector,
            "uid": data.get("unitId", key),
            "city": data.get("city", "").removesuffix("市"),
            "district": data.get("district", ""),
            "mode": data.get("rentalMode", ""),
            "rent": data.get("monthlyRentFen", 0),
        }

    def sync(self, kind, vectors: Mapping, metadata=None, checkpoint=None):
        with self._lock:
            self.ensure(kind, create=True)
            existing = self.keys(kind)
            new = sorted(vectors.keys() - existing)
            rows = [self.row(k, vectors[k], metadata[k] if metadata else None) for k in new]
            report = self.mutate(kind, rows, sorted(existing - vectors.keys()), checkpoint)
            if (report["written"] or report["removed"]) and self.keys(kind) != set(vectors):
                raise RuntimeError("vector reconciliation failed")
            return {**report, "total": len(vectors), "collection": self.name(kind)}

    def _query(self, kind, query, expression, limit):
        if (
            len(query) != self.dimension
            or not 1 <= limit <= 256
            or not all(map(math.isfinite, query))
            or not any(query)
        ):
            raise ValueError("invalid vector query")
        rows = self.client.search(
            collection_name=self.name(kind),
            data=[query],
            filter=expression,
            limit=limit,
            output_fields=["uid"],
            consistency_level="Strong",
            search_params={"metric_type": "COSINE"},
            timeout=8,
        )
        return [(r["id"], r["entity"]["uid"], float(r["distance"])) for r in rows[0]]

    def recall(self, query, criteria, target=None, skip=(), limit=80):
        terms = []
        for key, attr in (("city", "city"), ("district", "district"), ("rentalMode", "mode")):
            v = criteria.get(key)
            if v:
                if key == "city":
                    v = v.removesuffix("市")
                terms.append(f"{attr} == {json.dumps(v, ensure_ascii=False)}")
        if criteria.get("minRentFen") is not None:
            terms.append("rent >= " + str(int(criteria["minRentFen"])))
        if criteria.get("maxRentFen") is not None:
            terms.append("rent <= " + str(int(criteria["maxRentFen"])))
        if target:
            terms.append("uid == " + json.dumps(str(target)))
        if skip:
            terms.append("uid not in " + json.dumps(sorted(map(str, skip))[:256]))
        return self._query("units", query, " and ".join(terms), limit)

    def search(self, kind: str, query: list[float], keys: list[str]) -> list[str]:
        # The explicit offline demo may opt into a server, bounded per query even on a large corpus.
        found = {}
        for batch in chunks(keys, 256):
            for key, _, score in self._query(
                kind, query, "id in " + json.dumps(batch), min(20, len(batch))
            ):
                found[key] = score
        return sorted(found, key=lambda k: (-found[k], k))[:20]

    def close(self):
        with self._lock:
            if self._client is not None:
                self._client.close()
                self._client = None
