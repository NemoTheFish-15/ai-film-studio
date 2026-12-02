"""演示用 Web 服务：把领域内核包一层 HTTP 接口，给面试演示用。

只做展示，不含任何生成调用。所有数字都来自 app/ 下的真实实现：
状态机、校验、报价、额度冻结、影响面。
"""
from __future__ import annotations

import base64
import os
import sys
import time
import xml.sax.saxutils as saxutils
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
from app.image_provider import (  # noqa: E402
    ImageError,
    download_image,
    generate_view,
    save_image,
)
from app.llm import LLMError, VIDEO_MODEL_HINTS, list_models  # noqa: E402
from app.planning import DEFAULT_SCRIPT, plan_from_script  # noqa: E402
from app.promo import DEFAULT_STYLE, VISUAL_STYLES, PromoSpec, build_promo_plan  # noqa: E402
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
from app.video_provider import (  # noqa: E402
    MAX_WAIT_SECONDS,
    VideoError,
    build_provider,
    save_video,
)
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
        # ---- 人物形象：每个角色的三视图（URL / data URL），可生成或上传替换 ----
        self.character_views: dict[str, dict[str, str]] = {}
        # ---- 片段生成：shot_id -> [版本记录]；active_clip 指向当前版本 ----
        self.clips: dict[str, list[dict]] = {}
        self.active_clip: dict[str, str] = {}
        # ---- 项目类型与画风：系统层确定，不靠 AI 猜意图 ----
        self.project_type: str = "script"  # script | promo
        self.visual_style: str = DEFAULT_STYLE
        self.promo_spec: dict | None = None


session = Session()
app = FastAPI(title="AI 视频制片 Agent · 演示", version="0.1.0")

static_dir = Path(__file__).parent / "static"
clips_dir = static_dir / "clips"
characters_dir = static_dir / "characters"
clips_dir.mkdir(parents=True, exist_ok=True)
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


def advance_generations() -> None:
    """推进生成中的片段。

    两条路径：
    - live：真实 provider，轮询任务状态，成功后下载 mp4 落到 /static/clips/；
      失败或超时回退占位帧，但保留真实失败原因。
    - demo：无 key 时的占位生成，按预设时间落版（保留 S06 演示失败）。
    """
    provider = build_provider(settings_store.config)
    now = time.time()
    for shot_id, records in session.clips.items():
        for rec in records:
            if rec["status"] != "running":
                continue

            if rec.get("mode") == "live" and provider is not None:
                _advance_live(rec, provider, now)
            else:
                _advance_demo(rec, now)
            session.active_clip[shot_id] = rec["id"]


def _advance_demo(rec: dict, now: float) -> None:
    """占位生成：到点后按预设结果落版。"""
    if now - rec["started_at"] < rec["duration_sec"]:
        return
    if rec.get("will_fail"):
        rec["status"] = "failed"
        rec["reason"] = rec.get("failure_reason") or "生成失败（原因未标注）"
    else:
        rec["status"] = "succeeded"
    rec["mode"] = "demo"


def _advance_live(rec: dict, provider, now: float) -> None:
    """真实生成：轮询 → 下载 → 落盘；异常一律回退占位但保留原因。"""
    elapsed = now - rec["started_at"]
    if now - rec.get("last_poll_at", 0) < 2.0:
        return  # 每 2 秒最多轮询一次，别把额度轮询光
    rec["last_poll_at"] = now

    if elapsed > MAX_WAIT_SECONDS:
        rec["status"] = "failed"
        rec["reason"] = f"生成超时（超过 {MAX_WAIT_SECONDS:.0f} 秒），已回退占位预览"
        rec["content"] = _frame_data_url_from_rec(rec)
        return

    try:
        task = provider.poll(rec["remote_id"])
    except VideoError as exc:
        rec["status"] = "failed"
        rec["reason"] = f"查询失败：{exc}（已回退占位预览）"
        rec["content"] = _frame_data_url_from_rec(rec)
        return

    if task.status == "running":
        rec["progress_note"] = "服务端生成中…"
        return
    if task.status == "failed":
        rec["status"] = "failed"
        rec["reason"] = f"服务端生成失败：{task.error}（已回退占位预览）"
        rec["content"] = _frame_data_url_from_rec(rec)
        return

    # succeeded：下载视频并保存
    try:
        video_bytes = provider.download(task.video_url)
        filename = f"{rec['id'].replace('#', '_')}.mp4"
        save_video(video_bytes, clips_dir, filename)
        rec["content"] = f"/static/clips/{filename}"
        rec["content_type"] = "video/mp4"
        rec["status"] = "succeeded"
        rec["progress_note"] = "真实视频已生成"
    except VideoError as exc:
        rec["status"] = "failed"
        rec["reason"] = f"下载失败：{exc}（已回退占位预览）"
        rec["content"] = _frame_data_url_from_rec(rec)


