# AI 视频制片 Agent —— 项目讲解

> 目标岗位：**Agent 开发工程师**
> 项目性质：个人项目（求职作品集）
> 领域标签：AIGC · 视频生成
> 能力标签：多 Agent 协作 · 结构化输出 · 人在环定板 · 成本与报价 · 可评测
> 状态：设计稿 v2.2；领域内核（定板 / 状态机 / 报价 / 校验 / 影响面）与真实生成链路（视频 / 图片）已实现，一致性校验与对照评测待接入

---

## 0. 一句话

> 给一个剧本，先出角色形象、再出分镜，**两次人工定板**确认后才进入花钱的生成阶段。每个镜头绑定角色版本，所以客户改形象时只重做受影响的镜头。

核心不是"一键出片"，而是**把影视生产的定板流程工程化**：可审核、可报价、可复现、改稿可控。

---

## 1. 背景

### 1.1 真实动机（来自岗位经历）

我在视频生成岗位做过企业宣传片的 AI 生产。交付中真正让人加班的原因，从来不是"模型画得不够好"，而是三件事：

| 痛点 | 表现 | 代价 |
|---|---|---|
| **改稿** | 客户改一个角色形象、一句台词，整条片子重做 | 前面几小时的生成全废 |
| **跨镜头不一致** | 同一角色在特写、中景、侧脸里像三个人 | 客户一眼看出"不是同一个人" |
| **报价失控** | 报价靠拍，做完发现亏；废片率高但事前不知道 | 毛利为负，且无法复盘 |

这三件事没有一个能靠"换个更强的模型"解决。它们都是**流程和工程问题**——这正是 agent 系统该干的活。

### 1.2 为什么这个项目适合证明 agent 工程能力

它不是"调 API 出片"，而是天然包含 agent 系统的全部难点：

- **多角色协作**：导演做规划、分镜做拆解、连续性角色把关，各有独立职责与契约
- **开放式输出**：没有唯一正确答案，只能评分 + 定板
- **人在环**：两次审批是业务流程的正式环节，不是异常分支
- **成本发散**：视频按秒计费，重试一次就是几块钱，必须有硬约束
- **长任务**：一次生成几十秒到几分钟，必须能断点恢复
- **可复现要求高**：客户说"上次那版好看"，你得能还原

**这些都是 agent 工程师面试里的高频考点，而这个项目每个都能落到代码上。**

---

## 2. 与简历上其他项目的关系

我还有一个电商项目 `novashop-agent`（Supervisor 多 Agent + Grounding RAG + HITL + RBAC + trace + Golden Set）。两个项目的差别是场景带来的，不是刻意设计：

| | NovaShop（电商） | 本项目（视频生产） |
|---|---|---|
| 输出 | 回答 / 交易动作 | 一批视频镜头 |
| 正确性 | 有标准答案，可断言 | 没有标准答案，只能评分 |
| 主要风险 | 越权、幻觉、重复提交 | 角色不一致、成本超支、废片 |
| 工程重点 | 工具权限、事务幂等 | 质量闭环、定板版本、报价 |

一句话：**电商项目练"agent 别做错事"，这个项目练"agent 做出来的东西不够好时怎么办"。**

> 不上升到"两种 agent 范式"这类说法。面试时说清场景差异就够了，拔太高反而显得在凑概念。

---

## 3. 六个核心设计判断

每条都是取舍，被追问要能说出放弃的那一面。

### 判断 1：真正的 agent 只有 2 个，其余 4 个是确定性组件

| 组件 | 形态 | 理由 |
|---|---|---|
| **Director** | 真 agent（规划 + 监督） | 要在约束下做取舍，没有唯一解 |
| **Casting** | 真 agent（结构化生成） | 从剧本文本理解角色，规则写不出来 |
| **Storyboard** | 真 agent（按场单次调用） | 场→镜的拆分需要判断 |
| **Continuity** | ❌ 确定性 + VLM 解释 | 把关者不能是被把的那一方 |
| **Shot worker** | ❌ 纯执行 | 输入输出都由上游定好 |
| **Editor** | ❌ FFmpeg 管线 | 合成没有需要"判断"的地方 |

