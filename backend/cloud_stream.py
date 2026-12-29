"""The only upstream text stream. Nothing from this protocol is sent to the UI directly."""

from __future__ import annotations

import asyncio
import codecs
import json
import time
from contextlib import aclosing

import httpx

from . import cloud
from .cloud import CloudError
from .structured_stream import InvalidEnvelope, Segments
from .telemetry import current_run

MAX_BODY = 512_000
MAX_EVENT = 16_384
MAX_CHARS = 1100
HTTP_FINISH_SECONDS = 0.015


def clock_ms():
    return round(time.time_ns() / 1e6, 3)


def mark(name):
    if trace := current_run.get():
        trace.stages.setdefault(name + "At", clock_ms())
        trace.stages.setdefault(name + "Ms", round((time.perf_counter() - trace.start) * 1000, 2))


async def lines(chunks):
    decoder = codecs.getincrementaldecoder("utf-8-sig")("strict")
    pending = ""
    total = 0
    async for data in chunks:
        total += len(data)
        if total > MAX_BODY:
            raise CloudError("stream_body_limit")
        pending += decoder.decode(data)
        # A CR at the transport boundary may be the first half of CRLF.
        trailing = pending.endswith("\r")
        part = pending[:-1] if trailing else pending
        *complete, pending = part.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if trailing:
            pending += "\r"
        for line in complete:
            if len(line) > MAX_EVENT:
                raise CloudError("stream_line_limit")
            yield line
        if len(pending) > MAX_EVENT:
            raise CloudError("stream_line_limit")
    pending += decoder.decode(b"", final=True)
    if pending:
        yield pending.removesuffix("\r")


async def data_events(chunks):
    parts = []
    size = 0
    async with aclosing(lines(chunks)) as stream:
        async for line in stream:
            if not line:
                if parts:
                    yield "\n".join(parts)
                    parts = []
                    size = 0
                continue
            if line.startswith(":"):
                continue
            field, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if field == "data":
                parts.append(value)
                size += len(value) + 1
                if size > MAX_EVENT:
                    raise CloudError("stream_frame_limit")
            elif field == "event" and value not in {"", "message", "completion"}:
                raise CloudError("stream_error_event")
    if parts and "\n".join(parts).strip() == "[DONE]":
        yield "[DONE]"


def unique_fields(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


async def _finish_http(chunks):
    # HTTP/1.1 needs one more read for EndOfMessage to return the connection
    # to the pool. Never parse or drain extra body fragments after [DONE].
    # On extra data or a stalled tail the response context closes the socket.
    try:
        async with asyncio.timeout(HTTP_FINISH_SECONDS):
            await anext(chunks, None)
    except (httpx.HTTPError, OSError):
        # The SSE reply already ended. Caller cancellation must still propagate.
        pass


async def parse(response, row):
    stopped = False
    length = 0
    stream_id = None
    async with (
        aclosing(response.aiter_bytes()) as chunks,
        aclosing(data_events(chunks)) as events,
    ):
        async for data in events:
            if not data.strip():
                continue
            if data.strip() == "[DONE]":
                if not stopped or not length:
                    raise CloudError("incomplete_stream")
                mark("upstreamDone")
                await _finish_http(chunks)
                return
            obj = json.loads(data, object_pairs_hook=unique_fields)
            if not isinstance(obj, dict) or "error" in obj:
                raise CloudError("stream_error")
            if obj.get("id") is not None:
                if not isinstance(obj["id"], str) or stream_id not in (None, obj["id"]):
                    raise CloudError("mixed_stream")
                stream_id = obj["id"]
            choices = obj.get("choices", [])
            if not isinstance(choices, list) or len(choices) > 1:
                raise CloudError("invalid_stream_choice")
            if usage := obj.get("usage"):
                if not isinstance(usage, dict):
                    raise CloudError("invalid_stream_usage")
                cloud._tokens(row, usage)
            if not choices:
                if "choices" not in obj and "usage" not in obj:
                    raise CloudError("invalid_stream_frame")
                continue
            choice = choices[0]
            if (
                stopped
                or not isinstance(choice, dict)
                or choice.get("index", 0) != 0
                or "message" in choice
                or not isinstance(choice.get("delta"), dict)
            ):
                raise CloudError("invalid_stream_choice")
            delta = choice["delta"]
            if (
                delta.get("role") not in (None, "assistant")
                or delta.get("tool_calls")
                or delta.get("function_call")
                or delta.get("refusal")
            ):
                raise CloudError("unexpected_stream_tool")
            reason = choice.get("finish_reason")
            if reason not in (None, "stop"):
                raise CloudError("incomplete_stream")
            if reason == "stop":
                stopped = True
                mark("upstreamEnd")
            text = delta.get("content")
            if text not in ("", None):
                if (
                    not isinstance(text, str)
                    or not text.isprintable()
                    and any(not ch.isprintable() and ch not in "\n\r\t" for ch in text)
                ):
                    raise CloudError("invalid_stream_text")
                length += len(text)
                if length > MAX_CHARS:
                    raise CloudError("stream_text_limit")
                mark("upstreamFirst")
                if trace := current_run.get():
                    trace.stages["upstreamDeltas"] = trace.stages.get("upstreamDeltas", 0) + 1
                yield text
    raise CloudError("incomplete_stream")


async def generate(http, payload):
    url, kind = cloud.CHAT, "platform_response"
    cloud._validate(url, payload, kind)
    # The validated reference writer uses JSON Object, one envelope per model stream.
    # The legacy plain-text writer keeps its original wire format.
    segments = None
    if payload.get("response_format") == {"type": "json_object"}:
        segments = Segments(json.loads(payload["messages"][1]["content"])["段数上限"])
    key = cloud._secret(platform_chat=True)
    row = dict(
        model=payload["model"], kind=kind, input_tokens=0, output_tokens=0, status="pending", ms=0.0
    )
    for scope in cloud._scopes.get():
        scope.records.append(row)
    start = time.perf_counter()
    mark("upstreamStart")
    try:
        async with http.stream(
            "POST",
            url,
            headers={
                "Authorization": "Bearer " + key,
                "Accept": "text/event-stream",
                "Accept-Encoding": "identity",
            },
            json=payload,
            follow_redirects=False,
            timeout=httpx.Timeout(8, connect=3),
        ) as response:
            if response.status_code != 200:
                raise CloudError(f"http_{response.status_code}")
            if (
                response.headers.get("content-type", "").partition(";")[0].lower().strip()
                != "text/event-stream"
            ):
                raise CloudError("unexpected_stream_type")
            async with aclosing(parse(response, row)) as stream:
                async for text in stream:
                    if segments is None:
                        yield text
                    elif (frame := segments.feed(text)) is not None:
                        yield frame
            row["status"] = "ok" if row["input_tokens"] else "usage_missing"
            if segments is not None:
                yield segments.finish()
    except InvalidEnvelope:
        # Keep the provider's usage, even though the writer did not meet the contract.
        row["status"] = "invalid_envelope"
        raise
    except CloudError as e:
        row["status"] = str(e)
        raise
    except (asyncio.CancelledError, GeneratorExit):
        row["status"] = "cancelled"
        raise
    except (httpx.HTTPError, TimeoutError, OSError):
        row["status"] = "network_error"
        raise CloudError("network_error") from None
    except (UnicodeError, ValueError, KeyError, TypeError, RecursionError):
        row["status"] = "malformed_response"
        raise CloudError("malformed_response") from None
    finally:
        row["ms"] = round((time.perf_counter() - start) * 1000, 2)
