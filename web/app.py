"""演示用 Web 服务：把领域内核包一层 HTTP 接口，给面试演示用。

只做展示，不含任何生成调用。所有数字都来自 app/ 下的真实实现：
状态机、校验、报价、额度冻结、影响面。
"""
from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.domain import (  # noqa: E402
    CameraMove,
    CharacterRef,
    CharacterSpec,
    CharacterVersion,
    ProductionPlan,
    Scene,
    Shot,
    ShotSize,
)
from app.impact import build_impact  # noqa: E402
from app.llm import LLMError, VIDEO_MODEL_HINTS, list_models  # noqa: E402
from app.planning import DEFAULT_SCRIPT, plan_from_script  # noqa: E402
from app.pricing import (  # noqa: E402
    BudgetExceeded,
    BudgetHold,
    Measured,
    ModelProfile,
    PricingError,
    PricingRule,
    estimate_plan,
    make_quote,
)
from app.settings import ProviderConfig, SettingsStore, is_masked  # noqa: E402
from app.scriptfile import ScriptParseError, extract_text  # noqa: E402
from app.state import InvalidTransition, Stage, Task  # noqa: E402
from app.validate import validate_plan  # noqa: E402

SECRETS_PATH = ROOT / ".secrets.json"
settings_store = SettingsStore(SECRETS_PATH)
settings_store.load_once()  # 启动时读一次，之后全部走内存

STAGE_LABELS = {
    Stage.DRAFT: "草稿",
    Stage.PLANNING: "剧本解析",
    Stage.CASTING: "形象候选生成",
    Stage.AWAITING_CASTING_LOCK: "等待形象定板",
    Stage.CASTING_LOCKED: "形象已定板",
    Stage.STORYBOARDING: "分镜生成",
    Stage.AWAITING_BOARD_LOCK: "等待分镜定板",
    Stage.BOARD_LOCKED: "分镜已定板",
    Stage.GENERATING: "按镜生成",
    Stage.QA: "一致性质检",
    Stage.REPAIRING: "单镜返工",
    Stage.COMPOSITING: "合成",
    Stage.AWAITING_FINAL: "等待成片确认",
    Stage.DELIVERED: "已交付",
    Stage.REVISING: "改稿中",
    Stage.FAILED: "失败",
    Stage.CANCELLED: "已取消",
}

EVENT_LABELS = {
    "submit": "提交剧本",
    "plan_ready": "解析完成",
    "casting_ready": "形象候选就绪",
    "lock_casting": "形象定板 ✓",
    "storyboard_start": "开始出分镜",
    "board_ready": "分镜就绪",
    "lock_board": "分镜定板 ✓",
    "start_generate": "开始生成（花钱）",
    "qa": "送质检",
    "qa_pass": "质检通过",
    "qa_fail": "质检不过",
    "compose_done": "合成完成",
    "approve": "确认成片",
    "reject": "退回重做",
    "fail": "标记失败",
    "retry": "重试",
    "abandon": "放弃该镜",
    "revise_done": "改稿完成",
    "cancel": "取消",
}

FLOW = [
    ("剧本", [Stage.DRAFT, Stage.PLANNING]),
    ("形象定板", [Stage.CASTING, Stage.AWAITING_CASTING_LOCK, Stage.CASTING_LOCKED]),
    ("分镜定板", [Stage.STORYBOARDING, Stage.AWAITING_BOARD_LOCK, Stage.BOARD_LOCKED]),
    ("生成与质检", [Stage.GENERATING, Stage.QA, Stage.REPAIRING]),
    ("合成交付", [Stage.COMPOSITING, Stage.AWAITING_FINAL, Stage.DELIVERED]),
]

