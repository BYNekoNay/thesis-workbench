# 论文规范工作台

本地优先的论文规范 Agent：把学校模板与规范变成**带证据、可修改、可版本化**的规则包，
把论文变成可审计的问题清单；用户确认之后**只对副本**执行确定性修复，并渲染复核。

- 产品与技术判断：[产品调研与技术方案.md](产品调研与技术方案.md)
- 落地计划（0.1–0.5）：[论文规范工作台-Agent-0.1-0.5-实施计划.md](docs/plans/论文规范工作台-Agent-0.1-0.5-实施计划.md)
- 版本演进记录：[CHANGELOG.md](CHANGELOG.md)

> 当前版本：**v1.4.0**（AI 全文结构诊断与安全落盘收口）。新增「全文结构诊断 → 大纲确认 → 批量安全落盘」闭环，
> 支持图表题注按章重编号与正文引用联动、题注居中与文本框自适应防截断、目录域 XML 脏标记 + Word COM/LibreOffice 实算刷新，
> 以及 Word 自动编号（`w:numPr`）解析与落盘屏蔽、同级标题跳号自纠；`docx_engine` 继续执行媒体/文本框/正文零删改安全守卫。
> 此前 v1.3.0 已具备 C 端个人账号（JWT）与跨用户隔离、点数钱包与兑换码充值闭环、线上限流/僵尸作业回收/产物自动 GC 三大防线、
> 段落级 AI 辅助红绿色差确认与自动保存/自动体检，以及 Playwright Chromium 真实浏览器 E2E 门禁。
> 核心链路默认使用本地 SQLite + mock 模型，**无外部依赖、零配置可跑**；LibreOffice 仅用于可选的
> PDF/截图渲染，缺失时自动降级为 DOCX 预览与 `redline-diff.docx` 交付。
> 历史细节见 [CHANGELOG.md](CHANGELOG.md) 与 [docs/issue-tracking.md](docs/issue-tracking.md)。

## 5 分钟快速开始

### 路径 A：本地单机零配置体验（推荐先跑这条）

不需要 `.env`、Redis、Postgres、LibreOffice 或任何 API Key：默认使用 SQLite（`var/dev.db`）、
本地制品目录（`var/artifacts`）与 `mock` 模型网关，论文内容不出本机。

```powershell
# 1) 一次性准备：Python 3.12 venv、后端依赖（含 dev）、pnpm 前端依赖、初始迁移
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/bootstrap.ps1

# 2) 启动：先 alembic upgrade head，再启动 Web(3000) 与 API(8000，默认 --reload)
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/dev.ps1

# 可选：只起 API（批量脚本/API 调试）；或跳过迁移、关闭热重载
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/dev.ps1 -NoWeb
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/dev.ps1 -SkipMigrate -NoReload

# 质量门禁：pytest + ruff + pyright + 前端 typecheck/lint/test
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/test.ps1

# 离线冒烟：临时 SQLite + alembic + worker 探测 + 健康检查 + 闭环演示
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/smoke.ps1
```

- 打开 <http://127.0.0.1:3000> 进入四步工作台（1 选规范 → 2 写论文 → 3 体检勾选修复 → 4 对比导出）；<http://127.0.0.1:8000/docs> 是 Swagger API 文档。
- 装了 PowerShell 7 可把 `powershell -NoProfile -ExecutionPolicy Bypass` 换成 `pwsh`；
  装了 `make` 也可用 `make bootstrap` / `make dev` / `make test` / `make smoke`。
- 未安装 LibreOffice 时，`GET /api/v1/health` 会返回 `capabilities.render_pdf = false`，页面会直接提示
  使用 DOCX 预览与 Word 修订对比稿（`documents/redline-diff.docx`），不会等到导出时才报 409；
  需要 PDF 渲染与页级视觉对比时，使用下方「路径 B+」的 `docker-compose.full.yml` 全功能一键部署。

### 路径 B：Docker 鉴权部署（Postgres + Redis + API + Web）

`docker-compose.yml` 编排 postgres:16-alpine、redis:7-alpine、api、web，所有端口只绑定
`127.0.0.1`（5432 / 6379 / 8000 / 3000）。API 容器使用 `TSW_APP_ENV=prod`，因此所有
`/api/v1/*` 受保护接口都要求 `Authorization: Bearer <TSW_API_TOKEN>`（`/api/v1/health` 始终放行）。

```powershell
# 在启动前为 API 与 Web 注入同一个 Bearer Token（请替换为足够长的随机值）
$env:TSW_API_TOKEN = "replace-with-a-long-random-token"
$env:NEXT_PUBLIC_TSW_API_TOKEN = $env:TSW_API_TOKEN

# 构建并后台启动；api 容器启动时自动执行 alembic upgrade head
docker compose up --build -d

# 查看状态 / 验证健康检查（健康检查无需 Token）
docker compose ps
Invoke-RestMethod http://127.0.0.1:8000/api/v1/health

# 停止并保留数据卷（pgdata / artifacts）；加 -v 才会清空数据
docker compose down
```

- `TSW_API_TOKEN` 通过 `docker-compose.yml` 注入 API 容器的 `TSW_API_TOKEN`；
  `NEXT_PUBLIC_TSW_API_TOKEN` 是 Web 的**构建参数**，修改 Token 后需要重新
  `docker compose up --build -d` 才会生效。两者保持一致，否则工作台会收到 401。
- Web 浏览器端访问 `http://127.0.0.1:3000`，默认通过构建参数
  `NEXT_PUBLIC_TSW_API_BASE_URL=http://127.0.0.1:8000` 调用 API；容器内 SSR 使用
  `TSW_API_BASE_URL=http://api:8000`。可用环境变量 `TSW_MAX_UPLOAD_MB` 覆盖上传上限（默认 50）。
- 容器镜像不含 LibreOffice，健康检查会如实返回 `libreoffice: unavailable`，并启用 DOCX + 修订对比稿交付。
- 未配置 `TSW_API_TOKEN` 时 API 仍可启动且 `/api/v1/health` 正常，但受保护接口会统一返回 401。

### 路径 B+：全功能一键部署（内置 LibreOffice + 中文字体，解锁 PDF 渲染与页级视觉对比）

`docker-compose.full.yml` 在轻量编排基础上叠加 `INSTALL_LIBREOFFICE=true` 构建参数：镜像构建层固化安装
`libreoffice-writer`、`fonts-noto-cjk`、`fonts-liberation` 并刷新 `fc-cache`（不依赖运行时下载），
`/api/v1/health` 返回 `capabilities.render_pdf = true`，可直接使用 PDF 渲染与页级视觉对比。

```powershell
$env:TSW_API_TOKEN = "replace-with-a-long-random-token"
$env:NEXT_PUBLIC_TSW_API_TOKEN = $env:TSW_API_TOKEN

# 构建并后台启动全功能镜像（独立项目名 thesis-workbench-full 与独立数据卷）
docker compose -f docker-compose.full.yml up -d --build

# 验证是否解锁渲染能力：health 中 capabilities.render_pdf 应为 true
Invoke-RestMethod http://127.0.0.1:8000/api/v1/health

# 停止（保留数据卷）；加 -v 才会清空数据
docker compose -f docker-compose.full.yml down
```

- 原 `docker-compose.yml` 与 `apps/api/Dockerfile` 的默认轻量行为保持不变（`INSTALL_LIBREOFFICE=false` 零回归）。
- `TSW_MAX_RENDER_CONCURRENCY` 控制 LibreOffice 渲染类重作业的独立并发上限（默认 1），避免挤占 `audit` / `apply` 线程。

## 异步作业与 PDF 页级视觉对比（v1.1.0）

### 持久化异步作业与实时进度

- 默认零 Redis 开箱即用：API 进程内 `LocalThreadJobRunner` 线程池执行 + `background_jobs` 表持久化作业状态，
  进度与终态同步写入 `events` 表（`job.progress` / `job.completed` / `job.failed` / `job.cancelled`）；
  配置 `TSW_REDIS_URL` 时为可插拔扩展点（`workers/main.py probe` 如实报告 `local-thread` 与 Redis 状态）。
- 接口：`POST /api/v1/tasks/{task_id}/jobs`（`202 Accepted`，`kind` 支持 `audit` / `changeset_apply` /
  `changeset_render` / `suggestions_generate` / `export_build`）、`GET /api/v1/tasks/{task_id}/jobs`、
  `GET /api/v1/jobs/{job_id}`、`POST /api/v1/jobs/{job_id}/cancel`。既有同步端点 100% 向后兼容保留。
- 终态语义：`succeeded` 表示已自动完成；非 `local/test` 环境触发 `changeset_review_required` 时进入
  `awaiting_review` 等待人工审批，前端进度条提供一键跳转审批。
- 前端通过 `apps/web/hooks/useTaskProgress.ts` 订阅/轮询作业进度，`JobProgressBar.tsx` 展示阶段文案、百分比与取消按钮。

### LLM 预算熔断与提示词注入隔离

- 默认单任务预算：`default_max_llm_calls = 30`、`default_max_llm_tokens = 120000`（任务可用 `max_llm_calls` /
  `max_llm_tokens` 覆盖）；超限时拒绝外发并返回 `409 llm_budget_exceeded`，`details` 含
  `used_calls` / `max_calls` / `used_tokens` / `max_tokens`，前端引导条直接展示已用/上限。
- 论文正文进入模型上下文前统一经 `packages/model_gateway/prompt_guard.py` 的
  `<THESIS_DATA_BEGIN>` / `<THESIS_DATA_END>` 数据边界包裹并转义同名标签，防止论文内容劫持系统指令。

### PDF 页级视觉对比

