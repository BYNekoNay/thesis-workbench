# M2 统一 ChangeSet 架构 RFC

- 状态：Implemented (M2 Completed)
- 架构师评审结论：2026-12-27 按 §6 三项建议全部通过，按“确认单切换 + Expand/Backfill/Dual-write + 环境分层风控”实施 M2-B 后端；前端三步视图拆解已在 M2-C 落地（`page.tsx` → `WorkspaceProvider + WorkspaceShell`，主修复链路切换 `/changesets`）
- 范围：`apps/api/app/api/*` 写入路径、`apps/api/app/models/agent.py`、`apps/api/app/services/changesets.py`、`apps/web/app/page.tsx`
- 非目标：M2-A 内不删除/重写任何现有端点；本 RFC 只定义 M2-B 的收敛目标与迁移路径

## 1. 现状盘点

### 1.1 四条写入路径的数据流与表结构

当前所有“把修改写到副本”的能力分散在四条路径。它们共享同一套底座
`ArtifactRow`（`origin=derived`、`parent_artifact_id`、`storage_path`）与
`ConfirmationRow`（`kind/status/items/payload/consumed_at`），但各自的“计划”表与状态机互不认识。

| 路径 | 入口端点 | 生成/落库 | 审批与守卫 | 应用结果 |
|---|---|---|---|---|
| **PatchPlan（规则/排版修复）** | `POST /tasks/{id}/patch-plans`、`POST /patch-plans/{id}/confirm`、`POST /patch-plans/{id}/apply` | 读 `audit.json` → `build_layout_operations()` 生成 `operations/skipped` → `patch_plans`（`base_artifact_id/base_sha256/status/operations/skipped/result`） | `confirm` 只创建 `ConfirmationKind.patch_plan`（`step_id="patch"`，`payload.plan_id`）；`apply` 调 `require_approval(PATCH_PLAN_APPROVAL, match=plan_id)` 并消费确认单 | `apply_patch()` 写派生 DOCX → `ArtifactRow(kind="patched_docx", parent_artifact_id=base)` → `tasks.active_artifact_id` → `patch_plans.applied_artifact_id/result`；已应用重放直接返回 |
| **Suggestion / SuggestionPlan（润色）** | `POST /tasks/{id}/suggestions`、`POST /suggestions/{id}/decision`、`POST /tasks/{id}/suggestion-plans`、`POST /suggestion-plans/{id}/confirm`、`POST /suggestion-plans/{id}/apply`；另有 `POST /tasks/{id}/suggestions/apply` 快捷路径 | `suggestions`（`paragraph_node_id/locator/original/suggested/reason/risk/status/violations/diff`）；`suggestion_plans` 对已接受建议做快照：`suggestion_ids/operations/skipped/base_artifact_id/base_sha256/status` | 生成建议受 `rewrite_scope`（`EXTERNAL_SEND_APPROVAL`）约束；应用受 `suggestion_review`（`WRITE_COPY_APPROVAL`）约束；`suggestion-plans/{id}/confirm` 用 `require_approval_or_local`，`apply` 只检查 `plan.status != draft`；`/suggestions/apply` 用 `require_approval(..., consume=False)` | `apply_rewrite_operations()` 写派生 DOCX，更新 `suggestion_plans.applied_artifact_id` 或直接返回派生 Artifact；均改 `active_artifact_id` |
| **Edit（对话式修改）** | Agent 工具 `propose_edits`；`GET /tasks/{id}/edits`、`POST /edits/{id}/decision`、`POST /edits/apply`、`POST /edits/apply-pending`、`POST /edits/request-confirmation`、`POST /tasks/{id}/auto-apply` | `edits`（`paragraph_node_id/locator/operation(original→suggested)/reason/status/applied_artifact_id`，唯一约束 `task_id+locator+operation+suggested`） | 批量应用 `apply-pending` / 打开 `auto-apply` 在非 local/test 下要 `edit_batch`（`EDIT_BATCH_APPROVAL`）；单条 `apply` 与 `/fixes/*` 直接调 `apply_task_edits()`，**当前没有统一审批守卫** | `apply_accepted_edits()` 写派生 DOCX，`mark_edits_applied()` 回写每条 `applied_artifact_id`，再切 `active_artifact_id` |
| **StepHandler（步骤流）** | `POST /tasks` 创建后 `run` 推进；`POST /tasks/{id}/confirmations/{id}` 处理闸门；`POST /tasks/{id}/run` 续跑 | `steps`（`seq/name/kind/status/idempotency_key/output`）；`STEP_HANDLERS` 覆盖 `plan/inspect/rules/audit/relations/rewrite_scope/suggestions/summarize`；`StepOutcome` 落 `artifacts`（`plan.json/inspection.json/rules.json/audit.json` 等） | 步骤处理器返回 `ConfirmationDraft` → `runtime._advance()` 写 `confirmations` 并把 `tasks.status` 置为 `awaiting_confirmation`；`task_plan/inspection_review/rule_batch/audit_review/relations_review/rewrite_scope` 走步骤状态机，`runtime.resolve_confirmation()` 仅在 `awaiting_confirmation` 接受，拒绝会 `paused` | 步骤 Handler 主要产出只读/中间 Artifact 与确认节点；`rules` 确认后才允许 `audit`；不直接写论文副本，但决定后续所有路径的基线（`active_artifact_id`、`rule_pack_id`） |

