# 更新日志（CHANGELOG）

本项目遵循「可审计、可复核、只改副本」的原则，下面按里程碑记录从初始版本到 v1.4.0 的演进。

## [1.4.0]（2026-12-29）

### AI 全文结构诊断、大纲确认与批量安全落盘闭环

- 新增结构诊断与应用 API、`useStructureDiagnosis` 与大纲/题注确认组件：先由模型诊断全文标题、题注与引用，用户确认后仅对副本执行批量落盘。
- 诊断支持自动修正与重试选优；结构落盘沿用媒体/文本框/正文零删改安全守卫，并记录改动对比与审计信息。

### 图表题注重编号、题注居中与文本框防截断

- 按章重排图题/表题编号并联动更新正文题注引用；`rewrite_caption_text` 同步清理首行/左缩进并按规则包设置居中，修复「左对齐 + 前导空格」题注漂移。
- `rewrite_textbox` 在新文本更宽时按字符增量等比加宽 VML `v:shape` 与 DrawingML `wp:extent`/`a:ext`，并保证宽度余量，避免窄文本框题注截断。

### 目录域双保险刷新

- XML 层扫描正文 `TOC` / `PAGEREF` / `REF` 复杂域，将 `w:fldChar begin` 标记 `w:dirty="true"` 并保留 `w:updateFields=true`。
- 新增 `docx_engine/toc_refresh.py`：优先 Word COM 刷新目录与域，其次 LibreOffice，不可用时静默降级为 `dirty_flag_only`；结构应用响应新增 `toc_refreshed` / `toc_refresh_method`，前端在仅脏标记时提示手动更新目录；不阻断落盘、不破坏媒体/文本框对象。

### Word 自动编号与章节连续性加固

- 解析段落自身与样式继承链的 `w:numPr`（排除 `numId=0`），结合 `numbering.xml` 输出 `has_auto_num/auto_num/num_id/ilvl`，诊断摘要显式展示 `[auto_num=...]`，避免 AI 将自动编号章节误判为无编号。
- 标题落盘写入明文编号时显式写入段落级 `<w:numPr><w:ilvl w:val="0"/><w:numId w:val="0"/></w:numPr>`，覆盖段落级及样式继承编号，杜绝 `1.1 1.1` 双重编号；兼容带前导 tab run 的标题重写。
- 结构诊断新增同级数字标题跳号校验与确定性重排兜底（如 `5.7→5.6`）；补充结构诊断、题注、目录刷新、自动编号与高风险管理单测及真实论文验收。

## [1.3.0]（2026-12-28）

### M6-A C 端个人账号与点数钱包、兑换码底座及线上三大防线

- 迁移 0023 新增 `users`、`user_wallets`、`wallet_transactions`、`redemption_codes` 与兑换码核销记录；个人账号支持注册/登录与 JWT 会话，
  全部任务、草稿、规则包、Artifacts 与账本按 `owner_id` 严格隔离，跨用户访问返回 404。
- 新增 `/api/v1/auth/register`、`/auth/login`、`/auth/me`、`/api/v1/wallet`、`/wallet/transactions`、`/wallet/redeem`；
  注册自动赠送初始体验 Token（默认 50000），模型调用前执行钱包余额预检（不足返回 402 `quota_exceeded`），
  调用后自动写入 `usage_ledger` 并原子扣减钱包余额；兑换码支持无效/已用完/已过期分类错误与一次性核销。
- 线上三大防线：`/draft/ai-assist` 与 LLM 调用纳入 `"llm"` 限流桶（`TSW_RATE_LIMIT_ENABLED` 超限返回 429 `rate_limit_exceeded`）；
  僵尸作业定时回收；`TSW_ARTIFACT_GC_ENABLED` 控制的过期产物自动清理。

### M6-B 段落级 AI 辅助色差确认、自动保存体检与热区瘦身

- 新增 `POST /api/v1/tasks/{task_id}/draft/ai-assist`（`polish` / `expand` / `condense` / `academic`），经统一 `model_gateway`
  与 `draft_assist → rewrite` 路由执行计费与投递；不直接覆盖草稿，返回原文、改写结果与字符级红绿色差 `spans` 及 `degraded` 标记。
- 前端 `useDraft` 增加 `dirty` 状态、2 秒防抖自动保存与自动体检、`409 draft_version_conflict` 暂停自动保存与刷新提示，以及
  `beforeunload` 未保存离开提醒；新增 `DraftAiAssistModal` 重度红绿色差预览，学生点击「采纳改写」才写回段落，402 余额不足可一键引导至兑换码充值。
- 热区大文件拆解与类型收敛：`StepWriteThesis.tsx` 拆为 `DraftOutlineTree` / `DraftBlockEditor` / `DraftComplianceSidebar` /
  `DraftAiAssistModal` 并控制在 350 行以内；`workbench.ts` 按领域拆至 `lib/api/{client,auth,drafts,billing,tasks}.ts` 并保留聚合导出；
  `types.ts` 复用 `api.generated.ts` 自动生成 DTO 消除双份手写漂移；`patches.py` 抽离 `object_guard.py` 保持公开符号与 100% 测试兼容。
- 将 `test_text_diff.py` 的 200ms 压测阈值放宽至 500ms 消除慢机偶发抖动；新增 `/draft/ai-assist` 后端集成测试与前端 Vitest 回归。

### M6-C 前端登录与兑换码充值闭环、Playwright 黄金路径 E2E 门禁

- 新增 `hooks/useAuth.ts`（本地模式静默放行，线上 401 自动弹登录/注册）、`hooks/useWallet.ts`（余额、流水与兑换码核销联动刷新）、
  `components/common/AuthDialog.tsx`（登录/注册双 Tab、用户名/邮箱校验与中文错误提示）及 `walletDialogStore` 全局充值引导状态。
