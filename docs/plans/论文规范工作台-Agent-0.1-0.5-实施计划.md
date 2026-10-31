---
title: "论文规范工作台 Agent 0.1-0.5 - Plan"
type: feat
date: 2026-10-23
artifact_contract: ce-unified-plan/v1
artifact_readiness: implementation-ready
product_contract_source: ce-plan-bootstrap
execution: code
---

# 论文规范工作台 Agent 0.1-0.5 - Plan

## Goal Capsule

### Objective

在 0.1 到 0.5 版本内交付一个本地优先的论文规范 Agent。用户通过对话描述目标、提供论文和学校模板，Agent 调用确定性文档工具与可替换的大模型，按步骤解释发现并请求确认，最后生成格式化副本、审计报告和可继续修改的任务记录。

### Authority

1. 用户上传的学校模板、规范文件和用户确认的规则高于模型推断。
2. 规则包和工具返回的结构化证据高于模型的自然语言判断。
3. 确定性解析、修改、渲染和验证工具高于 Agent 生成的计划。
4. 本计划高于实现细节中的临时假设；不确定项必须进入 `needs_confirmation` 或 `needs_review`。

### Stop Conditions

- 不得在没有用户确认的情况下覆盖原稿、上传全文或导出最终交付文件。
- 不得把模型生成的参考文献、实验结果、结论或学校要求当作事实写入论文。
- 解析、修复或渲染无法验证时，任务必须暂停并给出证据、影响和人工处理入口。
- 任何版本未满足该版本验收标准，不进入下一版本。

### Execution Profile

- 交付形态：本地 Web 应用，可选连接外部模型；核心文档数据默认不出本机。
- 语言：界面和 Agent 默认中文，工具协议和代码字段使用英文。
- 文档优先级：DOCX 为主，PDF/图片为输入证据和解析来源。
- 版本策略：每个版本必须可独立启动、可演示、可回滚；所有修改写入新派生文件。

## Product Contract

### Summary

论文规范工作台 Agent 解决学生面对不同高校格式要求时的配置、识别和修改问题。它把学校规范转换为带证据的规则，把论文转换为可审计的中间文档模型，把修改拆成可确认的动作，并在最终导出前重新验证。

### Problem Frame

- 高校规范分散在 Word 模板、PDF 手册和示例论文中，规则可能随学院、学位层级和年份变化。
- Word 中的图、表、公式、题注、交叉引用和分页关系不能靠纯文本或大模型可靠处理。
- 学生需要自然语言协助，但论文原文、未发表研究和个人信息不应默认上传到外部服务。
- “降重/去 AI”不能等同于同义词替换或一个不可靠的检测分数。

### Actors

- 学生：上传文件、描述目标、确认规则、接受或拒绝建议、导出结果。
- 导师/审阅者：查看审计报告、证据和修改记录，可不直接编辑原稿。
- Agent：规划任务、调用工具、解释结果、请求确认、恢复中断任务。
- 文档工具：解析、审计、修改、渲染和验证，必须返回结构化结果。
- 模型提供方：提供对话、视觉、嵌入和重排序能力，不拥有文档修改权限。

### Requirements

#### R-001 Agent 任务创建

用户可以用一句自然语言创建任务，Agent 能识别目标类别并要求缺失的文件或元数据。目标类别至少包括模板分析、格式审计、格式修复、图表整理、引用检查和内容润色。

#### R-002 可恢复任务

任务由持久化状态机驱动。浏览器刷新、模型超时或用户离开后，可以从最近一个已完成步骤继续，不重复产生副本或重复扣除模型调用额度。

#### R-003 文件隔离

原始文件只读保存。每次修复生成带任务 ID 和版本号的派生文件；用户确认前不得标记为最终文件。

#### R-004 规则证据

每条规则至少记录来源文件、页码或模板样式名、提取值、置信度和确认状态。推断规则不能显示为学校官方要求。

#### R-005 规则可修改

用户可以确认、修改、禁用或标记规则为人工复核。规则包支持学校、学院、学位、年份继承以及版本比较。

#### R-006 论文中间模型

系统至少识别文档、章节、段落、列表、图片、表格、公式、题注、引用标记和参考文献，并保存源位置、页码或 OOXML 路径。

#### R-007 审计报告

报告按严重级别和类别展示问题：当前值、期望值、规则证据、影响范围、置信度、可修复性和建议动作。

#### R-008 用户确认

规则确认、修复计划、内容建议和最终导出必须是独立确认节点。确认显示原值、新值、依据、影响范围和撤销方式。

#### R-009 确定性修复

自动修复只通过工具执行，且输出变更清单。初期支持页边距、字体、字号、段落、样式、题注和高置信度编号修复。

#### R-010 渲染复核