**放弃的是**："多 agent 协作"这个卖点的数量感。**换来的是**：可测、可计费、可解释。

### 判断 2：Director 永远不直接调生成模型

它只有 5 个工具：`readScript` / `proposeCharacters` / `proposeShots` / `estimateCost` / `requestHumanApproval`。

一旦允许它自己发 `generateVideo` 请求，预算守卫就形同虚设，断点恢复也无从谈起。

### 判断 3：定板 = 不可变快照 + 下游绑定

```sql
-- 角色 v3 定板后，用户说"换个发型"，影响面是一条 SQL
SELECT s.id, s.duration, s.est_cost
FROM shot s JOIN shot_character sc ON sc.shot_id = s.id
WHERE sc.character_id = $1
  AND sc.character_version < $2
  AND s.state IN ('ready','approved','rendered');
```

返回"影响 23 个镜头，预计 ¥19.8 / 12 分钟"，用户确认后才动。

**这个功能不需要额外代码**——是数据模型对了自然长出来的。

### 判断 4：一致性靠首帧锚定 + 确定性校验，不靠 LLM 互评

- **生成侧**：用定板角色图生成每个镜头的首帧，再图生视频。一致性靠首帧，不靠模型"记住"
- **校验侧**：抽帧 → 人脸 embedding 距离 + OCR 模板匹配 + 帧间 SSIM。VLM 只负责写人类可读的失败原因

> 用一个模型检查另一个模型的产物，你得到的是"两个模型意见一致"，不是"产物正确"。

### 判断 5：修复分级，绝不整片重跑

| 问题 | 错误做法 | 正确做法 |
|---|---|---|
| 单镜角色不像 | 整片重跑 | 只重生该镜头 |
| 某镜形变 | 重抽 3 次 | 先缩短时长到 4s，再重抽 |
| 文字/logo 糊 | 调 prompt | **不交给模型生成**，后期合成贴图 |
| 主体根本不支持 | 无限重试 | 换模型（能力问题 ≠ 运气问题） |

**区分"运气问题"和"能力问题"**是 Repair 的核心逻辑。

### 判断 6：先有 baseline，才有资格谈优化

第 1 周必须跑出裸 pipeline 的数字。项目成本结构决定实验只能做在**镜头级**，不做整片级——详见第 8 章。

---

## 4. 系统架构

```
剧本
 ├─[1] Director: 剧本解析 → 场次表 + 角色清单
 │       └─ Casting: CharacterSpec（槽位化）+ 候选形象图
 │             └─ ⛔ Gate1 形象定板 → CharacterBible v1（不可变快照）
 │
 ├─[2] Storyboard: 场 → 镜（结构化 Shot[]）
 │       └─ 报价引擎：镜头数 × 时长 × 单价 ÷ 一次通过率
 │             └─ ⛔ Gate2 分镜定板（含费用/耗时预估）
 │
 ├─[3] Shot worker: 并发按镜生成
 │       └─ 首帧锚定 → 图生视频 → 抽帧
 │             └─ Continuity: SSIM / embedding / OCR 判定
 │                   └─ 不过 → Repair（单镜重生 / 缩短时长 / 换模型）
 │
 └─[4] Editor: 拼接 / 配音 / 字幕 / 多规格导出 → 成片
         └─ ⛔ Gate3 成片确认
```

横切能力：**预算守卫 / 状态机与断点恢复 / 结构化输出校验 / 确定性兜底 / trace 与回放**。

**入口分流是系统能力，不是提示词能力。** 剧本制片与产品宣传片由两个下单接口区分：
`/api/plan` 解析剧本文本，`/api/promo/plan` 消费结构化表单（`app/promo.py`）并按固定模板产出
8 镜 × 4 秒 = 32 秒的计划。调用方显式选择，模型不做意图识别；两种入口产出同一种
`ProductionPlan`，下游校验、定板、生成、审核与溯源完全一致。画风同样由调用方勾选，
确定性写入每条镜头提示词，避免同一项目内人物与场景画风漂移。图片模型 URL / Key / Model
在配置层预留，掩码持久化，待形象生成接入时直接读取。