MODEL_PROFILES: dict[str, ModelProfile] = {
    "draft": ModelProfile(
        model_id="draft-720p",
        provider="example-a",
        region="cn",
        durations=(4.0, 5.0, 6.0),
        resolutions=("720p",),
        supports_first_frame=True,
        supports_last_frame=False,
        max_multi_ref=1,
        supports_audio=False,
        pricing=PricingRule(kind="per_second", unit_price_cny=0.30),
        measured=Measured(first_pass_rate=0.58, samples=30),
    ),
    "standard": ModelProfile(
        model_id="standard-1080p",
        provider="example-b",
        region="cn",
        durations=(4.0, 5.0, 6.0),
        resolutions=("720p", "1080p"),
        supports_first_frame=True,
        supports_last_frame=True,
        max_multi_ref=2,
        supports_audio=False,
        pricing=PricingRule(kind="per_second", unit_price_cny=0.60),
        measured=Measured(first_pass_rate=0.72, samples=20),
    ),
    "premium": ModelProfile(
        model_id="premium-4k",
        provider="example-c",
        region="global",
        durations=(5.0, 6.0),
        resolutions=("1080p", "4k"),
        supports_first_frame=True,
        supports_last_frame=True,
        max_multi_ref=3,
        supports_audio=True,
        pricing=PricingRule(kind="per_second", unit_price_cny=1.20),
        measured=Measured(first_pass_rate=0.81, samples=8),
    ),
}


def build_plan() -> ProductionPlan:
    """8 个镜头 × 5s = 40s：前 5 个出现主角，后 3 个空镜。"""
    shots = tuple(
        Shot(
            shot_id=f"S{index:02d}",
            scene_id="sc1",
            duration=5.0,
            shot_size=[ShotSize.CLOSE, ShotSize.MEDIUM, ShotSize.WIDE][index % 3],
            camera_move=[CameraMove.PUSH_IN, CameraMove.ORBIT, CameraMove.LIGHT_SWEEP][
                index % 3
            ],
            action=f"镜头 {index}：主角在窗前回头，光线扫过侧脸",
            characters=(CharacterRef("c1", 1),) if index <= 5 else (),
        )
        for index in range(1, 9)
    )
    return ProductionPlan(
        scenes=(Scene(scene_id="sc1", shots=shots),), budget_cap_cny=200.0
    )


class Session:
    """单用户演示会话（内存态）。"""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.task = Task(task_id="demo-001", budget_cap_cny=200.0)
        self.plan = build_plan()
        self.characters = {
            "c1": CharacterVersion(
                character_id="c1",
                name="主角·林",
                version=1,
                spec=CharacterSpec(
                    face="鹅蛋脸", hair="短发", wardrobe="米色风衣", style="写实电影感"
                ),
                locked_at="2026-11-18T10:00:00+08:00",
            )
        }
        self.budget = BudgetHold(cap_cny=200.0)
        self.quote = None
        self.model_key = "standard"
        # ---- 记忆 / 缓存 ----
        self.script = DEFAULT_SCRIPT
        self.plan_version = 0
        self._estimate_cache: dict[tuple, object] = {}
        self.plan_meta: dict | None = None
        # ---- 审核（板块④）：shot_id -> 记录 ----
        self.reviews: dict[str, dict] = {}


session = Session()
app = FastAPI(title="AI 视频制片 Agent · 演示", version="0.1.0")

static_dir = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")


class EventIn(BaseModel):
    event: str


class ModelIn(BaseModel):
    model: str


class AmountIn(BaseModel):
    amount: float


class ImpactIn(BaseModel):
    character_id: str = "c1"
    from_version: int = 1
    to_version: int = 2


def locked_versions() -> dict[str, int]:
    return {cid: cv.version for cid, cv in session.characters.items()}


def current_estimate():
    """带缓存的报价：同一份计划同一档位只算一次（O(1) 命中）。"""
    key = (session.model_key, session.plan_version)
    cached = session._estimate_cache.get(key)
    if cached is None:
        cached = estimate_plan(session.plan, MODEL_PROFILES[session.model_key])
        if len(session._estimate_cache) > 32:
            session._estimate_cache.clear()
        session._estimate_cache[key] = cached
    return cached