修复后必须渲染页面并检查页边距、对象裁切、题注分离、表格分页和字段更新状态。渲染结果可关联到具体问题。

#### R-011 内容建议

润色、术语统一、逻辑和相似性提示以差异形式展示。模型不得直接写入论文，不得生成未提供的来源、数据或结论。

#### R-012 模型网关

外部和本地模型通过统一接口接入，记录供应商、模型、版本、提示模板、耗时、费用、失败原因和发送范围。

#### R-013 隐私控制

外部模型调用前显示目标模型、发送的文本范围和用途；用户可选择本地模式。全文、原始文件和 API Key 不得写入日志。

#### R-014 可观测性

每个 Agent 步骤有事件 ID、任务 ID、输入摘要、输出 schema 版本、耗时、状态和重试次数。日志默认脱敏。

### Acceptance Examples

1. 用户上传学校模板和论文后说“按模板检查格式”。Agent 先识别文件，再展示学校/学位/年份确认，不直接修改文件。
2. 模板没有明确规定表格题注位置。系统显示“未确认”，引用模板中观察到的样式，不自动修复。
3. 论文中出现“如图 3-2 所示”但没有对应题注。报告定位到正文段落，并把问题标为高优先级人工确认。
4. 用户拒绝全部字体修复。系统保留审计报告，任务可以继续做引用检查，且原稿不变。
5. 外部模型超时。Agent 重试一次后降级到本地/模拟模型或暂停任务，不能伪造完成结果。
6. 用户刷新浏览器。任务恢复到最近一个确认节点，已生成的派生文件和工具结果可复用。

### Scope Boundaries

本计划包含 Agent 编排、DOCX/PDF 输入、规则提取、格式审计、有限自动修复、渲染复核、图表/公式/引用候选识别和段落级润色建议。

本计划不包含学校官方认证、最终查重替代、准确 AI 检测、自动生成学术事实、自动提交教务系统、多人实时协作和任意 Word 到 LaTeX 的完美转换。

## Version Contract: 0.1-0.5

### 0.1 基础 Agent 与任务状态

#### 用户闭环

用户打开本地 Web 页面，输入目标，创建任务，上传文件或使用演示文件。Agent 返回任务计划，并能通过确认节点推进一个模拟工具流程。

#### 功能要求

- 提供中文对话界面、任务步骤列表、确认卡片和事件时间线。
- 实现 `Task`、`Step`、`Artifact`、`Confirmation`、`ModelCall` 数据模型。
- 实现状态机：`created -> collecting -> planned -> awaiting_confirmation -> running -> paused -> completed | failed`。
- 实现 Model Gateway 的 mock provider 和至少一个 OpenAI-compatible provider 配置，不在代码中绑定具体供应商。
- 实现工具注册表、JSON Schema 校验、幂等键和事件日志。
- 提供 `inspect_document` mock 工具和一个无文档输入的演示任务。

#### 必要验收标准

- 新任务在 2 秒内展示计划和第一条确认请求，除模型调用外无阻塞请求。
- 用户确认、拒绝、修改三种结果都会改变状态并留下事件记录。
- 同一个幂等键重试不会创建第二个任务步骤或第二个 Artifact。
- 刷新浏览器后任务状态和对话时间线保持一致。
- mock provider 可完全离线运行；缺少 API Key 时不会导致应用启动失败。
- API、状态机和前端确认流程有自动化测试；可执行一条 documented smoke 命令完成演示。

#### 版本完成定义

0.1 只有在离线模式可以从“创建任务”走到“完成演示步骤”，状态可恢复、工具 schema 可校验、原始输入不被修改时完成。

### 0.2 文档接入与结构检查

#### 用户闭环

用户上传 `.docx`、可选 `.pdf` 规范和论文。Agent 识别文件、提取结构、生成带页码/样式证据的文档摘要，并请求确认学校、学位和年份。

#### 功能要求

- 支持 DOCX 文件类型、大小和基本安全校验；PDF 先支持文本型 PDF。
- 通过 `python-docx` 和 OOXML 读取页面、节、样式、段落、表格、图片关系、题注候选、域和公式标记。
- 通过 PDF 解析适配器提取页码、段落和文本块；解析器不可用时返回明确的能力缺口。
- 建立 `DocumentIR` 中间模型和稳定的 `SourceLocator`。
- `inspect_document` 返回结构树、统计信息、解析警告和证据片段。
- Agent 识别文件角色：学校模板、规范 PDF、学生论文、参考材料。

#### 必要验收标准