---

## 5. 模块详解

### 5.1 Director

**它没有对话记忆。** 每次唤醒从数据库重建只读状态切片：`project + script + 已定板角色 + 预算余额 + 当前阶段 + 历史决策`。

**双模式**：

- `plan()`：一次性产出 `ProductionPlan`，交给编排器执行
- `supervise(event)`：只在 `shot.failed` / `qa.rejected` / `quote.exceeded` 时唤醒，做一个决策

```python
class ProductionPlan(BaseModel):
    scenes: list[Scene]              # 场次 + 镜头
    casting_needs: list[CastingNeed] # 需要设计的角色
    budget_allocation: BudgetSplit   # casting / board / generation 三段预算
    risks: list[Risk]                # 风险项，呈现给用户
    model_suggestions: list[ModelSuggestion]
```

**校验器是代码，不是 prompt**：

```python
def validate_plan(plan, ctx) -> list[ValidationError]:
    # 总时长在 [min, max]
    # 镜头数在允许区间
    # 每个 shot 绑定已定板角色版本 或 显式标注 no_character
    # 运镜必须来自品类允许集合
    # estimate(plan).expected <= ctx.budget_cap
    # 每个 casting_need 都能在剧本里找到出处
```

**失败路径**：

```
generate → validate → 带错误信息 repair（≤2 次） → 仍失败 → rule_based_plan(script) 兜底
```

`rule_based_plan()` 不聪明，但永远可用——它保证 LLM 全挂时系统仍能产出一版可人工修改的分镜。**这个函数大概 150 行，价值极高。**

### 5.2 Casting

产出**槽位化**的角色规格，而不是一段 prompt：

```python
class CharacterSpec(BaseModel):
    face: str          # 脸型/五官
    hair: str
    body: str
    wardrobe: str
    accessories: str
    age: str
    style: str
```

**为什么必须拆槽位**：用户一定会说"脸再瘦一点""换成黑色风衣"。拆了槽位才能局部重绘，不拆只能整张重抽，体验立刻崩。

每张候选存 `candidate` 表，定板时把选中者 promote 成 `character_version`（不可变），未选中的保留可回溯。

### 5.3 Storyboard

**必须按场切分**——3 分钟短剧的剧本直接喂给一个 LLM 产分镜会丢细节。每场独立生成，Director 只维护场间连贯性摘要。

```python
class Shot(BaseModel):
    shot_id: str
    scene_id: str
    duration: float                  # 硬约束：4–6 秒
    shot_size: Literal["close", "medium", "wide", "full"]
    camera_move: Literal["push_in", "orbit", "light_sweep", "pan", "static"]
    characters: list[CharacterRef]   # (character_id, version)
    action: str
    dialogue: str | None
    est_cost: float
```

### 5.4 Continuity

**不是 LLM agent。** 三层确定性检测：

| 检测项 | 方法 | 阈值 |
|---|---|---|
| 商品/角色外观一致 | 人脸/主体 embedding 与定板图距离 | 按模型标定 |
| logo / 文字保真 | 模板匹配 + OCR | 相似度 ≥ 0.9 |
| 时序稳定（有无形变） | 帧间 SSIM | **≥ 0.88**（商用阈值） |
| 综合 | 三项任一不过即 fail | — |

VLM 只在失败时被调用，作用是把"SSIM 0.71"翻译成"第 2 秒瓶身左侧轮廓塌陷"。

**可靠性证明**：人工标注 50 个镜头片段，算 Continuity 与人的一致性（Cohen's κ）。κ < 0.6 就调阈值，不带病上线。

### 5.5 Shot worker + 模型路由

```python
class VideoProvider(Protocol):
    def capabilities(self) -> Capabilities: ...   # 时长档位/分辨率/首尾帧/多主体参考/成本/region
    def generate(self, first_frame: bytes, prompt: str, **params) -> Generation: ...
```