def serialise_state() -> dict:
    task = session.task
    estimate = None
    try:
        estimate = current_estimate()
    except PricingError:
        pass

    issues = validate_plan(
        session.plan,
        locked_versions=locked_versions(),
        expected_cost_cny=estimate.expected_cny if estimate else None,
    )

    flow = []
    for label, stages in FLOW:
        if task.stage in stages:
            status = "current"
        else:
            done_markers = [s for _, group in FLOW for s in group]
            current_index = done_markers.index(task.stage) if task.stage in done_markers else 0
            stage_index = done_markers.index(stages[0])
            status = "done" if stage_index < current_index else "todo"
        flow.append({"label": label, "status": status})

    return {
        "stage": task.stage.value,
        "stage_label": STAGE_LABELS.get(task.stage, task.stage.value),
        "waiting_human": task.is_waiting_human,
        "terminal": task.is_terminal,
        "flow": flow,
        "events": [
            {"event": e, "label": EVENT_LABELS.get(e, e)} for e in task.allowed_events()
        ],
        "history": task.history,
        "plan": {
            "shot_count": session.plan.shot_count,
            "total_duration": session.plan.total_duration,
            "budget_cap": session.plan.budget_cap_cny,
            "shots": [
                {
                    "shot_id": s.shot_id,
                    "duration": s.duration,
                    "shot_size": s.shot_size.value,
                    "camera_move": s.camera_move.value,
                    "action": s.action,
                    "characters": [
                        f"{c.character_id} v{c.version}" for c in s.characters
                    ],
                }
                for s in session.plan.shots
            ],
        },
        "characters": [
            {
                "character_id": cv.character_id,
                "name": cv.name,
                "version": cv.version,
                "spec": cv.spec.__dict__,
            }
            for cv in session.characters.values()
        ],
        "models": [
            {
                "key": key,
                "model_id": p.model_id,
                "provider": p.provider,
                "region": p.region,
                "unit_price": p.pricing.unit_price_cny,
                "pass_rate": p.measured.rate(),
                "samples": p.measured.samples,
            }
            for key, p in MODEL_PROFILES.items()
        ],
        "model_key": session.model_key,
        "estimate": None
        if estimate is None
        else {
            "min": estimate.min_cny,
            "expected": estimate.expected_cny,
            "max": estimate.max_cny,
            "pass_rate": estimate.pass_rate,
            "shots": [
                {
                    "shot_id": s.shot_id,
                    "base": s.base_cny,
                    "expected": s.expected_cny,
                    "max": s.max_cny,
                }
                for s in estimate.shots
            ],
        },
        "quote": None
        if session.quote is None
        else {
            "quote_id": session.quote.quote_id,
            "model_id": session.quote.model_id,
            "pricing_version": session.quote.pricing_version,
            "min": session.quote.min_cny,
            "expected": session.quote.expected_cny,
            "max": session.quote.max_cny,
            "valid_until": session.quote.valid_until,
        },
        "budget": {
            "cap": session.budget.cap_cny,
            "reserved": session.budget.reserved_cny,
            "spent": session.budget.spent_cny,
            "available": session.budget.available_cny,
        },
        "issues": [str(i) for i in issues],
        "reviews": session.reviews,
        "script": session.script,
        "plan_meta": session.plan_meta,
        "settings": {
            "llm_ready": settings_store.config.llm_ready,
            "video_ready": settings_store.config.video_ready,
            "masked": settings_store.config.masked(),
            "persisted": SECRETS_PATH.exists(),
        },
    }


@app.get("/")
def index() -> RedirectResponse:
    return RedirectResponse("/script")


@app.get("/classic")
def classic() -> FileResponse:
    """旧版单页演示，保留作为兜底。"""
    return FileResponse(str(static_dir / "index.html"))


# ---------------- 导航（服务端守卫，防跳步） ----------------
STAGE_SEQUENCE = [
    Stage.DRAFT, Stage.PLANNING, Stage.CASTING, Stage.AWAITING_CASTING_LOCK,
    Stage.CASTING_LOCKED, Stage.STORYBOARDING, Stage.AWAITING_BOARD_LOCK,
    Stage.BOARD_LOCKED, Stage.GENERATING, Stage.QA, Stage.REPAIRING,
    Stage.COMPOSITING, Stage.AWAITING_FINAL, Stage.DELIVERED,
]
#: 阶段没在序列里时的保守取值（改稿仍保有分镜，不锁死下游）
STAGE_FALLBACK = {Stage.REVISING: 7, Stage.FAILED: 1, Stage.CANCELLED: 0}

PAGE_DEFS = [
    {"key": "script", "num": "①", "label": "剧本", "path": "/script", "need": 0,
     "reason": ""},
    {"key": "cast", "num": "②", "label": "人物形象", "path": "/cast", "need": 1,
     "reason": "需先解析剧本"},
    {"key": "board", "num": "③", "label": "分镜", "path": "/board", "need": 4,
     "reason": "需先完成形象定板"},
    {"key": "generate", "num": "④", "label": "生成", "path": "/generate", "need": 7,
     "reason": "需先完成分镜定板"},
    {"key": "edit", "num": "⑤", "label": "剪辑", "path": "/edit", "need": 11,
     "reason": "需先完成片段生成"},
]