- `POST /api/v1/changesets/{changeset_id}/visual-diff`：对已应用 ChangeSet 的基线稿与修复稿逐页渲染对比，
  返回每页 `status`（`unchanged` / `modified` / `added` / `removed`）、`diff_ratio`（0–1）、
  `page_delta`、`changed_pages` 及经短期签名票据访问的基线页 / 修复页 / 差异高亮页图片 URL；
  环境无 LibreOffice 时返回 `409 render_unavailable`。
- 前端「对比导出」步骤内置「页级视觉对比」面板：`render_pdf = true` 时一键生成并双栏对照（基线页 / 修复页 /
  差异高亮页），支持页码跳转与「仅看变化页」筛选；`render_pdf = false` 时优雅降级，提示用
  `docker-compose.full.yml` 解锁，当前继续使用 DOCX 块级预览与 `redline-diff.docx` 修订对比稿。
- 相关配置：`TSW_MAX_RENDER_CONCURRENCY`（默认 1，渲染并发隔离）、`TSW_LIBREOFFICE_PATH`（可选，指定 soffice 路径）。

## 四步工作台、文字级色差 Diff 与 Token 看板（v1.2.0 / M5）

### 在线写论文与 4 步工作台

- 工作台升级为四步：**1 选规范 → 2 写论文 → 3 体检勾选修复 → 4 对比导出**。已有论文原稿的用户在第 1 步确认规则包后
  可直接进入第 3 步体检；未上传原稿或主动选择「在线写论文」时进入第 2 步，不强迫老用户绕路。
- 第 2 步「写论文」为三栏响应式编辑器（章节大纲树 / 结构化编辑区 / 实时合规检查）：支持封面元信息、中英文摘要与关键词、
  1~3 级递归章节、正文段落、三线表、图题、公式、参考文献与致谢；支持 `GET/PUT /api/v1/tasks/{task_id}/draft` 乐观锁
  `expected_version`（冲突 409 `draft_version_conflict` 提示刷新最新版本，绝不静默覆盖）、`POST .../draft/scaffold` 生成合规骨架、
  `POST .../draft/preview-audit` 内存即时体检、`POST .../draft/compile` 按当前规则包编译为 `authored-thesis.docx`
  并自动刷新任务 Artifacts、跳转第 3 步审阅。未选规则包（409 `no_rule_pack`）会引导返回第 1 步。
- 编译引擎位于 `packages/docx_engine/authoring.py`，5 套内置规则包的「脚手架 → 编译 → 审计」矩阵均为 0 违规、0 自动修复项。

### 全稿结构化文字与格式色差 Diff

- 第 4 步「对比导出」提供双 Tab：**文字与格式色差 Diff（默认）** 与 **PDF 版面视觉 Diff**（原 `VisualDiffPanel` 保留）。
- 文字 Diff 调用 `GET /api/v1/tasks/{task_id}/diff`（支持 `base_artifact_id` / `revised_artifact_id` / `only_changes`）：
  行内红绿 / 并排对照双阅读模式，仅看改动开关；对整段删除、大幅删减（≥15 字且占比 ≥30%）、对象数量变化展示红色高危警示条；
  顶部展示修改/删增字数/仅格式变动/高危告警汇总，以及图片公式完整性盾牌（行内公式图、插图、OLE、OMML 与丢失计数）。
  409 `no_thesis_artifact` 给友好引导而不会崩溃，无修订稿时展示原稿自对比提示。
- 预览图片统一 `loading="lazy"`、`decoding="async"`；WMF/EMF（按扩展名或 MIME）与加载失败的图片 fallback 为
  「Word 矢量公式/图元，导出 Word 时原样保留」占位提示。

### 个人 AI Token 计量、计费看板与视觉回归

- 迁移 0021 新增 `usage_ledger` 账本，记录每次真实模型调用的 feature / provider / model / prompt & completion tokens /
  token_source（reported 实测 / estimated 估算）/ 单价快照与 cost_amount；模型未返回 tokens 时按字符数估算兜底。
  `GET /api/v1/usage/summary` 与 `GET /api/v1/usage/ledger?format=json|csv` 支持 owner_id / task_id / 时间范围过滤与 CSV 导出。
- 顶栏新增轻量 Token 徽标 + 详情弹层：紧凑展示当前任务与个人累计 Token，弹层展示总 Token、输入/输出 Token、调用次数、预估费用、
  5 类功能拆分明细与实测/估算说明，并一键下载 CSV 明细；全局错误处理将 402 `quota_exceeded` 转为包含已用/上限 Token 的友好中文提示。
- 视觉回归门禁：除既有 5 套规则包「脚手架 → 编译 → 审计」0 自动修复违规矩阵与 763+ 后端测试外，新增 M5-C 前端三组
  Vitest 断言（在线写作/草稿冲突与编译回调、Diff 渲染与盾牌/高危警示、WMF/EMF 占位与 Token 看板/402 提示）。

## C 端账号、点数钱包与商业化部署（v1.3.0 / M6）

- **个人账号**：`/api/v1/auth/register`（注册即赠初始体验 Token，默认 50000，可用 `TSW_WALLET_SIGNUP_BONUS_TOKENS` 调整）、
  `/auth/login`（用户名或邮箱 + 密码，返回 JWT）、`/auth/me`；前端顶栏 `AuthDialog` 自动探测认证模式，本地开发 `auth_mode="local"`
  静默放行，线上未登录（401）自动弹出登录/注册窗口，令牌保存在浏览器 `tsw_access_token`。
- **点数钱包与兑换码**：`GET /api/v1/wallet`、`GET /api/v1/wallet/transactions`、`POST /api/v1/wallet/redeem`；
  顶栏「额度与账单」弹层展示剩余/累计获赠/累计消耗余额卡片、兑换码输入框与最近流水；兑换成功即时刷新余额、流水与 Token 看板。
  402 `quota_exceeded` 会显示「去兑换额度」按钮并聚焦兑换码输入框。
- **兑换码运营**：在服务端通过 `redemption_codes` 表生成一次性兑换码（含面额 `granted_tokens`、过期时间与可用次数），
  接口对 `invalid_redemption_code` / `redemption_code_expired` / `redemption_code_exhausted` 分别返回中文可读提示，核销与入账同一事务原子完成。
- **上线开关（`TSW_*`）**：
  - `TSW_AUTH_ENABLED=true`：开启 JWT 认证与 `owner_id` 跨用户隔离（默认 `false`，本地免登录）；生产环境必须同时配置 `TSW_AUTH_JWT_SECRET`。
  - `TSW_WALLET_ENFORCE_BALANCE=true`：模型调用前强制预检钱包余额，余额不足返回 402 `quota_exceeded`；每次调用自动写 `usage_ledger` 并原子扣费。
  - `TSW_RATE_LIMIT_ENABLED=true`：启用限流桶，`/draft/ai-assist` 与 LLM 调用命中 `"llm"` 桶，超限返回 429 `rate_limit_exceeded`。
  - `TSW_ARTIFACT_GC_ENABLED=true`：开启过期产物自动 GC，并与僵尸作业回收协同清理磁盘。
- **E2E 回归**：`apps/web` 下执行 `pnpm exec playwright install chromium`（首次）与 `pnpm test:e2e`，Playwright 会自动拉起
  `TSW_APP_ENV=test TSW_MODEL_PROVIDER=mock` 的独立临时 SQLite 后端（`var/e2e/e2e.db`）与 Next.js 前端，不污染 `var/dev.db`；
  设置 `TSW_E2E_REUSE_SERVERS=1` 可复用已启动服务。`pnpm test`（Vitest）已排除 `e2e/`，与 `pnpm test:e2e` 互不干扰。

## 批量处理论文库

一条命令把整个论文目录逐篇跑完：解析 → 学校规则审计 → 图表/引用关系检查 → 确定性修复 → 导出副本与报告。

```powershell
# 先启动 API（8000）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/dev.ps1 -NoWeb

# 先拿 2 篇小样验证，再跑全库
python scripts/batch_theses.py --source "G:\毕业论文" --limit 2 --out var/batch/probe
python scripts/batch_theses.py --source "G:\毕业论文" --out var/batch/full --school-pack panzhihua_thesis
# 中断后从已有 run.json 续跑；只重跑失败项
python scripts/batch_theses.py --source "G:\毕业论文" --out var/batch/full --resume --only-failed
```

- `.doc`（Word 97-2003）会先经本机 **Word COM** 转成 `.docx`（`scripts/convert_legacy_doc.ps1`），
  转换稿写到输出目录的 `inputs/`，**原目录只读、原文件不动**；Word 不可用时显式报 `word_unavailable`。
  不想转换就加 `--skip-doc`。
- `--school-pack panzhihua_thesis` 使用 `packages/rule_engine/data/panzhihua_thesis.json`
  （每条规则都带学校规范原文引文，加载时缺引文直接报错）。
- 产物结构：

```text
var/batch/<run_id>/
  inputs/                 .doc 转换出的 .docx
  <论文>/result.docx      有修改时的修复副本
  <论文>/report.json      单篇报告（审计计数、关系缺陷、编辑原因、校验不变量）
  summary.md              总表 + 人工项清单（带 locator）
  summary.csv
  run.json                逐篇结果与总 checksum；每篇结束增量写 partial 清单，中断后可用 --resume 续跑
```

- 启动批量前脚本会探测 `/api/v1/health`，API 不可用时直接以退出码 2 退出；`--limit` 拒绝负数。

- 退出码：0 = 全部达标；1 = 有确定性缺陷未清零、自动可修残余未清零、规则覆盖不全，或仍有未处理的 P0/P1 人工项；2 = 环境/参数错误。
  批量会把“改前/改后/自动可修残余/人工项/规则覆盖率”写进 `summary.md` 与 `run.json`；
  若确认要带着人工项交付，加 `--allow-open-manual`（报告仍会逐条列出 open 项）。
