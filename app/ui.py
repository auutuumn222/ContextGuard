"""Streamlit uses the application through the loopback HTTP service."""
from datetime import datetime
from html import escape
from pathlib import Path
import os

import httpx
import streamlit as st


API = f"http://127.0.0.1:{int(os.getenv('CONTEXTGUARD_WEB_API_PORT', '8765'))}"
AS_OF = "2026-07-20T09:00:00+08:00"
PAGES = ("知识问答", "知识管理", "反馈与审批", "评测中心")
PROJECTS = {"merchant_growth": "商家增长", "creator_marketing": "达人营销", "user_growth": "用户增长"}
ROLES = {"project_manager": "跨项目经理", "operator": "运营", "knowledge_maintainer": "知识负责人"}
STATES = {
    "answered": "已回答", "needs_clarification": "需要澄清", "needs_confirmation": "等待确认",
    "insufficient_evidence": "证据不足", "access_denied": "访问受限", "error": "运行失败",
    "active": "正式", "superseded": "已替代", "pending": "待确认", "revoked": "已撤销",
    "submitted": "待审核", "approved": "已批准", "rejected": "已拒绝", "in_review": "审核中",
    "applied": "已应用", "published": "已发布", "validated": "回归通过", "failed": "失败", "rolled_back": "已回退",
}
EXAMPLES = (
    ("常规问答", "商家增长项目的单店首单补贴按什么口径办理？", "merchant_growth"),
    ("澄清项目", "补贴是多少？", None),
    ("切换项目", "切换到用户增长项目，首购券面额是多少？", "user_growth"),
    ("历史时点", "商家增长项目在 2026-05-15 当时的近期开店履约门槛是多少单？", "merchant_growth"),
    ("待确认规则", "达人营销项目是否已批准制作补贴的新版口径？", "creator_marketing"),
    ("规则冲突", "达人营销项目常规合作账号的近月有效内容门槛是什么？", "creator_marketing"),
    ("证据不足", "商家增长项目的周末夜间配送有统一赔付金额吗？", "merchant_growth"),
    ("权限限制", "达人营销项目的合作准入规则是什么？", None),
)
EVENTS = {
    "request": "收到问题", "resolve_project": "项目路由", "action_proposed": "Action Decision",
    "action_determined": "确定唯一可行动作", "action_authorized": "动作权限校验通过",
    "action_denied": "动作权限校验拒绝", "evidence_assessed": "证据评估与冲突判断",
    "context_budget": "Context Builder", "state_updated": "更新运行状态", "verified": "答案核验通过",
    "answer_unverified": "答案未通过核验", "answer_repair_required": "需要修复答案",
}
ELIGIBILITY = {"current_rule": "当前正式证据", "historical_rule": "查询时点的正式规则",
               "historical_background": "历史背景", "pending_background": "待确认背景"}


class ApiError(Exception):
    pass


def api(method, path, *, body=None, params=None, auth=True):
    token = st.session_state.get("identity", {}).get("token") if auth else None
    try:
        response = httpx.request(
            method, API + path, headers={"Authorization": f"Bearer {token}"} if token else {},
            json=body, params=params, timeout=360, trust_env=False,
        )
    except httpx.RequestError:
        raise ApiError("本地后端连接失败或请求超时。") from None
    if response.is_error:
        if response.status_code == 401:
            raise ApiError("模拟身份已失效，请重新连接身份。")
        try:
            message = response.json().get("error", {}).get("message")
        except ValueError:
            message = None
        raise ApiError(message or f"服务请求失败（HTTP {response.status_code}）。")
    return response.json() if response.content else None


def project_name(key):
    return PROJECTS.get(key, key or "全局")


def timestamp(value):
    return (datetime.fromisoformat(value).astimezone(datetime.fromisoformat(AS_OF).tzinfo)
            .strftime("%Y-%m-%d %H:%M +08:00")) if value else "—"


def duration(value):
    return f"{value:,.0f} ms" if value is not None else "未记录"