def stage_index(stage: Stage) -> int:
    if stage in STAGE_SEQUENCE:
        return STAGE_SEQUENCE.index(stage)
    return STAGE_FALLBACK.get(stage, 0)


def nav_pages() -> list[dict]:
    current = stage_index(session.task.stage)
    pages = []
    for page in PAGE_DEFS:
        item = dict(page)
        item["status"] = "available" if current >= page["need"] else "locked"
        pages.append(item)
    return pages


@app.get("/api/nav")
def get_nav() -> dict:
    return {"stage": session.task.stage.value, "pages": nav_pages()}


def _serve_page(key: str):
    """服务端守卫：未解锁的板块直接送回最后一个可用页面。"""
    page = next(p for p in PAGE_DEFS if p["key"] == key)
    if stage_index(session.task.stage) < page["need"]:
        reachable = [p for p in PAGE_DEFS if stage_index(session.task.stage) >= p["need"]]
        return RedirectResponse(reachable[-1]["path"])
    return FileResponse(str(static_dir / f"{key}.html"))


@app.get("/script")
def page_script():
    return _serve_page("script")


@app.get("/cast")
def page_cast():
    return _serve_page("cast")


@app.get("/board")
def page_board():
    return _serve_page("board")


@app.get("/generate")
def page_generate():
    return _serve_page("generate")


@app.get("/edit")
def page_edit():
    return _serve_page("edit")


@app.get("/api/state")
def get_state() -> dict:
    return serialise_state()


@app.post("/api/event")
def fire_event(payload: EventIn) -> dict:
    try:
        session.task.fire(payload.event)
    except InvalidTransition as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return serialise_state()


@app.post("/api/reset")
def reset() -> dict:
    session.reset()
    return serialise_state()


@app.post("/api/model")
def set_model(payload: ModelIn) -> dict:
    if payload.model not in MODEL_PROFILES:
        raise HTTPException(status_code=400, detail="未知模型档位")
    session.model_key = payload.model
    session.quote = None
    return serialise_state()


# ---------------- 配置（密钥） ----------------
class SettingsIn(BaseModel):
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    llm_model: str | None = None
    video_base_url: str | None = None
    video_api_key: str | None = None
    video_model: str | None = None
    persist: bool = True


class ScriptIn(BaseModel):
    script: str = ""
    use_llm: bool = True


def settings_payload() -> dict:
    config = settings_store.config
    return {
        "llm_ready": config.llm_ready,
        "video_ready": config.video_ready,
        "masked": config.masked(),
        "persisted": SECRETS_PATH.exists(),
    }


@app.get("/api/settings")
def get_settings() -> dict:
    return settings_payload()


@app.post("/api/settings")
def update_settings(payload: SettingsIn) -> dict:
    data = payload.model_dump()
    persist = bool(data.pop("persist", True))
    payload_fields = {k: v for k, v in data.items() if v is not None}
    try:
        settings_store.update(payload_fields)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if persist:
        settings_store.save()
    return settings_payload()


@app.post("/api/settings/clear")
def clear_settings() -> dict:
    settings_store.clear()
    return settings_payload()


# ---------------- 剧本 → 计划 ----------------
@app.post("/api/plan")
def plan_from_script_endpoint(payload: ScriptIn) -> dict:
    config = settings_store.config if payload.use_llm else ProviderConfig()
    result = plan_from_script(
        payload.script,
        config,
        locked_versions=locked_versions(),
        budget_cny=session.plan.budget_cap_cny,
    )
    session.plan = result.plan
    session.script = payload.script.strip() or DEFAULT_SCRIPT
    session.plan_version += 1
    session.quote = None
    session.plan_meta = {
        "source": result.source,
        "elapsed_ms": result.elapsed_ms,
        "note": result.note,
        "shot_count": result.plan.shot_count,
        "total_duration": result.plan.total_duration,
    }
    return serialise_state()


