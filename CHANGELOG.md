# 更新日志（CHANGELOG）

本项目遵循「可审计、可复核、只改副本」的原则，下面按里程碑记录从初始版本到 v1.1.0 的演进。

## v1.1.0（2026-12-27）

### M4-A 契约收口与前端 Hook 拆解

- **下线 19 个 Deprecated 旧写端点**：OpenAPI 中 `deprecated=true` 操作清零，旧写路径统一收口到
  `/changesets`、`/confirmations`、`/rules` 等正式契约；同步移除相关旧测试与前端调用。
- **OpenAPI → TypeScript 自动生成**：新增 `scripts/gen_ts_types.py`，从 `packages/contracts/openapi.json`
  确定性生成 `apps/web/lib/api.generated.ts`（`types.ts` 统一重导出，禁止手写漂移 DTO）；
  CI 增加 `export_openapi.py --check` 与 `gen_ts_types.py --check` 双契约漂移门禁。
- **Hook 拆解**：`useChangeset` / `useConfirmations` / `useProposals` 等大 Hook 拆分并保持在 300 行以内，
  新增 `useTaskProgress` 承接异步作业订阅；`health.schema.json` 收紧 `capabilities` 字段契约。

### M4-B 异步作业引擎、实时进度流与 LLM 预算/防注入治理

- **迁移 0020**：新增 `background_jobs` 表（`kind`、`status`、`progress(0-100)`、`stage`、`message`、
  `payload`/`result`/`error` JSON、`cancel_requested`、起止时间与索引）与 `tasks.max_llm_calls` /
  `tasks.max_llm_tokens` 可选单任务预算字段，兼容 SQLite 与 PostgreSQL 且支持干净 `downgrade`。
- **持久化异步作业引擎**：新增 `app/services/jobs.py`，`JobRunner` 抽象 + 零依赖默认实现
  `LocalThreadJobRunner`（进程内线程池 + 协作式取消 + 阶段进度回调）；支持 `audit`、`changeset_apply`、
  `changeset_render`、`suggestions_generate`、`export_build`；进度与终态写入 `events` 表
  （`job.progress` / `job.completed` / `job.failed` / `job.cancelled`），明确区分 `succeeded`（自动完成）
  与 `awaiting_review`（非 local/test 触发 `changeset_review_required` 等待人工审批）；配置
  `TSW_REDIS_URL` 时具备可插拔 Redis 扩展点。新增 `/api/v1/tasks/{task_id}/jobs`（`202 Accepted`）、
  `GET /api/v1/tasks/{task_id}/jobs`、`GET /api/v1/jobs/{job_id}`、`POST /api/v1/jobs/{job_id}/cancel`；
  `workers/main.py probe` 如实报告 `local-thread` 执行器与 Redis 扩展状态。
- **LLM 预算熔断**：`Settings` 新增 `default_max_llm_calls=30`、`default_max_llm_tokens=120000`；
  模型调用前强制校验任务累计调用次数与 Token 用量，超限拒绝外发并抛 `409 llm_budget_exceeded`
  （`details` 含 `used_calls`/`max_calls`/`used_tokens`/`max_tokens`）。
- **提示词注入隔离**：新增 `packages/model_gateway/prompt_guard.py`，提供
  `wrap_untrusted_thesis_text()` 与 `UNTRUSTED_DATA_SYSTEM_NOTICE`，用 `<THESIS_DATA_BEGIN>` /
  `<THESIS_DATA_END>` 显式边界包裹论文正文并转义正文内同名标签；接入润色建议、规范抽取 LLM 增强
  与对话 Agent 上下文拼接。
- **Agent 写路径收口**：`agent_tools.py` 的 `fix_typography` / `fix_structure` / `fix_numbering` 统一改走
  `ChangeSetService`（`local/test` 直通应用并落 `changesets` 记录，其余环境走 `changeset_review` 门禁），
  彻底消除绕过 ChangeSet 的直写旁路。