- 对提供的 DOCX fixture 能识别节数、页边距、命名样式、段落数量、表格数量、图片数量和公式候选。
- 每个识别节点都有唯一 ID 和源定位；同一文件重复解析的节点 ID 稳定。
- 损坏 DOCX、密码保护文件、超大文件和不支持的格式不会使 worker 崩溃，均返回可读错误。
- PDF 页码证据能够定位到具体页；扫描 PDF 明确标记为需要 OCR/人工复核。
- 前端能展示结构树和至少一个证据片段，用户可以修正文件角色。
- 解析测试覆盖至少 1 个正文、1 个表格、1 个图片、1 个公式和 1 个页眉页脚样例。

#### 版本完成定义

0.2 只有在真实 DOCX/PDF 可以进入任务、生成稳定 DocumentIR、展示证据并正确处理失败输入时完成。

### 0.3 规则包与格式审计

#### 用户闭环

Agent 从模板和规范 PDF 生成候选规则。用户确认或修改规则后，Agent 对论文执行格式审计，并按严重级别展示问题清单。

#### 功能要求

- 实现版本化 YAML/JSON 规则包，覆盖页面、字体、段落、标题层级、页码、题注、表格和引用格式。
- 实现 `analyze_template`、`extract_pdf_evidence` 和 `audit_document` 工具。
- 规则支持 `source`、`confidence`、`status`、`scope`、`exceptions` 和 `effective_from`。
- 审计结果支持 `P0 blocker`、`P1 major`、`P2 minor`、`P3 info` 四级。
- 规则确认支持整组确认、单条修改、禁用和标记人工复核。
- 报告支持按规则、章节、严重级别和可修复性过滤。
- 规则冲突时保留两条证据，暂停自动修复并请求用户选择。

#### 必要验收标准

- 给定 fixture 模板可以提取至少 10 条候选规则，并且每条规则有来源或明确标记为模板推断。
- 相同规则包在同一论文上产生确定性审计结果；无关模型调用不会改变结果。
- 规则确认前不能调用写入型修复工具。
- 页面、字体、正文样式、标题层级和题注规则至少各有 1 个通过和 1 个失败测试。
- 审计报告中的每个问题都可从问题 ID跳转到 DocumentIR 节点和规则证据。
- 规则版本比较能显示新增、删除和修改项；旧任务仍引用原版本。

#### 版本完成定义

0.3 只有在“模板/规范 -> 候选规则 -> 用户确认 -> 论文审计 -> 可定位报告”闭环完整，且规则与审计可重复时完成。

### 0.4 确定性修复与页面复核

#### 用户闭环

用户选择一组高置信度格式问题，Agent 展示修复计划。用户确认后，系统生成新 DOCX，渲染页面，展示变化和剩余问题。

#### 功能要求

- 实现 `apply_patch_to_copy`，只接受经过 schema 校验的 Patch Plan。
- Patch Plan 每项包含目标节点、原值、目标值、规则 ID、置信度、可撤销标识和预期影响。
- 支持字体、字号、段落间距、缩进、页边距、命名样式、题注位置和高置信度编号修复。
- 禁止首版自动修改原始图片像素、表格内容、公式语义和用户正文语义。
- 实现 `render_document`：优先 LibreOffice headless，返回 PDF/页面图片和渲染警告。
- 实现 `verify_document`：重新解析派生文件并比较修复前后问题。
- 前端支持预览原稿/派生稿、变更列表、批量接受、拒绝和回滚到上一派生版本。

#### 必要验收标准

- 原稿 SHA-256 在任务全生命周期保持不变。
- 任何未确认 Patch Plan 都不能生成标记为 `confirmed_output` 的文件。
- 已确认修复只改变计划中的节点；变更清单能列出原值和新值。
- 重复执行同一 Patch Plan 具有幂等性，不产生递增漂移。
- 生成的 DOCX 可被 Word/LibreOffice 打开；页面渲染无明显裁切、空白页或题注分离。
- 修复后重新审计，已修复问题状态为 `resolved`，无法验证的问题状态为 `needs_review`。
- 至少有 1 个失败修复测试，验证事务不会留下半写入文件。

#### 版本完成定义

0.4 只有在用户确认后能安全生成派生 DOCX、完成页面渲染、提供变更证据并重新审计时完成。

### 0.5 图表/公式/引用与内容建议

#### 用户闭环

Agent 识别正文、图、表、公式、题注和引用关系，展示问题和证据；用户确认后执行高置信度排版修复，并对段落提供差异化润色建议。

#### 功能要求

- 实现 `detect_figures_tables`，识别内嵌/浮动图片、表格、题注、公式候选和正文引用。
- 建立 `Figure`、`Table`、`Equation`、`Caption`、`Citation` 关系模型。
- 检查图表编号重复、缺失、顺序错误、未引用、题注位置、首次引用和页边界。
- 检查公式编号候选、OMML 存在性、正文式号引用和图片公式的人工复核状态。
- 检查参考文献标记与参考文献列表的存在性和编号一致性；不自动生成来源。
- 实现 `propose_rewrite`，支持术语一致、冗余、句法、逻辑连接和可疑空泛表述建议。
- 外部模型发送前按段落切片、脱敏并展示发送范围；所有建议必须有 diff 和理由。
- 输出图表关系图和“需人工确认”队列。