补充旁路：`POST /tasks/{id}/fixes/{structure,numbering,typography,run}` 默认 `apply=true`，内部创建 `edits` 后直接调 `apply_task_edits()`（`analysis.py:127-136`），是 Edit 路径的“免确认快捷入口”，也是 M2-B 必须收编的第五个事实写入口。

### 1.2 表结构快照

| 表 | 关键列 | 状态取值（当前代码） |
|---|---|---|
| `patch_plans` | `id, task_id, status, base_artifact_id, base_sha256, operations(JSON), skipped(JSON), applied_artifact_id, result, confirmed_at, applied_at` | `draft / confirmed / applied` |
| `suggestion_plans` | `id, task_id, status, base_artifact_id, base_sha256, suggestion_ids(JSON), operations(JSON), skipped(JSON), applied_artifact_id, result, confirmed_at, applied_at` | `draft / confirmed / applied` |
| `suggestions` | `id, task_id, paragraph_node_id, locator, original, suggested, reason, risk, status, violations, diff, model_provider, model_name, decided_at` | `pending / needs_review / accepted / rejected` |
| `edits` | `id, task_id, paragraph_node_id, locator, operation, original, suggested, reason, status, applied_artifact_id, decided_at, applied_at` | `pending / accepted / rejected / applied` |
| `confirmations` | `id, task_id, step_id, kind, status, title, summary, items(JSON), payload(JSON), result(JSON), consumed_at` | `pending / approved / rejected / edited` |
| `tasks` | `id, status, current_step_id, rule_pack_id/version, active_artifact_id, content_review, auto_apply_edits` | 任务态 + 两个行为开关 |
| `artifacts` | `id, task_id, kind, name, sha256, storage_path, origin, role, parent_artifact_id, filename, media_type` | 原稿 `role=source` 只读；派生稿 `origin=derived`，由 `tasks.active_artifact_id` 指向当前版本 |

### 1.3 确认单冲突点对照表

| 确认类型 `ConfirmationKind` | 产生方 | 消费方 | 当前冲突/耦合点 |
|---|---|---|---|
| `task_plan` / `inspection_review` / `rule_batch` / `audit_review` / `relations_review` | `StepHandler`（`step_id` 为步骤 id） | `runtime.resolve_confirmation` 推进 `tasks.status` | 与业务授权单共用一张表；`rule_batch` 额外承载 `Decision.edited` 的规则修改提交（`runtime.py:243-260`） |
| `rewrite_scope` | 步骤 `rewrite_scope` 或 `POST /suggestions/request-rewrite-scope`（`step_id="suggestions"`） | 生成建议 / 发送模型前 `EXTERNAL_SEND_APPROVAL` | 同一 kind 两种来源：步骤流闸门 vs 独立授权单；M1 用 `step_id in {"suggestions","edits"} or status != awaiting_confirmation` 特判分流 |
| `suggestion_review` | 步骤 `suggestions` 或 `POST /suggestions/request-apply-approval`（`step_id="suggestions"`） | `apply` / `confirm_suggestion_plan` 的 `WRITE_COPY_APPROVAL` | `suggestion-plans/{id}/confirm` 要求先有**任意**已批准 `suggestion_review`，未绑定到具体 plan；`/suggestions/apply` 使用 `consume=False`，授权可被重复使用 |
| `patch_plan` | `POST /patch-plans/{id}/confirm`（`step_id="patch"`，`payload.plan_id`） | `patch-plans/{id}/apply`（按 `plan_id` 匹配并消费） | 已是“绑定到计划”的较优模型，但只有这一条路径做了 `payload.plan_id` 绑定与一次性消费 |
| `edit_batch` | `POST /edits/request-confirmation` / `POST /auto-apply` 前守卫（`step_id="edits"`） | `apply-pending` / `auto-apply` 的 `EDIT_BATCH_APPROVAL` | 只按 kind 取最新一张，不绑定具体 edit 集合；`edits/apply` 与 `/fixes/*` 没有守卫；`auto-apply` 还把“改开关 + 批量接受 + 应用”揉在一次请求里 |
| `export_review` | `POST /export-requests`（`payload.acknowledged_risks`） | `export-requests/{id}/resolve` 生成 ZIP；`POST /exports` 用 `EXPORT_APPROVAL` 再校验 | 导出前风险确认与确认单 payload 绑定良好，但 `POST /exports` 与 `export-requests` 两套出口并存 |
| `agent_external_call` | 对话 Agent 循环 | `runtime.resolve_confirmation` 消息恢复 | 与步骤流独立，只记录决定不推进任务状态；`confirmation.step_id` 语义不统一 |