- 修复只走同一套工具实现，不经过模型；原稿永不修改，副本按 `origin=derived` 登记。
  批量调用统一管线 `POST /tasks/{id}/fixes/run`：结构/编号/编辑/排版一次跑完，随后重新解析、
  重新审计，返回 `resolved / remaining_auto_fixable / remaining_manual / coverage / converged`。
  单步接口（`/fixes/structure`、`/fixes/numbering`、`/fixes/typography`）保留给脚本。
  排版修复按已确认规则包执行：页边距、正文与摘要/关键词/参考文献的字号/字体/固定行距、
  H1–H3 字号与中文字体；派生副本基于“上一份派生稿”链式生成，排版修复会叠在编号/结构修复之上。
- 验收口径：确定性编号缺陷（重复/断号/题注章号不符/标题编号）与参考文献字面编号必须清零；
  `remaining_auto_fixable` 必须为 0、`converged` 必须为 true、规则覆盖率必须 100%；
  **正文引用到不存在的题注**、含分节符的空标题、重复标题命名等需要人决定的问题会列进
  `summary.md` 的人工项，工具不猜；未处理的 P0/P1 人工项会阻止 `accepted`。

## 最小前端工作台

`apps/web` 现在是可操作的单页工作台（客户端组件，调用同一套 REST API）：

- 创建任务（可选 `content_review`）、上传模板/论文，并在历史任务间切换（切换/重传时清理旧版本缓存）；
- 处理确认卡片（批准/拒绝/人工项标记已修复或忽略并填写备注）、推进/暂停/恢复任务、查看步骤与 SSE 事件；
- 读取审计报告与降级提示、图表/引用关系、附件预览（DOCX 段落/表格合并单元格）；
- 规则包面板：应用学校预设、编辑草稿、比较版本、保存全部修改，确认不静默代签；
- 生成润色建议、看逐段 diff、逐条接受/拒绝、应用已接受建议；
- 导出走 `/export-requests` 正式确认单：先创建待确认导出，再 resolve 并下载 ZIP。

启动：`scripts/dev.ps1` 会同时起 API(8000) 与 Web(3000)；单独启动 Web 用 `pnpm dev`。
浏览器侧 API 地址由 `NEXT_PUBLIC_TSW_API_BASE_URL` 控制（默认 `http://127.0.0.1:8000`），
后端 CORS 默认允许 `localhost:3000` / `127.0.0.1:3000`。非 `local`/`test` 环境后端启用 Bearer Token，
前端通过 `NEXT_PUBLIC_TSW_API_TOKEN` 在 `fetch` 请求中附带 `Authorization: Bearer <token>`（留空则不附带）。

默认 `mock` provider 现在会在 `purpose=rewrite` 时按 prompt 里的段落追加"（模拟润色）"，
因此不配置任何 Key 也能把"生成建议 → 接受 → 应用 → 导出"整条链路走完；它仍然只是占位文本，
会经过同一套保护项校验。

## 外部依赖策略

核心链路只依赖 Python 包（FastAPI / SQLAlchemy / python-docx / PyMuPDF 等），**不要求安装
LibreOffice、OCR 引擎或任何外部服务**：

| 能力 | 依赖 | 不可用时 |
| --- | --- | --- |
| 解析、规则、审计、修复、建议、导出 JSON/ZIP | 无额外依赖 | — |
| 版式页码、跨页候选 | 纯 Python 估算（[`document_ir/layout.py`](packages/document_ir/layout.py)） | 标注 `estimated` + `needs_review`，不阻塞任务 |
| PDF/页面截图 | LibreOffice（可选） | 明确 409 `render_unavailable`；导出仍可只带 DOCX/审计 |
| 扫描页 OCR | 未内置（可选适配器） | 扫描页保持 `needs_review`，不伪造 OCR 结果 |

估算页只用样式、页边距、字号与文本长度推算，**不是渲染结果**；任何依赖它的结论都必须能回到
`estimated: true` 的证据，人工可推翻。

## Agent 运行期（0.1）

### 状态机

显式白名单，写在 [`app/domain/task.py`](apps/api/app/domain/task.py) 里；任何未列出的转移都会被拒绝（409 `invalid_transition`）。

```text
created ──► collecting ──► planned ──► running ──► completed
                               │           │  ▲
                               │           ▼  │
                               └──► awaiting_confirmation
                                        │
paused ◄────────────────────────────────┘   （可从 collecting / planned / running / awaiting_confirmation 进入）
```

- `awaiting_confirmation` 是硬闸门：不提交确认，`/run` 只会得到 409 `confirmation_pending`。
- `paused` 恢复时，如果还有未决的确认单，会回到 `awaiting_confirmation` 而不是越过它。
- 拒绝确认 = 暂停 + 保留全部已产出产物，**不回滚**；恢复后从下一个待执行步骤继续。
- 每次状态变化都写 `task.status_changed`；`rebuild_status()` 可用事件流重放校验磁盘快照（测试里就在做这件事）。

### 接口

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| POST | `/api/v1/tasks` | 创建任务；可选 `content_review=true` 把润色纳入步骤流 |
| GET | `/api/v1/tasks` | 最近任务列表 |
| GET | `/api/v1/tasks/{id}` | 任务详情（刷新恢复用，一次拿全） |
| POST | `/api/v1/tasks/{id}/run` | 推进到下一个确认节点或终态 |
| POST | `/api/v1/tasks/{id}/pause` | 暂停（幂等） |
| POST | `/api/v1/tasks/{id}/confirmations/{cid}` | 提交确认：`approved` / `rejected` / `edited` |
| GET | `/api/v1/tasks/{id}/events` | SSE 事件流，任务终态后自动关闭 |
| GET | `/api/v1/tasks/{id}/timeline` | 同一份事件流的 REST 快照，支持 `after_seq` |

### 幂等

所有写接口接受 `Idempotency-Key` 头：

- 同键 + 同请求体 → 返回**原来那份响应**，不产生第二个任务 / 步骤 / 产物，也不追加事件；
- 同键 + 不同请求体 → 409 `idempotency_conflict`；
- 不带该头 → 每次都是新请求（创建任务会得到新任务）。

幂等记录与业务写入在同一个事务里提交，重启后依然有效（有测试覆盖）。重复提交**相同决议**的确认也是幂等的；
提交**不同决议**则返回 409 `confirmation_already_resolved`。

### 事件

信封固定为 `agent-event/v1`，字段与枚举由 [`agent-event.schema.json`](packages/contracts/schemas/agent-event.schema.json) 和测试双向锁定：

`task.created`、`task.status_changed`、`task.paused`、`task.resumed`、`task.completed`、`task.failed`、
`step.started`、`step.completed`、`step.failed`、`confirmation.requested`、`confirmation.resolved`、
`artifact.created`、`tool.called`、`audit.updated`。

每个事件带 `event_id` / `task_id` / `seq` / `occurred_at` / `schema_version` / `actor` / 脱敏后的 `payload`；
`seq` 每个任务从 1 递增，由 `(task_id, seq)` 唯一约束兜底，并发写宁可失败也不静默乱序。

### 关于"演示任务"

0.1 还没有文档解析能力，所以内置的三个步骤（计划 → 结构检查 → 汇总）全部是占位实现：

- 产物里带 `"mock": true` 和一段说明；
- 工具调用事件是 `mock.inspect_document`，并显式标注 `"reads_document": false`；
- 检查项的结论统一是 `needs_review`，不会生成任何"格式合格/不合格"的判断。

这部分在 U-004 接入真实 DOCX/PDF 后会替换，现在保留是为了让运行期、确认、事件、恢复先跑通。

## 模型网关与工具协议（U-003）

### Provider

| provider | 是否外部 | 默认 | 说明 |
| --- | --- | --- | --- |
| `mock` | 否 | ✅ | 完全离线、确定性；结构化输出由 JSON Schema 反推合法样例；cost 记 0.0 |
| `openai_compatible` | 是 | | 只有显式配置 `TSW_MODEL_BASE_URL` + `TSW_MODEL_NAME` 才会被构造；要求 Key，缺少时**不发请求** |

所有供应商都走同一个 `ModelGateway`：`chat` 语义相同，差异被隔离在适配器里；调用方不直接碰 httpx。

### 重试、降级与结构化输出

- 只有 `retryable` 的错误才重试（超时、5xx/429、非法 JSON、schema 不匹配）；4xx 直接失败，不浪费额度；
- 重试次数由 `TSW_MODEL_MAX_ATTEMPTS` 控制（默认 2），退避基数 `TSW_MODEL_BACKOFF_S`；
- 重试用尽后，如果配置了 fallback（外部 provider → 本地 mock），会返回**标记了 `degraded: true`** 的结果，
  审计状态记 `degraded`，并把原始错误码保留下来——降级结果必须被当作不可信；
- 给了 `response_schema` 就用 JSON Schema 校验，输出不是合法 JSON 或不符合 schema 都按可重试错误处理。

### 隐私闸门（R-013）

- `allow_external` 由配置决定：`provider=mock` 时恒为 false，任何外部调用都会先被 `PrivacyBlocked` 拦下；
- 无 Key 时在发起请求前就失败，并留一条失败审计；
- 日志与 `model_calls` 表只存 provider / model / 版本 / purpose / 耗时 / token / 费用 / **提示词长度与 sha256**，
  正文与 Key 既不落库也不进日志（有测试逐字符检查）；
- 每次调用的 `SendScope` 记录目的地、用途、消息条数、字符数，界面可以据此在发送前提示用户。

### 工具协议

工具统一返回 `tool-result/v1`：

```json
{"status": "needs_review", "schema_version": "tool-result/v1", "data": {}, "evidence": [],
 "confidence": null, "changes": [], "needs_confirmation": true, "warnings": ["..."], "error": null}
```