**首帧锚定流程**：

```
定板角色图 → 图生图生成该镜头首帧（注入角色参考）→ 首帧 + prompt → 图生视频
```

路由策略：

| 阶段 | 档位 | 理由 |
|---|---|---|
| 首轮草稿 | 便宜档 + 低分辨率 | 大部分会被 Continuity 毙掉 |
| 第 2 轮修复 | 中档 | 便宜档连续失败说明是能力问题 |
| 定稿 | 高档 + 目标分辨率 | 只对通过的镜头重跑一次 |

**硬约束**：单镜时长 4–6 秒。行业实测数据表明长片段形变率随时长线性上涨，长片靠后期拼接，不靠单段生成。

### 5.6 Editor

拼接、配音（角色 voice_id）、字幕、多规格导出（9:16 / 16:9 / 1:1）。

确定性 FFmpeg 管线，无 agent 参与。

### 5.7 报价引擎

```python
class ModelProfile(BaseModel):
    id: str
    provider: str
    region: Literal["cn", "global"]        # 决定数据出境合规
    durations: list[int]                   # 支持的时长档位
    resolutions: list[str]
    supports: Supports                     # first_frame / last_frame / multi_ref / audio
    pricing: PricingRule
    measured: Measured                     # ★ 自己实测，不是厂商宣称
```

```python
class Measured(BaseModel):
    first_pass_rate: float      # 一次通过率
    p95_latency_sec: int
    samples: int                # 样本数，低于阈值时用保守先验
```

**报价公式**：

```
单镜基准成本 = 单价 × 时长（或按 credit 折算）
单镜期望成本 = 基准成本 × [1 + (1-p) + (1-p)^2]   ← p 为实测一次通过率
期望尝试次数 = 1 + (1-p) + (1-p)^2，截断到 MAX_ATTEMPTS = 3 次
任务期望成本 = Σ单镜期望成本 + 后期/配音/多规格导出
报价区间     = [乐观值, 期望值, 悲观值]
```

> 与早期稿件的差异：早期写「基准成本 ÷ 一次通过率」，没有上界，无法承诺；
> 现按执行层硬上限 3 次截断，代码常量为 `app/pricing.py::MAX_ATTEMPTS`。
> 接入真实 provider 时必须落实同样的重试上限，否则报价会低估。

**三条硬要求**：

1. **报价快照**：每次报价落 `quote` 记录（含 model + pricing 版本、有效期）。涨价不影响已报的价。
2. **冻结—结算**：报价后冻结额度（hold），执行中扣减，完成后结算（settle），差额释放。绝不"先跑完再算账"。
3. **估准率监控**：`|实际 − 期望| / 期望` 按模型统计，目标 MAPE < 15%。这是整个成本体系的反馈闭环。

---

## 6. Agent 运行时

### 6.1 状态机

```
draft → analyzing → casting → ⛔awaiting_casting_lock → casting_locked
      → storyboarding → ⛔awaiting_board_lock → board_locked
      → generating（并发） → qa → compositing → ⛔awaiting_final → delivered
                                            ↑
                                    repairing ┘（单镜，不阻塞其他镜头）
任意阶段 → paused / cancelled / revising
```

- `⛔awaiting_*` 是**持久化状态**，落库挂起，等审批事件推进
- `revising` 独立于 `failed`——客户改需求不是系统失败，不该复用重试逻辑
- `repairing` 是**镜头级**状态，不阻塞批次

### 6.2 结构化输出 + 校验 + 修复 + 兜底

```
generate → validate → repair（≤2 次） → fallback（确定性）
```

```python
class Agent(Protocol[I, O]):
    def run(self, input: I, ctx: RunContext) -> AgentRun[O]: ...
    def validate(self, output: O, ctx: RunContext) -> list[ValidationError]: ...
    def fallback(self, input: I, ctx: RunContext) -> O: ...   # ← 必选，不实现编译不过
```