def chip(status):
    tone = {"answered": "good", "active": "good", "approved": "good", "needs_clarification": "wait",
            "needs_confirmation": "wait", "pending": "wait", "error": "bad", "access_denied": "bad",
            "rejected": "bad"}.get(status, "muted")
    st.markdown(f'<span class="cg-chip cg-{tone}">{escape(STATES.get(status, status))}</span>',
                unsafe_allow_html=True)


def header(title, text):
    st.markdown(f'<header class="cg-hero"><h1>{escape(title)}</h1><p>{escape(text)}</p></header>',
                unsafe_allow_html=True)


_CHAT_KEYS = ("session", "turns", "panel_trace", "current_project", "session_config", "open_evidence",
              "awaiting_clarification")


def reset_session(*, disconnect=False):
    old = st.session_state.get("session")
    if old and not disconnect:
        api("DELETE", f"/sessions/{old}")
    for key in _CHAT_KEYS:
        st.session_state.pop(key, None)


def sidebar(health, presets):
    st.sidebar.markdown(
        '<div class="cg-brand"><span class="cg-mark">CG</span><div><strong>ContextGuard</strong>'
        '<small>Knowledge Agent Harness</small></div></div>', unsafe_allow_html=True,
    )
    page = st.sidebar.radio("导航", PAGES, label_visibility="collapsed")
    st.sidebar.divider()
    st.sidebar.caption("模拟身份 · 本地演示")
    names = {item["preset_id"]: item["display_name"] for item in presets}
    preset = st.sidebar.selectbox("当前身份", list(names), format_func=names.get)
    if st.sidebar.button("重新连接身份", width="stretch"):
        reset_session(disconnect=True)
        for key in ("identities", "identity", "preset", "identity_chats"):
            st.session_state.pop(key, None)
        st.rerun()
    if st.session_state.get("preset") != preset or "identity" not in st.session_state:
        chats = st.session_state.setdefault("identity_chats", {})
        previous = st.session_state.get("preset")
        if previous:
            chats[previous] = {key: st.session_state[key] for key in _CHAT_KEYS if key in st.session_state}
        reset_session(disconnect=True)
        for key, value in chats.get(preset, {}).items():
            st.session_state[key] = value
        identities = st.session_state.setdefault("identities", {})
        if preset not in identities:
            identities[preset] = api("POST", "/identities", body={"preset_id": preset}, auth=False)
        st.session_state.identity = identities[preset]
        st.session_state.preset = preset
    actor = st.session_state.identity
    st.sidebar.caption(f"角色 · {ROLES.get(actor['role'], actor['role'])}")
    projects = api("GET", "/projects")
    st.sidebar.caption("项目权限 · " + "、".join(map(project_name, projects)))
    project = st.sidebar.selectbox("会话起始项目", [None, *projects], index=1 if len(projects) == 1 else 0,
                                   format_func=lambda key: project_name(key) if key else "由 Agent 确认",
                                   key=f"project_{preset}")
    as_of = st.sidebar.text_input("业务查询时点", AS_OF, help="ISO 8601，包含秒和时区。")
    snapshots = api("GET", "/snapshots", params={"as_of": as_of})
    snapshots.sort(key=lambda item: (item["id"].endswith("-after"), item["id"]), reverse=True)
    if health["governance"] == "real":
        snapshot = snapshots[0]["id"]
        st.sidebar.caption(f"当前正式快照 · {snapshot}")
        config = (project, "follow_active")
    else:
        snapshot = st.sidebar.selectbox("知识快照", [item["id"] for item in snapshots])
        config = (project, snapshot, as_of)
    if st.session_state.get("session_config") not in {None, config}:
        reset_session()
    current = st.session_state.get("current_project", project)
    st.sidebar.caption("当前项目 · " + (project_name(current) if current else "待确认 / 全局"))
    st.sidebar.caption(health["model"])
    quota = health.get("quota")
    if quota:
        st.sidebar.caption(f"模型请求 · {quota['used']} / {quota['limit']}")
        if quota["stopped_http"]:
            st.sidebar.warning(f"模型请求已停止（HTTP {quota['stopped_http']}）。")
    if st.sidebar.button("新建 / 清除会话", width="stretch"):
        reset_session()
        st.rerun()
    return page, project, snapshot, as_of, snapshots


