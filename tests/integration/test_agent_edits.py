"""对话式修改闭环：AI 提提案 → 预览标红 → 逐条接受 → 应用副本 → 标绿。

验证的关键边界：提案本身不改文件；只有应用后才产生派生 DOCX，原稿 sha256 不变。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from model_gateway import MockProvider, ModelGateway
from model_gateway.types import ToolCall
from tests.fixtures.docx_files import build_bad_thesis

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _state(client: TestClient) -> Any:
    return cast(FastAPI, client.app).state


def _script(client: TestClient, script: list[list[ToolCall]]) -> None:
    _state(client).model_gateway = ModelGateway(
        MockProvider(tool_call_script=script),
        allow_external=False,
        recorder=_state(client).model_gateway.recorder,
    )


def _setup(client: TestClient, tmp_path: Path) -> tuple[str, dict[str, Any], str]:
    task_id = client.post("/api/v1/tasks", json={"goal": "修改闭环"}).json()["task"]["id"]
    path = build_bad_thesis(tmp_path / "thesis.docx")
    with path.open("rb") as handle:
        uploaded = client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
        )
    assert uploaded.status_code == 201, uploaded.text
    artifact = uploaded.json()

    preview = client.get(f"/api/v1/tasks/{task_id}/artifacts/{artifact['id']}/preview").json()
    locator = next(
        block["locator"]
        for block in preview["blocks"]
        if block["kind"] == "paragraph" and block.get("text")
    )
    return task_id, artifact, locator


def _enable_auto_apply(client: TestClient, task_id: str) -> None:
    response = client.post(f"/api/v1/tasks/{task_id}/auto-apply", json={"enabled": True})
    assert response.status_code == 200, response.text


def _edit_changeset(client: TestClient, task_id: str) -> str:
    """M4-A：批量应用修改提案统一经 kind=edit 的 ChangeSet。"""
    created = client.post(f"/api/v1/tasks/{task_id}/changesets", json={"kind": "edit"})
    assert created.status_code == 201, created.text
    return created.json()["id"]


def _approve_and_resume(client: TestClient, task_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """编辑类写工具会先停在授权卡；批准后恢复同一轮并返回新消息。"""
    assert body["stopped_reason"] == "needs_confirmation", body
    confirmation_id = body["pending_confirmation_id"]
    assert confirmation_id, body
    approved = client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{confirmation_id}",
        json={"decision": "approved"},
    )
    assert approved.status_code == 200, approved.text
    resumed = client.post(
        f"/api/v1/tasks/{task_id}/messages/{body['reply']['id']}/resume",
        json={"confirmation_id": confirmation_id},
    )
    assert resumed.status_code == 200, resumed.text
    return resumed.json()


def _send_and_authorize(client: TestClient, task_id: str, content: str) -> dict[str, Any]:
    body = client.post(f"/api/v1/tasks/{task_id}/messages", json={"content": content}).json()
    return _approve_and_resume(client, task_id, body)


def test_agent_can_propose_then_apply_edits_to_copy(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id, artifact, locator = _setup(agent_client, tmp_path)
    agent_client.post(f"/api/v1/tasks/{task_id}/auto-apply", json={"enabled": False})
    original_sha = artifact["sha256"]

    new_text = "本文研究论文格式规范的自动化检查方法（已按建议修改）。"
    _script(
        agent_client,
        [
            [
                ToolCall(
                    id="c1",
                    name="propose_edits",
                    arguments={
                        "edits": [
                            {
                                "locator": locator,
                                "new_text": new_text,
                                "reason": "统一表述并去掉冗余",
                            }
                        ]
                    },
                )
            ]
        ],
    )
    body = agent_client.post(
        f"/api/v1/tasks/{task_id}/messages", json={"content": "帮我改这一句"}
    ).json()

    # propose_edits 是写类工具：批准前不落 edits、不写任何文件。
    assert body["stopped_reason"] == "needs_confirmation", body
    assert body["pending_tool"] == "propose_edits"
    assert body["pending_confirmation_id"]
    assert agent_client.get(f"/api/v1/tasks/{task_id}/edits").json()["counts"]["pending"] == 0
    confirmation = next(
        item
        for item in agent_client.get(f"/api/v1/tasks/{task_id}").json()["confirmations"]
        if item["id"] == body["pending_confirmation_id"]
    )
    details = " ".join(str(item.get("detail", "")) for item in confirmation["items"])
    assert new_text in details
    assert "未开启自动应用" in details

    resumed = _approve_and_resume(agent_client, task_id, body)
    trace = resumed["reply"]["tool_traces"][0]
    assert trace["name"] == "propose_edits"
    assert trace["status"] == "ok", trace

    listed = agent_client.get(f"/api/v1/tasks/{task_id}/edits").json()
    assert listed["counts"]["pending"] == 1
    edit = listed["edits"][0]
    assert edit["locator"] == locator
    assert edit["original"] != new_text

    # 提案阶段不改原稿，也不产生派生 Artifact。
    artifacts = agent_client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"]
    assert not [item for item in artifacts if item["kind"] == "edited_docx"]

    decided = agent_client.post(
        f"/api/v1/edits/{edit['id']}/decision", json={"decision": "accepted"}
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["status"] == "accepted"

    changeset_id = _edit_changeset(agent_client, task_id)
    applied = agent_client.post(f"/api/v1/changesets/{changeset_id}/apply")
    assert applied.status_code == 200, applied.text
    result = applied.json()
    assert result["artifact"]["kind"] == "edited_docx"
    assert result["artifact"]["origin"] == "derived"
    assert result["applied_edit_ids"] == [edit["id"]]

    # 逐条状态变成 applied；原稿哈希与上传时一致。
    listed = agent_client.get(f"/api/v1/tasks/{task_id}/edits").json()
    assert listed["counts"]["applied"] == 1
    source = next(
        item
        for item in agent_client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"]
        if item["id"] == artifact["id"]
    )
    assert source["sha256"] == original_sha

    # 派生副本里那段文字确实改成了新值。
    derived = agent_client.get(
        f"/api/v1/tasks/{task_id}/artifacts/{result['artifact']['id']}/preview"
    ).json()
    changed = next(block for block in derived["blocks"] if block.get("locator") == locator)
    assert changed["text"] == new_text


def test_apply_is_idempotent(agent_client: TestClient, tmp_path: Path) -> None:
    task_id, _artifact, locator = _setup(agent_client, tmp_path)
    agent_client.post(f"/api/v1/tasks/{task_id}/auto-apply", json={"enabled": False})
    _script(
        agent_client,
        [
            [
                ToolCall(
                    id="c1",
                    name="propose_edits",
                    arguments={
                        "edits": [
                            {
                                "locator": locator,
                                "new_text": "改写后的句子。",
                                "reason": "测试",
                            }
                        ]
                    },
                )
            ]
        ],
    )
    _send_and_authorize(agent_client, task_id, "改一下")
    edit = agent_client.get(f"/api/v1/tasks/{task_id}/edits").json()["edits"][0]
    agent_client.post(f"/api/v1/edits/{edit['id']}/decision", json={"decision": "accepted"})

    changeset_id = _edit_changeset(agent_client, task_id)
    first = agent_client.post(f"/api/v1/changesets/{changeset_id}/apply").json()
    second = agent_client.post(f"/api/v1/changesets/{changeset_id}/apply")
    assert second.status_code == 200, second.text
    assert second.json()["artifact"]["id"] == first["artifact"]["id"]
    assert second.json()["reused"] is True


def test_fix_structure_issues_repairs_spacing_and_empty_headings(
    agent_client: TestClient, tmp_path: Path
) -> None:
    """一次调用覆盖全部确定性标题问题：补空格 + 删空标题，并自动写入副本。"""
    from docx import Document

    source = tmp_path / "format-issues.docx"
    document = Document()
    document.add_heading("第一章 绪论", level=1)
    document.add_paragraph("正文第一段。")
    document.add_heading("1.1研究背景", level=2)
    document.add_heading("", level=1)
    document.save(str(source))

    task_id = agent_client.post("/api/v1/tasks", json={"goal": "全部修好"}).json()["task"]["id"]
    _enable_auto_apply(agent_client, task_id)
    with source.open("rb") as handle:
        uploaded = agent_client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (source.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
        )
    assert uploaded.status_code == 201, uploaded.text
    artifact = uploaded.json()

    _script(
        agent_client,
        [[ToolCall(id="c1", name="fix_structure_issues", arguments={})]],
    )
    body = _send_and_authorize(agent_client, task_id, "把格式问题全部改掉")
    assert body["reply"]["tool_traces"][0]["status"] == "ok", body
    assert "已自动应用" in body["reply"]["content"]

    listed = agent_client.get(f"/api/v1/tasks/{task_id}/edits").json()
    assert listed["counts"]["applied"] == 2
    assert listed["counts"]["pending"] == 0

    artifacts = agent_client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"]
    edited = [item for item in artifacts if item["kind"] == "edited_docx"][-1]
    derived = agent_client.get(f"/api/v1/tasks/{task_id}/artifacts/{edited['id']}/preview").json()
    texts = [block.get("text") for block in derived["blocks"]]
    assert "1.1 研究背景" in texts
    assert not [
        block for block in derived["blocks"] if block["kind"] == "heading" and not block.get("text")
    ]
    source_artifact = next(item for item in artifacts if item["id"] == artifact["id"])
    assert source_artifact["sha256"] == artifact["sha256"]


def test_fix_structure_issues_promotes_pseudo_headings(
    agent_client: TestClient, tmp_path: Path
) -> None:
    """像标题但用了正文样式的编号段落（2.31 Eclipse）要补编号并套标题样式。"""
    from docx import Document

    source = tmp_path / "pseudo-heading.docx"
    document = Document()
    document.add_heading("第二章 相关技术", level=1)
    document.add_heading("2.3 开发工具及环境", level=2)
    document.add_paragraph("2.31 Eclipse")
    document.add_paragraph("2.3.2 Tomcat服务器")
    document.save(str(source))

    task_id = agent_client.post("/api/v1/tasks", json={"goal": "提升标题"}).json()["task"]["id"]
    _enable_auto_apply(agent_client, task_id)
    with source.open("rb") as handle:
        agent_client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (source.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
        )

    _script(agent_client, [[ToolCall(id="c1", name="fix_structure_issues", arguments={})]])
    body = _send_and_authorize(agent_client, task_id, "把格式问题全部改掉")
    assert body["reply"]["tool_traces"][0]["status"] == "ok", body

    listed = agent_client.get(f"/api/v1/tasks/{task_id}/edits").json()
    operations = {(item["locator"], item["operation"]) for item in listed["edits"]}
    assert any(op == "set_style" for _locator, op in operations)
    assert all(item["status"] == "applied" for item in listed["edits"])

    artifacts = agent_client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"]
    edited = [item for item in artifacts if item["kind"] == "edited_docx"][-1]
    derived = agent_client.get(f"/api/v1/tasks/{task_id}/artifacts/{edited['id']}/preview").json()
    promoted = [
        block
        for block in derived["blocks"]
        if block["kind"] == "heading"
        and block.get("text") in {"2.3.1 Eclipse", "2.3.2 Tomcat服务器"}
    ]
    assert len(promoted) == 2, promoted
    assert all(block.get("level") == 3 for block in promoted)


def test_fix_numbering_issues_renumbers_duplicate_figures(
    agent_client: TestClient, tmp_path: Path
) -> None:
    """重复的图编号按出现顺序重排；歧义正文引用不自动改，留给用户确认。"""
    from docx import Document

    source = tmp_path / "numbering.docx"
    document = Document()
    document.add_heading("第五章 系统实现", level=1)
    document.add_paragraph("图5.2 登录界面")
    document.add_paragraph("图5.2 选择菜品")
    document.add_paragraph("图5.4 生成订单")
    document.add_paragraph("如图5.2所示，界面如下。")
    document.save(str(source))

    task_id = agent_client.post("/api/v1/tasks", json={"goal": "修复编号"}).json()["task"]["id"]
    _enable_auto_apply(agent_client, task_id)
    with source.open("rb") as handle:
        agent_client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (source.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
        )

    _script(agent_client, [[ToolCall(id="c1", name="fix_numbering_issues", arguments={})]])
    body = _send_and_authorize(agent_client, task_id, "把图表编号顺序修好")
    trace = body["reply"]["tool_traces"][0]
    assert trace["name"] == "fix_numbering_issues" and trace["status"] == "ok", trace

    listed = agent_client.get(f"/api/v1/tasks/{task_id}/edits").json()
    assert listed["counts"]["applied"] == 2, listed

    artifacts = agent_client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"]
    edited = [item for item in artifacts if item["kind"] == "edited_docx"][-1]
    derived = agent_client.get(f"/api/v1/tasks/{task_id}/artifacts/{edited['id']}/preview").json()
    texts = [block.get("text") for block in derived["blocks"]]
    assert "图5.1 登录界面" in texts
    assert "图5.2 选择菜品" in texts
    assert "图5.3 生成订单" in texts
    # 旧编号 5-2 对应多个题注，正文引用无法唯一映射，必须保持原样。
    assert "如图5.2所示，界面如下。" in texts


def test_fix_numbering_issues_renumbers_references(
    agent_client: TestClient, tmp_path: Path
) -> None:
    """正文先引用 [4]：该条目排到 [1]，条目编号连续、正文标记同步。"""
    from docx import Document

    source = tmp_path / "refs.docx"
    document = Document()
    document.add_heading("参考文献", level=1)
    document.add_paragraph("[1] 张三. 论文格式研究. 2024.")
    document.add_paragraph("[2] 李四. 排版规范. 2023.")
    document.add_paragraph("[4] 王五. 引用规范. 2022.")
    document.add_paragraph("前人研究[4]给出了相关结论。")
    document.save(str(source))

    task_id = agent_client.post("/api/v1/tasks", json={"goal": "参考文献顺序"}).json()["task"]["id"]
    _enable_auto_apply(agent_client, task_id)
    with source.open("rb") as handle:
        agent_client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (source.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
        )

    _script(agent_client, [[ToolCall(id="c1", name="fix_numbering_issues", arguments={})]])
    _send_and_authorize(agent_client, task_id, "把参考文献顺序修好")

    artifacts = agent_client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"]
    edited = [item for item in artifacts if item["kind"] == "edited_docx"][-1]
    derived = agent_client.get(f"/api/v1/tasks/{task_id}/artifacts/{edited['id']}/preview").json()
    texts = [block.get("text") for block in derived["blocks"]]
    assert "[1] 王五. 引用规范. 2022." in texts
    assert "前人研究[1]给出了相关结论。" in texts
    assert "[4] 王五. 引用规范. 2022." not in texts


def _applied_count(client: TestClient, task_id: str) -> int:
    return client.get(f"/api/v1/tasks/{task_id}/edits").json()["counts"]["applied"]


def test_fix_structure_issues_renumbers_heading_sequence(
    agent_client: TestClient, tmp_path: Path
) -> None:
    """章内标题编号重复/跳号要按出现顺序重排；该章第一个节标题保持原样。"""
    from docx import Document

    source = tmp_path / "heading-sequence.docx"
    document = Document()
    document.add_heading("第2章 相关技术", level=1)
    document.add_heading("2.1 开发环境", level=2)
    document.add_heading("2.1 开发工具", level=2)
    document.add_heading("2.4 数据库", level=2)
    document.add_heading("第3章 系统设计", level=1)
    document.add_heading("3.2 需求分析", level=2)
    document.save(str(source))

    task_id = agent_client.post("/api/v1/tasks", json={"goal": "修标题编号"}).json()["task"]["id"]
    _enable_auto_apply(agent_client, task_id)
    with source.open("rb") as handle:
        agent_client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (source.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
        )

    _script(agent_client, [[ToolCall(id="c1", name="fix_structure_issues", arguments={})]])
    body = _send_and_authorize(agent_client, task_id, "把标题编号顺序改对")
    trace = body["reply"]["tool_traces"][0]
    assert trace["name"] == "fix_structure_issues" and trace["status"] == "ok", trace

    artifacts = agent_client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"]
    edited = [item for item in artifacts if item["kind"] == "edited_docx"][-1]
    derived = agent_client.get(f"/api/v1/tasks/{task_id}/artifacts/{edited['id']}/preview").json()
    texts = [block.get("text") for block in derived["blocks"]]
    assert "2.2 开发工具" in texts
    assert "2.3 数据库" in texts
    # 该章第一个节标题是 3.2（不是 3.1）：可能是论文节选，不能擅自改成 3.1。
    assert "3.2 需求分析" in texts
    assert _applied_count(agent_client, task_id) == 2


def test_fix_numbering_issues_sorts_references_by_first_citation(
    agent_client: TestClient, tmp_path: Path
) -> None:
    """正文先引用 [3] 再引用 [1]：条目按引用顺序前移为 [1][2][3]，标记同步。"""
    from docx import Document

    source = tmp_path / "refs-order.docx"
    document = Document()
    document.add_paragraph("已有研究[3]提出方法，[1]给出对比。")
    document.add_heading("参考文献", level=1)
    document.add_paragraph("[1] 张三. 论文格式研究. 2024.")
    document.add_paragraph("[2] 李四. 排版规范. 2023.")
    document.add_paragraph("[3] 王五. 引用规范. 2022.")
    document.save(str(source))

    task_id = agent_client.post("/api/v1/tasks", json={"goal": "参考文献按引用顺序"}).json()[
        "task"
    ]["id"]
    _enable_auto_apply(agent_client, task_id)
    with source.open("rb") as handle:
        agent_client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (source.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
        )

    _script(agent_client, [[ToolCall(id="c1", name="fix_numbering_issues", arguments={})]])
    _send_and_authorize(agent_client, task_id, "参考文献按引用顺序排好")

    artifacts = agent_client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"]
    edited = [item for item in artifacts if item["kind"] == "edited_docx"][-1]
    derived = agent_client.get(f"/api/v1/tasks/{task_id}/artifacts/{edited['id']}/preview").json()
    texts = [block.get("text") for block in derived["blocks"]]
    assert "[1] 王五. 引用规范. 2022." in texts
    assert "[2] 张三. 论文格式研究. 2024." in texts
    assert "[3] 李四. 排版规范. 2023." in texts
    assert "已有研究[1]提出方法，[2]给出对比。" in texts


def test_fix_numbering_issues_renumbers_equations(agent_client: TestClient, tmp_path: Path) -> None:
    """公式题注按章重排（式 2-2、2-3 → 2-1、2-2），正文公式引用同步。"""
    from docx import Document

    source = tmp_path / "equations.docx"
    document = Document()
    document.add_heading("第2章 系统设计", level=1)
    document.add_paragraph("式（2-2）质能方程")
    document.add_paragraph("式（2-3）欧拉公式")
    document.add_paragraph("由式（2-2）可得关系。")
    document.save(str(source))

    task_id = agent_client.post("/api/v1/tasks", json={"goal": "公式编号"}).json()["task"]["id"]
    _enable_auto_apply(agent_client, task_id)
    with source.open("rb") as handle:
        agent_client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (source.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
        )

    _script(agent_client, [[ToolCall(id="c1", name="fix_numbering_issues", arguments={})]])
    _send_and_authorize(agent_client, task_id, "把公式编号修好")

    artifacts = agent_client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"]
    edited = [item for item in artifacts if item["kind"] == "edited_docx"][-1]
    derived = agent_client.get(f"/api/v1/tasks/{task_id}/artifacts/{edited['id']}/preview").json()
    texts = [block.get("text") for block in derived["blocks"]]
    assert "式（2-1）质能方程" in texts
    assert "式（2-2）欧拉公式" in texts
    assert "由式（2-1）可得关系。" in texts
    assert "式（2-2）质能方程" not in texts


def test_fix_numbering_issues_repairs_caption_chapter_and_citations(
    agent_client: TestClient, tmp_path: Path
) -> None:
    """第 3 章里的「表 2.5」要改成 3-1，并把同章后续表号与正文引用一起顺移。"""
    from docx import Document

    source = tmp_path / "caption-chapter.docx"
    document = Document()
    document.add_heading("3 需求分析", level=1)
    document.add_paragraph("表 2.5 需求图")
    document.add_paragraph("见表3.1所示的模块划分。")
    document.add_paragraph("表3.1 模块划分")
    document.add_paragraph("表3.2 数据库表")
    document.save(str(source))

    task_id = agent_client.post("/api/v1/tasks", json={"goal": "修表格编号"}).json()["task"]["id"]
    _enable_auto_apply(agent_client, task_id)
    with source.open("rb") as handle:
        agent_client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (source.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
        )

    _script(agent_client, [[ToolCall(id="c1", name="fix_numbering_issues", arguments={})]])
    body = _send_and_authorize(agent_client, task_id, "表格编号不对，帮我修好")
    trace = body["reply"]["tool_traces"][0]
    assert trace["name"] == "fix_numbering_issues" and trace["status"] == "ok", trace

    artifacts = agent_client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"]
    edited = [item for item in artifacts if item["kind"] == "edited_docx"][-1]
    derived = agent_client.get(f"/api/v1/tasks/{task_id}/artifacts/{edited['id']}/preview").json()
    texts = [block.get("text") for block in derived["blocks"]]
    assert "表 3.1 需求图" in texts
    assert "表3.2 模块划分" in texts
    assert "表3.3 数据库表" in texts
    assert "见表3.2所示的模块划分。" in texts
    assert "表 2.5 需求图" not in texts


def test_fix_numbering_issues_rewrites_textbox_caption(
    agent_client: TestClient, tmp_path: Path
) -> None:
    """题注在图形文本框里时，也要按章重排并真正改写文本框文字。"""
    from docx import Document

    from docx_engine import parse_docx
    from tests.fixtures.docx_files import add_textbox_caption

    source = tmp_path / "textbox-numbering.docx"
    document = Document()
    document.add_heading("4 系统设计", level=1)
    add_textbox_caption(document, "图3.5实体联系图")
    document.add_paragraph("图3.5实体联系图")
    document.save(str(source))

    task_id = agent_client.post("/api/v1/tasks", json={"goal": "修文本框题注"}).json()["task"]["id"]
    _enable_auto_apply(agent_client, task_id)
    with source.open("rb") as handle:
        agent_client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (source.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
        )

    _script(agent_client, [[ToolCall(id="c1", name="fix_numbering_issues", arguments={})]])
    body = _send_and_authorize(agent_client, task_id, "图编号不对，帮我修好")
    trace = body["reply"]["tool_traces"][0]
    assert trace["name"] == "fix_numbering_issues" and trace["status"] == "ok", trace

    artifacts = agent_client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"]
    edited = [item for item in artifacts if item["kind"] == "edited_docx"][-1]
    downloaded = agent_client.get(str(edited["download_path"]))
    assert downloaded.status_code == 200
    fixed_path = tmp_path / "fixed-textbox.docx"
    fixed_path.write_bytes(downloaded.content)

    fixed = parse_docx(
        fixed_path, filename=fixed_path.name, sha256="0" * 64, size_bytes=fixed_path.stat().st_size
    )
    textbox_paragraph = next(item for item in fixed.nodes if item.locator.uri == "docx:body/p[1]")
    assert textbox_paragraph.meta["textbox_captions"] == ["图4.1实体联系图"]
    caption_paragraph = next(item for item in fixed.nodes if item.locator.uri == "docx:body/p[2]")
    assert caption_paragraph.text == "图4.2实体联系图"


def test_auto_apply_writes_the_copy_without_extra_confirmations(
    agent_client: TestClient, tmp_path: Path
) -> None:
    """显式开启自动应用：授权卡批准后修改直接落成副本，不再逐条点确认。"""
    task_id, artifact, locator = _setup(agent_client, tmp_path)
    _enable_auto_apply(agent_client, task_id)
    new_text = "本文研究论文格式规范的自动化检查方法（自动应用）。"
    _script(
        agent_client,
        [
            [
                ToolCall(
                    id="c1",
                    name="propose_edits",
                    arguments={
                        "edits": [{"locator": locator, "new_text": new_text, "reason": "统一表述"}]
                    },
                )
            ]
        ],
    )

    body = agent_client.post(
        f"/api/v1/tasks/{task_id}/messages", json={"content": "帮我改掉这一句"}
    ).json()
    assert body["stopped_reason"] == "needs_confirmation", body
    assert body["pending_tool"] == "propose_edits"
    confirmation = next(
        item
        for item in agent_client.get(f"/api/v1/tasks/{task_id}").json()["confirmations"]
        if item["id"] == body["pending_confirmation_id"]
    )
    details = " ".join(str(item.get("detail", "")) for item in confirmation["items"])
    assert "已开启自动应用" in details and "派生副本" in details
    assert agent_client.get(f"/api/v1/tasks/{task_id}/edits").json()["counts"]["applied"] == 0

    resumed = _approve_and_resume(agent_client, task_id, body)
    assert "已自动应用" in resumed["reply"]["content"]
    listed = agent_client.get(f"/api/v1/tasks/{task_id}/edits").json()
    assert listed["counts"]["applied"] == 1
    assert listed["counts"]["pending"] == 0

    artifacts = agent_client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"]
    edited = [item for item in artifacts if item["kind"] == "edited_docx"]
    assert edited, "自动应用后应产出派生副本"
    derived = agent_client.get(
        f"/api/v1/tasks/{task_id}/artifacts/{edited[-1]['id']}/preview"
    ).json()
    changed = next(block for block in derived["blocks"] if block.get("locator") == locator)
    assert changed["text"] == new_text
    source = next(item for item in artifacts if item["id"] == artifact["id"])
    assert source["sha256"] == artifact["sha256"], "原稿不能变"


def test_manual_mode_keeps_proposals_and_bulk_apply_works(
    agent_client: TestClient, tmp_path: Path
) -> None:
    """关掉自动应用后恢复逐条确认；一键批量应用仍然可用。"""
    task_id, _artifact, locator = _setup(agent_client, tmp_path)
    agent_client.post(f"/api/v1/tasks/{task_id}/auto-apply", json={"enabled": False})

    _script(
        agent_client,
        [
            [
                ToolCall(
                    id="c1",
                    name="propose_edits",
                    arguments={
                        "edits": [
                            {"locator": locator, "new_text": "改写后的句子。", "reason": "测试"}
                        ]
                    },
                )
            ]
        ],
    )
    _send_and_authorize(agent_client, task_id, "改一下")

    listed = agent_client.get(f"/api/v1/tasks/{task_id}/edits").json()
    assert listed["counts"]["pending"] == 1
    assert listed["counts"]["applied"] == 0

    pending_edit = listed["edits"][0]
    agent_client.post(f"/api/v1/edits/{pending_edit['id']}/decision", json={"decision": "accepted"})
    changeset_id = _edit_changeset(agent_client, task_id)
    applied = agent_client.post(f"/api/v1/changesets/{changeset_id}/apply")
    assert applied.status_code == 200, applied.text
    assert applied.json()["applied_edit_ids"]
    assert agent_client.get(f"/api/v1/tasks/{task_id}/edits").json()["counts"]["applied"] == 1


def test_agent_can_delete_a_paragraph(agent_client: TestClient, tmp_path: Path) -> None:
    """空标题/误插段落需要能整段删除，而不只是替换文字。"""
    task_id, artifact, locator = _setup(agent_client, tmp_path)
    agent_client.post(f"/api/v1/tasks/{task_id}/auto-apply", json={"enabled": False})
    original = agent_client.get(
        f"/api/v1/tasks/{task_id}/artifacts/{artifact['id']}/preview"
    ).json()
    target_text = next(
        block["text"] for block in original["blocks"] if block.get("locator") == locator
    )

    _script(
        agent_client,
        [
            [
                ToolCall(
                    id="c1",
                    name="propose_edits",
                    arguments={
                        "edits": [
                            {
                                "locator": locator,
                                "action": "delete",
                                "reason": "这一段是误插的空段落",
                            }
                        ]
                    },
                )
            ]
        ],
    )
    _send_and_authorize(agent_client, task_id, "删掉多余的段落")

    edit = agent_client.get(f"/api/v1/tasks/{task_id}/edits").json()["edits"][0]
    assert edit["operation"] == "delete"
    agent_client.post(f"/api/v1/edits/{edit['id']}/decision", json={"decision": "accepted"})

    changeset_id = _edit_changeset(agent_client, task_id)
    applied = agent_client.post(f"/api/v1/changesets/{changeset_id}/apply").json()
    derived = agent_client.get(
        f"/api/v1/tasks/{task_id}/artifacts/{applied['artifact']['id']}/preview"
    ).json()
    texts = [block.get("text") for block in derived["blocks"]]
    assert target_text not in texts
    assert len(derived["blocks"]) == len(original["blocks"]) - 1


def test_new_task_defaults_to_manual_and_edit_tools_wait_for_authorization(
    agent_client: TestClient, tmp_path: Path
) -> None:
    """新任务默认不自动应用；修复工具批准前不写 edits、不生成派生副本。"""
    task_id, _artifact, _locator = _setup(agent_client, tmp_path)
    detail = agent_client.get(f"/api/v1/tasks/{task_id}").json()
    assert detail["task"]["auto_apply_edits"] is False
    before_artifacts = len(detail["artifacts"])

    _script(agent_client, [[ToolCall(id="c1", name="fix_structure_issues", arguments={})]])
    body = agent_client.post(
        f"/api/v1/tasks/{task_id}/messages", json={"content": "把格式问题全部改掉"}
    ).json()

    assert body["stopped_reason"] == "needs_confirmation", body
    assert body["pending_tool"] == "fix_structure_issues"
    assert body["pending_confirmation_id"]
    assert agent_client.get(f"/api/v1/tasks/{task_id}/edits").json()["counts"] == {
        "pending": 0,
        "accepted": 0,
        "rejected": 0,
        "applied": 0,
    }
    after = agent_client.get(f"/api/v1/tasks/{task_id}").json()
    assert len(after["artifacts"]) == before_artifacts
    assert not [item for item in after["artifacts"] if item["kind"] == "edited_docx"]
    confirmation = next(
        item for item in after["confirmations"] if item["id"] == body["pending_confirmation_id"]
    )
    details = " ".join(str(item.get("detail", "")) for item in confirmation["items"])
    assert "未开启自动应用" in details
    assert "批准后只记录提案" in details

    rejected = agent_client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{body['pending_confirmation_id']}",
        json={"decision": "rejected"},
    )
    assert rejected.status_code == 200, rejected.text
    assert agent_client.get(f"/api/v1/tasks/{task_id}/edits").json()["counts"]["pending"] == 0
    assert not [
        item
        for item in agent_client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"]
        if item["kind"] == "edited_docx"
    ]
