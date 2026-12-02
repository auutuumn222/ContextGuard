import { architecture } from "./architecture.js";

const mark = "./assets/images/mark.svg";
const demo = document.querySelector("#demo-app");
const dialog = document.querySelector("#detail-dialog");

function element(tag, { className = "", text = "", attrs = {} } = {}, ...children) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  node.append(...children);
  return node;
}

function paragraph(text, className = "") {
  return element("p", { className, text });
}

function button(text, onClick, className = "button outline small", attrs = {}) {
  const node = element("button", { className, text, attrs: { type: "button", ...attrs } });
  node.addEventListener("click", onClick);
  return node;
}

function choices(items, selected, onSelect, label, className = "segmented") {
  return element("div", { className, attrs: { role: "group", "aria-label": label } },
    ...items.map(([id, name]) =>
      button(name, () => onSelect(id), "choice", { "aria-pressed": id === selected })));
}

function showDialog(title, ...content) {
  dialog.querySelector("#dialog-title").textContent = title;
  dialog.querySelector("#dialog-content").replaceChildren(...content);
  dialog.showModal();
}

function badge(text, tone = "") {
  return element("span", { className: `pill ${tone}`, text });
}

function renderArchitecture() {
  const root = document.querySelector("#architecture-app");
  const details = element("aside", { className: "arch-info", attrs: { "aria-live": "polite", "aria-label": "所选架构模块" } });
  const map = element("div", { className: "arch-map" });
  let active;
  function select(node, control) {
    active?.setAttribute("aria-pressed", "false");
    control.setAttribute("aria-pressed", "true");
    active = control;
    const labels = ["职责", "输入", "输出", "解决的问题"];
    details.replaceChildren(
      element("h3", { text: node[0] }),
      element("dl", {}, ...labels.flatMap((label, index) => [
        element("dt", { text: label }), element("dd", { text: node[index + 1] })
      ]))
    );
  }
  for (const layer of architecture) {
    const nodes = layer.nodes.map((node) => {
      const control = button(node[0], () => {
        select(node, control);
        if (matchMedia("(max-width: 730px)").matches) details.scrollIntoView({ block: "nearest" });
      }, "choice", { "aria-pressed": "false" });
      if (!active) select(node, control);
      return control;
    });
    map.append(element("section", { className: "arch-layer" },
      element("h3", { text: layer.title }),
      element("div", { className: "arch-nodes" }, ...nodes)
    ));
    if (layer.link) map.append(paragraph(layer.link, "arch-link"));
  }
  root.replaceChildren(map, details);
}

function renderGallery() {
  const pictures = [
    ["chat", "知识问答", "初始规则与带引用答复"],
    ["evidence", "Evidence 面板", "公开节选与适用时点"],
    ["trace", "Agent Trace", "真实动作与核验事件"],
    ["knowledge", "知识版本管理", "版本状态与时点筛选"],
    ["feedback", "反馈与审批", "修订提议及审核留档"],
    ["gate", "回归门禁", "首轮真实回归未通过"],
    ["published", "发布后真实回答", "原会话引用新版本"],
    ["rollback", "回退记录", "恢复上一正式快照"],
    ["evaluation", "评测中心", "数据规模与报告入口"]
  ];
  const root = document.querySelector("#gallery-grid");
  pictures.forEach(([file, title, caption]) => {
    const src = `./assets/images/${file}.webp`;
    const image = (lazy) => element("img", {
      attrs: { src, alt: `${title} · ${caption}`, decoding: "async", loading: lazy ? "lazy" : "eager" }
    });
    const control = button("", () => showDialog(title, image(false), paragraph(caption, "muted")), "gallery-card",
      { "aria-label": `放大查看${title}` });
    control.append(image(true), element("strong", { text: title }), element("span", { text: caption }));
    root.append(control);
  });
}