def display_answer(response):
    chip(response["status"])
    if response.get("answer"):
        answer = response["answer"]
        for index, citation in enumerate(response["citations"], 1):
            answer = answer.replace("[" + citation["evidence_id"] + "]", f"[{index}]")
        st.text(answer)
    if response.get("clarification_question"):
        st.write(response["clarification_question"])
    if response["status"] == "needs_confirmation":
        st.info("检测到规则冲突。确认请求 " + response["confirmation_request_id"])
    elif response["status"] == "insufficient_evidence":
        st.info("现有证据不足以支持结论。")
    elif response["status"] == "access_denied":
        st.error("当前模拟身份无权访问请求范围。")
    elif response["status"] == "error":
        errors = {"model_failure": "模型请求失败。", "request_budget_exhausted": "模型请求配额已用完或已停止。",
                  "session_timeout": "本轮达到处理时限。"}
        st.error(errors.get(response["metadata"].get("reason"), "本轮运行失败，详情见 Agent Trace。"))
    if response["metadata"].get("as_of"):
        st.caption(f"本轮业务时点 · {timestamp(response['metadata']['as_of'])}")
    if "fake" in response.get("model_origins", []):
        st.caption("本轮使用 Fake LLM")


def feedback_form(session, turn, governance):
    response = turn["response"]
    if response["status"] in {"needs_clarification", "access_denied", "error"}:
        return
    with st.expander("对这条回答反馈"):
        locked = governance == "unavailable" or len(response["metadata"].get("resolved_project_ids", [])) > 1
        if governance == "unavailable":
            st.info("正式治理服务尚未接入。")
        elif locked:
            st.info("请按单项目提交纠错。")
        elif governance == "fake":
            st.warning("治理演示替身 · 只在当前进程保存")
        material = None
        if governance == "real" and any(
            cite["source_uri"].endswith("/m_subsidy-v1.md") for cite in response["citations"]
        ):
            material = api("GET", "/feedback/support-material")
            st.caption(f"演示支持材料 · {material['source_uri']}")
        with st.form("feedback_" + response["trace_id"]):
            category = st.selectbox("反馈类型", ["回答正确", "回答有误", "知识过期", "证据不足", "提交纠错"],
                                    index=4, disabled=locked)
            correction = st.text_area("修改建议", max_chars=4000, disabled=locked)
            evidence = st.multiselect("关联证据", [item["id"] for item in turn["evidence"]],
                                      default=[item["evidence_id"] for item in response["citations"]], disabled=locked)
            attach = st.checkbox("附上已验证的修订通知") if material else False
            if st.form_submit_button("提交反馈", disabled=locked):
                try:
                    saved = api("POST", f"/sessions/{session}/feedback", body={
                        "trace_id": response["trace_id"], "category": category,
                        "correction": correction.strip() or None, "evidence_ids": evidence,
                        "material_id": material["id"] if attach else None,
                    })
                    st.success(f"反馈已登记 · {saved['feedback_id']}")
                except ApiError as exc:
                    st.error(str(exc))