核心结论：**“计划（操作集合）”与“授权（确认单）”在四条路径里有四套表、四种匹配粒度（按 plan_id / 任意最新 / 不绑定 / consume=False）**；`ConfirmationKind` 同时承担“任务状态机闸门”和“副作用授权票据”两种职责，导致 M1 不得不在 `runtime.resolve_confirmation` 增加辅助 kind 特判，且新写入入口很容易漏掉守卫。

## 2. 目标模型：统一 ChangeSet + ChangeItem

### 2.1 数据模型

保留 `Confirmations` 作为唯一“人的决定”事实表，但把“待应用的变更集合”从各业务表抽成统一聚合根：

```text
changesets
  id                 PK  cs_xxx
  task_id            FK  tasks.id (CASCADE, index)
  kind               layout | rewrite | edit | mixed
  title              str
  summary            str | null
  base_artifact_id   str                    -- 创建时冻结的基线派生稿/原稿
  base_sha256        str                    -- apply 前强校验，防基线漂移
  status             draft | pending_review | approved | rejected | applied | stale | superseded
  approval_id        str | null             -- 指向 confirmations.id（批准后回填）
  applied_artifact_id str | null            -- 应用产出的派生 Artifact
  result             JSON | null            -- changes/skipped/校验摘要
  source_refs        JSON                  -- {"audit_checksum":..., "patch_plan_id":..., "suggestion_plan_id":..., "edit_ids":[...]}
  created_at / updated_at / approved_at / applied_at

changeset_items
  id                 PK  ci_xxx
  changeset_id       FK  changesets.id (CASCADE, index)
  task_id            FK  tasks.id (CASCADE)
  locator            str                   -- docx:...
  node_id            str | null             -- paragraph/table node id
  operation          str                   -- replace_text | set_style | set_paragraph_format | delete_paragraph | set_borders | ...
  target             JSON                  -- 具体属性/样式路径
  before             JSON | null            -- 创建时快照，用于对比与过期检测
  after              JSON | null
  reason             str
  source             str                   -- audit_rule | layout_fix | suggestion | edit | manual
  source_ref         str                   -- finding_id / suggestion_id / edit_id / fingerprint
  severity           str | null             -- P0-P3，仅审计来源
  risk               str                   -- low | medium | high
  status             proposed | accepted | rejected | skipped | applied | conflict
  diff               JSON | null
  order_no           int
  created_at / decided_at

UNIQUE(changeset_id, source, source_ref, locator, operation)
```

约束与不变量：