function renderMetrics(metrics) {
  const root = document.querySelector("#metrics");
  const number = (item) => element("div", {}, element("strong", { text: item.value }), element("span", { text: item.label }));
  const card = (item) => element("article", { className: "metric-card" }, number(item), paragraph(item.note));
  const bar = element("div", { className: "split-bar", attrs: { "aria-hidden": "true" } });
  for (const split of metrics.splits) {
    const segment = element("span");
    segment.style.flexGrow = split.value;
    bar.append(segment);
  }
  const dataset = element("article", { className: "metric-card dataset" },
    element("div", { className: "dataset-stats" }, ...metrics.data.map(number)), bar,
    element("div", { className: "split-labels" },
      ...metrics.splits.map((item) => element("span", { text: `${item.label} ${item.value}` })))
  );
  function gate(title, data, passed) {
    return element("article", { className: "result-card" },
      badge(passed ? "门禁通过" : "发布拦截", passed ? "" : "error"),
      element("h3", { text: `${title} · ${data.passed}/${data.total}` }),
      paragraph(`${data.checks} 项确定性检查通过。${data.summary}`));
  }
  root.replaceChildren(
    element("div", { className: "metric-grid" }, dataset, ...metrics.validation.map(card)),
    element("div", { className: "result-grid" },
      gate("首轮候选回归", metrics.gates.first, false),
      gate("重新审批及回归", metrics.gates.second, true),
      element("article", { className: "result-card" }, badge(metrics.benchmark.status, "warn"),
        element("h3", { text: "Phase 5 · 正式 Benchmark" }), paragraph(metrics.benchmark.note))
    ),
    paragraph("浏览器实测补贴变化为 120 元 → 150 元 → 120 元。发布后原会话曾在历史查询中返回证据不足，独立会话随后查到 120 元。209 项是工程测试结果，模型问答准确率待正式评测。", "results-note muted")
  );
}

const scenarios = [
  ["normal", "知识问答"],
  ["clarify", "主动澄清"],
  ["history", "历史时点"],
  ["permission", "权限隔离"],
  ["conflict", "规则冲突"],
  ["evolution", "知识更新"]
];

const statusLabels = {
  answered: ["已回答", ""],
  needs_clarification: ["需要澄清", "warn"],
  needs_confirmation: ["等待确认", "warn"],
  insufficient_evidence: ["证据不足", "error"]
};