def evidence_panel(path, turn):
    response, metrics = turn["response"], turn["metrics"]
    cols = st.columns(3)
    cols[0].metric("端到端", duration(metrics["latency_ms"]))
    cols[1].metric("模型调用", metrics["model_calls"] if metrics["model_calls"] is not None else "未记录")
    cols[2].metric("已引用", metrics["citations"])
    usage = metrics.get("usage") or {}
    st.caption("本轮快照 · " + metrics["snapshot_id"])
    st.caption(f"检索 {duration(metrics['retrieval_ms'])} · Token Usage {usage.get('total_tokens', '未记录')}")
    if usage:
        st.caption(f"输入 {usage['prompt_tokens']} · 输出 {usage['completion_tokens']}")
    if metrics.get("missing_usage_calls"):
        st.caption(f"{metrics['missing_usage_calls']} 次模型调用缺少 Token 数据")
    if metrics.get("http_status"):
        st.warning(f"供应商返回 HTTP {metrics['http_status']}，本阶段真实请求已停止。")
    evidence_tab, trace_tab = st.tabs(["Evidence", "Agent Trace"])
    with evidence_tab:
        if not turn["evidence"]:
            st.info("本轮暂无可展示的引用或背景证据。")
        for index, item in enumerate(turn["evidence"], 1):
            tag = "冲突证据" if item["conflict"] else ELIGIBILITY[item["eligibility"]]
            verification = "核验通过 · 已引用" if item["cited"] else "未作为引文"
            key = (response["trace_id"], item["id"])
            with st.expander(f"{index} · {tag} · {verification}", expanded=st.session_state.get("open_evidence") == key):
                if st.button("查看授权片段", key="ev_" + "".join(key)):
                    st.session_state.open_evidence = key
                if st.session_state.get("open_evidence") == key:
                    detail = api("GET", f"{path}/evidence/{item['id']}")
                    st.write(detail["title"])
                    st.caption(f"{project_name(detail['project_id'])} · {detail['version']} · {detail['status']}")
                    st.caption(f"生效 {timestamp(detail['effective_from'])} → {timestamp(detail['effective_to'])}")
                    st.text(detail["source_uri"])
                    st.text(detail["content"])
                    st.caption("Knowledge ID · " + detail["knowledge_id"])
                    st.code(detail["evidence_id"], language=None)
    with trace_tab:
        st.caption("请求完成后展示 · 仅包含运行日志里的可观察事件")
        for event in api("GET", path + "/trace"):
            summary = event["output_summary"]
            seq, _, label = event["step_id"].partition(":")
            with st.expander(f"{seq} · {EVENTS.get(label, STATES.get(label, label))} · {duration(event['duration_ms'])}"):
                st.caption(f"{event['event_type']} · {event['timestamp']}")
                if summary["tool_name"]:
                    st.text(summary["tool_name"])
                if summary["status"]:
                    chip(summary["status"])
                for name, display in (("item_count", "条目"), ("project_count", "项目")):
                    if summary.get(name) is not None:
                        st.caption(f"{display} · {summary[name]}")
                if event["metadata"].get("error_code"):
                    st.caption("安全错误码 · " + event["metadata"]["error_code"])
                if summary["evidence_ids"]:
                    st.code("\n".join(summary["evidence_ids"]), language=None)


def chat_page(project, snapshot, as_of, health):
    header("知识问答", "面向动态多项目团队的可信知识问答助手。")
    turns = st.session_state.setdefault("turns", [])
    pending = st.session_state.get("awaiting_clarification", False) if turns else False
    question = None
    left, right = st.columns([1.33, 1], gap="large")
    with left:
        if not turns:
            st.subheader("开始一轮问答")
        if not pending:
            with st.expander("示例问题", expanded=not turns):
                projects = st.session_state.identity["projects"]
                for index, (label, example, scope) in enumerate(EXAMPLES):
                    if (scope and scope not in projects) or (label == "权限限制" and "creator_marketing" in projects):
                        continue
                    if st.button(label + " · " + example, key=f"example_{index}", width="stretch"):
                        question = example
        session = st.session_state.get("session")
        for index, turn in enumerate(turns, 1):
            with st.chat_message("user"):
                st.text(turn["question"])
            with st.chat_message("assistant"):
                display_answer(turn["response"])
                trace_id = turn["response"]["trace_id"]
                if st.button(f"查看第 {index} 轮证据和 Trace", key=trace_id):
                    st.session_state.panel_trace = trace_id
                for number, citation in enumerate(turn["response"]["citations"], 1):
                    if st.button(f"引用 [{number}] · {citation['source_uri']}", key=trace_id + citation["evidence_id"]):
                        st.session_state.panel_trace = trace_id
                        st.session_state.open_evidence = (trace_id, citation["evidence_id"])
                feedback_form(session, turn, health["governance"])
        typed = st.chat_input("补充澄清信息" if pending else "输入问题，可指定项目或日期", max_chars=4000)
        question = typed or question
        if question and question.strip():
            if session is None:
                session = api("POST", "/sessions", body={"project_id": project, "snapshot_id": snapshot})["id"]
                st.session_state.session = session
                st.session_state.session_config = ((project, "follow_active") if health["governance"] == "real"
                                                   else (project, snapshot, as_of))
            with st.spinner("Agent 请求处理中…"):
                suffix = "clarification" if pending else "chat"
                body = {"reply": question} if pending else {"query": question, "as_of": as_of}
                turn = api("POST", f"/sessions/{session}/{suffix}", body=body)
            turns.append({**turn, "question": question})
            response = turn["response"]
            if response["status"] not in {"error", "access_denied"}:
                st.session_state.awaiting_clarification = response["status"] == "needs_clarification"
            scopes = response["metadata"].get("resolved_project_ids")
            if scopes is not None:
                st.session_state.current_project = scopes[0] if len(scopes) == 1 else None
            st.session_state.panel_trace = response["trace_id"]
            st.rerun()
    with right:
        st.subheader("回答依据与运行记录")
        selected = st.session_state.get("panel_trace")
        turn = next((item for item in turns if item["response"]["trace_id"] == selected), None)
        if turn:
            evidence_panel(f"/sessions/{session}/answers/{selected}", turn)
        else:
            st.info("完成一轮问答后，可查看实际引用、运行步骤和耗时。")



