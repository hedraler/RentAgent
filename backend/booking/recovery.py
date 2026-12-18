"""Reconcile abandoned confirmed operations in the standalone simulator. Never submit."""

from __future__ import annotations

import asyncio
import sqlite3
from collections import Counter

import pymysql
from fastapi import HTTPException

from .service import BookingService

FAILURES = (
    sqlite3.DatabaseError,
    pymysql.MySQLError,
    HTTPException,
    TimeoutError,
    ConnectionError,
    ValueError,
)


def reconcile_pending(service: BookingService, *, batch=32):
    """Use the same ownership checks, lock order and read-only drive as GET operation.

    Even past a local deadline an UNKNOWN response keeps its hold. An expired
    card can be rejected only after the simulator answers ABSENT.
    """
    counts = Counter()
    cursor = ""
    while True:
        with service.store.transaction() as db:
            # A calendar or slot read may already have archived a landlord
            # closure and released the hold before its receipt was reconciled.
            entries = db.execute(
                "SELECT o.id, s.owner FROM booking_ops o "
                "JOIN sessions s ON o.sid=s.id "
                "WHERE o.status IN ('SUBMITTING','VERIFYING') AND o.id>? ORDER BY o.id LIMIT ?",
                (cursor, batch),
            ).fetchall()
        for row in entries:
            cursor = row["id"]
            try:
                result = service.operation(row["owner"], row["id"])
                counts[result["status"]] += 1
            except FAILURES:
                counts["unavailable"] += 1
        if len(entries) < batch:
            return dict(counts)


async def recovery_worker(app, stop: asyncio.Event):
    """Start at boot, then poll only unsettled operations. No tasks run after shutdown."""
    while not stop.is_set():
        try:
            app.state.recovery = await asyncio.to_thread(reconcile_pending, app.state.booking)
        except FAILURES:
            app.state.recovery = {"unavailable": 1}
        try:
            await asyncio.wait_for(stop.wait(), timeout=60)
        except TimeoutError:
            continue