- `failed` 必须带 `error`，`succeeded` 不允许带 `error`，`needs_review` 必须说明原因（warnings 非空）——模型层校验；
- 注册时校验输入 JSON Schema；调用前再校验一次实际输入，报错带出错字段路径；
- 工具内部抛异常不会向上炸，而是变成 `failed` + `tool_failed`；返回非 `ToolResult` 记 `tool_contract_violation`；
- 带幂等键时结果写入 `idempotency_records`，重试返回同一份结果（处理器只执行一次）。

内置 `mock.inspect_document` 只用来验证协议，`metadata` 里明确 `mock: true` / `reads_document: false`。

### 端点

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | `/api/v1/tools` | 已注册工具、描述、输入 schema、是否需要确认 |
| GET | `/api/v1/model/info` | 网关状态：provider、model、是否外部、是否已配置、重试次数（**不含凭据**） |

`tool.called` 事件现在会带 `status`、`confidence`、`needs_confirmation`、`evidence_count`。

## 文档接入与解析（U-004）

### 支持什么

| 格式 | 解析器 | 能读到 | 明确读不到的 |
| --- | --- | --- | --- |
| `.docx` | python-docx + OOXML | 节与页边距、命名样式、段落与标题层级、表格尺寸、内嵌图片、OMML 公式、页眉页脚、题注候选 | 文本框内容、域与交叉引用、浮动锚点坐标 |
| `.pdf` | PyMuPDF | 页数、页码、文本块与坐标、图片、扫描页识别 | 表格结构、公式语义、需要 OCR 的扫描正文 |

扫描页判定是保守的：某页可提取文本少于 20 字符且含图片 → 记 `warnings`，明确要求 OCR 或人工复核。
解析失败返回稳定 code（`corrupted_file` / `encrypted_file` / `unsupported_format` / `unsupported_ir_version`），
任务进入 `failed` 并在 `failure_reason` 里带上 `step_failed:inspect:<code>: <中文说明>`，worker 不会崩。

### DocumentIR

`document-ir/v2`（[schema](packages/contracts/schemas/document-ir.schema.json)）是解析器与规则引擎之间的唯一契约：

- 节点 ID 由 **locator 哈希**派生（`par-<12 hex>`），同一文件重复解析得到同一批 ID；
- 每个节点带 `SourceLocator`（`docx:body/p[3]`、`pdf:page[7]/block[2]`，PDF 还带页码）；
- 顶层带 `sections`、`styles`、`warnings`、`source`（文件名、sha256、大小、解析器版本）；
- `from_dict` 会校验版本并**重算节点 ID**，被篡改的 IR 直接拒绝。

IR 会作为 `<原文件名>.ir.json` 的 Artifact 落库，供后续规则引擎复用，不重复解析。

### 上传与角色

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/v1/tasks/{id}/artifacts` | multipart 上传；`role=template\|guideline\|thesis\|other` |
| PATCH | `/api/v1/tasks/{id}/artifacts/{aid}` | 只改角色（元数据），不改文件 |
| GET | `/api/v1/artifacts/{aid}/download` | 下载原稿（只读） |

- 扩展名 + 魔数双重校验：`.docx` 必须 `PK\x03\x04`，`.pdf` 必须 `%PDF-`；
- 大小上限 `TSW_MAX_UPLOAD_MB`（默认 50），超限返回 413；
- 存储按 `task_id/sha256[0:2]/sha256.ext` 组织，同内容重复上传返回已有 Artifact（200，不写第二份）；
- 原稿写后不可改：没有覆盖接口，也没有删除接口（删除策略属于后续版本）。

任务里一旦有上传文件，结构检查步骤自动切到真实解析（`inspect_document`），产物 `mock: false`；
没有文件时仍走占位工具，产物 `mock: true`。分支由任务状态决定，不看配置。

## 规则包与格式审计（U-005）

### 规则来自哪里、凭什么生效

- 规则用点分路径标识：`page.size`、`page.margins.top_mm`、`styles.body.size_pt`、
  `styles.heading_1.size_pt`、`headings.max_level`、`figures.caption.position`…
- 每条规则都带 `source`（文件、样式名、引文、置信度）与 `status`：
  `inferred`（模板推断）/ `confirmed`（用户确认）/ `needs_review`（无法判定）/ `disabled`（用户禁用）；
- **只有 `confirmed` 规则参与审计**；未确认的规则只能展示，不能当学校要求执行
  （`audit_document` 工具对 draft 包直接返回 `rule_pack_not_confirmed`）；
- 同一路径的冲突不覆盖：胜出值生效，落选值留在 `conflicts` 里作为证据；
- `merge_layers()` 支持学校 → 学院 → 学位 → 年份的覆盖合并，覆盖时保留冲突证据。

### 模板 → 候选规则

`analyze_template(ir)` 是纯函数（吃 `DocumentIR`，不读文件、不联网），从模板提取：

| 类别 | 候选规则 | 置信度 |
| --- | --- | --- |
| 页面 | 纸张尺寸、上下左右页边距 | 0.9 |
| 正文 | 样式名、字号、中文字体、西文字体、行距、首行缩进 | 0.6–0.85 |
| 标题 | H1–H3 的样式名/字号/加粗、最深层级 | 0.6–0.8 |
| 题注 | 图/表题注前缀、题注在对象上方还是下方 | 0.65–0.9 |

模板里定位不到题注位置时，该规则直接是 `needs_review` 且值为 `null`，不猜。

### 审计检查项

| 检查 | 规则路径 | 严重级别 |
| --- | --- | --- |
| 纸张尺寸 | `page.size` | P1 |
| 四向页边距（±0.5mm） | `page.margins.*_mm` | P1 |
| 正文字号 / 中文字体 | `styles.body.size_pt` / `font_cn` | P2 |
| 标题层级跳级 | `headings.max_level` | P1 |
| 首个标题不是 H1、标题过深 | `headings.max_level` | P2 |
| 一级标题字号 | `styles.heading_1.size_pt` | P2 |
| 图/表题注位置 | `figures/tables.caption.position` | P2 |
| 题注前缀 | `figures/tables.caption.prefix` | P3 |

每个问题都带：稳定 `id`、`severity`、`rule_path`、`locator`（`docx:body/p[3]`）、
`node_id`（可跳回 DocumentIR 节点）、当前值、期望值、是否可自动修复、规则来源引文。
报告本身有 `checksum`：**同一份 IR + 同一份规则包必然得到同一份报告**（测试断言两次审计逐字段相等）。

### 规则版本与确认

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/v1/tasks/{id}/rules` | 当前规则包（含来源与状态） |
| PUT | `/api/v1/tasks/{id}/rules` | 修改/禁用/新增规则 → 生成**新版本**（draft） |
| POST | `/api/v1/tasks/{id}/rules/confirm` | 确认当前版本（`disabled` 的规则不会被执行） |
| GET | `/api/v1/rule-packs/{pack_id}/versions` | 版本列表（版本、状态、checksum、规则数） |
| GET | `/api/v1/rule-packs/{pack_id}/compare?from_version=&to_version=` | 新增 / 删除 / 修改 |
| GET | `/api/v1/tasks/{id}/audit` | 审计报告（未审计或 skipped 时分别 404 / 409 `audit_skipped`） |

旧版本永不覆盖；任务通过 `rule_pack_id` + `rule_pack_version` 指向它当时用的版本。

### 完整确认链路（上传了模板与论文时）

```text
默认（content_review=false）：
task_plan → inspection_review → rule_batch → audit_review → relations_review → completed

显式内容润色（content_review=true）：
task_plan → inspection_review → rule_batch → audit_review → relations_review
          → rewrite_scope → suggestion_review → completed
```

没有模板时，规则与审计步骤会产出 `{"skipped": true, "reason": ...}` 的产物并继续，
不会编造规则或审计结论。没有上传论文时，关系检查与润色步骤同样跳过。

## 确定性修复与页面复核（U-006）

### 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/v1/tasks/{id}/patch-plans` | 从审计结果生成修复计划（`draft`），可按 `rule_paths` 过滤 |
| GET | `/api/v1/patch-plans/{plan_id}` | 查看计划（操作、跳过的项、状态） |
| POST | `/api/v1/patch-plans/{plan_id}/confirm` | 确认计划（唯一能解锁 apply 的动作） |
| POST | `/api/v1/patch-plans/{plan_id}/apply` | 应用到副本，返回派生 Artifact 与逐条变更；**幂等** |
| POST | `/api/v1/patch-plans/{plan_id}/verify` | 重新解析派生文件并复审计，返回 resolved / remaining / needs_review |
| POST | `/api/v1/patch-plans/{plan_id}/render` | LibreOffice 渲染页面；缺失时返回 409 `render_unavailable` |

### 硬约束（与验收一一对应）

- **未确认不能应用**：`status=draft` 时 apply 返回 409 `plan_not_confirmed`，且不产出任何 Artifact；
- **只改计划内节点**：apply 前校验原稿 sha256 与计划基线一致（不一致 → 409 `artifact_integrity_error`），
  操作按 locator 精确命中段落/节；变更清单逐条列出 `locator / old / new / rule_id`；
- **原稿不变**：补丁只读原稿、写临时目录，成功后由存储层按 sha256 落盘为 `origin=derived` 的新 Artifact；
- **失败不留半成品**：非法 locator、未知样式、保存失败都会删除目标文件（有专门测试）；
- **幂等**：重复 apply 返回同一份派生 Artifact；同一原稿 + 同一计划产出**字节相同**的 DOCX
  （保存后会把 zip 条目时间戳归一化，否则每次哈希都不同）；
- **渲染不可用就说不可用**：找不到 `soffice` 时返回 409，不用占位图冒充页面预览。

### 可自动修复的范围