1. **不可变快照**：`ChangeItem.before/after` 创建即冻结；用户编辑通过新增 `revision` 复制整张 ChangeSet（`superseded` 旧版）或仅修改 `status`，不原地改 `after`。
2. **基线绑定**：`apply` 前按 `base_artifact_id` 读取文件并校验 `sha256 == base_sha256`，不一致返回 `409 changeset_base_stale` 并置 `stale`；禁止“在别人的派生稿上套旧操作”。
3. **单一应用出口**：一次 `apply` 只产出一个派生 Document Artifact（`parent_artifact_id = base_artifact_id`），写 `tasks.active_artifact_id`、回填 `changesets.applied_artifact_id/result` 和已应用 item 的 `status/applied`；重复 `apply` 直接返回同一 Artifact（幂等，不重复消费授权）。
4. **选择性应用**：用户只勾选子集时，调用方先 `POST /changesets/{id}/items/decision` 或 `POST /changesets` 创建子集快照；`apply` 只执行 `status=accepted` 的 items，未勾选项保留 `proposed/skipped`。
5. **审批票据统一**：新增 `ConfirmationKind.changeset_review`，`payload={"changeset_id": ..., "base_sha256": ..., "item_count": ...}`；`require_approval` 按 `changeset_id` 精确匹配并一次性 `consume`（仅重放已应用 changeset 时跳过授权）。步骤流闸门继续使用原 kind，不混入 ChangeSet。
6. **兼容旧表**：`patch_plans / suggestion_plans / edits / suggestions` 在过渡期保留；由适配器把旧行投影为 ChangeSet/Item（见 2.3）。

### 2.2 状态流转图

```mermaid
stateDiagram-v2
    [*] --> draft: 创建草稿(从 audit/fix/suggestion/edit 选入 items)
    draft --> draft: 修改 item 勾选/编辑
    draft --> pending_review: POST /changesets/{id}/confirm\n创建 changeset_review 确认单
    draft --> superseded: 新建 revision / 用户放弃
    pending_review --> approved: 人批准(consume 绑定 changeset_id)
    pending_review --> rejected: 人拒绝
    pending_review --> superseded: 基线变化前撤回
    approved --> applying: POST /changesets/{id}/apply\n校验 base_sha256
    applying --> applied: 写派生 DOCX + 回填 item/applied_artifact_id
    applying --> stale: 基线 sha256 不一致\n409 changeset_base_stale
    approved --> stale: 其他路径切换了 active_artifact
    stale --> draft: 基于新基线重建 revision
    rejected --> [*]
    applied --> [*]
```

- `apply` 事务边界：校验授权 → 校验基线 → 生成新 DOCX → 写 `artifacts` → 更新 `changesets/items/tasks` → `events`，与现有 `confirmations/` 写入同事务提交（遵循 M1 的“业务写与幂等记录同事务”口径）。
- `verify` / `render` 作为 `applied` 之后的只读派生动作，直接挂到 `applied_artifact_id`，不再各自维护计划表。

### 2.3 兼容旧数据的迁移策略

采用 **Expand → Dual-write/Backfill → Adapter → Contract** 四步，任何一步都保留旧端点原响应结构：

1. **Expand（新增迁移 0019）**：只新增 `changesets`、`changeset_items` 两张表与索引，不动旧表；`ConfirmationKind` 增加 `changeset_review`（Python enum 值，无 DB enum 约束）。
2. **Backfill（一次性幂等脚本）**：
   - `patch_plans` → `changesets(kind="layout", id=cs_patch_<old_id>)`，operations 展开为 `changeset_items(source="layout_fix")`；状态映射 `draft→draft, confirmed→approved, applied→applied`，`applied_artifact_id/base_sha256` 原样保留。
   - `suggestion_plans` → `changesets(kind="rewrite", id=cs_suggplan_<old_id>)`，operations 展开为 `source="suggestion"`，关联 `source_ref=suggestion_id`（缺省用 locator 哈希）；状态同上。
   - `edits` → 按“同一批次/应用产物”聚合为 `changesets(kind="edit", id=cs_edit_<artifact_or_hash>)`；无应用记录的 pending/accepted 单条生成 `item.status=proposed/accepted` 的草稿 ChangeSet（或按用户首次批量操作时惰性聚合），`applied_artifact_id` 回填 `applied`。
   - 回填以旧表主键做 `UNIQUE(legacy_kind, legacy_id)` 映射（可放 `changesets.source_refs`），重复执行 `ON CONFLICT DO NOTHING`。
3. **Dual-write + Adapter（M2-B 第 1 个 PR）**：
   - 新代码只写 `changesets/items`；旧端点保留路径与响应 DTO，内部调统一 `ChangeSetService`，再由“旧表投影适配器”按需写/读旧表（过渡期旧表可继续落投影，读路径优先读 ChangeSet）。
   - 旧授权消费规则需要兼容：`patch_plan` 已绑定 plan_id 可直接映射 `changeset_id=cs_patch_<plan_id>`；`suggestion_review/edit_batch` 这类“未绑定”的历史授权仅对回填的 legacy ChangeSet 生效一次，新 ChangeSet 一律要求 `changeset_review` 并按 `changeset_id` 绑定。
