"""The supervisor's read-only final node. One writer, concurrent head review, bounded tail review."""

from __future__ import annotations

import asyncio
import time
from contextlib import aclosing

import anyio
from fastapi import HTTPException

from ..cloud_stream import mark
from ..proof_mode import references_active
from ..structured_stream import InvalidEnvelope
from ..telemetry import current_run, issue
from . import dialogue, language, reference_frames
from .grounding import admissible, violation
from .policy import Unavailable
from .response_evidence import build, writer_projection


class Rejected(Unavailable):
    def __init__(self, reason, verdict=None):
        super().__init__(reason)
        self.verdict = verdict
        self.correction = language.REVIEW_FAILURE.get(verdict)


def preview(rows):
    # No controls, photos, historical links, addresses or instructions in the ephemeral projection.
    keys = ("unitId", "revision", "monthlyRentFen", "area", "rentalMode", "district", "facing")
    return [{k: u[k] for k in keys if k in u} for u in rows]


async def generate_response(s):
    result = dict(s["result"])
    budget, model, session = s["budget"], s["model"], s["session"]
    if not budget.settings.streaming:
        return {"result": result}
    if result.get("preserveContext"):
        result["responseMode"] = "degraded"
        return {"result": result}
    result.setdefault("notes", dialogue.personal(s["inputs"], session, s.get("plan")))
    result["lastPosition"] = dialogue.location(s["inputs"], result, session)
    ledger = build(s, result)
    if result["action"].startswith("search") and result.get("units"):
        budget.notify({"preview": preview(result["units"][:3])})
    mark("evidenceReady")
    chunks = []
    started = time.perf_counter()
    trace = current_run.get()
    repeat_tail_audit = False

    use_refs = references_active()

    async def approve(part, *, final, projection):
        options = {}
        if use_refs:
            try:
                segment = reference_frames.parse(part, projection, ledger.content)
            except reference_frames.InvalidFrame:
                if trace:
                    trace.stages["invalidReference"] = trace.stages.get("invalidReference", 0) + 1
                error = Rejected("unsupported_fact")
                error.correction = "用一个 JSON 对象。segments 仅一项，parts 中的整数取自可用引用第一列，sources 列出对应来源代码。"
                raise error from None
            part = segment.text
            options["segment"] = segment
        else:
            part = language.bind_values(part, language.value_refs(ledger.content))
            token = violation.set(None)
            try:
                if not admissible(ledger, part):
                    error = Rejected("unsupported_fact")
                    error.correction = language.fact_feedback(violation.get())
                    raise error
            finally:
                violation.reset(token)
        before = "".join(chunks)
        if before and (part.startswith(before) or len(before) + 1 + len(part) > 1100):
            raise Rejected("unverified_claim")
        check = time.perf_counter()
        accepted = (
            "S"
            if not use_refs and not before and final and exact_value(ledger.content, part)
            else False
        )
        if not accepted:
            accepted = await budget.expression(
                "verify_response",
                lambda: language.verify(
                    model, ledger.content, before, part, final=final, **options
                ),
                final_repair_audit=bool(repeat_tail_audit and final and before),
            )
        elif trace:
            trace.stages["exactValueProof"] = 1
        if trace:
            trace.stages["verifyMs"] = round(
                trace.stages.get("verifyMs", 0) + (time.perf_counter() - check) * 1000, 2
            )
        if accepted not in ("Y", "S") or (final and accepted != "S"):
            raise Rejected("unverified_claim", accepted)
        budget.remaining()
        if trace and use_refs:
            trace.stages["reviewedFrames"] = trace.stages.get("reviewedFrames", 0) + 1
            trace.stages["boundScalars"] = trace.stages.get("boundScalars", 0) + len(segment.used)
        prefix = "\n" if before else ""
        mark("trusted")
        chunks.append(prefix + part)
        budget.notify({"answer_delta": chunks[-1]})
        return accepted

    async def consume(*, repair=False, correction=None):
        previous = len(chunks)
        info = writer_projection(ledger.content, repair=repair)
        if repair:
            if trace:
                # A successful second attempt must not inherit a first attempt's
                # provider finish time. Retain both in separate numeric fields.
                for k in tuple(trace.stages):
                    if k.startswith(("upstream", "headReady")):
                        trace.stages["prior" + k[0].upper() + k[1:]] = trace.stages.pop(k)
            info = {
                **info,
                "重新核验": correction
                or "前稿未获证据支持。直接回应本轮。不作其他推断，不再列举。",
            }
            if chunks:
                # Re-supply only a verified prefix. Never forward the discarded
                # completion, or treat the continuation as a fresh whole turn.
                info["已核验首段"] = chunks[0]
                info["重新核验"] = "只补足还没有说到的内容，已发出的结论和理由不能更改或重复。" + (
                    correction or ""
                )
        first = None
        pending = ""
        try:
            async with aclosing(language.write(model, info)) as stream:
                async for delta in stream:
                    if first and first.done():
                        # A denied head cannot be used. Close the writer before attempting repair.
                        await first
                    pending += delta
                    if not repair and first is None and "\n" in pending:
                        head, _, pending = pending.partition("\n")
                        if head.strip():
                            # Read on while the independent audit is running. No unverified token is queued.
                            mark("headReady")
                            first = asyncio.create_task(
                                approve(head.strip(), final=False, projection=info)
                            )
            coverage = await first if first else None
            if pending.strip():
                try:
                    lines = [line.strip() for line in pending.splitlines() if line.strip()]
                    # A second stream sometimes echoes the approved frame
                    # verbatim before its continuation. Only de-duplicate a
                    # whole, identical protocol frame. Audit the remaining
                    # text together with the original prefix before release.
                    if repair and previous and len(lines) > 1 and lines[0] == chunks[0]:
                        lines.pop(0)
                        if trace:
                            trace.stages["repeatedHead"] = 1
                    # Keep the reasoning and any suggested checks together.
                    # Dropping just the unsafe line can erase the entire reason
                    # for a recommendation while leaving a plausible ending.
                    if use_refs and len(lines) != 1:
                        raise Rejected("unsupported_fact")
                    await approve("\n".join(lines), final=True, projection=info)
                except Rejected:
                    # The writer MUST have reached a valid stop + DONE. Only the
                    # independent verifier may designate a fully sufficient answer.
                    # Never convert a cancelled/truncated provider stream to success.
                    # A separate on-site task was explicitly chosen by the
                    # advisor. A provisional head vote cannot waive it when
                    # the writer actually supplied an unsafe second part.
                    # Repair and audit the entire exchange or abort this turn.
                    if (
                        use_refs
                        or coverage != "S"
                        or ledger.content["任务结果"].get("需要现场核实方法")
                    ):
                        raise
                    if trace:
                        trace.stages["discardedSupplement"] = 1
            elif coverage == "Y":
                # The transport finished successfully, but the reviewer says
                # a required part is missing. One continuation and final audit
                # fit the original response budget. Truncation cannot get here.
                raise Rejected("missing_coverage", "C")
            if len(chunks) == previous:
                raise Unavailable("empty_response")
        except InvalidEnvelope:
            if trace:
                trace.stages["invalidEnvelope"] = trace.stages.get("invalidEnvelope", 0) + 1
            error = Rejected("unsupported_fact")
            error.correction = (
                "只输出一个 JSON 对象，segments 数组仅含一项，提供 parts 和 sources 两个数组。"
            )
            raise error from None
        finally:
            if first:
                if not first.done():
                    first.cancel()
                with anyio.CancelScope(shield=True):
                    await asyncio.gather(first, return_exceptions=True)

    try:
        try:
            await budget.expression("generate_response", consume)
        except Rejected as rejection:
            # Only an exhausted, well-formed provider stream can reject its
            # pending tail here. A transport failure raises Unavailable, not
            # Rejected. Reserve one complete writer + audit pair for repair.
            # A typed factual rejection of the *last* part can arrive after
            # two reviews. The first part already passed. Borrow one unspent
            # planning slot only for the final whole-message audit. A refusal
            # on permissions or an unclassified verdict never gets this route.
            repeat_tail_audit = bool(
                chunks
                and budget.response_calls == 3
                and budget.calls <= 5
                and rejection.verdict in ("F", "H", "U", "R", "B", "C")
                and budget.remaining() >= 5
            )
            if (
                (budget.response_calls > 2 and not repeat_tail_audit)
                or budget.remaining() < 3.5
                or (chunks and len(chunks[0]) > 500)
                or (
                    chunks
                    and str(rejection) not in {"unsupported_fact", "missing_coverage"}
                    and not repeat_tail_audit
                )
            ):
                raise
            issue("response_recheck")
            if trace:
                trace.stages["repair"] = 1
                if chunks:
                    trace.stages["supplementRepair"] = 1
                if repeat_tail_audit:
                    trace.stages["tailAuditRepair"] = 1
            correction = rejection.correction
            await budget.expression(
                "generate_response", lambda: consume(repair=True, correction=correction)
            )
        result.update(answer="".join(chunks), responseMode="model")
    except Unavailable as exc:
        code = str(exc)
        issue(
            code
            if code
            in {
                "unsupported_fact",
                "unverified_claim",
                "response_timeout",
                "response_limit",
                "incomplete_stream",
                "invalid_response_payload",
                "invalid_verdict",
            }
            else "generation_failed"
        )
        if chunks:
            # No completed view and no business transition if a displayed answer breaks mid-stream.
            issue("response_interrupted")
            raise HTTPException(503, "生成中断，本轮未保存。请核对会话后重试。") from None
        result.update(
            responseMode="degraded",
            partial=True,
            answer=(
                "文字回复暂时不可用，已核实的房源见卡片。"
                if result.get("units") and result["action"].startswith("search")
                else "文字回复暂时不可用，请稍后重试。"
            ),
        )
    finally:
        if trace:
            trace.stages.update(
                responseMs=round((time.perf_counter() - started) * 1000, 2),
                trustedSegments=len(chunks),
            )
    return {"result": result}


def exact_value(info, part):
    """A bare exact value with one binding needs no probabilistic fact judge.

    Does not decide a style, task or response. Only the writer can produce the text.
    Any assertion beyond one verbatim typed quantity is routed to the full verifier.
    """
    cards = info.get("可租房源核验", {})
    scope = info["任务结果"]
    if (
        len(cards) != 1
        or scope["动作"] != "explain"
        or scope.get("部分成功")
        or scope.get("待澄清")
        or scope.get("表达选择") != "value"
        or info.keys() & {"通勤核验", "申请核验", "差值"}
    ):
        return False
    row = next(iter(cards.values()))
    for field, unit, code in (("月租元", "元", "rent"), ("面积㎡", "㎡", "area")):
        if (
            scope.get("关注项目") == [code]
            and set(row) == {field}
            and part.removesuffix("。") == row[field] + unit
        ):
            return True
    return False