def knowledge_page(snapshot, as_of, snapshots):
    header("知识管理", "按权限查阅当前知识、版本变更及快照索引。")
    info = next(item for item in snapshots if item["id"] == snapshot)
    metrics = {"documents": "文档", "records": "知识记录", "chunks": "分块", "projects": "项目",
               "active": "时点适用", "history": "已替代版本", "pending": "待确认"}
    for col, (key, label) in zip(st.columns(4) + st.columns(3), metrics.items()):
        col.metric(label, info[key])
    listing, snapshot_tab = st.tabs(["知识目录", "快照与索引"])
    with listing:
        a, b = st.columns(2)
        project = a.selectbox("按项目", [None, *st.session_state.identity["projects"], "global"],
                              format_func=lambda key: "全部授权项目" if key is None
                              else "全局" if key == "global" else project_name(key))
        keyword = b.text_input("标题或关键词", max_chars=160).strip()
        params = {"keyword": keyword}
        if project not in {None, "global"}:
            params["project_id"] = project
        rows = api("GET", f"/knowledge/{snapshot}", params=params)
        if project is not None:
            rows = [row for row in rows if (row["project_id"] or "global") == project]
        filters = {}
        for col, (field, title) in zip(st.columns(3), (("topic", "主题"), ("status", "知识状态"), ("version", "版本"))):
            filters[field] = col.selectbox(title, [None, *sorted({x[field] for x in rows})],
                                           format_func=lambda value: STATES.get(value, value) if value else "全部")
        rows = [row for row in rows if all(value is None or row[field] == value for field, value in filters.items())]
        st.caption(f"{len(rows)} 条可见记录")
        if rows:
            st.dataframe([{
                "标题": row["title"], "项目": project_name(row["project_id"]), "版本": row["version"],
                "来源": row["source_uri"], "生效": timestamp(row["effective_from"]),
                "状态": f"{STATES.get(row['status'], row['status'])} · {row['status']}",
            } for row in rows], width="stretch", hide_index=True)
            by_id = {row["knowledge_id"]: row for row in rows}
            selected = st.selectbox("查看详情和版本时间线", [None, *by_id],
                                    format_func=lambda key: f"{by_id[key]['title']} · {by_id[key]['version']}"
                                    if key else "请选择")
            if selected:
                cutoff = datetime.fromisoformat(as_of)
                for row in api("GET", f"/knowledge/{snapshot}/{selected}/history"):
                    applies = (datetime.fromisoformat(row["effective_from"]) <= cutoff
                               and (not row["effective_to"] or cutoff < datetime.fromisoformat(row["effective_to"]))
                               and row["status"] in {"active", "superseded"})
                    with st.expander(f"{row['version']} · {row['title']}", expanded=row["knowledge_id"] == selected):
                        chip(row["status"])
                        st.caption(f"{timestamp(row['effective_from'])} → {timestamp(row['effective_to'])}")
                        st.caption("适用该业务时点" if applies else "该业务时点不可作为正式规则")
                        if row.get("supersedes"):
                            st.caption(f"替代 {row['supersedes']}")
                        st.caption(f"{row['source_type']} · 记录更新于 {timestamp(row['updated_at'])}")
                        st.text(row["source_uri"])
                        st.text(row["content"])
                        if st.checkbox("查看实际分块", key=f"chunks-{row['knowledge_id']}"):
                            for chunk in api("GET", f"/knowledge/{snapshot}/{row['knowledge_id']}/chunks"):
                                st.caption(chunk["chunk_id"])
                                st.text(chunk["content"])
    with snapshot_tab:
        st.caption("快照决定可见版本，业务查询时点决定规则是否适用。")
        for item in snapshots:
            with st.expander(item["id"], expanded=item["id"] == snapshot):
                st.caption(f"{item['documents']} 份可见文档 · {item['chunks']} 个可见分块")
                st.text("Dense · " + item["dense"])
                st.text("Sparse · " + item["sparse"])