**不用 ReAct 自由 tool-use 循环。** 无法做覆盖率测试的状态机不是工程。

### 6.3 预算守卫

```python
class BudgetGuard:
    def check(self, action: Action) -> Literal["ok", "degrade", "stop"]: ...
```

- `degrade`：换便宜模型 / 降分辨率 / 减少候选数
- `stop`：硬停，交付已完成部分 + 说明缺什么

### 6.4 零 Key 可演示

面试现场不能依赖外部 API 和网络：

- **无 Key 模式**：用 Pillow + FFmpeg 生成占位分镜板（镜头框、角色色块、时长标注），跑通全流程状态机与报价
- **有 Key 模式**：自动切换真实生成

保证任何一台电脑 `python run.py` 就能演示完整流程。

---

## 7. 数据模型

| 表 | 关键字段 |
|---|---|
| `project` | id, name, script, budget_cap, state |
| `task_stage` | id, project_id, kind, state, attempt, started_at |
| `character` | id, project_id, name, latest_version |
| `character_version` | id, character_id, version, spec_json, ref_images, locked_at ★不可变 |
| `candidate` | id, subject_type, subject_id, artifact_id, selected |
| `shot` | id, project_id, scene_id, seq, duration, shot_size, camera_move, state, est_cost |
| `shot_character` | shot_id, character_id, **character_version** ★版本绑定 |
| `artifact` | id, sha256, kind, uri, w, h, duration, provenance_json |
| `critique` | id, artifact_id, ssim, embedding_dist, ocr_score, passed, reason |
| `repair_attempt` | id, shot_id, strategy, round, cost_cny |
| `quote` | id, project_id, model_profile_id, pricing_version, min/expected/max, valid_until |
| `cost_event` | project_id, shot_id, provider, model, unit, qty, amount |
| `approval` | project_id, gate, actor, action, comment, decided_at |
| `audit_log` | actor, action, target, before, after, at（append-only） |

**两个关键设计**：

1. **不用单一 `status` 字段**。企业需求一上来就要"某阶段失败但成果保留""部分镜头已完成"，单一枚举立刻崩。用 `task_stage` 表 + 当前指针。
2. **`asset.sha256` 唯一索引**——内容寻址，同素材不重复计费。

---

## 8. 评测体系

### 8.1 成本结构决定实验规模

视频按秒计费：5 秒 720P 单条大致 ¥2–18（模型间差 40 倍）。所以：

- **实验做在镜头级，不做整片级**（整片 12 镜 × 30 个剧本 = 360 条，成本过高）
- 评测集：**24 个镜头片段**，覆盖 4 类（特写 / 中景 / 全身 / 侧脸）+ 3 个角色
- 整片只在最后做 2–3 条端到端验证

一次完整实验的生成预算控制在 **¥500 以内**。

### 8.2 指标

| 指标 | 定义 | 为什么重要 |
|---|---|---|
| **一次通过率** | 首轮生成即过 Continuity 的比例 | 决定报价里的重试系数 |
| **可用率** | 经 Repair 后最终可用比例 | 客户真正拿到东西的比例 |
| **形变率** | 出现轮廓/logo/纹理失真的样本占比 | 商用红线 |
| **帧间 SSIM** | 商品/主体区域时序稳定性 | 商用阈值 ≥ 0.88 |
| **单条可用素材成本** | 总成本 ÷ 可用条数 | **唯一该看的成本指标** |
| **Continuity-人一致性** | Cohen's κ | 证明自动校验可信 |
| **估准率** | \|实际−期望\|/期望 的 MAPE | 证明报价不是拍脑袋 |

> 不要报"生成速度"。快但废片多的系统，实际成本更高。

### 8.3 对照实验（第 7 周核心产出）

同一批 24 个镜头，三种策略：

| 组 | 策略 |
|---|---|
| A | 裸生成：文本 prompt 直出，无首帧，不校验 |
| B | A + 首帧锚定 + Continuity 校验 + 重抽（≤3 次） |
| C | B + 分级 Repair（缩短时长 / 换模型 / 局部重绘）+ 模型路由 |