4. **Contract（下一版本）**：前端全部切到 `/changesets`，旧写端点标 `Deprecated: true`；观察一个发布周期且审计导出/回放无旧表读取后，再停止旧表投影并删除旧表（单独迁移 0020）。

回滚策略：ChangeSet 表是增量数据，旧表与旧投影在过渡期保留；关闭 `CHANGESET_WRITE_ENABLED=false` 即可退回旧实现，不发生数据丢失。

## 3. API 收敛清单

> 口径说明：`packages/contracts/openapi.json`（M2-A 快照）当前为 **71 个 operations / 67 条 path**；任务单提到的 65 为上一轮统计，差额来自 M1 新增的 3 个票据端点与 2 个 suggestion 确认端点。下表按 71 个 operations 全量盘点，避免遗漏。

### 3.1 状态约定

- **保留**：路径与响应不变，继续作为长期 API。
- **Deprecated**：M2-B 起 OpenAPI 标 `deprecated: true` + 响应头 `Deprecation`/`Sunset`；路径保留并转发到 ChangeSet 服务，响应 DTO 不变，至少保留一个发布周期。
- **合并**：由新增 `/changesets` 系列端点承接；旧端点进入 Deprecated。
- **新增（M2-B）**：`POST /api/v1/tasks/{task_id}/changesets`、`GET /api/v1/changesets/{changeset_id}`、`PATCH /api/v1/changesets/{changeset_id}/items`（批量决策/勾选）、`POST /api/v1/changesets/{changeset_id}/confirm`、`POST /api/v1/changesets/{changeset_id}/apply`、`POST /api/v1/changesets/{changeset_id}/verify`、`POST /api/v1/changesets/{changeset_id}/render`。

### 3.2 保留（52 个 operations）

| 分组 | 端点 | 说明 |
|---|---|---|
| 任务与步骤 | `GET/POST /tasks`、`GET /tasks/{id}`、`POST /tasks/{id}/active-artifact`、`POST /tasks/{id}/pause`、`POST /tasks/{id}/run`、`GET /tasks/{id}/timeline`、`POST /tasks/{id}/confirmations/{id}` | 任务生命周期与统一确认单提交入口不变；`/confirmations/{id}` 同时承载 `changeset_review` |
| 上传/预览/下载 | `POST /tasks/{id}/artifacts`、`PATCH /tasks/{id}/artifacts/{id}`、`GET /artifacts/{id}/download`、`POST /artifacts/{id}/download-ticket`、`GET /tasks/{id}/artifacts/{id}/preview`、`GET /tasks/{id}/artifacts/{id}/images/{path}`、`POST /tasks/{id}/artifacts/{id}/images-ticket` | 原稿只读、短期票据模型不变 |
| 规则包 | `GET/PUT /tasks/{id}/rules`、`POST /tasks/{id}/rules/confirm`、`POST /tasks/{id}/rules/request-confirmation`、`POST /tasks/{id}/rules/school`、`GET /rule-packs/{id}/versions`、`GET /rule-packs/{id}/compare`、`GET /rule-packs/{id}/export`、`POST /rule-packs/import` | 规则确认是独立合规节点，不并入 ChangeSet |
| 审计与关系 | `GET /tasks/{id}/audit`、`GET /tasks/{id}/audit-export`、`POST /tasks/{id}/audit/run`、`POST /tasks/{id}/relations` | 纯读/纯审计，作为 ChangeSet 的 item 来源 |
| 建议与对话 | `GET/POST /tasks/{id}/suggestions`、`POST /suggestions/{id}/decision`、`GET /tasks/{id}/rewrite-candidates`、`POST /tasks/{id}/suggestions/request-rewrite-scope`、`GET/POST /tasks/{id}/messages`、`POST /tasks/{id}/messages/{id}/resume`、`POST /tasks/{id}/auto-apply`（仅保留开关语义，副作用迁往 ChangeSet） | “生成建议/出站授权/对话”保留；应用动作被 ChangeSet 接管 |
| 人工项与任务交互 | `GET /tasks/{id}/manual-items`、`POST /tasks/{id}/manual-items/{id}/decision`、`GET /tasks/{id}/events`、`POST /tasks/{id}/events-ticket` | 人工项台账与事件流保留 |
| 变更提案收件箱 | `GET /tasks/{id}/edits`、`POST /edits/{id}/decision` | 保留为“提案列表/单条接受拒绝”，仅取消其直接应用副作用 |
| 导出 | `GET /tasks/{id}/export-preview`、`POST /tasks/{id}/export-requests`、`POST /tasks/{id}/export-requests/{id}/resolve`、`POST /tasks/{id}/exports` | 保留 `export_review` 双入口（UI 流程 + 脚本入口）；M2-B 仅把导出内容来源改为 ChangeSet 审计日志 |
| 基础设施 | `GET /health`、`GET /health/live`、`GET /health/ready`、`GET /model/info`、`GET /tools` | 不变 |