def _frame_data_url_from_rec(rec: dict) -> str:
    """兜底占位帧：从记录里的提示词拼一张预览，避免失败时页面空白。"""
    action = saxutils.escape(rec.get("prompt", "")[:40])
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="480" height="270" viewBox="0 0 480 270">'
        '<rect width="480" height="270" fill="#5b6472"/>'
        f'<text x="24" y="140" fill="#fff" font-size="18" font-family="sans-serif">'
        f'{saxutils.escape(rec.get("shot_id", ""))} · 生成失败</text>'
        f'<text x="24" y="170" fill="#e8d5d5" font-size="13" font-family="sans-serif">{action}</text>'
        "</svg>"
    )
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")


def _frame_data_url(shot, attempt: int) -> str:
    """占位「视频帧」：用 SVG 生成可预览的成品缩略图，不依赖任何生成服务。"""
    action = saxutils.escape(shot.action[:20])
    refs = ", ".join(f"{c.character_id} v{c.version}" for c in shot.characters) or "空镜"
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="480" height="270" viewBox="0 0 480 270">'
        '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0" stop-color="#1f3864"/><stop offset="1" stop-color="#5b8ac6"/>'
        '</linearGradient></defs>'
        '<rect width="480" height="270" fill="url(#g)"/>'
        '<circle cx="360" cy="70" r="46" fill="#ffffff" opacity=".12"/>'
        f'<text x="24" y="46" fill="#fff" font-size="28" font-family="sans-serif">'
        f'{saxutils.escape(shot.shot_id)} · 第 {attempt} 版</text>'
        f'<text x="24" y="208" fill="#fff" font-size="18" font-family="sans-serif">{action}</text>'
        f'<text x="24" y="240" fill="#d9e6f5" font-size="14" font-family="sans-serif">'
        f'{saxutils.escape(refs)} · {shot.duration:g}s · 占位预览</text>'
        "</svg>"
    )
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")


def _should_fail(shot_id: str, attempt: int) -> str:
    """演示用确定性失败：首个镜头 S06 首次生成失败一次，用来展示失败原因与重跑。"""
    if attempt == 1 and shot_id == "S06":
        return "首帧锚定失败：主体轮廓在侧脸角度不稳定（演示失败，可点「重做」重试）"
    return ""


def start_generation(shot_ids: list[str]) -> int:
    """按镜头追加一个生成版本。返回实际启动的条数。"""
    if session.task.stage == "board_locked":
        session.task.fire("start_generate")
    provider = build_provider(settings_store.config)
    launched = 0
    for shot_id in shot_ids:
        shot = session.plan.find_shot(shot_id)
        if shot is None:
            continue
        records = session.clips.setdefault(shot_id, [])
        attempt = len(records) + 1
        active = records[-1] if records else None
        note = (active or {}).get("note", "")
        prompt = _prompt_for(shot, note)
        rec = {
            "id": f"{shot_id}#{attempt}",
            "shot_id": shot_id,
            "attempt": attempt,
            "status": "running",
            "prompt": prompt,
            "content": _frame_data_url(shot, attempt),
            "reason": "",
            "note": note,
            "created_at": _now_iso(),
            "started_at": time.time(),
            "started_iso": _now_iso(),
            "last_poll_at": 0,
            "mode": "demo",
            "will_fail": False,
            "failure_reason": "",
            "progress_note": "",
        }

        if provider is not None:
            try:
                rec["remote_id"] = provider.submit(prompt, shot.duration)
                rec["mode"] = "live"
                rec["progress_note"] = "已提交到视频服务，等待生成…"
            except VideoError as exc:
                # 提交失败：保留原因，回退占位生成，保证演示不中断
                rec["status"] = "failed"
                rec["reason"] = f"提交失败：{exc}（已回退占位预览）"
                rec["content"] = _frame_data_url_from_rec(rec)
        else:
            reason = _should_fail(shot_id, attempt)
            rec["will_fail"] = bool(reason)
            rec["failure_reason"] = reason
            rec["duration_sec"] = 2.5

        records.append(rec)
        session.active_clip[shot_id] = rec["id"]
        session.reviews[shot_id] = {"history": [], "prompt": prompt}
        launched += 1
    return launched


