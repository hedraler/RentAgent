"""Public response schemas shared by OpenAPI and contract tests.

The HTTP application also supports older local snapshots. Describe the current
wire format without re-serializing responses or filling in absent optional fields.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .parse import Filters


class Wire(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class InventoryFilters(Filters):
    """City comes from EnjoyRent inventory, not the demo model's prediction schema."""

    city: str | None = Field(None, max_length=50)


class Health(Wire):
    service: Literal["RentAgent"]
    appSha256: str = Field(pattern=r"^[a-f0-9]{64}$", description="启动时的后端与演示语料摘要")
    mode: Literal["demo", "enjoyrent"]
    parser: Literal["qwen", "local"]
    storage: Literal["mysql", "sqlite", "postgresql"]
    cache: Literal["redis", "local"]
    mcp: Literal["stdio", "inprocess", "reconnecting", "platform"]
    routes: Literal["sample", "amap", "unavailable"]
    vectors: Literal["cloud", "offline"]
    index: dict
    langfuse: bool
    orchestration: dict | None = None


class Capabilities(Wire):
    commute: bool = Field(
        description="当前租客可按通勤找房。实际路线取决于已核验公共入口与服务状态。"
    )


class Rule(Wire):
    id: str
    version: int
    title: str
    text: str
    source: str
    scope: str
    active: bool
    validFrom: str | None = None
    validTo: str | None = None


class RouteEvidence(Wire):
    source: str
    origin: str
    condition: str
    checkedAt: str


class RentalAttributes(Wire):
    """Only reviewed per-unit fields. Null means unknown, including legacy snapshots."""

    rooms: int | None = Field(None, ge=1, le=9)
    halls: int | None = Field(None, ge=0, le=4)
    petPolicy: Literal["CAT_ALLOWED", "NO_CATS", "NO_PETS"] | None = None
    desk: bool | None = None
    light: bool | None = None
    lift: bool | None = None
    metro: bool | None = None
    green: bool | None = None
    quiet: bool | None = None
    balcony: bool | None = None


class PublicUnit(Wire):
    attributes: RentalAttributes | None = None
    unitId: str
    propertyId: str
    revision: int
    city: str
    district: str
    name: str
    rentalMode: Literal["WHOLE", "ROOM"]
    monthlyRentFen: int = Field(ge=0, description="月租，单位为分")
    availability: Literal["AVAILABLE"]
    petPolicy: str
    publicDescription: str
    area: int | float
    layout: str
    facing: str
    bath: bool | None
    photoFileId: int | None = None
    reason: str | None = None
    sourceRef: str
    publicPlaceId: str | None = None
    minutes: int | None = None
    route: RouteEvidence | None = None


class Draft(Wire):
    draftId: str
    operationId: str
    requestId: str
    draftVersion: int
    unitId: str
    name: str
    monthlyRentFen: int
    revision: int
    slot: str
    timezone: Literal["Asia/Shanghai"]
    simulated: bool
    propertyId: str | None = None
    feeFen: int
    feeNote: str
    termsVersion: int
    expiresAt: str
    confirmationToken: str = Field(repr=False, description="仅保存在有效确认卡内，不得记录或转发")


class Receipt(Wire):
    id: str
    requestId: str | None = None
    unitId: str
    slot: str
    name: str
    status: str
    simulated: bool
    propertyId: str | None = None


class Operation(Wire):
    operationId: str
    requestId: str
    status: Literal[
        "WAITING", "SUBMITTING", "VERIFYING", "COMPLETED", "DISMISSED", "SUPERSEDED", "REJECTED"
    ]
    simulated: bool
    message: str | None = None
    booking: Receipt | None
    retryable: bool | None = None
    slots: list[str] | None = None
    changes: dict | None = None


class PreviewSnapshot(Wire):
    """Safe to show in the original turn after the actionable draft has expired."""

    draftId: str
    operationId: str
    requestId: str
    unitId: str
    name: str
    slot: str
    monthlyRentFen: int
    feeFen: int
    feeNote: str
    expiresAt: str


class HistoryItem(Wire):
    sessionId: str
    title: str
    updatedAt: int = Field(ge=0, description="最近活跃时间，Unix 毫秒。无时间的旧记录为 0")


class History(Wire):
    items: list[HistoryItem]
    more: bool


class Window(Wire):
    """EnjoyRent accepts a requested time, subject to the landlord's acceptance."""

    simulated: Literal[False]
    timezone: Literal["Asia/Shanghai"]
    earliest: str
    latest: str
    feeFen: int = Field(gt=0)
    feeNote: str