只做可逆的排版修复：页边距、正文字号/中文字体、固定行距（含把样式里的倍数行距改成规则要求的固定磅值）、
H1–H3 字号与中文字体。
题注位置、标题层级跳级这类需要移动内容的改动**不会**自动修，而是进入 `skipped` / `needs_review`，
由用户处理——这符合"首版不自动修改正文语义"的边界。

`verify` 的判定：基线审计里存在、派生文件复审计后消失的 finding → `resolved`；
仍然存在的 → `remaining`；计划里跳过的 → `needs_review`。

## 统一修复管线与质量门禁（P0）

### 一次跑完并复核

`POST /api/v1/tasks/{task_id}/fixes/run`：

```json
{"categories": ["structure", "numbering", "edits", "typography"], "max_passes": 2, "apply": true}
```

返回的 `report` 不是“改了多少”的自述，而是**改前/改后/剩余**的对账：

| 字段 | 含义 |
| --- | --- |
| `audit_before` / `audit_after` | 两次审计的 counts、findings、checksum |
| `resolved` | 改前有、改后消失的 finding id |
| `remaining_auto_fixable` | 仍可自动修但未收敛的条数；必须为 0 |
| `remaining_manual` | 需要人决定的条数 |
| `manual_items` | 人工项明细：code / severity / locator / current / expected / 建议动作 |
| `coverage` | 已确认规则中有多少条真的有检查器；`unchecked_confirmed_rules` 不得静默存在 |
| `converged` | 第二轮是否还出现新的可自动修问题 |
| `changes` | structure / numbering / edits / typography 各类实际执行数 |

同一输入重复运行不会新增修改；原稿 sha256 全程不变。

### 规则覆盖率

`packages/rule_engine/coverage.py` 把“规则存在但没有检查器”显式列出来。
攀枝花学校包现在覆盖：正文、摘要（中/英）、关键词（中/英）、H1–H3、题注前缀、
公式题注前缀、参考文献条目字体/字号/固定行距；`tables.style.three_line`、
`references.entry.type_markers`、`structure.required_front_matter` 是原文里的
示例/“尽量”类软要求，标 `needs_review`，不参与自动判定。

### 正文区间与安全删除

- 正文规则只作用于“第一个章节标题 → 参考文献/致谢/附录”之间；封面、摘要、目录、
  参考文献各自有独立规则，不会被正文小四号误改。
- 删除空标题前检查段落是否含分节符、分页符、图片、公式、域、书签或文本框；
  命中任一项就不删，转为人工项。批量报告里的 `unsafe_empty` 就是这类情况。
- 摘要/关键词/参考文献的字体/字号/固定行距是可逆格式，规则确认后会直接修；
  关键词数量、正文引用缺失、重复标题命名等仍只报告。

### 人工项台账

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/v1/tasks/{task_id}/manual-items` | 人工项列表与状态计数；`?status=open` 只看未处理 |
| POST | `/api/v1/tasks/{task_id}/manual-items/{issue_id}/decision` | `acknowledged` / `ignored` / `fixed` |

台账按“code + locator + current + expected”的指纹去重；同一问题重跑不会重复冒出，
已消失的自动标 `fixed`。批量退出码只看 **open 的 P0/P1**；`--allow-open-manual`
可显式放行，但报告仍会列出。

## 图表/公式/引用关系与内容建议（U-007）

### 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/v1/tasks/{id}/relations` | 基于已解析论文 IR 建关系图：图/表/公式/题注/引用，返回 counts、issues、checksum；**只读** |
| POST | `/api/v1/tasks/{id}/suggestions` | 切片选段 → 模型（`purpose=rewrite`）→ 保护项校验 → 写 `suggestions` 表（201） |
| GET | `/api/v1/tasks/{id}/suggestions` | 建议列表与各状态计数；可用 `status` 过滤 |
| GET | `/api/v1/tasks/{id}/rewrite-candidates` | 可润色段落候选（章节上下文、页码），供选择发送范围 |
| POST | `/api/v1/suggestions/{id}/decision` | 接受或拒绝一条建议；同一决议重复提交幂等 |
| POST | `/api/v1/tasks/{id}/suggestions/apply` | 单步应用已接受建议（跳过计划门禁）；**幂等** |
| POST | `/api/v1/tasks/{id}/suggestion-plans` | 从已接受建议生成应用计划（draft，固化操作快照） |
| GET | `/api/v1/suggestion-plans/{plan_id}` | 查看计划（操作、跳过项、状态） |
| POST | `/api/v1/suggestion-plans/{plan_id}/confirm` | 确认计划（唯一能解锁 apply 的动作） |
| POST | `/api/v1/suggestion-plans/{plan_id}/apply` | 应用已确认计划，写派生 DOCX；**幂等** |
| GET | `/api/v1/tasks/{id}/audit-export` | 导出完整审计记录（解析器、规则版本、模型调用、确认、变更、事件）；`?download=true` 加附件头 |
| GET | `/api/v1/tasks/{id}/export-preview` | 导出预览：将包含哪些文件、是否有未确认/高风险项 |
| POST | `/api/v1/tasks/{id}/exports` | 导出打包：审计 + 变更日志 + 原稿/派生文档 → ZIP Artifact |
| POST | `/api/v1/tasks/{id}/export-requests` | 发起导出确认（正式 `ConfirmationRow`，不改任务状态） |
| POST | `/api/v1/tasks/{id}/export-requests/{rid}/resolve` | 批准/拒绝导出；批准后生成 ZIP 包 |

关系分析与建议生成都要求任务里已有**已解析的论文原稿**：没有原稿 → 409 `no_thesis_artifact`，
原稿未解析 → 409 `document_not_parsed`。

### 任务步骤流

- **关系检查是默认步骤**（`relations`）：论文解析成功后生成 `relations.json`，停在
  `relations_review` 确认节点；没有论文或未解析时产出 `skipped` 产物，不阻塞任务。
- **润色建议是显式步骤组**：创建任务时传 `content_review=true` 才会追加
  `rewrite_scope → suggestions` 两个步骤。
  - `rewrite_scope` 先列出将被发送的段落、目的地与 provider，停在 `rewrite_scope` 确认节点；
    可以用 `edited` 提交选中的段落子集，只发送被选中的部分；
  - 用户**拒绝发送范围**时，`suggestions` 步骤直接跳过，**不会调用模型**；
  - 模型故障（超时、非法 JSON、建议对不上段落）不会把任务置为 failed：写入
    `suggestions.json` 的失败摘要并停在 `suggestion_review`，随后可通过建议接口重试或逐条决策。
- 步骤流与 `POST /suggestions` 共用 `suggestion_flow.generate_suggestions()`，
  保护项校验只有一套实现；模型调用审计带 `task_id` + `step_id`。

### 关系检查

`build_relations(ir)` 是纯函数，检查图/表/公式/题注编号的重复、缺口、题注位置、正文引用缺失，
以及参考文献标记与列表的存在性与编号一致性。响应里给出 `objects` / `captions` / `citations`
明细与逐条 `issues`；它**不会**自动修编号、也不会生成来源；
无法判定的对象进入 `needs_review`。响应带 `checksum`，同一份 IR 必然得到同一份关系图；
分析不新增 Artifact。

**图片公式**：题注是"式"但对象是图片时，登记为 `image_formula=true` 的公式候选，
并产出 `image_equation_needs_review`（P2）——既不算成普通插图，也不静默丢弃。

**跨页候选（估算）**：`document_ir/layout.py` 不做渲染，只用页面尺寸、页边距、字号、行距与
文本长度估算页码。长表估算高度超过页面可用高度 → `table_cross_page`；题注与对象估算在不同页
→ `caption_cross_page`。两者都是 P2 + `needs_review`，details 带 `estimated: true`；
`counts.cross_page_candidates` 记录数量。PDF 输入有真实页码，不使用估算。

### 分类评测（precision / recall）

[`document_ir/evaluation.py`](packages/document_ir/evaluation.py) 把关系图与**人工标注**的
fixture 期望集比对，按 `figures / tables / equations / captions / citations` 五类分别给出
TP / FP / FN、precision、recall 与缺失/多余清单；报告刻意**没有单一总分**。
匹配键是"类别 + 编号"的多重集合，所以同一编号出现两次就要求两对，重复编号不会被吞掉。

当前语料（5 份 fixture，见 [`relations_corpus.py`](tests/fixtures/relations_corpus.py)）：

| 类别 | 期望 | 命中 | precision | recall |
| --- | --- | --- | --- | --- |
| 图 | 5 | 5 | 1.0 | 1.0 |
| 表 | 3 | 3 | 1.0 | 1.0 |
| 公式 | 3 | 3 | 1.0 | 1.0 |
| 题注 | 11 | 11 | 1.0 | 1.0 |
| 正文引用 | 4 | 4 | 1.0 | 1.0 |

语料覆盖：内嵌图、**浮动图（`wp:anchor`）**、表、OMML 公式、**图片公式**、正文引用与参考文献。
浮动图由 python-docx 生成后改写 `<wp:inline>` 为 `<wp:anchor>`，验证解析器不是只认内嵌图片。

- 没有可判定样本时指标为 `null`（某份文档没有公式），不伪造成 0 或 1；
- 评测器自身的 FP/FN 行为有独立单测（故意标注不存在的编号 → precision/recall 降到 0.5）；
- 这 5 份 DOCX 是回归证据，不是公开基准；扩充语料的待办见"下一步"。

### 审计记录导出

`GET /api/v1/tasks/{id}/audit-export` 聚合出一份可离线保存的 JSON：

- `documents`：每份 DocumentIR 的解析器、版本、源文件 sha256、结构计数与警告；
- `rule_pack`：任务当时确认的规则包版本、checksum 与规则内容；
- `confirmations`：所有确认单（决议、时间、条目）；
- `patch_plans` + `suggestion_plans` + `derived_artifacts` + `artifacts`：
  两类计划、逐条变更、派生稿哈希与原稿清单；