@app.post("/api/quote")
def create_quote() -> dict:
    estimate = current_estimate()
    session.quote = make_quote(
        estimate,
        model_id=MODEL_PROFILES[session.model_key].model_id,
        pricing_version="2026-11-01",
        now=datetime.now(),
    )
    return serialise_state()


@app.post("/api/hold")
def hold_budget(payload: AmountIn) -> dict:
    try:
        session.budget.hold(payload.amount)
    except (BudgetExceeded, PricingError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return serialise_state()


@app.post("/api/settle")
def settle_budget(payload: AmountIn) -> dict:
    try:
        session.budget.settle(payload.amount)
    except (BudgetExceeded, PricingError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return serialise_state()


@app.post("/api/impact")
def impact(payload: ImpactIn) -> dict:
    profile = MODEL_PROFILES[session.model_key]
    try:
        report = build_impact(
            session.plan,
            character_id=payload.character_id,
            from_version=payload.from_version,
            to_version=payload.to_version,
            profile=profile,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "character_id": report.character_id,
        "from_version": report.from_version,
        "to_version": report.to_version,
        "shot_ids": list(report.shot_ids),
        "shot_count": report.shot_count,
        "total_duration": report.total_duration,
        "expected_cost": report.expected_cost_cny,
        "full_cost": report.full_rerun_cost_cny,
        "saved": report.saved_cny,
    }

# ---------------- 片段审核（板块④） ----------------
def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _prompt_for(shot) -> str:
    """由镜头结构拼出的提示词占位（真实版本应来自生成时的实际 prompt）。"""
    bits = [f"{shot.shot_size.value} 景别", f"{shot.camera_move.value} 运镜", f"{shot.duration:g}s"]
    if shot.characters:
        bits.append("角色 " + ", ".join(f"{c.character_id} v{c.version}" for c in shot.characters))
    return "，".join(bits) + f"；{shot.action}"


class ReviewIn(BaseModel):
    shot_id: str
    verdict: str  # approved | rejected | pending
    note: str = ""


@app.post("/api/review")
def review_clip(payload: ReviewIn) -> dict:
    if payload.verdict not in {"approved", "rejected", "pending"}:
        raise HTTPException(status_code=400, detail="verdict 仅支持 approved / rejected / pending")
    shot = next((s for s in session.plan.shots if s.shot_id == payload.shot_id), None)
    if shot is None:
        raise HTTPException(status_code=404, detail="镜头不存在")

    record = session.reviews.get(payload.shot_id) or {"history": []}
    entry = {"verdict": payload.verdict, "note": payload.note.strip(), "at": _now_iso()}
    record.update(entry)
    record["prompt"] = _prompt_for(shot)
    record["history"] = list(record.get("history", [])) + [entry]
    session.reviews[payload.shot_id] = record
    return serialise_state()

# ---------------- 剧本文件上传（板块①） ----------------
@app.post("/api/script/upload")
async def upload_script(file: UploadFile = File(...)) -> dict:
    """接收 txt/md/docx/pdf，返回纯文本；不落盘，不保存原文件。"""
    raw = await file.read()
    try:
        text = extract_text(file.filename or "", raw)
    except ScriptParseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "filename": file.filename,
        "chars": len(text),
        "text": text,
    }


class ProbeIn(BaseModel):
    kind: str = "llm"  # llm | video
    base_url: str = ""
    api_key: str = ""


@app.post("/api/settings/probe")
def probe_models(payload: ProbeIn) -> dict:
    """拉取可用模型列表，供设置面板下拉选择。

    请求里可以只带 base_url（密钥留空则用已保存的）；返回掩码值视为"用已存的"。
    """
    config = settings_store.config
    is_video = payload.kind == "video"
    base = (payload.base_url or (config.video_base_url if is_video else config.llm_base_url)).strip()
    key = (payload.api_key or "").strip()
    if not key or is_masked(key):
        key = config.video_api_key if is_video else config.llm_api_key
    if not base:
        raise HTTPException(status_code=400, detail="请先填写 Base URL")

    if is_video:
        # 视频服务多为厂商私有协议，不通用的 /models，只回候选
        return {"kind": "video", "source": "hint", "models": VIDEO_MODEL_HINTS}

    if not key:
        raise HTTPException(status_code=400, detail="请先填写 API Key")

    try:
        models = list_models(base, key)
    except LLMError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"kind": "llm", "source": "api", "models": models}