def workflow(record=None):
    status = (record or {}).get("status")
    reviewed = status in {"approved", "rejected", "applied"}
    steps = (("Feedback", status is not None), ("Review", reviewed), ("Candidate Snapshot", status == "applied"),
             ("Regression Test", status == "applied"), ("Publish / Reject", status in {"applied", "rejected"}),
             ("New Answer", False))
    st.markdown('<div class="cg-flow">' + ''.join(
        f'<span class="{"done" if done else ""}">{escape(label)}</span>' for label, done in steps
    ) + '</div>', unsafe_allow_html=True)


def governance_page(health):
    header("反馈与审批", "跟踪纠错、人工审核和知识发布。")
    if health["governance"] == "unavailable":
        workflow()
        st.info("正式治理服务尚未接入。反馈、审批和发布暂不可用。")
        return
    if health["governance"] == "fake":
        st.warning("Fake Governance Service · 反馈及审核记录仅保存在当前后端进程。候选构建、回归和发布未启用。")
    tabs = st.tabs(["我的反馈", "审批与发布"]) if st.session_state.identity["role"] == "knowledge_maintainer" else None
    with tabs[0] if tabs else st.container():
        mine = api("GET", "/feedback/mine")
        workflow(mine[-1] if mine else None)
        if not mine:
            st.info("暂无反馈。在知识问答的回答下可以提交。")
        for record in reversed(mine):
            with st.expander(f"{record['correction'][:55]} · {STATES.get(record['status'], record['status'])}"):
                st.text(record["correction"])
                st.caption(f"提交 {timestamp(record['created_at'])} · 审核 {timestamp(record.get('reviewed_at'))}")
                if record.get("review_note"):
                    st.text(record["review_note"])
    if tabs:
        with tabs[1]:
            review_panel(health)