### 3.3 Deprecated（19 个 operations，路径保留、内部改委托 ChangeSet）

| 原端点 | 收敛到 | 说明 |
|---|---|---|
| `POST /tasks/{id}/patch-plans` | `POST /tasks/{id}/changesets`（`kind=layout`） | 保留请求体 `rule_paths`，响应仍为 `PatchPlanOut` 投影 |
| `GET /patch-plans/{id}` | `GET /changesets/{id}` | 兼容读取旧 id：`cs_patch_<id>` 解析 |
| `POST /patch-plans/{id}/confirm` | `POST /changesets/{id}/confirm` | 内部创建 `changeset_review` 确认单，响应结构不变 |
| `POST /patch-plans/{id}/apply` | `POST /changesets/{id}/apply` | 统一 base_sha256 校验、幂等与授权消费 |
| `POST /patch-plans/{id}/verify` / `render` | `POST /changesets/{id}/verify` / `render` | 基于 `applied_artifact_id` 的派生操作 |
| `POST /tasks/{id}/suggestion-plans` | `POST /tasks/{id}/changesets`（`kind=rewrite`） | 从 accepted suggestions 生成 items |
| `GET /suggestion-plans/{id}` | `GET /changesets/{id}` | `cs_suggplan_<id>` 解析 |
| `POST /suggestion-plans/{id}/confirm` | `POST /changesets/{id}/confirm` | 统一审批绑定 changeset |
| `POST /suggestion-plans/{id}/apply` | `POST /changesets/{id}/apply` | 保留 `ApplySuggestionPlanOut` 投影 |
| `POST /tasks/{id}/suggestions/apply` | `POST /tasks/{id}/changesets` + `apply` | 接受一次创建+应用（等价旧快捷语义，但必须走 `changeset_review`） |
| `POST /tasks/{id}/suggestions/request-apply-approval` | `POST /changesets/{id}/confirm` | 旧响应仍返回 `ConfirmationOut` 投影 |
| `POST /tasks/{id}/edits/apply` | `POST /tasks/{id}/changesets`（`kind=edit`，只选 accepted edits）+ `apply` | 补齐当前缺失的 `edit_batch`/`changeset_review` 守卫 |
| `POST /tasks/{id}/edits/apply-pending` | 同上（items 选 pending→accepted） | 不再按 kind 取任意最新授权 |
| `POST /tasks/{id}/edits/request-confirmation` | `POST /changesets/{id}/confirm` | 确认单绑定具体 change set |
| `POST /tasks/{id}/fixes/structure` / `numbering` / `typography` / `run` | `POST /tasks/{id}/changesets`（`kind=layout`，`source=layout_fix`）+ 可选立即 `confirm/apply` | `apply=true` 在非 local/test 必须产生 `changeset_review`，修复当前免守卫旁路；`apply=false` 仍只返回提案 |

> 合并计数：上表 19 项旧写操作全部 Deprecated，其中 patch/suggestion/edit/fixes 的计划、确认、应用动作统一由 ChangeSet 端点承接；52 个保留 + 19 个 Deprecated = 71，全覆盖当前快照。

## 4. 前端 `page.tsx` 拆解方案

当前 `apps/web/app/page.tsx` 实测 **862 行**（M1 收尾后口径；任务单 788 行为 M1 前统计），含 28 个 `useState`、6 个 `useRef`、8 个 `useEffect`、约 20 个 `handle*` 函数与 3 个纯 selector。拆解目标：`page.tsx` 收敛到 **≤ 120 行**，只保留“三步工作台壳层 + 步骤导航”，业务状态进入 hooks/store，UI 按领域组件化。

### 4.1 目录与职责边界