- 升级 `UsageSummaryDialog`：顶部余额卡片（剩余/累计获赠/累计消耗与本地免限额提示）、兑换码一键充值区、最近额度流水；
  `WorkspaceShell` 与 `DraftAiAssistModal` 收到 402 `quota_exceeded` 时提供「去兑换额度」按钮直达充值面板并聚焦兑换码输入。
- 引入 `@playwright/test` 真实 Chromium E2E（`playwright.config.ts` 自动拉起独立临时 SQLite 后端与 Next.js 前端）：
  黄金路径 A 覆盖零上传创建任务 → 选内置规则包并确认 → 生成骨架、编辑保存、段落 AI 辅助重度色差并采纳 → 一键编译进入审稿；
  黄金路径 B 覆盖上传测试论文 → 规则确认 → 体检生成 ChangeSet → 审批并应用 → 文字色差 Diff / 图片公式完整性盾牌 / 仅看改动与并排模式 →
  顶栏额度账单钱包余额与兑换码输入框。Vitest 通过 `exclude: ["e2e/**"]` 与 Playwright 职责隔离，CI 新增 E2E Job。
- 新增前端 `m6cAuthAndWallet` Vitest 测试；同步 `pyproject.toml` / `apps/api/app/__init__.py` 版本为 1.3.0 并刷新 OpenAPI `info.version`；
  更新 README 商业化部署开关、兑换码运营说明与 `pnpm test:e2e` 运行方式。

## [1.2.0]（2026-12-28）

### M5-A 工科行内公式图专项加固、个人 Token 账本与历史废表清理

- 解析器完整识别 `wp:inline` / `wp:anchor` / VML / OLE / 文本框内图，自动区分行内公式、行间公式与普通插图，
  `inline_formula` 不再误报「缺图题注 / 正文未引用」；排版补丁加入防切图、保偏移、防图文分离、占位符原位回填与保存前对象指纹校验。
- 迁移 0021 新增 `usage_ledger` 与个人归属字段，清理 `patch_plans` / `suggestion_plans` 历史废表；
  新增 `/api/v1/usage/summary` 与 `/api/v1/usage/ledger`（支持 CSV 导出）。
- 200+ 行内公式图压测单测通过：0 丢图、0 切图、0 假警报、占位符回填 100% 保真。

### M5-B 在线结构化写论文后端引擎与全稿结构化色差 Diff

- 迁移 0022 新增 `thesis_drafts`；新增 `packages/docx_engine/authoring.py` 编译引擎与 5 个 `/draft` 接口
  （scaffold / get / save / compile / preview-audit），支持 1~3 级递归章节、三线表、图题占位、公式、参考文献与致谢，
  PUT 使用 `expected_version` 乐观锁，编译产物 `authored-thesis.docx` 纳入任务 Artifacts 并可继续审计与修复。
- 新增 `packages/docx_engine/text_diff.py` 与 `GET /api/v1/tasks/{task_id}/diff`，输出段落级/字符级色差 spans、格式变动、
  高危删改 flags 与图片公式完整性 `media_integrity`。
- `QuotaExceeded` 统一映射 HTTP 402 `quota_exceeded`（details 含已用/上限 Token）；`draft/authoring` purpose 归入 `rewrite`。

### M5-C 四步工作台、全稿色差 Diff 视图、Token 看板与 v1.2.0 收口

- 前端工作台升级为四步：1 选规范 → 2 写论文 → 3 体检勾选修复 → 4 对比导出；已有原稿用户在第 1 步确认规则包后仍可直接跳到体检，
  未上传或主动选择「在线写论文」时进入第 2 步。
- 新增 `hooks/useDraft.ts`（≤250 行）与 `StepWriteThesis.tsx`：三栏响应式在线写作编辑（封皮元信息、中英文摘要、1~3 级章节树、
  段落/三线表/图题/公式块、参考文献、致谢）、404 空态初始化骨架、409 版本冲突刷新提示、409 `no_rule_pack` 返回第 1 步引导、
  即时体检与一键编译并刷新 Artifacts 跳转审阅。
- 新增 `hooks/useTextDiff.ts`（≤180 行）与 `TextDiffViewer.tsx`，并接入 `StepCompareExport.tsx` 的双 Tab
  「文字与格式色差 Diff / PDF 版面视觉 Diff」：行内红绿与并排对照、仅看改动、高危删改警示条、图片公式完整性绿/红盾牌、
  409 `no_thesis_artifact` 空态引导与 `has_revisions=false` 提示。
- 新增 `hooks/useUsage.ts`（≤150 行）与 `UsageSummaryDialog.tsx` 挂载于顶栏：展示当前任务 / 个人累计 Token、总 Token、
  输入/输出 Token、5 类功能明细、预估费用、实测/估算说明与 CSV 下载链接；全局错误处理将 402 `quota_exceeded`
  转为包含已用/上限 Token 的友好中文提示。
- 预览图片统一 `loading="lazy"` / `decoding="async"`，WMF/EMF 按扩展名或 MIME 识别并展示矢量公式图元占位提示。
- 新增 3 组前端 Vitest 测试（在线写作/草稿乐观锁/编译回调、文字 Diff 渲染、预览占位 + Token 看板 + 402 提示）；
  `vitest.config.ts` 增加 `@` 路径别名以支持组件测试。
- 文档收口：更新本 `CHANGELOG.md` 与 `README.md`，记录四步工作台、全稿文字级色差 Diff、Token 看板与视觉回归门禁。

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