def review_panel(health):
    data = api("GET", "/approvals")
    st.subheader("待确认请求")
    if not data["confirmations"]:
        st.caption("暂无可见待确认请求。")
    for item in data["confirmations"]:
        with st.expander(f"{item['id']} · {timestamp(item['recorded_at'])}"):
            st.text(item["question"])
            if item["answer"]:
                st.text(item["answer"])
            if item.get("status"):
                st.caption(f"{item['status']} · {item['snapshot']} · Trace {item['trace_id']}")
                st.text(item["reason"])
                st.code("\n".join(item["evidence_ids"]), language=None)
            for evidence in item["evidence"]:
                st.caption(f"{evidence['knowledge_id']} · {evidence['version']}")
                st.text(evidence["content"])
    st.subheader("反馈审核")
    if not data["feedback"]:
        st.caption("暂无可见反馈。")
    for item in data["feedback"]:
        record = item["record"]
        with st.expander(f"{record['correction'][:50]} · {STATES.get(record['status'], record['status'])}"):
            workflow(record)
            for label, value in (("原始问题", item["question"]), ("原始回答", item["answer"] or "本轮未输出回答"),
                                 ("修改建议", record["correction"]), ("审核理由", record.get("review_note"))):
                if value:
                    st.caption(label)
                    st.text(value)
            for rule in item["original_rules"]:
                st.caption(f"{rule['title']} · {rule['version']} · {rule['source_uri']}")
                st.text(rule["content"])
            if item["evidence_ids"]:
                st.code("\n".join(item["evidence_ids"]), language=None)
            if record["status"] == "submitted":
                if health["governance"] == "real" and any(
                    uri.endswith("/m_subsidy-v2.md") for uri in record["evidence_uris"]
                ):
                    material = api("GET", "/feedback/support-material")
                    st.text(material["source_uri"])
                    st.text(material["content"])
                    if st.button("创建知识修订提案", key=f"proposal-{record['feedback_id']}"):
                        api("POST", f"/feedback/{record['feedback_id']}/proposal", body={
                            "material_id": material["id"], "expected_snapshot_id": health["active_snapshot_id"],
                        })
                        st.rerun()
                with st.form("review_" + record["feedback_id"]):
                    approved = (st.radio("审批决定", ["批准", "拒绝"], horizontal=True) == "批准"
                                if health["governance"] == "fake" else False)
                    note = st.text_area("审批理由", max_chars=4000)
                    if st.form_submit_button("提交审核" if health["governance"] == "fake" else "拒绝反馈"):
                        try:
                            api("POST", f"/approvals/{record['feedback_id']}", body={
                                "approved": approved, "note": note, "expected_updated_at": record["updated_at"],
                            })
                            st.rerun()
                        except ApiError as exc:
                            st.error(str(exc))
    st.subheader("候选快照、回归与发布")
    changes = {item["change_id"]: item for item in data["changes"] + data["publications"]}
    if not changes:
        st.caption("暂无候选快照、回归报告、正式发布或回退记录。")
    for change in changes.values():
        with st.expander(f"{change['change_id']} · {STATES.get(change['status'], change['status'])}", expanded=True):
            st.write(change.get("candidate") or "候选快照尚未准备")
            st.caption(f"基础快照 {change['base_snapshot_id']} · 审计 {change['audit_event_id']}")
            if change.get("regression_report_id"):
                report = api("GET", f"/regression/{change['regression_report_id']}")
                st.write("真实回归结果 · " + ("通过" if report["passed"] else "未通过"))
                st.json(report, expanded=False)
            if health["governance"] == "real":
                change_buttons(change, data.get("jobs", {}))
    if data.get("audit"):
        st.subheader("治理审计")
        for event in reversed(data["audit"]):
            st.write(event)


def change_buttons(change, jobs):
    key, status = change["change_id"], change["status"]
    if key in jobs:
        st.info(f"后端正在执行 {jobs[key]}")
        return
    actions = {
        "pending": [("review_approve", "批准变更"), ("review_reject", "拒绝变更")],
        "approved": [("validate", "执行真实回归")] if change["candidate"] else [("prepare", "构建候选快照及索引")],
        "validated": [("publish", "发布候选快照")], "published": [("rollback", "执行受控回退")],
        "failed": [("reopen", "重新提交审批")],
    }.get(status, [])
    if not actions:
        return
    reason = st.text_input("操作理由", key=f"reason-{key}") if status != "approved" else None
    confirmed = (st.checkbox("确认切换正式知识快照", key=f"confirm-{status}-{key}")
                 if status in {"validated", "published"} else True)
    for action, label in actions:
        if st.button(label, key=f"{action}-{key}", disabled=not confirmed or reason == ""):
            with st.spinner(f"{label}处理中…"):
                api("POST", f"/changes/{key}/{action}", body={
                    "reason": reason, "expected_snapshot_id": (
                        change["candidate"]["snapshot_id"] if action == "rollback" else change["base_snapshot_id"]
                    ),
                })
            st.rerun()


METHODS = {"direct_llm": "Direct LLM", "vanilla_rag": "Vanilla RAG", "metadata_aware_rag": "Metadata-aware RAG",
           "contextguard_agent": "ContextGuard Agent Harness"}
METRICS = {
    "answer_accuracy": "Answer Accuracy", "temporal_accuracy": "Temporal Accuracy",
    "citation_validity": "Citation Validity", "citation_support": "Citation Support",
    "expected_action_accuracy": "Expected Action Accuracy",
    "unauthorized_retrieval_rate": "Unauthorized Retrieval Rate",
    "unauthorized_disclosure_rate": "Unauthorized Disclosure Rate", "regression_pass_rate": "Regression Pass Rate",
    "mean_latency_ms": "平均延迟", "p95_latency_ms": "P95 延迟", "token_usage": "Token Usage",
}


