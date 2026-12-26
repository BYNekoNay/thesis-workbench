# Open Issue 治理追踪矩阵

本表对应 GitHub 仓库 `BYNekoNay/thesis-workbench` 的 68 个 Open Issue，按已批准计划划分为 Wave 0–7。每个条目在对应 Wave 的回归测试中补充验收用例，并在 Wave 7 逐项关闭。

## Wave 0：基线与护栏

- CI：`.github/workflows/ci.yml` 覆盖后端 `pytest`、`ruff format --check`、`ruff check`、`pyright` 与前端 `typecheck` / `lint` / `test` / `build`。
- 只读数据：`docs/毕业论文测试数据/` 不移动、不覆盖、不删除、不暂存、不提交；真实论文回归输出写入 `var/eval/`。
- 本文件作为 68 个 issue 的追踪入口。

## Wave 1：安全与持久化底座

涉及 issue：`#5 #11 #13 #28 #32 #34 #37 #56 #58 #60`  
主要文件：`apps/api/app/persistence/db.py`、`store.py`、`artifacts.py`、`models/agent.py`、`storage/local.py`、`core/logging.py`、`main.py`、`migrations/versions/0015_auto_apply_edits.py`、`0018_wave1_hardening.py`  
验收测试：`tests/integration/test_wave1_hardening.py`、`tests/integration/test_rule_pack_io.py`、`tests/integration/test_exports.py`、`tests/integration/test_cors.py`

## Wave 2：文档引擎原子操作与保真

涉及 issue：`#1 #2 #30 #42 #50 #54`（`#54` 的对话空白消息/seq 并发子项归 Wave 4）  
主要文件：`packages/rule_engine/rewrite.py`、`packages/docx_engine/patches.py`、`parser.py`、`packages/document_ir/guards.py`  
验收测试：`tests/unit/test_rewrite.py`、`tests/unit/test_docx_patches.py`

## Wave 3：版本、IR、编辑提案与修复管线统一

涉及 issue：`#3 #14 #16 #17 #43 #47 #48 #49`  
主要文件：`apps/api/app/agent/{agent_tools,rewrite_apply,edit_apply,fix_pipeline}.py`、`apps/api/app/api/{artifacts,patches,suggestions,suggestion_plans,conversations}.py`  
验收测试：`tests/integration/test_suggestions.py`、`tests/integration/test_patches.py`、`tests/integration/test_edits.py`

## Wave 4：对话、确认、导出、审计、模型网关与批处理事务链

涉及 issue：`#7 #10 #24 #33 #35 #40 #44 #45 #46 #52 #55 #59`、`#26` 的 Agent 多写工具子项、`#54` 的对话子项  
主要文件：`apps/api/app/api/{conversations,tasks,exports,audit_export}.py`、`apps/api/app/agent/{orchestrator,runtime}.py`、`apps/api/app/agent/step_handlers/{rules,rewrite}.py`、`apps/api/app/tools/registry.py`、`packages/model_gateway/{gateway,providers/openai_compatible}.py`、`apps/api/app/persistence/{store,issues}.py`、`apps/api/app/capabilities.py`、`core/config.py`、`wiring.py`  
验收测试：`tests/integration/test_wave4_hardening.py`、`tests/integration/test_content_review_flow.py`、`tests/integration/test_conversations.py`、`tests/integration/test_exports.py`、`tests/integration/test_audit_export.py`、`tests/integration/test_catalog_and_gateway.py`

## Wave 5：解析、规则、关系与论文规范全覆盖

涉及 issue：`#8 #9 #19 #20 #21 #25 #26 #29 #31 #38 #39 #53 #57 #61 #62 #63 #64 #65 #66 #67 #68`  
主要文件：`packages/docx_engine/{parser,patches,preview}.py`、`packages/document_ir/{models,structure,references,relations,guards,layout}.py`、`packages/rule_engine/{audit,rewrite,coverage,sections,template,presets}.py`、`packages/rule_engine/data/*.json`、`packages/pdf_engine/parser.py`、`packages/render_engine/__init__.py`、`apps/api/app/persistence/model_calls.py`、`apps/api/app/agent/layout_plan.py`、`apps/api/app/api/analysis.py`  
验收测试：`tests/unit/test_wave5_hardening.py`、`tests/integration/test_wave5_hardening_api.py`、`tests/unit/test_section_meta.py` 及各模块既有单测；真实论文只读回归输出 `var/eval/wave7_real_data.json`

## Wave 6：前端、批处理与部署

涉及 issue：`#4 #6 #12 #15 #18 #22 #23 #27 #36 #41 #51`、`#21` 的 PDF 上传 UI 子项、`#5` 的前端鉴权请求头集成  
主要文件：`apps/web/app/page.tsx`、`apps/web/lib/{workbench,types,taskEvents}.ts`、`apps/web/components/{chat,preview,task,common}/*.tsx`、`apps/web/tests/*`、`apps/api/app/batch/runner.py`、`scripts/*.ps1`、`docker-compose.yml`、`apps/api/Dockerfile`、`apps/web/Dockerfile`、`.github/workflows/ci.yml`  
验收测试：`apps/web/tests/*`、`tests/unit/test_wave6_ops.py`、`tests/integration/test_batch_runner.py`

## Wave 7：全量回归、文档与发布收口

- 全量门禁：`pytest -q`（661 passed）、`ruff check .`、`ruff format --check .`、`pyright`（0 errors）、前端 `pnpm typecheck` / `pnpm lint` / `pnpm test`（12 passed）/ `pnpm build`。
- 只读真实论文回归：读取 `docs/毕业论文测试数据/`，9 份 `.docx` 全部解析与审计成功，输出写入 `var/eval/wave7_real_data.json`；8 份 `.doc` 与 1 份学校规范 `.doc` 因本机缺少 LibreOffice/Word COM 未转换（源文件保持只读）。
- 更新 README / 部署说明 / 本追踪表，提交并推送 GitHub，逐项关闭 68 个 Open Issue。

## 逐项状态

| Wave | Issue 列表 | 状态 |
| --- | --- | --- |
| Wave 0 | 基线与护栏 | 已完成 |
| Wave 1 | `#5 #11 #13 #28 #32 #34 #37 #56 #58 #60` | 已完成代码与专项测试 |
| Wave 2 | `#1 #2 #30 #42 #50 #54` | 已完成代码与专项测试 |
| Wave 3 | `#3 #14 #16 #17 #43 #47 #48 #49` | 已完成代码与专项测试 |
| Wave 4 | `#7 #10 #24 #33 #35 #40 #44 #45 #46 #52 #55 #59` + `#26/#54` 子项 | 已完成代码与 `test_wave4_hardening.py` |
| Wave 5 | `#8 #9 #19 #20 #21 #25 #26 #29 #31 #38 #39 #53 #57 #61 #62 #63 #64 #65 #66 #67 #68` | 已完成代码与 Wave5 专项测试，全量回归通过 |
| Wave 6 | `#4 #6 #12 #15 #18 #22 #23 #27 #36 #41 #51` + `#21/#5` 子项 | 已完成代码、前端测试与运维测试 |
| Wave 7 | 全量回归、文档、提交推送与 Issue 关闭 | 已执行全量门禁与只读回归，待提交推送与逐项关闭 Issue |