#### 必要验收标准

- fixture 至少包含内嵌图、浮动图、表格、跨页候选、OMML 公式、图片公式、正文引用和参考文献。
- 图、表、公式候选识别分别统计 precision/recall；不能用一个总分替代分类结果。
- 编号重复、正文引用缺失、题注位置错误和未引用对象都能生成定位问题。
- OCR/视觉模型无法确认时，结果为 `needs_review`，不会静默重排或改写。
- 润色建议不改变数字、单位、公式、引用标记和专有名词，除非用户单独确认。
- 用户拒绝润色后，派生文档和任务状态不包含该建议的正文变化。
- 外部模型失败、超时或返回非法 JSON 时，Agent 能重试、降级或暂停，并保留原始段落。
- 导出的审计记录包含解析器、规则版本、模型调用摘要、用户确认和所有变更。

#### 版本完成定义

0.5 只有在图表/公式/引用关系可审计、内容建议可逐条确认、外部模型故障可恢复、文档修改可追溯时完成。

## Planning Contract

### High-Level Architecture

```text
Web UI
  | REST/SSE
API + Agent Runtime
  |-- Task State Machine
  |-- Tool Registry + JSON Schema Validator
  |-- Confirmation Manager
  |-- Model Gateway
  |-- Audit/Event Service
  |
Worker Queue
  |-- DOCX/OOXML Adapter
  |-- PDF Adapter
  |-- Rule Engine
  |-- Patch Engine
  |-- Render Engine
  |-- Vision/LLM Adapter
  |
PostgreSQL      File Store        Redis
 tasks/events   originals/        queue/cache
 rules/reports  derivatives/      idempotency
```

### Recommended Stack

- Backend：Python 3.12、FastAPI、Pydantic v2、SQLAlchemy 2、Alembic。
- Agent：显式状态机和工具调用协议；首版不把业务状态隐藏在 Agent 框架的内存对象中。可在适配层接入 LangGraph 或其他框架，但持久化状态必须属于本项目。
- Worker：Celery 或 RQ；任务必须可重试、可取消、可查询。
- Database：PostgreSQL 16；开发环境允许 SQLite 作为测试替代，但生产 schema 不得依赖 SQLite 特性。
- Storage：本地目录适配器起步，接口预留 S3-compatible 存储。
- Frontend：Next.js/React、TypeScript、Tailwind；SSE 展示 Agent 事件和步骤进度。
- Document：`python-docx`、OOXML、PyMuPDF/pdfplumber；MinerU/GROBID 通过可选服务适配器接入。
- Render：LibreOffice headless；Windows 开发环境必须提供能力检测和安装提示。
- Test：pytest、pytest-asyncio、Hypothesis（schema/幂等性）、Playwright（核心确认流程）。
- Quality：Ruff、Pyright 或 mypy、Biome/ESLint、Prettier、Docker Compose。

### Key Technical Decisions

#### KTD-001 显式状态机高于自由 Agent 循环

任务必须在允许的状态和转移内运行。模型输出只能提出下一步或工具参数，不能自行跳过确认状态。理由是文档修改、隐私传输和导出都需要可验证边界。

#### KTD-002 工具返回结构化结果

工具统一返回 `ToolResult[T]`，包含 `status`、`data`、`evidence`、`confidence`、`changes`、`needs_confirmation`、`warnings` 和 `error`。Agent 不解析 shell 文本。

#### KTD-003 规则与解析器解耦

解析器输出 DocumentIR，规则引擎消费 DocumentIR；学校差异进入规则包，不能进入 `if school == ...` 分支。

#### KTD-004 只写派生文件

原稿、派生稿和渲染物均使用不可变 Artifact 记录。回滚通过选择旧 Artifact，不通过覆盖文件实现。

#### KTD-005 模型可替换且默认最小发送

所有供应商通过 Model Gateway；Prompt、schema 和发送范围可审计。无需模型的任务不得调用模型。

#### KTD-006 证据优先于结论

任何学校规则、图表对象或修复建议都必须能关联源定位；置信度不足进入 `needs_review`。

### Repository Layout

```text
apps/
  api/
    app/main.py
    app/api/
    app/agent/
    app/domain/
    app/tools/
    app/models/
    app/persistence/
  web/
    app/
    components/
packages/
  contracts/           # JSON Schema 和 TypeScript/Pydantic 契约
  document_ir/         # DocumentIR、定位和序列化
  rule_engine/         # 规则加载、合并、审计
  docx_engine/         # DOCX/OOXML 读写
  render_engine/       # LibreOffice 和页面产物
  model_gateway/       # provider、路由、脱敏和调用审计
workers/
  jobs/                # 可重试异步任务
tests/
  unit/
  integration/
  fixtures/
  e2e/
docs/
  plans/
  contracts/
```