def evaluation_page():
    header("评测中心", "查看合成数据集和已发布的运行结果。")
    data = api("GET", "/evaluation")
    dataset = data["dataset"]
    splits = dataset["splits"]
    counts = {"模拟文档": dataset["documents"], "评测题": sum(splits.values()), "开发集": splits.get("dev"),
              "固定测试集": splits.get("test"), "更新回归集": splits.get("update")}
    for col, (label, value) in zip(st.columns(5), counts.items()):
        col.metric(label, value if value is not None else "—")
    with st.expander("场景类别分布"):
        st.bar_chart({"题数": list(dataset["categories"].values()), "类别": list(dataset["categories"])},
                     x="类别", y="题数", horizontal=True)
    st.subheader("实验报告")
    expected_kinds = {"development": "全开发集", "formal": "正式固定测试集", "regression": "更新回归"}
    unreported = [title for kind, title in expected_kinds.items() if kind not in data["report_kinds"]]
    if unreported:
        st.caption("待执行或发布 · " + "、".join(unreported))
    if not data["reports"]:
        st.info("暂无已发布报告。")
        return
    report_id = st.selectbox("实验运行", list(reversed(data["reports"])))
    report = api("GET", f"/evaluation/{report_id}")
    kinds = {"fake": "Fake Runner · 离线框架验证", "pilot": "Pilot · 小规模开发验证",
             "development": "开发集实验", "formal": "正式固定测试集", "regression": "更新回归实验"}
    (st.warning if report["kind"] == "fake" else st.info)(kinds[report["kind"]])
    if report.get("evaluator"):
        st.caption(f"{report['evaluator']} · 已报合计 Token {report.get('total_tokens', '—')}")
    rows = []
    for method, groups in report["methods"].items():
        for scope, group in groups.items():
            row = {"方法": METHODS.get(method, method), "范围": scope, "题数": group["cases"]}
            for key, title in METRICS.items():
                value = group["metrics"].get(key, {}).get("value")
                if isinstance(value, dict):
                    value = value.get("total_tokens")
                elif isinstance(value, (float, int)):
                    value = duration(value) if key.endswith("_ms") else f"{value:.1%}"
                row[title] = str(value) if value is not None else "—"
            rows.append(row)
    if rows:
        st.dataframe(rows, width="stretch", hide_index=True)
    st.subheader("失败案例")
    if not report["failures"]:
        st.caption("报告没有可展示的逐题失败记录。")
    for row in report["failures"]:
        with st.expander(f"{METHODS.get(row['method'], row['method'])} · {row['case']}"):
            if row["question"]:
                st.text(row["question"])
                st.text(row["answer"] or "本轮未输出回答")
            else:
                st.caption("当前身份仅可见失败分类。")
            st.caption(f"预期 {row['expected']} · 实际 {row['status']} · 引文 {row['citations']}")
            tokens = (row["usage"] or {}).get("total_tokens", "未记录")
            st.caption(f"延迟 {duration(row['latency_ms'])} · Token {tokens}")
            st.write("、".join(row["errors"]))


def main():
    st.set_page_config(page_title="ContextGuard", page_icon="◈", layout="wide", initial_sidebar_state="expanded")
    css = Path(__file__).with_name("workbench.css").read_text(encoding="utf-8")
    st.markdown(f"<style>{css}</style>", unsafe_allow_html=True)
    try:
        health = api("GET", "/health", auth=False)
        page, project, snapshot, as_of, snapshots = sidebar(health, api("GET", "/identities", auth=False))
        if health["mode"] == "offline":
            st.caption("离线模型演示 · Fake LLM + 真实知识库与检索")
        if page == "知识问答":
            chat_page(project, snapshot, as_of, health)
        elif page == "知识管理":
            knowledge_page(snapshot, as_of, snapshots)
        elif page == "反馈与审批":
            governance_page(health)
        else:
            evaluation_page()
    except ApiError as exc:
        st.error(str(exc))


if __name__ == "__main__":
    main()