预期结论（数字待实测）：

| 组 | 一次通过率 | 可用率 | 总成本 | 可用条数 | 单条可用成本 |
|---|---|---|---|---|---|
| A | 【待填】 | 【待填】 | 【待填】 | 【待填】 | 【待填】 |
| B | 【待填】 | 【待填】 | 【待填】 | 【待填】 | 【待填】 |
| C | 【待填】 | 【待填】 | 【待填】 | 【待填】 | 【待填】 |

C 组的意义：如果分级 Repair 让"单条可用成本"低于 B，就证明了**聪明的修复比暴力重抽更省钱**——这是项目最想证明的一件事。

---

## 9. 技术选型

| 层 | 选型 | 理由 |
|---|---|---|
| 语言 | Python 3.11+ | 与现有项目一致，模型生态最全 |
| Web | FastAPI + Pydantic v2 | 结构化输出 + 校验一体化 |
| ORM/DB | SQLAlchemy 2.x + SQLite / Postgres | 零依赖启动 |
| 图像/视频处理 | Pillow + FFmpeg | 首帧、合成、抽帧、SSIM，全本地 |
| 指标 | numpy + 自写 SSIM / 模板匹配 | 可解释、可复现 |
| 生成 | `VideoProvider` 抽象 + capability matrix | 不焊死单一厂商 |
| 观测 | 自建 trace + Prometheus `/metrics` | 对齐现有项目 |

### 明确不用的东西（要能讲理由）

| 不用 | 理由 |
|---|---|
| LangGraph / CrewAI | 流程是受控 DAG + 有限决策点，框架的状态管理挡住断点恢复和预算硬停 |
| ReAct 自由循环 | 无法做覆盖率测试 |
| 自研工作流引擎 | 单人项目 SQLite + 状态表够用；ADR 写清"什么规模该换 Temporal" |
| 多租户 / 计费 / 备案 | 作品集不需要真跑；写成一页《上线补齐清单》更显成熟 |
| LLM 互评做一致性检查 | 得到的是"两个模型意见一致"，不是"产物正确" |

---

## 10. 目录结构

```
ai-film-studio/
├─ app/
│  ├─ agent/
│  │  ├─ runtime.py        # 执行循环、状态机、断点恢复、超时
│  │  ├─ director.py       # plan / supervise + validate_plan + rule_based_plan
│  │  ├─ casting.py
│  │  ├─ storyboard.py
│  │  ├─ continuity.py     # SSIM / embedding / OCR（确定性）
│  │  ├─ repair.py         # 缺陷 → 策略分派
│  │  ├─ guardrails.py     # 预算守卫、运镜白名单
│  │  ├─ prompts.py
│  │  └─ types.py
│  ├─ providers/           # VideoProvider 抽象 + 适配 + capability matrix
│  ├─ pricing/             # ModelProfile / PricingRule / estimate / 冻结结算
│  ├─ assembly/            # FFmpeg 拼接、配音、字幕、多规格导出
│  ├─ evals/               # 评测集、A/B/C 实验、κ 校准、估准率
│  ├─ observability/
│  ├─ security/            # 注入拦截、内容审核、生成标识
│  ├─ api/
│  ├─ domain.py  models.py  schemas.py  config.py  database.py  main.py
├─ data/  docs/  scripts/  tests/
├─ pyproject.toml  requirements.txt  run.py  README.md
```

**可测性要求**：`agent/` 与 `pricing/` 不得直接发网络请求，provider 依赖注入。这样绝大部分逻辑无需 Key 即可单测。

---

## 11. 八周实施计划