### API and Event Surface

首版 REST 路径保持稳定，后续版本只增加字段或新增路径，不改变已发布字段语义：

```text
POST   /api/v1/tasks                         创建任务
GET    /api/v1/tasks/{task_id}               获取任务和当前步骤
POST   /api/v1/tasks/{task_id}/artifacts     上传/登记 Artifact
GET    /api/v1/tasks/{task_id}/events        SSE 事件流
POST   /api/v1/tasks/{task_id}/confirmations/{id}  提交确认
POST   /api/v1/tasks/{task_id}/run           执行下一步
POST   /api/v1/tasks/{task_id}/pause        暂停任务
GET    /api/v1/tasks/{task_id}/audit         获取审计报告
GET    /api/v1/artifacts/{artifact_id}/download 下载派生产物
```

事件名称至少包括 `task.created`、`step.started`、`step.completed`、`confirmation.requested`、`confirmation.resolved`、`tool.called`、`artifact.created`、`audit.updated`、`task.paused`、`task.failed` 和 `task.completed`。事件必须包含 `event_id`、`task_id`、`occurred_at`、`schema_version` 和脱敏后的 `payload`。

### Core Data Contracts

#### Task

```json
{
  "id": "task_01",
  "status": "awaiting_confirmation",
  "goal": "按学校模板检查论文格式",
  "current_step_id": "step_03",
  "rule_pack_id": null,
  "source_artifact_ids": ["artifact_template", "artifact_thesis"],
  "created_at": "2026-10-23T00:00:00Z",
  "updated_at": "2026-10-23T00:00:00Z"
}
```

#### ToolResult

```json
{
  "status": "succeeded",
  "schema_version": "tool-result/v1",
  "data": {},
  "evidence": [{"locator": "docx:styles/正文", "quote": "宋体 12 磅"}],
  "confidence": 0.93,
  "changes": [],
  "needs_confirmation": true,
  "warnings": [],
  "error": null
}
```

#### Confirmation

```json
{
  "id": "confirm_01",
  "task_id": "task_01",
  "kind": "rule_batch",
  "status": "pending",
  "items": [{"path": "styles.body.size_pt", "old": 10.5, "new": 12, "evidence_ids": ["ev_01"]}],
  "expires_at": null,
  "resolved_by": null
}
```

#### PatchPlan

```json
{
  "base_artifact_sha256": "...",
  "rule_pack_version": "school-x/master/2026@1",
  "operations": [{
    "op": "set_paragraph_style",
    "target_locator": "docx:paragraph/42",
    "old_value": "正文旧样式",
    "new_value": "正文",
    "rule_id": "styles.body",
    "confidence": 0.98,
    "reversible": true
  }]
}
```

### Core Flow and Secondary Steps

#### Flow A：创建任务

1. 用户输入目标。
2. Agent 分类目标并生成缺口清单。
3. 用户上传文件或选择已存在 Artifact。
4. 系统计算哈希、检测类型和病毒/压缩包安全边界。
5. Agent 识别文件角色并请求确认。
6. 系统创建任务快照和第一步状态。

#### Flow B：解析文档

1. 调度解析任务并写入 `step.started`。
2. DOCX 读取包结构、节、样式、段落、表格、对象关系和公式标记。
3. PDF 读取页码、文本块和坐标；扫描页标记 OCR 缺口。
4. 归一化为 DocumentIR。
5. 为节点生成稳定 locator、证据和警告。
6. 写入解析器版本、耗时和产物哈希。
7. Agent 用摘要解释发现并决定下一步。

#### Flow C：生成和确认规则

1. 从模板样式和规范 PDF 提取候选规则。
2. 合并同路径规则，保留冲突证据。
3. 给规则计算置信度和确认状态。
4. 按页面、样式、标题、图表、引用分组展示。
5. 用户确认、修改、禁用或标记人工复核。
6. 固化不可变 RulePack 版本。

#### Flow D：审计论文

1. 加载已确认 RulePack 和论文 DocumentIR。
2. 运行确定性检查器。
3. 对图表/公式/引用运行候选识别器。
4. 生成问题、证据、建议动作和严重级别。
5. 合并重复问题，避免一处错误产生多条噪声。
6. 按修复风险生成批量确认卡片。

#### Flow E：修复和复核