def serialise_state() -> dict:
    advance_generations()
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
                "views": session.character_views.get(cv.character_id, {}),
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
        "clips": session.clips,
        "active_clip": session.active_clip,
        "script": session.script,
        "plan_meta": session.plan_meta,
        "project_type": session.project_type,
        "visual_style": session.visual_style,
        "visual_style_label": VISUAL_STYLES.get(session.visual_style, {}).get(
            "label", session.visual_style
        ),
        "promo_spec": session.promo_spec,
        "visual_styles": [
            {"key": key, "label": value["label"]}
            for key, value in VISUAL_STYLES.items()
        ],
        "settings": {
            "llm_ready": settings_store.config.llm_ready,
            "video_ready": settings_store.config.video_ready,
            "video_model": settings_store.config.video_model,
            "image_ready": settings_store.config.image_ready,
            "image_model": settings_store.config.image_model,
            "generate_mode": "live" if settings_store.config.video_ready else "demo",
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
    image_base_url: str | None = None
    image_api_key: str | None = None
    image_model: str | None = None
    persist: bool = True


class ScriptIn(BaseModel):
    script: str = ""
    use_llm: bool = True
    reset_characters: bool = False
    visual_style: str = DEFAULT_STYLE
    fresh_project: bool = False  # 从剧本页重新下单时，把状态机拉回草稿


def settings_payload() -> dict:
    config = settings_store.config
    return {
        "llm_ready": config.llm_ready,
        "video_ready": config.video_ready,
        "video_model": config.video_model,
        "image_ready": config.image_ready,
        "image_model": config.image_model,
        "generate_mode": "live" if config.video_ready else "demo",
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
    # 返回完整 state，与 /api/state 及其他写接口一致，前端可直接 render()
    return serialise_state()


@app.post("/api/settings/clear")
def clear_settings() -> dict:
    settings_store.clear()
    return serialise_state()


# ---------------- 剧本 → 计划 ----------------
@app.post("/api/plan")
def plan_from_script_endpoint(payload: ScriptIn) -> dict:
    if payload.reset_characters:
        session.characters = {}
        session.character_views = {}
    config = settings_store.config if payload.use_llm else ProviderConfig()
    style_key = payload.visual_style if payload.visual_style in VISUAL_STYLES else DEFAULT_STYLE
    session.project_type = "script"
    session.visual_style = style_key
    session.promo_spec = None
    if payload.fresh_project:
        session.task = Task(task_id="demo-001", budget_cap_cny=200.0)
        session.budget = BudgetHold(cap_cny=200.0)
    style_directive = f"【画风要求】{VISUAL_STYLES[style_key]['prompt']}\n"
    result = plan_from_script(
        style_directive + payload.script,
        config,
        locked_versions=locked_versions(),
        budget_cny=session.plan.budget_cap_cny,
    )
    for item in result.characters:
        cid = item["character_id"]
        if cid in session.characters:
            continue
        spec_data = {
            slot: (item.get("spec") or {}).get(slot, "")
            for slot in ("face", "hair", "body", "wardrobe", "accessories", "age", "style")
        }
        session.characters[cid] = CharacterVersion(
            character_id=cid,
            name=item.get("name") or cid,
            version=item.get("version", 1),
            spec=CharacterSpec(**spec_data),
            locked_at=_now_iso(),
        )
    session.plan = result.plan
    session.script = payload.script.strip() or DEFAULT_SCRIPT
    session.plan_version += 1
    session.quote = None
    # 换计划后旧片段/审核/历史不再对应当前分镜，清空避免错绑
    session.clips = {}
    session.active_clip = {}
    session.reviews = {}
    session.plan_meta = {
        "source": result.source,
        "elapsed_ms": result.elapsed_ms,
        "note": result.note,
        "shot_count": result.plan.shot_count,
        "total_duration": result.plan.total_duration,
        "character_count": len(result.characters),
    }
    return serialise_state()


# ---------------- 产品宣传片（系统层确定性模板，不调用 AI） ----------------
class PromoIn(BaseModel):
    product_name: str = ""
    tagline: str = ""
    features: list[str] | str | None = None
    audience: str = ""
    aspect: str = "9:16"
    visual_style: str = DEFAULT_STYLE
    fresh_project: bool = False


@app.post("/api/promo/plan")
def plan_from_promo_endpoint(payload: PromoIn) -> dict:
    """宣传片走固定分镜模板：表单字段直接决定镜头，不做意图识别。"""
    spec = PromoSpec.from_dict(payload.model_dump())
    built = build_promo_plan(spec)
    session.project_type = "promo"
    session.visual_style = spec.visual_style
    session.promo_spec = {
        "product_name": spec.product_name,
        "tagline": spec.tagline,
        "features": list(spec.features),
        "audience": spec.audience,
        "aspect": spec.aspect,
        "visual_style": spec.visual_style,
    }
    if payload.fresh_project:
        session.task = Task(task_id="demo-001", budget_cap_cny=200.0)
        session.budget = BudgetHold(cap_cny=200.0)
    session.plan = built.plan
    session.script = built.script
    session.characters = {built.character.character_id: built.character}
    session.character_views = {}
    session.plan_version += 1
    session.quote = None
    session.clips = {}
    session.active_clip = {}
    session.reviews = {}
    session.plan_meta = {
        "source": "promo_template",
        "elapsed_ms": 0,
        "note": "系统层确定性模板生成，未调用 AI",
        "shot_count": built.plan.shot_count,
        "total_duration": built.plan.total_duration,
        "character_count": 1,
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


def _prompt_for(shot, note: str = "") -> str:
    """由镜头结构拼出的提示词占位（真实版本应来自生成时的实际 prompt）。"""
    bits = [f"{shot.shot_size.value} 景别", f"{shot.camera_move.value} 运镜", f"{shot.duration:g}s"]
    if shot.characters:
        bits.append("角色 " + ", ".join(f"{c.character_id} v{c.version}" for c in shot.characters))
    prompt = "，".join(bits) + f"；{shot.action}"
    if note.strip():
        prompt += f"；修改意见：{note.strip()}"
    return prompt


class ReviewIn(BaseModel):
    shot_id: str
    verdict: str  # approved | rejected | pending
    note: str = ""
    issues: list[str] = []  # 结构化审核项（人物/画风/运镜/时长/画质等）


@app.post("/api/clip/upload")
async def upload_clip(file: UploadFile = File(...), shot_id: str = "") -> dict:
    """上传用户自制的片段，作为该镜头的一个新版本加入历史。

    - 接受 mp4/webm/mov，限制 50MB；落盘到 static/clips/，不回显路径以外的信息。
    - 写入 clips 记录（source=uploaded，status=pending 待审核），可审核/回滚/下载。
    """
    if shot_id not in {s.shot_id for s in session.plan.shots}:
        raise HTTPException(status_code=404, detail="镜头不存在")
    raw = await file.read()
    if len(raw) > 50 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="视频不能超过 50MB")
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in {".mp4", ".webm", ".mov", ".m4v"}:
        raise HTTPException(status_code=400, detail="请上传 mp4 / webm / mov 视频")
    safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in shot_id)
    filename = f"{safe_id}_upload_{int(time.time())}{suffix}"
    path = save_video(raw, clips_dir, filename)
    url = f"/static/clips/{path.name}"

    records = session.clips.setdefault(shot_id, [])
    attempt = len(records) + 1
    rec = {
        "id": f"{shot_id}#{attempt}",
        "shot_id": shot_id,
        "attempt": attempt,
        "status": "pending",
        "prompt": "用户上传的片段（未经过系统生成）",
        "content": url,
        "content_type": "video/mp4" if suffix != ".webm" else "video/webm",
        "reason": "",
        "note": "",
        "created_at": _now_iso(),
        "started_at": time.time(),
        "started_iso": _now_iso(),
        "last_poll_at": 0,
        "mode": "uploaded",
        "source": "uploaded",
        "will_fail": False,
        "failure_reason": "",
        "progress_note": "已上传，等待审核",
    }
    records.append(rec)
    session.active_clip[shot_id] = rec["id"]
    review = session.reviews.setdefault(shot_id, {"history": []})
    review["prompt"] = rec["prompt"]
    return serialise_state()


@app.post("/api/review")
def review_clip(payload: ReviewIn) -> dict:
    if payload.verdict not in {"approved", "rejected", "pending"}:
        raise HTTPException(status_code=400, detail="verdict 仅支持 approved / rejected / pending")
    shot = next((s for s in session.plan.shots if s.shot_id == payload.shot_id), None)
    if shot is None:
        raise HTTPException(status_code=404, detail="镜头不存在")

    issues = [str(x).strip() for x in payload.issues if str(x).strip()][:10]
    note = payload.note.strip()
    full_note = ("；".join(issues + ([note] if note else []))) if issues else note

    record = session.reviews.get(payload.shot_id) or {"history": []}
    entry = {
        "verdict": payload.verdict, "note": full_note, "issues": issues,
        "detail": note, "at": _now_iso(),
    }
    record.update(entry)
    record["prompt"] = _prompt_for(shot, note)
    record["history"] = list(record.get("history", [])) + [entry]
    session.reviews[payload.shot_id] = record

    # 审核结果同步到当前片段版本：合格/不合格直接决定行的颜色与“重做”按钮
    active_id = session.active_clip.get(payload.shot_id)
    for clip in session.clips.get(payload.shot_id, []):
        if clip["id"] == active_id:
            clip["status"] = payload.verdict
            clip["note"] = full_note
            clip["issues"] = issues
            clip["detail"] = note
            if payload.verdict == "rejected":
                clip["reason"] = full_note
            break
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


class ViewsIn(BaseModel):
    character_id: str
    views: dict[str, str]  # front / side / back -> data URL
    replace: bool = False


@app.post("/api/character/views")
def save_character_views(payload: ViewsIn) -> dict:
    """保存三视图：系统生成或使用者上传的图片都走这里写入状态。"""
    if payload.character_id not in session.characters:
        raise HTTPException(status_code=404, detail="角色不存在")
    for view, data in payload.views.items():
        if view not in {"front", "side", "back"}:
            raise HTTPException(status_code=400, detail=f"未知视角 {view}")
        if not isinstance(data, str) or not data.startswith("data:image/"):
            raise HTTPException(status_code=400, detail="图片必须是 data URL")
        if len(data) > 2_000_000:
            raise HTTPException(status_code=400, detail="单张图片不能超过约 1.5MB")
    if payload.replace:
        session.character_views[payload.character_id] = dict(payload.views)
    else:
        session.character_views.setdefault(payload.character_id, {}).update(payload.views)
    return serialise_state()


class GenerateViewsIn(BaseModel):
    character_id: str
    views: list[str] = ["front", "side", "back"]


@app.post("/api/character/views/generate")
def generate_character_views(payload: GenerateViewsIn) -> dict:
    """按第一步选定的画风，用图片模型生成角色三视图。

    - 正视图先生成；侧视/背视把正视图 URL 作为参考图传入，保持同一人物。
    - 产物落盘到 static/characters/，返回可访问 URL。
    - 图片模型未配置或调用失败：返回 400 + 真实原因，前端可回退占位图。
    """
    cv = session.characters.get(payload.character_id)
    if cv is None:
        raise HTTPException(status_code=404, detail="角色不存在")
    allowed = {"front", "side", "back"}
    ordered = [v for v in payload.views if v in allowed]
    if not ordered:
        raise HTTPException(status_code=400, detail="请选择要生成的视角")

    config = settings_store.config
    if not (config.image_base_url.strip() and config.image_api_key.strip()):
        raise HTTPException(status_code=400, detail="图片模型未配置，请在设置面板填写图片模型 URL/Key/Model")

    style_key = session.visual_style
    spec = {
        "hair": cv.spec.hair,
        "wardrobe": cv.spec.wardrobe,
        "accessories": cv.spec.accessories,
    }
    results: dict[str, str] = {}
    errors: dict[str, str] = {}
    reference_url = ""
    for view in ordered:
        try:
            image_url = generate_view(
                config,
                name=cv.name,
                spec=spec,
                view=view,
                style_key=style_key,
                reference_url=reference_url,
            )
            content = download_image(image_url)
            safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in payload.character_id)
            filename = f"{safe_id}_{style_key}_{view}.png"
            path = save_image(content, characters_dir, filename)
            url = f"/static/characters/{path.name}"
            results[view] = url
            if view == "front":
                # 侧视/背视用本地文件 URL 作参考，避免外链过期
                reference_url = "data:image/png;base64," + base64.b64encode(content).decode("ascii")
        except ImageError as exc:
            errors[view] = str(exc)

    session.character_views.setdefault(payload.character_id, {}).update(results)
    state = serialise_state()
    if errors:
        state["view_errors"] = errors
    if results:
        state["view_generated"] = list(results.keys())
    state["view_style"] = style_key
    return state