| 周 | 任务 | 验收标准 |
|---|---|---|
| 1 | 裸 pipeline baseline（A 组）+ 24 镜头评测集 + 指标脚本 | 跑出 A 组四项数字 |
| 2 | `pricing`：ModelProfile、PricingRule、estimate、冻结结算 | 报价能算出区间，有快照 |
| 3–4 | Director：ProductionPlan、validate_plan、repair、`rule_based_plan` 兜底 | 故意让校验失败 3 次，能正确降级 |
| 5 | Casting + Storyboard + Gate1/Gate2 持久化审批 | 两级定板可挂起可恢复 |
| 6 | Continuity + Repair + 模型路由 | B/C 组能跑通，单镜成本可追踪 |
| 7 | 对照实验 A/B/C + κ 校准 + 估准率 | 产出完整对照表 |
| 8 | 5 分钟演示 + 5 篇 ADR + README | 任何电脑 `python run.py` 可演示 |

第 1 周和第 7 周是灵魂，中间六周都为这两周服务。

---

## 12. 简历怎么写

> **AI 视频制片 Agent** ｜ 个人项目 ｜ Python / FastAPI / FFmpeg / 多 Agent / OTel
>
> - 设计 Director–Casting–Storyboard–Continuity 多 Agent 制片流程，将"剧本到成片"拆为**两次人工定板 + 三次自动质检**，单条素材返工率从【X】% 降至【Y】%
> - 实现**角色版本快照 + 镜头绑定**模型，改稿影响面可一条 SQL 计算（"影响 23 镜 / ¥19.8 / 12 分钟"），改稿重生成成本下降【X】%
> - 采用**首帧锚定** + 帧间 SSIM / embedding / OCR 三层确定性校验替代 LLM 互评，Continuity 与人工判定一致性 **Cohen's κ = 【X】**，形变率从【X】% 降至【Y】%
> - 构建**报价引擎**：期望成本 = 单价 ÷ 实测一次通过率，输出区间报价 + 冻结/结算，报价估准率 MAPE 【X】%
> - 实现结构化输出校验 + repair + **确定性兜底**，模型不可用时仍产出可人工修改的分镜，任务失败率【X】% → 【Y】%

**关键词**：多 Agent 协作、结构化输出、确定性兜底、人在环审批、版本快照、模型路由、预算守卫、Golden Set 回归、可观测、轨迹回放。

> ⚠️ 数字必须真跑出来。面试官一定会问"这个 X% 怎么测的"。

---

## 13. 面试问答（12 题）

**Q1：这套系统对外是多 agent，实际只有两个？**
是。Director 和 Casting/Storyboard 需要判断，其余四个（Continuity、Shot worker、Editor、pricing）输出都能被规则校验，用确定性实现。这样可测、可计费、可解释。多 agent 数量本身不是指标，能不能收敛才是。

**Q2：为什么不用 LangGraph / CrewAI？**
流程是受控 DAG + 有限决策点。框架的状态管理挡住两件我要的东西：审批态要落库挂起、预算超限要能硬停。几十行显式状态机更可控。

**Q3：角色一致性怎么保证？**
两条：生成侧用首帧锚定（定板图 → 该镜首帧 → 图生视频），一致性靠静态首帧而不是模型记忆；校验侧用 embedding 距离 + OCR 模板 + 帧间 SSIM，阈值 0.88。不通过只重生该镜头。

**Q4：为什么一致性检查不用 LLM 评审？**
用一个模型检查另一个模型的产物，得到的是"两个模型意见一致"，不是"产物正确"。而且 LLM 输出不稳定，无法做阈值判定和回归。所以只在失败时用 VLM 写人类可读的原因。

**Q5：改稿怎么只重做受影响的镜头？**
`shot_character` 上存 `character_version`。角色定板后版本不可变，改版生成 v+1，未升级的镜头用一条 SQL 就能查出来，附上时长和单价直接算钱。

**Q6：报价凭什么准？**
期望成本 = 单价 ÷ 实测一次通过率。一次通过率是我自己跑出来的，不是厂商宣称值。另外给区间不给精确值，加冻结/结算，最后用 MAPE 监控估准率，超阈值就校准。

**Q7：为什么单镜限制 4–6 秒？**
长片段形变率随时长线性上涨，这是实测结论。所以长片靠多镜头后期拼接，不靠单段生成长视频。这也顺带降低了单次失败的成本。