- **前端进度与预算引导**：新增 `apps/web/hooks/useTaskProgress.ts`（≤250 行）与
  `JobProgressBar.tsx`，展示阶段文案、百分比进度、取消按钮与 `awaiting_review` 一键跳转审批；
  `parseChangeSetConflict` 与 `WorkspaceShell` 引导条识别 `409 llm_budget_exceeded` 并展示已用/上限。

### M4-C PDF 页级视觉 Diff、全功能 Docker 与规范抽取评测门禁

- **页级视觉 Diff 引擎**：新增 `packages/render_engine/visual_diff.py`，基于 PyMuPDF 逐页渲染 PNG，
  计算每页差异率 `diff_ratio`（0.0–1.0）、状态（`unchanged`/`modified`/`added`/`removed`）、页数偏移
  `page_delta` 与标红变化区域的差异高亮图，输出 `VisualDiffReport` / `PageDiffItem`。
- **强类型接口与票据**：新增 `POST /api/v1/changesets/{changeset_id}/visual-diff`（无 LibreOffice 返回
  `409 render_unavailable`；按需复用已落盘渲染结果并落盘对比图）与带短期签名票据的图片访问端点
  `/api/v1/changesets/{changeset_id}/visual-diff/images/{image_id}`；新增 `VisualDiffOut` / `PageDiffOut`
  契约并重生成 OpenAPI 与 TS 类型。
- **渲染并发隔离**：`LocalThreadJobRunner` 为 `changeset_render` 等 LibreOffice 渲染类重作业施加独立
  并发信号量（`TSW_MAX_RENDER_CONCURRENCY`，默认 `max_render_concurrency=1`），不挤占 `audit`/`apply` 线程；
  同步视觉 Diff 端点共用同一渲染槽。
- **前端双栏对比**：新增 `VisualDiffPanel.tsx` 并挂载到 `StepCompareExport.tsx`，`capabilities.render_pdf=true`
  时一键生成并双栏对照（基线页 / 修复页 / 差异高亮页），支持页码跳转与「仅看变化页」筛选；
  `render_pdf=false` 时优雅降级，提示使用全功能 Docker 镜像解锁并继续使用 DOCX 预览与 `redline-diff.docx`。
- **全功能一键 Docker**：`apps/api/Dockerfile` 支持 `ARG INSTALL_LIBREOFFICE=false`，启用时在构建层固化安装
  `libreoffice-writer`、`fonts-noto-cjk`、`fonts-liberation` 并刷新 `fc-cache`（不依赖运行时下载）；
  新增 `docker-compose.full.yml` 一键拉起完整 API + Web，原轻量 `docker-compose.yml` 零回归；
  `workers/main.py probe` 补充 `render_pdf` 能力状态与 `max_render_concurrency`。
- **规范抽取评测集 CI 门禁**：新增 `scripts/eval_spec_benchmark.py`（纯本地零 LLM，支持 `--json` / `--strict`），
  程序化构造 5 份风格迥异的高校规范样本（国标理工条款、人文社科条款、DOCX 表格化规范、口语化教务处通知、
  中英文混排规范）并配标准期望规则集；`--strict` 断言全样本召回率 ≥0.85、非法路径 ==0、无异常崩溃，
  接入 `.github/workflows/ci.yml` 的 `Spec extraction benchmark gate`；顺带修正规范抽取器「段前/段后」
  分别给出时被误解析为同值的缺陷。

### M4（续 M3 交付，v1.1.0 收口）

- 发布收口：更新本 `CHANGELOG.md` 与 `README.md`（补充全功能一键 Docker 部署、异步作业与 PDF 视觉对比说明）。

## v1.0.0（2026-12-27）

### M3 规则包生态、规范抽取与信任护城河

- **内置规则包种子库**：新增 `gb_t_7713_1_undergrad`、`gb_t_7713_1_master`、
  `engineering_thesis_general`、`humanities_thesis_general` 四套内置规则包，与
  `panzhihua_thesis` 共 5 套；所有规则路径均通过 `coverage.py` 覆盖校验（`coverage_ratio = 1.0`）。