1. 用户选择修复类别或单项。
2. Agent 生成 PatchPlan，校验 schema、版本和原稿哈希。
3. 用户确认 PatchPlan。
4. Patch Engine 在临时目录复制原稿并执行事务性修改。
5. 计算派生文件哈希并保存变更清单。
6. Render Engine 生成 PDF/页面图。
7. Verify Engine 重新解析、审计和比较。
8. Agent 展示已解决、未解决和需人工复核项。

#### Flow F：内容润色

1. 用户选择章节或段落范围。
2. 系统脱敏并切片，保存发送范围摘要。
3. Model Gateway 要求模型按 JSON schema 返回建议。
4. 校验数字、单位、公式、引用标记和术语保护项。
5. 展示 diff、原因、风险和证据。
6. 用户逐条接受、编辑、拒绝或暂存。
7. 只有确认后的建议才进入新的派生 Artifact。

#### Flow G：导出

1. Agent 检查是否存在未确认的高风险项。
2. 用户确认导出范围和剩余人工检查项。
3. 系统生成 DOCX、可选 PDF、审计 JSON 和变更日志。
4. 写入导出 Artifact，不覆盖中间产物。
5. 显示文件路径、哈希、规则版本和最后验证时间。

## Implementation Units

### U-001 项目骨架、配置和质量门禁

**Goal**：建立可运行的 API、Web、worker、数据库迁移、测试和本地开发环境。

**Depends on**：无。

**Requirements**：R-001、R-002、R-012、R-014。

**Files**：`apps/api/`、`apps/web/`、`packages/contracts/`、`workers/`、`tests/`、`docker-compose.yml`、`pyproject.toml`、`package.json`。

**Approach**：先实现健康检查、环境配置、结构化日志、数据库连接、Redis 检测和前端空状态页；所有外部依赖可通过 mock 或本地容器替换。

**Test scenarios**：缺少外部模型 Key 仍能启动；数据库迁移可重复；健康检查区分 API、DB、Redis 和 LibreOffice 能力；非法配置给出启动前错误。

**Verification**：`pytest tests/unit/test_config.py tests/integration/test_health.py`；前端 lint/typecheck；Docker Compose 启动 smoke。

### U-002 Agent 状态机、事件和确认管理

**Goal**：实现可恢复、可幂等、带确认节点的 Agent Runtime。

**Depends on**：U-001。

**Requirements**：R-001、R-002、R-008、R-014。

**Files**：`apps/api/app/agent/`、`apps/api/app/domain/task.py`、`apps/api/app/domain/events.py`、`apps/api/app/api/tasks.py`、`tests/unit/test_state_machine.py`、`tests/integration/test_task_resume.py`。

**Approach**：使用显式转移表；事件追加写入，当前状态由快照加事件恢复；工具和模型调用使用幂等键。

**Test scenarios**：合法/非法状态转移；重复确认；网络重试；浏览器刷新；任务暂停后恢复；同一步只产生一个 Artifact。

**Verification**：状态机单测全绿；集成测试验证进程重启后恢复；SSE 事件顺序稳定。

### U-003 Model Gateway 与工具注册表

**Goal**：让模型和工具都通过 schema 驱动的可替换接口工作。

**Depends on**：U-001、U-002。

**Requirements**：R-012、R-013、R-014。

**Files**：`packages/model_gateway/`、`packages/contracts/tool_result.schema.json`、`apps/api/app/tools/registry.py`、`tests/unit/test_gateway.py`、`tests/unit/test_tool_contracts.py`。

**Approach**：实现 mock provider、OpenAI-compatible provider、超时/重试/降级和敏感字段脱敏；工具注册时加载 JSON Schema。

**Test scenarios**：非法 JSON 返回 schema 错误；provider 超时后按策略重试；日志不含 Key 和原文；无模型任务不产生 provider 调用。

**Verification**：契约测试覆盖所有 ToolResult 字段；provider mock 下不访问外网；记录模型版本和费用字段。

### U-004 Artifact 存储和 DOCX/PDF 解析器

**Goal**：接入文件、生成稳定 DocumentIR 和证据定位。

**Depends on**：U-001、U-003。

**Requirements**：R-003、R-006、R-014。

**Files**：`packages/document_ir/`、`packages/docx_engine/`、`apps/api/app/tools/inspect_document.py`、`tests/fixtures/`、`tests/unit/test_document_ir.py`、`tests/integration/test_inspect_document.py`。

**Approach**：本地文件存储适配器先行；解析结果序列化为版本化 IR；节点 locator 不依赖运行时内存地址；对异常文件返回可恢复错误。

**Test scenarios**：正文/表格/图片/公式/页眉页脚；重复解析稳定性；损坏/超大/不支持文件；扫描 PDF 警告；Artifact 哈希一致性。

**Verification**：fixture 解析断言；IR schema 校验；解析器故障不导致 API worker 崩溃。

### U-005 规则包、模板分析和格式审计