function startDemo(data, metrics) {
  const { turns, sources, permission, conflict } = data;
  let scenario = "normal";
  let clarified = false;
  let history = "published";
  let identity = "operator";
  let flowIndex = 0;
  const area = element("div", { className: "demo-panel", attrs: { id: "scenario-panel" } });
  const heading = element("div", { className: "workbench-bar" },
    element("span", { className: "brand" }, element("img", { attrs: { src: mark, alt: "" } }), "演示工作台"),
    element("span", { className: "workbench-label", text: "预设场景 · 浏览器内运行" })
  );
  const navigation = choices(scenarios, scenario, openScenario, "演示场景", "scenarios");
  demo.replaceChildren(heading, navigation, area);

  function openScenario(id) {
    scenario = id;
    for (const [index, control] of Array.from(navigation.children).entries()) {
      control.setAttribute("aria-pressed", scenarios[index][0] === scenario);
    }
    render();
  }

  function cite(id, index) {
    const source = sources[id];
    return button(`[${index + 1}] ${source.id}`, () => showDialog(
      `证据节选 · ${source.id}`,
      paragraph("合成商家增长规则 · Phase 4 已引用分块", "muted"),
      element("blockquote", { text: source.excerpt }),
      paragraph(source.effective),
      paragraph(`Evidence ID 前缀 ${source.evidenceId}`, "muted")
    ));
  }

  function answer(turn, showQuestion = true) {
    const message = element("article", { className: "message answer" },
      element("div", { className: "answer-head" },
        element("span", { className: "message-label", text: turn.summary ? "Agent · 结果摘要" : "ContextGuard Agent" }),
        badge(...statusLabels[turn.status])),
      paragraph(turn.answer),
      paragraph(`业务时点 ${turn.asOf}`, "as-of")
    );
    if (turn.sources.length) {
      message.append(element("div", { className: "actions" }, ...turn.sources.map(cite)));
    }
    if (!showQuestion) return message;
    return element("div", { className: "conversation" },
      element("div", { className: "message" }, element("span", { className: "message-label", text: "问题" }), paragraph(turn.question)),
      message
    );
  }

  function trace(turn, open = true) {
    const attrs = open ? { open: "" } : {};
    return element("details", { className: "trace", attrs },
      element("summary", { text: "Agent Trace" }),
      paragraph(`Phase 4 可观察事件节选 · Trace ${turn.traceId}…`),
      element("ol", {}, ...turn.trace.map((event) =>
        element("li", { attrs: { value: event.step } },
          element("span", { text: event.label }), element("code", { text: event.event }))))
    );
  }

  function replay(turn) {
    return element("div", { className: "two-pane" }, answer(turn), trace(turn));
  }

  function liveLabel() {
    return paragraph("Recorded Live Execution / 真实运行记录回放", "mode");
  }

  function simulationLabel() {
    return paragraph("Interactive Simulation / 交互式流程演示", "mode simulation");
  }

  function clarification() {
    if (!clarified) {
      return [
        liveLabel(), replay(turns.clarification),
        element("div", { className: "actions docs-links" },
          button("选择商家增长 · 单店首单补贴", () => {
            clarified = true;
            render(true);
          }, "button primary"))
      ];
    }
    return [
      liveLabel(),
      paragraph(turns.clarification.answer, "callout"),
      paragraph("已补充项目和规则，继续回放同一会话的后续回答。", "demo-intro"),
      replay(turns.clarified),
      button("重新体验澄清", () => {
        clarified = false;
        render(true);
      }, "button outline small docs-links")
    ];
  }

  function historical() {
    const selection = choices([
      ["published", "当前规则 · 07-20"],
      ["historical", "历史规则 · 07-13"],
      ["historicalFailed", "查看原会话拒答"]
    ], history, (id) => {
      const selectedIndex = ["published", "historical", "historicalFailed"].indexOf(id);
      history = id;
      render();
      area.querySelectorAll(".segmented button")[selectedIndex].focus();
    }, "选择已记录的查询时点");
    return [
      liveLabel(),
      paragraph("同一发布快照，按业务时点比较答复。7 月 14 日 09:00（+08:00）是新规则生效边界。", "demo-intro"),
      selection, replay(turns[history]),
      paragraph("历史查询曾在原会话返回证据不足，同一快照和时点下，独立会话随后使用旧版证据回答 120 元。这两次运行均保留。", "callout warn")
    ];
  }

  function access() {
    const allowed = identity === "manager";
    const label = element("label", { text: "模拟身份", attrs: { for: "identity" } });
    const select = element("select", { attrs: { id: "identity" } },
      element("option", { text: "商家运营", attrs: { value: "operator" } }),
      element("option", { text: "跨项目经理", attrs: { value: "manager" } }));
    select.value = identity;
    select.addEventListener("change", () => {
      identity = select.value;
      render();
      area.querySelector("select").focus();
    });
    return [
      simulationLabel(),
      element("div", { className: "field" }, label, select),
      element("div", { className: "message" }, paragraph("访问请求 · 查看用户增长项目的知识列表")),
      element("div", { className: `callout ${allowed ? "" : "error"}`, attrs: { role: "status" } },
        allowed ? "项目授权通过。静态演示只显示授权结果。" : `HTTP ${permission.other_project} · 项目权限不足，请求在检索前被拒绝。`),
      paragraph(`Phase 4 真实 API 验证中，受限身份访问他人会话的 Evidence 和 Trace 均返回 ${permission.evidence}。此场景仅包含权限结果摘要。`, "muted")
    ];
  }

  function confirmation() {
    return [
      liveLabel(), replay(turns.conflict),
      element("div", { className: "actions docs-links" },
        button("查看负责人待确认列表", () => showDialog("知识负责人 · 待确认请求",
          liveLabel(),
          element("div", { className: "message docs-links" },
            badge(conflict.state, "warn"), paragraph(turns.conflict.question),
            paragraph("请负责人核对相互冲突的正式规则及来源权威性。"),
            paragraph(`事项 ${conflict.item}… · 关联证据 ${conflict.linkedEvidence} 条 · Trace ${turns.conflict.traceId}…`, "muted")
          )), "button primary"))
    ];
  }

  const flow = [
    { title: "初始正式规则", note: "原会话使用初始正式快照。", action: "提交 150 元修订反馈", turn: "initial" },
    { title: "反馈待审批", note: "已附修订通知。审批前重新问答，仍用当前正式快照。", action: "知识负责人批准变更", turn: "pending" },
    { title: "变更已批准", note: "负责人已核对旧版引文和修订材料。", action: "构建候选快照" },
    { title: "候选已构建", note: "候选 SQLite、向量及关键词索引独立准备。", action: "执行首轮回归" },
    { title: "首轮回归拦截", note: metrics.gates.first.summary, action: "重新提交审批", gate: "first" },
    { title: "候选待重审", note: "重新提交同一修订材料，保留先前失败报告。", action: "重新批准变更" },
    { title: "重审已批准", note: "使用同一基础快照重新构建候选。", action: "重新构建候选快照" },
    { title: "重审候选已就绪", note: "复用同样的五道题和评分门槛。", action: "重新执行回归" },
    { title: "重审回归通过", note: metrics.gates.second.summary, action: "发布候选快照", gate: "second" },
    { title: "新版已正式发布", note: "已切换服务使用的快照，原会话可以重新提问。", action: "原会话重新查询" },
    { title: "原会话采用新版", note: "相同问题随正式快照变化，答案和引用均已更新。", action: "核对历史查询", turn: "published" },
    { title: "历史规则核对", note: "发布后原会话曾返回证据不足，以下为独立会话的实际成功记录。", action: "核对无关项目", turn: "historical" },
    { title: "无关项目核对", note: "用户增长仍返回 20 元。这里只显示记录的答复，省略该项目原文。", action: "执行受控回退", turn: "coupon" },
    { title: "回退已验证", note: "恢复上一套已验收工件。取得新一轮真实 Trace 后确认回到 120 元。", turn: "rollback" }
  ];

  function versionTimeline(index) {
    const current = index === flow.length - 1 ? 2 : index >= 9 ? 1 : 0;
    const stages = [
      ["初始 · 120 元", "m_subsidy-v1 · 初始正式快照"],
      ["发布 · 150 元", "m_subsidy-v2 · 2026-07-14 09:00 +08:00 起"],
      ["回退 · 120 元", "m_subsidy-v1 · 恢复初始快照"]
    ];
    return element("ol", { className: "timeline", attrs: { "aria-label": "知识版本时间线" } },
      ...stages.map(([title, note], i) =>
        element("li", { attrs: i === current ? { "aria-current": "step" } : {} },
          element("strong", { text: title }), element("small", { text: note })))
    );
  }

  function evolution() {
    const step = flow[flowIndex];
    const turn = turns[step.turn];
    const active = flowIndex >= 9 && flowIndex < flow.length - 1 ? "150 元" : "120 元";
    const flowContent = element("div", { className: "flow" });
    const controls = element("article", { className: "flow-step" },
      element("div", { className: "flow-top" },
        element("h3", { text: step.title, attrs: { tabindex: "-1", "data-step-heading": "" } }),
        badge(`正式规则 ${active}`)),
      paragraph(step.note, "muted")
    );
    if (step.gate) {
      const data = metrics.gates[step.gate];
      controls.append(paragraph(
        `${data.checks} 项确定性检查通过 · 真实 Agent ${data.passed}/${data.total} · 报告 ${data.report}…`,
        `callout ${step.gate === "first" ? "error" : ""}`
      ));
    }
    const actions = element("div", { className: "actions" });
    if (step.action) actions.append(button(step.action, () => {
      flowIndex += 1;
      render(true);
    }, "button primary", { "data-advance": "" }));
    if (step.gate === "first") actions.append(button("发布候选快照", () => {}, "button outline", { disabled: "" }));
    actions.append(button("重置演示", () => {
      flowIndex = 0;
      render(true);
    }));
    controls.append(actions);
    flowContent.append(controls);
    if (turn) {
      flowContent.append(liveLabel(), answer(turn, false), trace(turn, false));
    }
    if (flowIndex >= 10) {
      const compare = element("details", { className: "details", attrs: flowIndex === 10 ? { open: "" } : {} },
        element("summary", { text: "比较发布前后的回答与证据" }),
        element("div", { className: "turn-pair docs-links" }, answer(turns.pending, false), answer(turns.published, false)));
      flowContent.append(compare);
    }
    return [
      simulationLabel(),
      paragraph(`第 ${flowIndex + 1} 步 / 共 ${flow.length} 步 · 页面状态依据 Phase 4 审批、回归、发布与回退记录推进。`, "demo-intro"),
      element("div", { className: "two-pane" }, flowContent, versionTimeline(flowIndex))
    ];
  }

  const renderers = {
    normal: () => [liveLabel(), replay(turns.initial)],
    clarify: clarification,
    history: historical,
    permission: access,
    conflict: confirmation,
    evolution
  };

  function render(focus = false) {
    area.replaceChildren(element("div", { className: "demo-inner" }, ...renderers[scenario]()));
    if (focus) area.querySelector("[data-step-heading], button")?.focus({ preventScroll: true });
  }
  render();
  return openScenario;
}

async function readData(file) {
  const response = await fetch(`./assets/data/${file}.json`);
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

renderArchitecture();
renderGallery();
const metrics = document.querySelector("#metrics");
const [replayResult, metricsResult] = await Promise.allSettled([readData("replays"), readData("metrics")]);
try {
  if (metricsResult.status === "rejected") throw metricsResult.reason;
  renderMetrics(metricsResult.value);
} catch {
  metrics.replaceChildren(paragraph("验证指标加载失败，请刷新页面后重试。", "loading"));
} finally {
  metrics.setAttribute("aria-busy", "false");
}

try {
  if (replayResult.status === "rejected") throw replayResult.reason;
  if (metricsResult.status === "rejected") throw metricsResult.reason;
  const openScenario = startDemo(replayResult.value, metricsResult.value);
  for (const link of document.querySelectorAll("[data-open-demo]")) {
    link.addEventListener("click", () => openScenario(link.dataset.openDemo));
  }
} catch {
  demo.replaceChildren(paragraph("演示数据加载失败，请通过 HTTP 访问网站并刷新。", "loading"));
} finally {
  demo.setAttribute("aria-busy", "false");
}