- `model_calls`：只含 provider/model/purpose/耗时/token/费用与提示词哈希，**不含正文**；
- `suggestions`：润色建议与逐条决策；
- `events`：完整事件流（按 seq 分页读全，不截断）。

`checksum` 对除 `generated_at` 外的内容做规范化哈希：同一任务、同一状态导出两次 checksum 相同，
可直接判断"内容有没有变"。导出是只读动作，不产生 Artifact；`?download=true` 会加附件下载头。

### 润色建议的硬边界

- **发送范围可枚举、可限定**：`GET /rewrite-candidates` 列出候选段落、所属章节与页码
  （DOCX 的 `estimated_page` 为估算值）；`POST /suggestions` 可用
  `section_ids` / `paragraph_ids` / `page_from` + `page_to` 只发送选中的范围，
  再受 `max_paragraphs` 截断。响应里的 `sending_scope.paragraphs` 与模型实际收到的段落一一对应；
- **非法输出不落库**：模型返回的 JSON 不合法或不符合 schema → 502 `model_invalid_output`，
  `suggestions` 表不新增行，原稿 IR Artifact 的 sha256 不变（有测试逐项断言）；
- **保护项**：数字、单位、公式、引用标记、拉丁专有名词必须原样保留。改动了就落库为 `needs_review`，
  接受返回 409 `suggestion_blocked`，只能拒绝；
- **生成不派生产物**：生成与决策都不写 Artifact、不改任务状态；只有显式 apply 才会产生派生稿；
- **调用可审计**：每次模型调用按 `task_id` + `purpose=rewrite` 写入 `model_calls`（只存哈希与长度）。

### 决策状态机

```text
pending ──accept──► accepted
   └─────reject───► rejected

needs_review ──reject──► rejected     （accept → 409 suggestion_blocked）
```

终态重复提交**同一决议**幂等（`decided_at` 不变）；改投相反决议 409 `suggestion_already_decided`。

### 应用到副本

有两条路径：

- **推荐：计划门禁**。`POST /tasks/{id}/suggestion-plans` 把已接受建议固化成操作快照
  （`old/new`、跳过项、建议 id），计划处于 `draft`；`POST /suggestion-plans/{id}/apply`
  在 draft 状态返回 409 `plan_not_confirmed`。必须先 `confirm` 才能写入派生 DOCX。
  计划、状态与派生产物 id 落库，审计导出的 `suggestion_plans` 可追溯。
- **单步便捷**。`POST /tasks/{id}/suggestions/apply` 一次完成"准备 → 写入"，
  适合已经完成接受动作的脚本调用；它不创建计划行，也没有 draft 门禁。

两条路径共用同一套校验与派生逻辑：

- 只应用 `status=accepted` 的建议；pending / needs_review / rejected 一律跳过并在 `skipped` 里说明原因；
- 应用前重新校验当前 IR 原文与保护项（数字、单位、公式、引用、专有名词），
  建议被篡改或原文已变化 → 不写入，返回 409 `no_applicable_suggestions` 并列出原因；
- **原稿不变**：只读上传原稿、写临时文件，成功后登记 `origin=derived` 的 `rewritten_docx` Artifact；
- **幂等**：派生文件名由"原稿 sha256 + 操作快照哈希"决定，同一组操作重复 apply
  返回同一个 Artifact；操作集合变化后再次 apply 会生成**新的**副本，旧副本按不可变 Artifact 保留；
- 变更清单逐条给出 `locator / old / new`；派生文件可通过
  `/api/v1/artifacts/{id}/download` 下载；审计导出里的 `rewrite_applications`
  记录每份派生稿对应的建议 id 与逐条变更。

格式取舍：段落重写会保留段落样式与第一个 run 的字符格式，删除其余 run。
这避免猜测行内格式（例如引用上标），但也不保留同一段内的多种字符格式。

### 导出打包（Flow G）

`GET /export-preview` 先列出导出范围与风险：

- `source` / `derived`：原稿与最新派生稿（`patched_docx` 或 `rewritten_docx`）；
- `audit_counts`、`pending_confirmation`、`pending_suggestions`；
- `requires_acknowledgement`：有待确认节点或 P0/P1 问题时为 true。

`POST /exports` 生成 ZIP Artifact：

```text
audit.json            完整审计记录（与 /audit-export 同源）
changes.json          结构化变更日志（修复计划 + 润色应用 + 建议决策 + 确认）
changes.md            人类可读的变更日志
documents/source.docx 原稿副本
documents/result.docx 最新派生稿；没有派生稿时为原稿副本
documents/result.pdf  可选：LibreOffice 渲染结果（缺失时 409 render_unavailable）
documents/pages/page-*.png 可选：逐页渲染截图（与 PDF 同时生成）
manifest.json         每个文件的 sha256/大小、规则包版本、审计 checksum、警告
```

- **高风险要显式确认**：存在待确认节点或 P0/P1 时，必须传 `acknowledged_risks=true`，
  否则 409 `export_requires_acknowledgement` 并返回预览；
- **正式确认路径**：`POST /export-requests` 创建 `export_review` 确认单（payload 保存导出预览），
  `POST .../resolve` 批准后才打包，拒绝不产出任何 Artifact；同一决议重复提交返回已生成的包。
  该路径**不改变任务状态**，因此已 `completed` 的任务也能确认导出；确认单的 `payload` / `result`
  会进入审计导出。
- **不覆盖中间产物**：ZIP 作为新的 `origin=export`、`kind=export_bundle` Artifact 登记，
  通过 `/api/v1/artifacts/{id}/download` 下载；
- **确定性**：ZIP 条目排序、时间戳固定；每次导出是独立快照，内容变化会产生新 Artifact；
- 上传接口仍然只接受 DOCX/PDF；ZIP 只能由导出路径写入。
- 直接 `POST /exports` 仍保留为**单步便捷路径**（`acknowledged_risks` 布尔值）。

### 0.5 验收对照

| 0.5 要求 | 证据 | 状态 |
| --- | --- | --- |
| 图/表/公式/引用关系可审计 | `POST /relations` 逐条定位 + checksum + 单测 | ✅ |
| 分类 precision/recall 分别统计 | `evaluate_corpus` 五类指标（无总分），5 份语料 | ✅ |
| 图片公式不静默处理 | `image_formula` 候选 + `image_equation_needs_review`（P2） | ✅ |
| 润色建议逐条确认 | 生成/列表/决策三接口 + 状态机测试 | ✅ |
| 接受后只写派生副本 | `suggestions/apply`：原稿哈希不变、幂等、保护项复检（集成测试） | ✅ |
| 应用有草稿门禁 | `suggestion-plans`：draft apply 返回 409，confirm 后才写派生稿 | ✅ |
| 发送范围先确认再调用模型 | `rewrite_scope` 确认节点；拒绝后不调用模型（集成测试） | ✅ |
| 可按章节/段落/估算页码限定范围 | `/rewrite-candidates` + `section_ids` / `paragraph_ids` / `page_from..page_to` | ✅ |
| 保护数字/单位/公式/引用 | `check_protected` + 违规 409 + 拒绝不产生 Artifact | ✅ |
| 外部模型故障可恢复 | 重试/降级；非法 JSON 502，不落库、原稿哈希不变 | ✅ |
| 审计记录完整可导出 | `/audit-export`：解析器、规则版本、模型调用、确认、变更、事件 | ✅ |
| 导出可打包、可追溯 | `/exports`：manifest + 审计 + 变更日志 + 原稿/派生稿，文件哈希可核对 | ✅ |
| 导出确认是正式节点 | `/export-requests`：`ConfirmationRow` + payload/result；批准才打包，拒绝不产出 | ✅ |
| 跨页表格/分页候选 | 纯 Python 版式估算：`table_cross_page` / `caption_cross_page`，标 `estimated` + `needs_review` | ✅ |
| 扫描页 OCR | 扫描页标 `needs_review`；OCR 作为可选适配器，不作为运行前提 | ⚠️ 可选 |

0.5 的版本完成定义（关系可审计、建议可逐条确认、模型故障可恢复、修改可追溯）四项均已满足；
跨页结论是带证据的估算，OCR 与真实渲染都是可选增强，核心链路不依赖它们。

## 已落地的东西