**Goal**：完成从模板和规范到可确认 RulePack，再到审计报告的闭环。

**Depends on**：U-002、U-004。

**Requirements**：R-004、R-005、R-007。

**Files**：`packages/rule_engine/`、`apps/api/app/tools/analyze_template.py`、`apps/api/app/tools/audit_document.py`、`tests/unit/test_rule_merge.py`、`tests/integration/test_audit.py`。

**Approach**：规则路径使用稳定标识；来源和模板观察值分开；冲突不覆盖，保留 evidence；审计器保持纯函数，便于重复验证。

**Test scenarios**：规则提取、规则继承、冲突、禁用、版本比较；页面/字体/段落/标题/题注各类审计通过和失败；问题定位。

**Verification**：同一输入产生相同规则和审计结果；每个 P0/P1 问题有证据；规则确认前无写入调用。

### U-006 Patch Engine 与渲染复核

**Goal**：安全生成派生 DOCX，渲染页面并重新审计。

**Depends on**：U-004、U-005。

**Requirements**：R-003、R-009、R-010。

**Files**：`packages/docx_engine/patches.py`、`packages/render_engine/`、`apps/api/app/tools/apply_patch.py`、`apps/api/app/tools/verify_document.py`、`tests/integration/test_patch.py`、`tests/e2e/test_render_review.py`。

**Approach**：PatchPlan 先校验 base hash；临时目录执行；成功后原子移动派生文件；失败清理临时文件；渲染能力缺失时任务明确暂停。

**Test scenarios**：确认/未确认 patch；幂等执行；原稿不变；中途失败；Word/LibreOffice 打开；修复后问题状态变化；无效 locator。

**Verification**：fixture 页面渲染；原稿 hash 断言；修复 diff 只包含计划节点；至少一个事务回滚测试。

### U-007 图表、公式、引用关系和内容建议

**Goal**：实现 0.5 的对象关系审计和逐条润色建议。

**Depends on**：U-003、U-004、U-005、U-006。

**Requirements**：R-006、R-007、R-011、R-013。

**Files**：`packages/document_ir/relations.py`、`apps/api/app/tools/detect_figures_tables.py`、`apps/api/app/tools/propose_rewrite.py`、`tests/fixtures/complex_thesis.docx`、`tests/unit/test_relations.py`、`tests/e2e/test_content_review.py`。

**Approach**：先用确定性规则识别题注和引用，再用视觉/语言模型补充候选；任何低置信度候选都进入人工队列；润色结果必须经过保护项校验。

**Test scenarios**：编号重复/缺失/顺序错误；首次引用；题注位置；浮动图；表格跨页；OMML/图片公式；引用和参考文献不一致；模型非法输出；用户拒绝建议。

**Verification**：分类 precision/recall 报告；建议 diff 保护数字/单位/公式/引用；外部模型故障可恢复；审计记录完整。

## Verification Contract

### Local Commands

实现阶段必须提供以下命令，命令名固定，具体脚本可以随项目调整：

```text
make dev                 # 启动 API、Web、DB、Redis
make test                # 单元测试和集成测试
make test-e2e            # Playwright 核心确认流程
make lint                # Ruff/Pyright/Biome 或等价检查
make contracts           # JSON Schema 与 Pydantic/TypeScript 契约一致性
make smoke               # 离线 mock provider 完成一次 Agent 演示任务
```

Windows 开发环境必须提供等价的 `scripts/dev.ps1`、`scripts/test.ps1` 和 `scripts/smoke.ps1`，避免依赖 Unix shell。

### Quality Gates by Version

| 版本 | 必须通过的门槛 |
| --- | --- |
| 0.1 | API/Web/DB/Redis 启动；mock Agent 闭环；状态恢复；schema 校验；lint/typecheck |
| 0.2 | DOCX/PDF fixture 解析；DocumentIR schema；稳定 locator；异常输入隔离；解析集成测试 |
| 0.3 | RulePack 版本化；规则证据；确定性审计；规则确认门禁；问题定位和回归测试 |
| 0.4 | 派生文件隔离；PatchPlan 校验；事务回滚；渲染；修复后验证；浏览器确认 E2E |
| 0.5 | 图表/公式/引用分类指标；润色 diff 保护；外部模型故障恢复；完整审计记录；隐私检查 |

### Required Test Fixtures

- `tests/fixtures/template_basic.docx`：命名样式、页边距、标题和题注。
- `tests/fixtures/thesis_basic.docx`：正文、章节、目录、页码、引用。
- `tests/fixtures/thesis_complex.docx`：内嵌图、浮动图、跨页表格、合并单元格、OMML 公式、图片公式、脚注。
- `tests/fixtures/guideline_text.pdf`：带页码的文本规范。
- `tests/fixtures/guideline_scan.pdf`：扫描规范，验证 OCR/人工复核状态。
- `tests/fixtures/provider_responses/`：合法、超时、非法 JSON、低置信度和含敏感字段响应。