- **学校规范文档抽取**：新增 `packages/rule_engine/spec_extractor.py`，支持纯文本 / `.docx` / `.pdf`
  的《高校毕业论文格式规范》确定性解析（纯本地零模型依赖；可选 LLM 增强受 `allow_external` 门禁控制），
  每条规则附带原文证据、置信度与未识别条款提示；新增 `GET /api/v1/rules/packs` 与
  `POST /api/v1/tasks/{task_id}/rules/from-spec`，前端接入规范文档抽取与证据展示。
- **摘要字数真实审计**：补齐 `abstract.zh.min_chars` / `abstract.zh.max_chars` 检查器，
  规范抽取器支持「300-500 字」「300 字左右」「不少于 / 不超过 N 字」等中文摘要字数条款；
  修正关键词分隔符与参考文献悬挂缩进（首行缩进 0）的误报。
- **Word 原生修订对比稿**：新增 `packages/docx_engine/redline.py`，基于 `base_docx` 与
  `revised_docx` 生成合法的 `redline-diff.docx`（字符/词级 `<w:del>` / `<w:ins>`、格式与
  页边距修订摘要、跳过含图片/公式/批注等受保护段落并提示人工复核）；导出 ZIP 自动包含该文件，
  `/export-preview` 与前端展示修订统计徽标（`text_changes` / `format_changes` / `skipped_complex`）。
- **渲染能力前置感知**：`/api/v1/health` 增加 `capabilities.render_pdf`（复用 LibreOffice 探测并缓存），
  前端在无 LibreOffice 时直接提示使用 DOCX 预览与 Word 修订对比稿。
- **规范文档防误选**：规范抽取候选默认优先 `guideline`，过滤 `thesis` 论文源稿并展示隐藏数量。
- **黄金论文评测集 CI 门禁**：新增 `scripts/eval_golden_benchmark.py`（`--json` / `--strict`），
  程序化生成 6 篇代表性合成论文（标准、工科、人文、目录分节、全局编号与保护段落、综合脏样本），
  闭环执行解析 → 审计 → ChangeSet 修复 → 复解析 → 复审 → 修订对比稿校验；纯本地确定性，
  接入 `.github/workflows/ci.yml` 作为持续质量门禁。
- **发布收口**：新增本 `CHANGELOG.md`，重写 `README.md` 的「5 分钟快速开始」，
  区分本地单机零配置体验与 Docker 鉴权部署；`docker-compose.yml` 透传 `TSW_API_TOKEN`。

## M2 架构收敛：检查器插件化 + 统一 ChangeSet + 三步工作台

- **M2-A**：拆分 `packages/rule_engine/checkers/` 检查器插件，统一 `SUPPORTED_RULES` 注册；
  锁死 OpenAPI 契约；补齐产物 GC 与 ChangeSet RFC。
- **M2-B**：落地统一 `ChangeSet` 服务（`/changesets`），新增迁移 `0019`，收敛 19 个旧写端点。
- **M2-C**：拆解 `apps/web/app/page.tsx` 为三步工作台主视图（规则 → 审计修复 → 对比导出），
  前端切换到 `/changesets` 链路。

## M1 质量止血

- 系统性处理 68 个 GitHub Issue：数据库/SQLite 并发、路径与日志脱敏、Bearer Token 与短期票据鉴权、
  文档引擎保真、版本链统一、确认/导出/审计事务、解析与规则覆盖、前端交互与部署加固。
- 清零回归项并完成前后端契约收口（迁移顺序与 downgrade、预览合并单元格、建议授权前置、
  IR 哈希前缀命名统一等）。

## 初始版本（0.1–0.5 核心闭环）

- **0.1**：Agent 运行期状态机、确认门闸、幂等键、事件流、模型网关（mock / OpenAI-compatible）
  与工具协议。
- **0.2–0.4**：DOCX/PDF 解析与 `document-ir/v2`、规则包版本链与确认、格式审计、
  确定性修复补丁与页面渲染探测、文件存储与上传下载接口。
- **0.5**：图/表/公式/引用关系检查与分类评测、润色建议逐条确认与应用计划、
  审计记录导出、ZIP 导出打包与正式导出确认单。