| 能力 | 位置 | 说明 |
| --- | --- | --- |
| 配置与启动前校验 | `apps/api/app/core/config.py` | 所有键有安全默认值；非法值在构造 `Settings` 时就报错 |
| 结构化日志与脱敏 | `apps/api/app/core/logging.py` | JSON 行输出，`api_key`/`token`/`secret` 等键自动遮蔽 |
| 健康检查 | `apps/api/app/api/health.py` | `/api/v1/health`、`/live`、`/ready`，逐项报告能力 |
| 能力探测 | `apps/api/app/capabilities.py` | DB / Redis / LibreOffice / 模型网关，四态区分 |
| 状态机与确认规则 | `apps/api/app/domain/` | 纯逻辑：转移白名单、确认决议、事件重放 |
| Agent 运行期 | `apps/api/app/agent/` | 步骤目录、处理器、推进/暂停/确认、崩溃恢复 |
| 任务 API | `apps/api/app/api/tasks.py` | REST + SSE + 幂等 + 统一错误体 |
| 持久化 | `apps/api/app/models/`、`app/persistence/` | ORM + 仓储；唯一约束承担幂等 |
| 迁移 | `apps/api/migrations/` | `0001`…`0018_wave1_hardening`，upgrade 可重复 |
| 规则引擎 | `packages/rule_engine/` | 候选规则提取、层级合并、版本 diff、确定性审计 |
| 关系检查 | `packages/document_ir/relations.py` | 图/表/公式/题注/引用关系图、重复/缺口/悬空引用、参考文献一致性 |
| 润色规则 | `packages/rule_engine/rewrite.py` | 段落切片、发送范围、保护项校验、diff、建议 schema |
| 润色建议 | `apps/api/app/api/suggestions.py` + `suggestions` 表 | 三个接口、逐条决策、违规建议不可接受 |
| 润色范围 | `GET /rewrite-candidates` + 章节/段落过滤 | 候选带章节上下文；只发送选中的范围 |
| 内容润色步骤 | `apps/api/app/agent/steps.py` + `suggestion_flow.py` | `content_review=true` 时的发送范围确认、模型生成与建议复核节点 |
| 建议应用 | `apps/api/app/agent/rewrite_apply.py` + `docx_engine/patches.py` | 已接受建议写派生 DOCX；保护项复检、原稿不变、幂等 |
| 润色应用计划 | `apps/api/app/api/suggestion_plans.py` + `suggestion_plans` 表 | draft → confirm → apply 门禁，操作快照与状态可追溯 |
| 导出打包 | `apps/api/app/api/exports.py` | 审计 + 变更日志 + 原稿/派生稿 → ZIP Artifact，manifest 记录文件哈希 |
| 导出确认 | `export-requests` + `confirmations.payload/result` | 正式确认单；批准后打包，拒绝不产出 |
| 分类评测 | `packages/document_ir/evaluation.py` + `tests/fixtures/relations_corpus.py` | 图/表/公式/题注/引用五类分别统计 precision/recall，无单一总分 |
| 版式估算 | `packages/document_ir/layout.py` | 无渲染依赖的页码/跨页候选；标 `estimated`，PDF 用真实页码 |
| 审计导出 | `apps/api/app/api/audit_export.py` | 一份 JSON 汇总解析器、规则版本、模型调用、确认、变更与事件 |
| 规则/审计工具 | `apps/api/app/tools/analyze_template.py`、`audit_document.py` | 纯函数工具，拒绝未确认规则包 |
| 规则版本 | `apps/api/app/api/rules.py` + `rule_packs` 表 | 版本化、确认门禁、版本比较、审计报告入口 |
| 补丁引擎 | `packages/docx_engine/patches.py` | 只改计划节点、失败清理、字节稳定输出 |
| 渲染引擎 | `packages/render_engine/` | LibreOffice 探测/转换 + PDF 光栅化，缺失时明确不可用 |
| 修复计划 | `apps/api/app/api/patches.py` + `patch_plans` 表 | 确认门禁、幂等 apply、复核、渲染入口 |
| 文档中间模型 | `packages/document_ir/` | `document-ir/v2`、稳定节点 ID、证据挑选、版本校验 |
| DOCX 解析 | `packages/docx_engine/` | 节/页边距/样式/标题层级/表格/图片/OMML/页眉页脚 |
| PDF 解析 | `packages/pdf_engine/` | 页码、文本块坐标、扫描页识别 |
| 文件存储 | `apps/api/app/storage/` | sha256 寻址、原子写入、路径穿越防护、魔数校验 |
| 文件 API | `apps/api/app/api/artifacts.py` | 上传 / 角色修正 / 下载，原稿只读 |
| 模型网关 | `packages/model_gateway/` | mock + OpenAI-compatible、重试/降级、结构化校验、隐私闸门 |
| 工具注册表 | `apps/api/app/tools/` | JSON Schema 校验、ToolResult 契约、幂等调用、内置 mock 工具 |
| 模型调用审计 | `apps/api/app/persistence/model_calls.py` | `model_calls` 表：只存哈希与长度，不存正文/Key |
| 契约 | `packages/contracts/schemas/` | 健康报告、事件信封、工具结果、DocumentIR 四份 JSON Schema |
| 统一修复管线 | `apps/api/app/agent/fix_pipeline.py` + `POST /fixes/run` | 四类修复一次跑完，重新审计，输出 resolved/残余/人工项/覆盖率 |
| 规则覆盖率 | `packages/rule_engine/coverage.py` | 已确认规则是否有检查器；无检查器的显式列出 |
| 人工项台账 | `apps/api/app/persistence/issues.py` + `/manual-items` | 指纹去重、状态保留、批量退出码只看 open P0/P1 |
| 删除安全守卫 | `packages/document_ir/guards.py` + `patches.py` | 含分节符/分页符/对象/域/书签/文本框的段落不自动删 |
| 最小工作台 | `apps/web/app/page.tsx` + `lib/workbench.ts` | 创建/上传/确认/审计/关系/建议 diff/应用/导出 ZIP/人工项；客户端调 API |
| worker 入口 | `workers/main.py` | 探测队列后端；当前任务同步执行，**不假装**有消费者 |
| 脚本 | `scripts/*.ps1` | PowerShell 5.1 兼容，UTF-8 with BOM |

## 健康检查的语义

`GET /api/v1/health` 永远返回 200，把细节交给调用方；`/api/v1/health/ready` 在**必检项**失败时返回 503。

| 状态 | 含义 |
| --- | --- |
| `ok` | 实测可用 |
| `disabled` | 按设计未启用（例如没配 `TSW_REDIS_URL`），不算故障 |
| `unavailable` | 期望存在但当前不可用（例如没装 LibreOffice） |
| `error` | 探测本身失败（配置错、权限问题） |

汇总状态：必检项全绿且其余为 `ok`/`disabled` → `ok`；有任何可选能力缺失 → `degraded`；必检项失败 → `unavailable`。

当前这台机器上 LibreOffice 未安装，因此报告是 `degraded` + `libreoffice: unavailable`。
这是**预期行为**：0.4 的 `render_document` 必须在这种情况明确暂停，而不是伪造渲染结果。

## 配置

复制 `.env.example` 为 `.env` 后按需修改；全部字段都有默认值，不填也能启动。

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `TSW_APP_ENV` | `local` | `local` / `test` / `ci` / `prod` |
| `TSW_API_HOST` / `TSW_API_PORT` | `127.0.0.1` / `8000` | 监听地址 |
| `TSW_DATABASE_URL` | `sqlite:///./var/dev.db` | 相对路径会锚定到仓库根 |
| `TSW_REDIS_URL` | 空 | 留空即不启用队列/缓存 |
| `TSW_LIBREOFFICE_PATH` | 空 | 留空自动探测 `soffice`；填了但不存在会启动前报错 |
| `TSW_MODEL_PROVIDER` | `mock` | `mock` 完全离线；`openai_compatible` 需要 base_url 与 model |
| `TSW_MODEL_BASE_URL` / `TSW_MODEL_NAME` | 空 | `provider=openai_compatible` 时必填 |
| `TSW_MODEL_API_KEY` | 空 | **可以缺**：应用照常启动，模型能力显示为 `unavailable` |
| `TSW_MODEL_TIMEOUT_S` | `30` | 外部调用超时（秒），超时按可重试处理 |
| `TSW_MODEL_MAX_ATTEMPTS` | `2` | 每个逻辑调用的最大尝试次数（含首次） |
| `TSW_MODEL_BACKOFF_S` | `0.2` | 重试退避基数，按尝试次数线性增长 |
| `TSW_ARTIFACT_ROOT` | `var/artifacts` | 原稿存储根；相对路径锚定仓库根 |
| `TSW_MAX_UPLOAD_MB` | `50` | 单文件上传上限 |
| `TSW_API_TOKEN` | 空 | 非 `local`/`test` 环境必填；用于校验 `Authorization: Bearer` |
| `TSW_CORS_ORIGINS` | `localhost:3000` / `127.0.0.1:3000` | 允许的前端来源列表（JSON 数组） |
| `TSW_MODEL_ALLOW_EXTERNAL` | `false` | 显式允许向外部模型发送内容的隐私闸门 |
| `TSW_AUTH_ENABLED` | `false` | 开启个人账号 JWT 认证与跨用户隔离（生产环境建议 `true`） |
| `TSW_WALLET_ENFORCE_BALANCE` | `false` | 模型调用前强制钱包余额预检，不足返回 402 `quota_exceeded` |
| `TSW_RATE_LIMIT_ENABLED` | `false`（`test` 默认关） | 开启限流桶，LLM/`draft/ai-assist` 命中 `"llm"` 桶返回 429 |
| `TSW_ARTIFACT_GC_ENABLED` | `false` | 开启过期产物自动清理，与僵尸作业回收协同回收磁盘 |

拼错的 `TSW_*` 变量不会被 pydantic-settings 拒绝，因此应用启动时会扫描并记一条 warning。

## 隐私边界

- 默认 `mock` provider，不发起任何网络调用；论文原文默认不出本机。
- 日志只写 `request_id`、状态码、耗时等元数据；密钥与敏感键名统一脱敏。
- 事件 payload 落库前同样过一遍脱敏。
- `.gitignore` 排除 `var/`（原稿、派生稿、渲染物、任务库）与 `.env`。
- 健康检查只回显 host/db 名，绝不回显口令。

## Docker

`docker-compose.yml` 提供 postgres 16 + redis 7 + api + web；完整鉴权部署命令见上方
「路径 B：Docker 鉴权部署」。核心要点：

```powershell
$env:TSW_API_TOKEN = "replace-with-a-long-random-token"
$env:NEXT_PUBLIC_TSW_API_TOKEN = $env:TSW_API_TOKEN
docker compose up --build -d
```

- 所有端口只绑定 `127.0.0.1`（5432/6379/8000/3000）；API 容器以非 root 用户 `appuser` 运行，Web 以 `node` 运行。
- API 制品目录 `/app/var/artifacts` 挂载命名卷 `artifacts`，容器重建后原稿/派生稿不丢失；`TSW_MAX_UPLOAD_MB` 可覆盖上传上限。
- API 容器固定 `TSW_APP_ENV=prod`，通过 `TSW_API_TOKEN` 校验 Bearer Token；Web 构建注入
  `NEXT_PUBLIC_TSW_API_BASE_URL`（默认 `http://127.0.0.1:8000`）与 `NEXT_PUBLIC_TSW_API_TOKEN`，
  修改 Token 后需重新构建 Web。未配置令牌时受保护接口统一返回 401。