class GenerateIn(BaseModel):
    shot_ids: list[str] = []


@app.post("/api/generate/run")
def run_generation(payload: GenerateIn) -> dict:
    if session.task.stage not in {
        "board_locked", "generating", "qa", "repairing", "compositing"
    }:
        raise HTTPException(status_code=400, detail="需先完成分镜定板才能生成")
    shot_ids = list(dict.fromkeys(payload.shot_ids))
    if not shot_ids:
        raise HTTPException(status_code=400, detail="请指定要生成的镜头编号")
    start_generation(shot_ids)
    return serialise_state()


class RollbackIn(BaseModel):
    shot_id: str
    clip_id: str


@app.post("/api/generate/rollback")
def rollback_clip(payload: RollbackIn) -> dict:
    target = next(
        (
            c
            for c in session.clips.get(payload.shot_id, [])
            if c["id"] == payload.clip_id
        ),
        None,
    )
    if target is None:
        raise HTTPException(status_code=404, detail="该版本不存在")
    if target["status"] == "running":
        raise HTTPException(status_code=400, detail="生成中的版本不能回滚")
    target["status"] = "succeeded"
    target["reason"] = ""
    session.active_clip[payload.shot_id] = target["id"]
    record = session.reviews.setdefault(payload.shot_id, {"history": []})
    record.setdefault("history", []).append(
        {"verdict": "rollback", "note": f"回滚到 {target['id']}", "at": _now_iso()}
    )
    record["verdict"] = "pending"
    record["prompt"] = target["prompt"]
    return serialise_state()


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
    kind = payload.kind if payload.kind in {"llm", "video", "image"} else "llm"
    saved_base = {
        "llm": config.llm_base_url,
        "video": config.video_base_url,
        "image": config.image_base_url,
    }[kind]
    saved_key = {
        "llm": config.llm_api_key,
        "video": config.video_api_key,
        "image": config.image_api_key,
    }[kind]
    base = (payload.base_url or saved_base).strip()
    key = (payload.api_key or "").strip()
    if not key or is_masked(key):
        key = saved_key
    if not base:
        raise HTTPException(status_code=400, detail="请先填写 Base URL")

    if kind == "image":
        return {
            "kind": "image",
            "source": "hint",
            "models": ["doubao-seedream-4-5", "其他 OpenAI 兼容图像模型"],
            "ready": config.image_ready,
            "model": config.image_model,
            "note": "填好 Base URL / Key / Model 并保存后，形象页即可按画风生成三视图",
        }

    if kind == "video":
        # 视频服务多为私有协议，不通用 /models；返回候选模型 + 配置就绪状态
        return {
            "kind": "video",
            "source": "hint",
            "models": VIDEO_MODEL_HINTS,
            "ready": settings_store.config.video_ready,
            "model": settings_store.config.video_model,
            "note": "填好 Base URL / Key / Model 并保存后，生成页将自动切换为真实调用",
        }

    if not key:
        raise HTTPException(status_code=400, detail="请先填写 API Key")

    try:
        models = list_models(base, key)
    except LLMError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"kind": "llm", "source": "api", "models": models}