class CommuteCondition(Wire):
    name: str
    district: str
    day: str
    departure: str
    metro: bool
    strategy: Literal["fast", "walk", "changes", "subway"]
    limit: int | None = None
    weekday: bool | None = None
    maxTransfers: int | None = Field(default=None, ge=0, le=10)
    maxWalkMeters: int | None = Field(default=None, ge=0, le=20000)
    maxWalkSeconds: int | None = Field(default=None, ge=0, le=7200)
    metroLine: int | None = Field(default=None, ge=1, le=99)
    order: Literal["route"] | None = None


class ComparisonDifference(Wire):
    deltaFen: int
    deltaAreaM2: float
    larger: Literal["h1", "h2", "equal"]
    cheaper: Literal["h1", "h2", "equal"]


class Message(Wire):
    responseMode: Literal["model", "degraded"] | None = None
    commute: CommuteCondition | None = None
    routeUnitId: str | None = None
    routeCard: PublicUnit | None = None
    differences: ComparisonDifference | None = None
    id: str | None = None
    createdAt: str | None = None
    role: Literal["user", "assistant"]
    text: str
    citations: list[Rule] | None = None
    units: list[PublicUnit] | None = None
    unitIds: list[str] | None = None
    comparison: list[PublicUnit] | None = None
    comparisonIds: list[str] | None = None
    actions: list[str] | None = None
    after: str | None = None
    listVersion: int | None = None
    visit: PublicUnit | None = None
    preview: PreviewSnapshot | None = None
    receipt: Receipt | None = None


class RunInfo(Wire):
    runId: str
    status: str
    steps: list[dict]
    tools: list[dict]
    plan: list[str]
    degraded: list[str]
    usage: dict
    ms: int | float
    transport: str
    retrieval: dict
    evidence: dict | None = None
    routeReuse: dict[str, list[str]] | None = None
    rejected: dict[str, str]
    replans: int
    agents: list[dict] | None = None
    stages: dict | None = None
    callbacks: list[dict] | None = None


class SessionView(Wire):
    pendingRun: bool | None = None
    sessionId: str
    profile: Literal["甲", "乙", "enjoyrent"]
    version: int
    listVersion: int
    filters: InventoryFilters
    units: list[PublicUnit]
    messages: list[Message]
    parser: Literal["local", "qwen", "fallback"]
    draft: Draft | None
    booking: Receipt | None
    bookingOperation: Operation | None = None
    decisions: dict[str, dict[str, str]] | None = None
    lastRun: RunInfo | None = None
    lastAction: str | None = Field(None, description="最新已提交对话的展示动作，仅用于恢复界面")


class Calendar(Wire):
    simulated: Literal[True]
    timezone: Literal["Asia/Shanghai"]
    bookings: list[Receipt]
    view: SessionView | None = Field(None, description="当前回执状态变化时返回更新后的版本")


class Slots(Wire):
    simulated: Literal[True]
    timezone: Literal["Asia/Shanghai"]
    slots: list[str]


class Withdrawal(Wire):
    simulated: Literal[True]
    booking: Receipt


class PreferenceValue(Wire):
    preferred: bool = Field(False, description="优先排序，不排除不满足的房源。")
    key: str
    value: bool | str | int | None
    version: int


class Preferences(Wire):
    preferences: list[PreferenceValue]


class StopReceipt(Wire):
    stopped: bool = Field(description="仅当本身份名下指定会话、消息和运行的租约被本次撤销时为真。")


class Problem(Wire):
    detail: str
    slots: list[str] | None = None
    changes: dict | None = None
    operation: Operation | None = None
    mode: str | None = None
    service: str | None = None


def responses(model=None, *, pending=False, booking=False):
    """Add response documentation, including business conflicts and HTTP 202."""
    headers = (
        {"X-Run-Id": {"schema": {"type": "string"}, "description": "预约请求的脱敏追踪编号"}}
        if booking
        else {}
    )
    result = {
        code: {"model": Problem, "description": note}
        for code, note in {
            403: "请求来源不匹配",
            404: "对象不存在或当前身份不可见",
            409: "会话、预约或版本冲突",
            422: "参数校验失败",
            503: "数据源暂不可核验",
        }.items()
    }
    result[200] = (
        {"model": model, "headers": headers}
        if model
        else {
            "description": (
                "Run 返回按 seq 递增的 SSE，以 completed 或 failed 结束。"
                "live 允许提交前的只读 preview 和已核验增量。断线先查询会话。"
                "StopCommand 只返回 JSON 撤销回执，未撤销时需核对原消息。"
            ),
            "content": {
                "text/event-stream": {"schema": {"type": "string"}},
                "application/json": {"schema": StopReceipt.model_json_schema()},
            },
        }
    )
    if pending:
        result[202] = {
            "model": SessionView,
            "headers": headers,
            "description": "状态未定，使用原 operationId 查询，禁止换号补发",
        }
    return result