```text
apps/web/lib/workspace/
  types.ts                 -- 后端 DTO 与前端 ViewModel 类型别名（从 workbench.ts 复用）
  selectors.ts             -- previewThesisOf / activeArtifactOf / latestEditedOf / previewTargetOf 等纯函数（可单测）
  workspaceStore.tsx       -- React Context + useReducer：task/detail/preview/audit/relations/rules/edits/suggestions/export 等服务器快照与当前步骤
apps/web/hooks/
  useTaskLoader.ts         -- loadTask/loadPreview/loadTaskAndPreview/refreshTasks/switchTask/resetTaskScopedState（含 loadTaskSeq/loadPreviewSeq 竞态保护）
  useTaskEvents.ts         -- watchTaskEvents 订阅、onAuthError、事件触发增量刷新、SSE 生命周期
  useChat.ts               -- messages/input/chatBusy/handleSend/handleResume
  useRules.ts              -- 规则包查询/编辑/确认/导入导出
  useAudit.ts              -- audit、relations、manualItems、runAudit、fixes 调用
  useProposals.ts          -- edits/suggestions 的生成、逐条 decision、ChangeSet 选择集合（items selected）
  useExport.ts             -- exportPreview/handleConfirmExport/handleRequestExport/resolvePending 中的 export_review 部分
  useLocatorHighlight.ts   -- scrollToLocator/highlightLocator/locatorMiss/highlightTimer
apps/web/components/workspace/
  WorkspaceShell.tsx       -- 顶栏 + 步骤导航 + 错误/提示条
  StepSelectRules.tsx      -- 第 1 步：选规范
  StepAuditFix.tsx         -- 第 2 步：体检勾选修复
  StepCompareExport.tsx    -- 第 3 步：对比导出
  ProposalInbox.tsx        -- 对话式修改/润色建议收件箱（右侧抽屉）
apps/web/app/page.tsx      -- 只做 Provider + WorkspaceShell 装配（~80-120 行）
```

- 已有 `PendingConfirmations`、`RulePackPanel`、`SuggestionPanel`、`TaskSidebar`、`DocumentPreview`、`ExportModal` 保留为领域组件，通过 props 接收 store 切片与 action，不再从 `page.tsx` 透传 20+ 回调。
- **状态分层**：服务器快照（`TaskDetail/Preview/Audit/Relations/Rules/Edits/Suggestions/ExportPreview`）放 `workspaceStore`；异步加载状态按 slice 放对应 hook；纯 UI 开关（弹窗、当前高亮、输入框）留组件局部 state。SSE 事件只做“按需失效重取”，不把事件 payload 当唯一数据源。
- **竞态与鉴权**：保留 M1 的 seq ref 防旧响应覆盖；下载/图片/SSE 统一走 `access.ts` 与票据流程，401/403 只触发一次全局鉴权错误提示，不静默重连。

### 4.2 三步主视图映射

| 步骤 | 主视图内容 | 复用现有组件/端点 | 后台数据 |
|---|---|---|---|
| **1. 选规范** | 上传模板/论文、选择学校规范或模板提取规则；展示规则摘要与未确认项；批准后进入下一步 | `RulePackPanel`、`PendingConfirmations`、`POST /tasks`、上传、`/rules/*` | `useRules` + `useTaskLoader` |
| **2. 体检勾选修复** | 审计概览（P0-P3 counts）、按严重度/规则筛选 findings、勾选要修的问题 → 生成 ChangeSet 草稿 → 查看逐项 before/after diff → 提交确认 → 应用并提示新版本；人工项与关系问题作为折叠面板 | `DocumentPreview` 标红/标绿，`SuggestionPanel`/`ProposalInbox`，`POST /audit/run`、`POST /changesets*`、`/manual-items`、`/relations` | `useAudit` + `useProposals` + `workspaceStore.currentChangesetId` |
| **3. 对比导出** | 当前派生稿 vs 基线稿切换/并排对比；展示本次 ChangeSet 变更摘要与未确认风险；打开导出预览、勾选风险确认、发起 `export_review` 并批准后下载 ZIP | `TaskSidebar`（版本切换）、`DocumentPreview`、`ExportModal`、`/export-preview`、`/export-requests*` | `useExport` + `selectors.activeArtifactOf` |

对话 Agent 与单条提案收件箱改为右侧抽屉（Tab：修改提案 / 润色建议 / 对话），不占主流程三步；任何会应用写副本的动作统一汇入第 2 步的 ChangeSet 选择集合。

