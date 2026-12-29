"""Turn one provider JSON object into complete, independently auditable segments.

An early segment is available only after the comma separating two array entries.
The last one waits for a complete, unique envelope and the transport's stop + DONE.
Untrusted strings never appear in an exception or in a diagnostic record.
"""

from __future__ import annotations

import json


class InvalidEnvelope(Exception):
    """An invalid shape is a writer refusal, not a successful empty reply."""


def _unique(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError
    return out


def _invalid(value):
    raise ValueError


_DECODER = json.JSONDecoder(
    object_pairs_hook=_unique, parse_constant=_invalid, parse_float=_invalid
)


def _skip(text, at):
    while at < len(text) and text[at] in " \t\r\n":
        at += 1
    return at


def _take(text, at, literal):
    at = _skip(text, at)
    if text[at] != literal:
        raise ValueError
    return _skip(text, at + 1)


def _wire(obj):
    if type(obj) is not dict or set(obj) != {"parts", "sources"}:
        raise ValueError
    # Emit a single physical line to the pre-existing reference validator.
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


class Segments:
    def __init__(self, limit: int):
        if type(limit) is not int or limit not in (1, 2):
            raise InvalidEnvelope
        self.limit = limit
        self.raw = ""
        self.first = None

    def feed(self, delta: str) -> str | None:
        # cloud_stream.parse bounds the whole response before this decoder.
        self.raw += delta
        if self.limit == 1 or self.first is not None or "," not in delta:
            return None
        try:
            at = _take(self.raw, 0, "{")
            key, at = _DECODER.raw_decode(self.raw, at)
            if key != "segments":
                return None
            at = _take(self.raw, at, ":")
            at = _take(self.raw, at, "[")
            obj, at = _DECODER.raw_decode(self.raw, at)
            _take(self.raw, at, ",")
            self.first = _wire(obj)
        except (ValueError, IndexError, RecursionError):
            # A partial token can become valid. finish() checks the entire body.
            return None
        return self.first + "\n"

    def finish(self) -> str:
        try:
            doc = _DECODER.decode(self.raw)
            if type(doc) is not dict or set(doc) != {"segments"}:
                raise ValueError
            frames = doc["segments"]
            if type(frames) is not list or not 1 <= len(frames) <= self.limit:
                raise ValueError
            if len(frames) == 2:
                if self.first is None or _wire(frames[0]) != self.first:
                    raise ValueError
            elif self.first is not None:
                raise ValueError
            return _wire(frames[-1])
        except (ValueError, RecursionError):
            raise InvalidEnvelope from None