**Q8：模型全挂怎么办？**
`fallback()` 是 Agent 接口必选方法。Director 有 `rule_based_plan()`，按剧本场次套默认镜头模板，产出一版可人工修改的分镜。系统永远能交付中间产物，不返回 500。

**Q9：怎么评测？**
24 个镜头片段，三组对照（裸生成 / 加首帧+校验 / 加分级 Repair）。核心看"单条可用素材成本"，不是生成速度。因为快但废片多，实际更贵。

**Q10：为什么只能做镜头级实验？**
成本。整片 12 镜 × 30 剧本是 360 条，预算不可接受。镜头级 24 条能把结论跑出来，整片只做 2–3 条端到端验证。这是资源约束下的取舍，我在文档里写明了样本量局限。

**Q11：这个项目和你的电商项目有什么区别？**
电商项目是有标准答案的场景，重点是工具权限和事务幂等；这个项目没有唯一答案，重点变成质量闭环、定板版本和报价。难点完全不同。

**Q12：上生产还差什么？**
多租户配额、真实内容审核接入、深度合成标识与备案、观测升级到标准 OTel + 告警、以及把状态机换成 Temporal 量级的编排。这些我写了清单但刻意没做，单人项目投入产出比太低。

---

## 14. 市场与竞品

| 层 | 代表 | 状态 |
|---|---|---|
| 模型层 | Seedance 2.x、可灵 3.0、Veo 3.1、Wan 3.0 | 成熟，按秒计费 |
| Agent 底座 | 火山 [Seedance Managed Agent](https://www.dtinsight.com.cn/sys-nd/4287.html)、阿里 [Aidge](https://help.aliyun.com/zh/aidge/api-aidge-2026-04-28-videogeneration) | 已把"规划→生成→检查"做成 API |
| 创作工具 | [即梦短剧工作室](https://it.ithome.com/archiver/1/017/943.htm)、LTX Studio | 面向创作者 |
| 行业服务商 | [筷子科技](https://m.sohu.com/a/1043189655_100116740/)（1.3 万企业客户） | 规模化交付 |

**怎么答**：

> "生成和编排这一层已经被大厂做成 API 了，我不在那个战场。我做的是**定板流程、改稿影响面、报价与预算**——这些太依赖具体交付场景，大厂不会做成通用 API，但它们恰好是项目亏钱的地方。"

一个可用的数据点：模型单价跨度极大（[14 个模型 $0.03–$1.21/秒](https://www.seeddance.io/ai-video-price-index)，差 40 倍）。**价格差 40 倍，正是"模型路由 + 报价引擎"存在的全部理由。**

另一个可引用的行业基线：某电商图生视频工程实践实测商品形变率 6%–31%（品类差异大，服饰最差），商用阈值 SSIM ≥ 0.88，并建议单段控制在 4–6 秒——这和我第 8 章的阈值设定是同一套标准。

---

## 15. 已知局限（主动说）

1. **样本量小**：24 个镜头片段，只能说验证了方向，不能说达到生产可用率。
2. **整片只跑 2–3 条**：端到端链路验证不充分。
3. **评测集自建**：镜头类型和角色都是我构造的，真实剧本的复杂度更高。
4. **单机架构**：无分布式调度，批量规模受单机并发限制。
5. **合规只有设计**：深度合成标识、内容审核、备案只有设计说明，没走真实流程。
6. **报价先验**：`first_pass_rate` 样本少时用保守先验，实际偏差可能较大。

---

## 16. 五件交付物

| # | 交付物 | 作用 |
|---|---|---|
| 1 | 可运行代码（零 Key 可演示） | 证明能落地 |
| 2 | 24 镜头 A/B/C 对照报告 | 证明有量化能力 |
| 3 | 5 分钟演示录屏 | 第一分钟抓注意力 |
| 4 | 5 篇 ADR | 证明决策过程 |
| 5 | κ 校准报告 + 估准率报告 | 证明"自动校验"和"报价"不是自嗨 |

---

*文档版本：v2.1（改为视频方向；对齐已实现的领域内核，执行层仍为设计）*