### 4.3 迁移顺序与测试

1. 先抽 `selectors.ts` 与 `useLocatorHighlight/useTaskLoader`（纯搬运、不改行为，补纯函数单测）。
2. 再引入 `workspaceStore` + `useTaskEvents/useRules/useAudit/useExport/useProposals`，页面仍渲染现有组件，`page.tsx` 降为装配层。
3. 最后替换三块布局为三步视图；E2E/手工回归覆盖“上传→批准规则→审计勾选→ChangeSet 应用→导出确认→下载”主链路；现有 Vitest 17 项 + `tsc --noEmit` + `next build` 必须保持全绿。

## 5. M2-B 实施切分与验收口径

| 阶段 | 交付 | 验收 |
|---|---|---|
| B1 数据层 | 迁移 0019（`changesets/changeset_items` + 回填脚本），`ChangeSetService` 创建/勾选/确认/应用/校验/渲染 | 旧数据回填幂等；基线 sha256 不一致返回 409；重复 apply 返回同一 Artifact |
| B2 API 适配 | 新增 `/changesets` 7 个端点；19 个旧端点标 Deprecated 并委托 ChangeSet；OpenAPI 快照更新且 `export_openapi.py --check` 通过 | 旧端点响应结构不变，现有 683 后端测试全绿；新增 ChangeSet 状态机/授权绑定/回填测试 |
| B3 前端三步视图 | `workspace` store + 6 个 hooks + 3 个步骤视图，`page.tsx ≤ 120 行` | `pnpm test`、`tsc --noEmit`、`pnpm build` 全绿；三步主链路回归通过 |

## 6. 需要架构师拍板的决策点

1. **确认单 kind 是否一次性切换**：M2-B 新 ChangeSet 使用新 `changeset_review` 绑定 `changeset_id` 并强制一次性消费；旧的 `patch_plan/suggestion_review/edit_batch` 只对回填的 legacy ChangeSet 兼容。是否同意**不再为旧 kinds 增加新的未绑定授权**？（若要求旧确认单也能解锁新 ChangeSet，需要额外迁移映射，复杂度和越权面都会上升。）
2. **旧表/旧端点保留周期**：建议旧写端点 Deprecated 但保留一个发布周期，期间旧表继续落投影；一个周期后单独迁移删旧表。是否接受“过渡期双写投影”的成本，还是要求 M2-B 一次切换并直接冻结旧表（只读回放）？
3. **`/fixes/*` 与 `auto_apply_edits` 的默认语义**：`/fixes/*` 目前默认 `apply=true` 且绕过审批，`auto-apply` 会隐式接受并应用历史 pending edits。建议 M2-B 统一为“先生成 ChangeSet 草稿，非 local/test 必须批准 `changeset_review` 后 apply”，`auto-apply` 只保留自动接受新提案/预勾选的开关语义、不再直接写副本。是否确认这一收紧会影响现有脚本调用方并同步更新其调用方式？

## 7. 架构师拍板结论（M2-B 已按此实现）

1. **确认单切换**：新增 `ConfirmationKind.changeset_review`，强制 `payload.changeset_id` 精确绑定与一次性消费；`suggestion_review` / `edit_batch` 不再为新 ChangeSet 放行，仅兼容 `source_refs.backfilled=true` 的回填 legacy ChangeSet。
2. **过渡期策略**：采用 Expand → Backfill → Dual-write/Adapter。M2-B 不删除旧表与旧端点；19 个旧写端点路径与响应 DTO 100% 保持，OpenAPI 标 `deprecated=True` 并在响应头附 `Deprecation: true`，内部统一委托 `ChangeSetService` 并同步投影 `patch_plans` / `suggestion_plans` / `edits`。
3. **环境分层风控**：`/fixes/*` 与 `auto-apply` 在非 `local/test` 环境必须走 `changeset_review` 审批（阻断返回 409 `changeset_review_required` 并落库 pending ChangeSet + 确认单）；`local/test` 允许经 `ChangeSetService` 直通应用，但必须完整写入 `changesets` + `changeset_items` 审计记录。

并发与事务铁律：`ChangeSetService.apply()` 在单事务内校验 `base_sha256`、`status`、消费授权并更新 `tasks.active_artifact_id`；基线漂移返回 409 `changeset_base_stale` 并将 ChangeSet 置 `stale`；重复 `apply` 幂等返回同一 `applied_artifact_id`。