- 本机没有可用的 Docker 守护进程，上述配置仅通过配置/静态测试校验，**未实际起过容器**；默认轻量镜像不含 LibreOffice，
  因此容器里的健康报告同样是 `libreoffice: unavailable`，并自动启用 DOCX 预览与 Word 修订对比稿交付。
  如需容器内解锁 PDF 渲染与页级视觉对比，改用全功能一键部署 `docker compose -f docker-compose.full.yml up -d --build`
  （`ARG INSTALL_LIBREOFFICE=true`，构建层固化安装 `libreoffice-writer` + `fonts-noto-cjk` + `fonts-liberation` 并刷新 `fc-cache`）。
  在没有 Docker 的机器上，`.ps1` 脚本 + SQLite + mock provider 是完全离线可用的路径。

## 已知限制

- **前端是单页工作台**：已支持任务历史、SSE 具名事件自动重连、规则包编辑/学校预设、润色建议与导出确认；
  仍没有多用户登录界面、项目空间、移动端精修与页面截图预览（需 LibreOffice）。
- **IR 存在 JSON 列里**：几百页论文的 IR 会明显膨胀 SQLite；文件型 IR 存储随对象存储适配器一起改。
- **DOCX 读不到文本框/域/浮动锚点**：python-docx 只覆盖主文档流；文本框里的**题注**已在
  `parser` 里单独登记，可用 `rewrite_textbox` 补丁改写；域、交叉引用与浮动锚点坐标仍然读不到。
- **`.doc` 需要本机 Word**：批量脚本用 Word COM 转换（`scripts/convert_legacy_doc.ps1`）；
  没有 Word 时整批报 `word_unavailable`，不会静默跳过；转换稿只用于派生修复，原目录只读。
- **自动编号的参考文献只报告**：列表没有 `[n]` 字面编号（Word 自动编号）时无法按编号重排，
  关系检查产出 `references_not_numbered`（P2）交人工处理；正文标记无法核实时报 `reference_marker_unverified`。
- **题注/引用不一致需要人决定**：正文引用了不存在的题注（`dangling_citation`）时，
  工具不会自己补题注或改引用，逐条列进批量报告的「人工项」（带 locator）。
- **图片像素里的题注改不了**：题注如果直接画在图片里（截图型），只能人工重做图片。
- **PDF 只做结构**：不识别表格结构、公式语义，扫描页只给警告不做 OCR（MinerU 适配器在后续接入）。
- **模型只在显式润色任务里被步骤流调用**：`content_review=true` 且用户批准发送范围后才会
  调用模型；默认任务与 KTD-005 一致，不产生任何模型调用。
- **应用建议会重建段落文本**：保留段落样式与第一个 run 的字符格式，删除同一段内其余 run；
  引用上标、局部加粗等行内样式不会被逐段保留。
- **单步 apply 没有计划门禁**：`suggestions/apply` 直接按"已接受"集合生成派生稿，
  适合脚本；需要可审计的 draft → confirm → apply 时用 `/suggestion-plans`。
- **步骤流范围仍是前 5 段**：`rewrite_scope` 默认只列前 5 个候选，可在确认时用 `edited`
  选子集；API 的 `/rewrite-candidates` 最多列 50 个并支持按章节/段落/估算页码过滤。
  页码来自纯 Python 估算，不是渲染结果。
- **步骤流里的模型故障停在复核节点**：不会把任务打成 failed，但也不会自动重试；
  需要人工再调用建议接口或恢复任务。
- **直接导出不创建确认单**：`POST /exports` 仍用 `acknowledged_risks` 布尔值；
  需要正式确认记录时走 `/export-requests`（会写 `ConfirmationRow` 与事件）。
- **导出截图依赖 LibreOffice**：`include_pdf=true` 会同时打包 PDF 与逐页 PNG；
  渲染能力缺失时整次导出返回 409，不会用占位图冒充页面。本机未安装 LibreOffice，
  截图路径只用假渲染器验证了打包逻辑，真实渲染仍需在装有 LibreOffice 的机器补跑。
- **没有费用计算**：未配置价格表时 `cost_usd` 为 `null`，不编造。
- **脱敏只到键名层**：日志/审计不写正文，但发送前对正文做 PII 掩码尚未实现。
- **规则覆盖面持续补齐**：已覆盖页面尺寸/页边距、正文、摘要、关键词、H1–H3、题注前缀与位置、
  公式题注、参考文献字体字号行距、页眉页脚/分节页码、表格单元格排版等；目录字段、表格三线表/表头重复、
  图表尺寸、参考文献条目类型标识仍需继续按学校规范细化。`panzhihua_thesis` 中部分标题/页面规则值来自规则包补全，
  仍需对照学校规范原文逐条复核。
- **正文规则只在正文区间生效**：找不到章节标题（没有 `1 绪论`/`第一章` 之类）时，正文规则会跳过，
  宁可不查也不误改封面；这类文档会只剩摘要/关键词/参考文献检查。
- **规则只从 DOCX 模板提取**：规范 PDF 的页码级证据提取（`extract_pdf_evidence`）还没做。
- **规则包可在工作台编辑**：单页工作台已支持应用学校预设、编辑草稿、版本比较与全部保存；
  更复杂的批量规则导入/导出仍通过 API 完成。
- **审计报告是 JSON Artifact**：`audit.json` 存在库里；`/audit-export` 已能一次导出全量记录，
  但 finding 的分页/筛选接口尚未做。
- **真实论文回归范围**：已验证 `docs/毕业论文测试数据/` 中 9 份 `.docx` 可全部解析并生成审计报告
  （结果写入 `var/eval/wave7_real_data.json`）；8 份旧版 `.doc` 与学校规范 `.doc` 需本机 Word COM/LibreOffice
  转换后才能在真实数据上验证；未做人工黄金标注，因此不宣称误报率/漏报率达到生产标准。
- **跨页是估算，不是渲染**：`table_cross_page` / `caption_cross_page` 来自
  `document_ir/layout.py` 的纯 Python 估算（标 `estimated` + `needs_review`）；
  精确分页仍需 LibreOffice 渲染，但该能力是可选的，不影响核心链路。
- **OCR 未内置**：扫描页只标 `needs_review`；需要 OCR 时接可选适配器，不把 OCR 引擎作为运行前提。
- **修复不在任务步骤流里**：审计完成后修复是独立动作，任务状态机不包含 patch 确认节点。
- **渲染没真正跑过**：本机未安装 LibreOffice，只验证了"明确不可用"的路径；页面截图需在装有 LibreOffice 的环境补跑。
- **任务同步执行**：`POST /run` 在请求内跑完当前流程，没有 Celery/RQ 队列。
- **单进程假设**：SQLite + 单写入者；事件 seq 由唯一约束兜底。

## 故障排查

| 现象 | 原因与处理 |
| --- | --- |
| `scripts/*.ps1` 报"字符串缺少终止符" | 脚本被存成了无 BOM 的 UTF-8。PowerShell 5.1 会按 GBK 解析中文。重新用 UTF-8 with BOM 保存（`tests/unit/test_scripts.py` 会拦住这种回退） |
| `alembic` 读取 `alembic.ini` 报 `UnicodeDecodeError: 'gbk'` | 该文件必须保持 ASCII-only，configparser 用系统区域编码读取 |
| 找不到 Python 3.12 | `bootstrap.ps1` 依次尝试 `uv` 管理的 3.12、`py -3.12`、`python`；也可 `-Python <exe>` 显式指定 |
| `Start-Process` 报"不是有效的 Win32 应用程序" | `pnpm` 在 Windows 解析到 `pnpm.ps1`，不能直接 Start-Process；脚本已改用 `scripts/common.ps1` 里的 `Start-PnpmProcess` |
| PowerShell 里看到中文乱码 | PS 5.1 按 ANSI 解码子进程输出；脚本已统一设成 UTF-8，手工调用请用 `scripts/common.ps1` 的 `Invoke-JsonApi`，或直接用 `/docs` |
| SQLite 路径里出现 `%E8%AE%BA...` | 已修：`resolved_database_url` 手工拼接路径，不做 URL 转义 |
| 打开 `http://127.0.0.1:3000` 报 `ERR_CONNECTION_REFUSED`（-102） | Web/API 没有启动。运行 `scripts/dev.ps1`，确认 3000 与 8000 都在监听；只启动 API 时页面能打开但会显示"API 未连接" |
| `pyright` 提示 `jsonschema` 无法解析源码 | 该依赖没有类型存根，只是 warning，不影响门禁 |

## 下一步（P1）

P0 的可信闭环（统一修复管线、修复后复核、删除守卫、规则覆盖率、人工项台账、
摘要/关键词/参考文献检查、正文区间隔离）已经落地。下一步按优先级：

1. **补齐剩余格式检查**：页码/页眉页脚/目录字段、表格三线表与表头重复、
   图表尺寸/超出版心、参考文献条目类型标识与标点；
2. **版本回退**：`active_artifact_id` + `EditRow.applied_artifact_id` 谱系，支持回到上一派生稿；
3. **批量工作台**：断点续跑、失败重跑、单篇详情、静态 HTML 报告；
4. **真实渲染**：目标机安装 LibreOffice，批量 `--render` 输出 PDF/PNG，做视觉抽查；
5. **评测语料**：扩充脱敏真实论文黄金标注，按规则统计通过/失败与修复误改抽检；
6. **可选 OCR / 异步队列**：扫描页 OCR 与长任务后台执行，不影响当前同步闭环。