### Security and Privacy Gates

- 日志、异常和模型调用记录不包含 API Key、全文原文或上传文件内容。
- 所有上传文件通过扩展名、MIME、大小和解压路径检查；禁止路径穿越和任意覆盖。
- 外部模型调用必须有发送范围和目标模型记录。
- 原始 Artifact 权限高于派生 Artifact；任务删除策略必须可配置，首版不做不可逆清除。

## Risks and Dependencies

- LibreOffice 在不同系统和版本中的分页结果可能不同；验收以固定 CI 环境和目标 Word 版本的人工抽样为准。
- DOCX 浮动对象、文本框、域和公式存在大量 OOXML 例外；低置信度必须停在人工复核。
- MinerU/GROBID 等外部组件的许可证、模型体积和 Windows 支持需要在集成前复核。
- 外部模型供应商的 schema 支持、限流和数据保留策略会变化；Model Gateway 必须隔离这些差异。
- 学校规范 PDF 可能文字描述与示例图冲突；冲突不能由模型静默裁决。
- 0.5 的“AI 痕迹”只能是解释性风险提示，不得营销为可靠检测或规避学校审查。

## Definition of Done

### Global

- 0.1-0.5 的每个版本均满足本计划对应验收标准和 Verification Contract。
- 每个实现单元的测试场景有自动化证明或书面说明为什么只能人工验证。
- 所有用户可见的修复都能追溯到规则、证据、工具调用和用户确认。
- 原稿永不被覆盖；任务中断后可恢复；模型故障不会伪造成功。
- 清理未采用的实验代码、死配置和临时 fixture；不把失败方案留在生产路径。
- README 包含本地启动、mock 模型、真实模型配置、fixture、隐私边界和故障排查。

### Version Exit Checklist

- **0.1**：用户可以离线创建任务、确认步骤、刷新恢复并完成 mock Agent 闭环。
- **0.2**：用户可以上传 DOCX/PDF，看到结构树、证据和解析警告。
- **0.3**：用户可以确认规则并得到可定位、可重复的格式审计报告。
- **0.4**：用户可以确认修复计划，获得不改原稿的派生 DOCX、页面渲染和复核报告。
- **0.5**：用户可以检查图表/公式/引用关系并逐条确认润色建议，所有结果可追溯。

## Appendix: Agent Implementation Notes

### Agent Prompt Contract

系统提示词只约束任务规划和工具调用，不授予修改文件权限。每次模型调用必须包含：当前任务状态、允许的下一步、已确认规则摘要、相关工具 schema、证据片段和隐私发送范围。模型输出只能是结构化的 `PlanProposal`、`ToolCallProposal`、`Explanation` 或 `ClarificationRequest`。

### Error Taxonomy

- `user_input_required`：缺少文件、元数据或确认。
- `tool_unavailable`：解析器、LibreOffice 或模型不可用。
- `tool_invalid_output`：工具返回不符合 schema。
- `conflict_detected`：规范、模板或用户选择冲突。
- `artifact_integrity_error`：哈希、文件写入或派生文件验证失败。
- `privacy_blocked`：外部发送范围未获授权。
- `needs_review`：结果存在无法自动确认的视觉或语义判断。

### Suggested First Coding Order

U-001 -> U-002 -> U-003 -> U-004 -> U-005 -> U-006 -> U-007。

先让 Agent、状态机和契约可离线运行，再接入真实文档和模型。任何实现单元都不能绕过 `Confirmation Manager` 直接调用写入或外部传输工具。

### Coding-Agent Execution Contract

编码 Agent 每次只实现一个 U-ID 或用户明确指定的子任务，并遵守以下输出协议：

1. 开始前读取本计划的 Goal Capsule、对应 U-ID、引用的 R-ID 和 Verification Contract；不得以猜测补齐未定义的产品行为。
2. 先检查当前工作树和已有实现，保留用户已有修改；不得用 destructive git 命令清理未知变更。
3. 实现前先列出将新增或修改的文件、依赖和测试场景；实现后必须运行该 U-ID 的验证命令。
4. 每个工具、API 和事件先落 schema/类型，再写实现；不允许以字符串拼接替代结构化契约。
5. 如果遇到文档格式不确定、外部依赖不可用或规则证据冲突，返回 `needs_review` 或说明 blocker，不得静默降低标准。
6. 回合结束时报告：完成的 U-ID、修改文件、测试命令及结果、未完成项、风险和下一步建议。
7. 只有当前 U-ID 的 Verification 和 Definition of Done 满足后，才进入下一个 U-ID；版本验收失败时不得宣称版本完成。
