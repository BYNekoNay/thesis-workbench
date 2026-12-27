# 更新日志（CHANGELOG）

本项目遵循「可审计、可复核、只改副本」的原则，下面按里程碑记录从初始版本到 v1.0.0 的演进。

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