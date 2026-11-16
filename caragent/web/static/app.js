/* ══════════════════════════════════════════════════════════════
   小车 agent · 前端
   职责：发消息 / 渲染事件流 / 给出人工介入的按钮
   不做任何推理——所有决策在后端。
   ══════════════════════════════════════════════════════════════ */

const $ = (id) => document.getElementById(id);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const chatEl = $("chat");
const inputEl = $("input");
const sendBtn = $("send");

/* ---------- 状态 ---------- */
const state = {
  busy: false,
  assistant: null,        // 正在流式的气泡 {el, text}
  thinking: "",
  activity: [],           // [{id,name,args,status,duration,summary,result}]
  confirm: null,          // {request_id, timer, deadline}
  startedAt: 0,
  elapsedTimer: null,
};

/* ══════════════════ 渲染：对话 ══════════════════ */
function scrollChat() { chatEl.scrollTop = chatEl.scrollHeight; }

function makeMessage(role, text = "") {
  const wrap = document.createElement("div");
  wrap.className = `msg ${role}`;

  const avatar = document.createElement("div");
  avatar.className = "avatar";
  avatar.textContent = role === "user" ? "你" : role === "system" ? "!" : "◈";

  const col = document.createElement("div");
  col.className = "col";
  const who = document.createElement("div");
  who.className = "who";
  who.textContent = role === "user" ? "你" : role === "system" ? "系统" : "agent";
  const body = document.createElement("div");
  body.className = "body";
  body.textContent = text;

  col.appendChild(who);
  col.appendChild(body);
  wrap.appendChild(avatar);
  wrap.appendChild(col);
  chatEl.appendChild(wrap);
  scrollChat();
  return { wrap, body, col };
}

function ensureAssistant() {
  if (!state.assistant) {
    const m = makeMessage("assistant", "");
    m.wrap.classList.add("streaming");
    state.assistant = { ...m, text: "" };
  }
  return state.assistant;
}

function closeAssistant() {
  if (state.assistant) state.assistant.wrap.classList.remove("streaming");
  state.assistant = null;
}

function addUserMessage(text, nImages = 0) {
  const m = makeMessage("user", text);
  if (nImages > 0) {
    const t = document.createElement("div");
    t.className = "thumbs";
    const img = document.createElement("img");
    img.src = "/api/frame?t=" + Date.now();
    img.alt = "当时画面";
    t.appendChild(img);
    m.col.appendChild(t);
  }
}

/* 三段式报错：发生了什么 / 细节 / 下一步 */
function addErrorCard(message, detail, hint) {
  const wrap = document.createElement("div");
  wrap.className = "msg system";
  const avatar = document.createElement("div");
  avatar.className = "avatar";
  avatar.textContent = "!";
  const col = document.createElement("div");
  col.className = "col";
  const who = document.createElement("div");
  who.className = "who";
  who.textContent = "系统";
  const body = document.createElement("div");
  body.className = "body";
  const card = document.createElement("div");
  card.className = "err-card";

  const row = (k, v, cls = "") => {
    if (!v) return;
    const line = document.createElement("div");
    line.className = "line";
    const kk = document.createElement("div");
    kk.className = "k";
    kk.textContent = k;
    const vv = document.createElement("div");
    vv.className = "v " + cls;
    vv.textContent = v;
    line.appendChild(kk);
    line.appendChild(vv);
    card.appendChild(line);
  };
  row("发生了什么", message);
  row("细节", detail);
  row("下一步", hint, "hint");

  body.appendChild(card);
  col.appendChild(who);
  col.appendChild(body);
  wrap.appendChild(avatar);
  wrap.appendChild(col);
  chatEl.appendChild(wrap);
  scrollChat();
}

/* ══════════════════ 渲染：活动轨迹 ══════════════════ */
function renderActivity() {
  const list = $("activity");
  $("act-count").textContent = String(state.activity.length);
  if (!state.activity.length) {
    list.innerHTML = '<li class="empty">agent 还没有执行过工具</li>';
    return;
  }
  list.innerHTML = "";
  state.activity.forEach((a, i) => {
    const li = document.createElement("li");
    li.className = `act ${a.status}`;
    if (a.open) li.classList.add("open");

    const head = document.createElement("div");
    head.className = "act-head";
    head.innerHTML = `
      <span class="idx">${String(i + 1).padStart(2, "0")}</span>
      <span class="sdot"></span>
      <span class="name">${esc(a.name)}</span>
      <span class="sum">${esc(a.summary || (a.status === "running" ? "执行中…" : ""))}</span>
      <span class="dur">${a.duration != null ? a.duration.toFixed(2) + "s" : ""}</span>`;
    head.onclick = () => { a.open = !a.open; renderActivity(); };

    const body = document.createElement("div");
    body.className = "act-body";
    body.innerHTML = `<div class="lbl">参数</div><pre>${esc(JSON.stringify(a.args ?? {}, null, 2))}</pre>`;
    if (a.result) {
      body.innerHTML += `<div class="lbl">结果</div><pre>${esc(JSON.stringify(a.result, null, 2))}</pre>`;
    }
    li.appendChild(head);
    li.appendChild(body);
    list.appendChild(li);
  });
}

function toolCall(callId, name, args) {
  if (state.activity.some((x) => x.id === callId)) return;
  state.activity.push({ id: callId, name, args, status: "running", summary: "执行中…" });
  renderActivity();
  $("activity").scrollTop = $("activity").scrollHeight;
}

function toolResult(callId, result, duration) {
  const a = state.activity.find((x) => x.id === callId);
  if (!a) return;
  a.status = result && result.ok === false ? "bad" : "ok";
  a.summary = result?.summary || "";
  a.result = result;
  a.duration = duration;
  renderActivity();
}

/* ══════════════════ 渲染：车况与 HUD ══════════════════ */
function renderStatus(d) {
  const st = $("pill-state");
  if (d.startup_error) {
    st.className = "pill is-bad";
    st.innerHTML = '<i class="dot"></i>启动失败';
  } else if (state.busy) {
    st.className = "pill is-busy";
    st.innerHTML = '<i class="dot"></i>执行中';
  } else {
    st.className = "pill " + (d.ready ? "is-ok" : "is-bad");
    st.innerHTML = `<i class="dot"></i>${d.ready ? "就绪" : "未就绪"}`;
  }
  const link = $("pill-link");
  link.textContent = "链路 " + (d.link === "zmq" ? "实车" : "仿真");
  const vis = $("pill-vision");
  vis.textContent = "视觉 " + (d.supports_vision ? "开" : "关");
  vis.title = d.notes || "";
  $("model-info").textContent = d.provider ? `${d.provider}/${d.model}` : "…";
  if (d.startup_error) addErrorCard("后端启动失败", d.startup_error, "检查 DEEPSEEK_API_KEY 与网络，或先用 CARAGENT_LLM_PROVIDER=fake 起前端。");
}

function renderTelemetry(s) {
  if (!s || !s.pose_m) return;
  const v = s.velocity?.linear_mps ?? 0;
  const w = s.velocity?.angular_rps ?? 0;
  const front = s.clearance_m?.front;
  const left = s.clearance_m?.left;
  const right = s.clearance_m?.right;

  $("v-speed").textContent = v.toFixed(2);
  $("v-wspeed").textContent = w.toFixed(2);
  $("v-pos").textContent = `${s.pose_m.x.toFixed(2)}, ${s.pose_m.y.toFixed(2)}`;
  $("v-yaw").textContent = s.pose_m.yaw_deg.toFixed(0);
  $("v-front").textContent = front == null ? "无回波" : front.toFixed(2);
  $("v-sides").textContent = `${left == null ? "–" : left.toFixed(1)} / ${right == null ? "–" : right.toFixed(1)}`;

  const fv = $("v-front").parentElement;
  fv.classList.toggle("is-danger", front != null && front < 0.35);
  fv.classList.toggle("is-warn", front != null && front >= 0.35 && front < 0.8);

  // HUD
  $("hud-speed").textContent = Math.abs(v).toFixed(2);
  $("hud-clear").textContent = front == null ? "—" : front.toFixed(2);
  const pct = front == null ? 100 : Math.max(0, Math.min(100, (front / 2.0) * 100));
  $("hud-bar").style.width = pct + "%";
  $("hud-time").textContent = new Date().toLocaleTimeString("zh-CN", { hour12: false });
}

/* ══════════════════ 轮询 ══════════════════ */
async function pollStatus() {
  try {
    const r = await fetch("/api/status");
    if (!r.ok) return;
    const d = await r.json();
    renderStatus(d);
    renderTelemetry(d.snapshot);
  } catch (e) {
    console.warn("状态轮询失败", e);
    $("pill-link").className = "pill is-bad";
  }
}

async function pollFrame() {
  try {
    const r = await fetch("/api/frame", { cache: "no-store" });
    if (r.status === 204) return;
    const blob = await r.blob();
    $("frame").src = URL.createObjectURL(blob);
    $("frame-empty").style.display = "none";
  } catch (_) { /* 忽略 */ }
}

/* ══════════════════ 忙碌状态 ══════════════════ */
function setBusy(v, label = "正在执行…") {
  state.busy = v;
  sendBtn.disabled = v;
  $("busy-banner").hidden = !v;
  if (v) {
    $("busy-text").textContent = label;
    state.startedAt = Date.now();
    clearInterval(state.elapsedTimer);
    state.elapsedTimer = setInterval(() => {
      $("busy-elapsed").textContent = ((Date.now() - state.startedAt) / 1000).toFixed(1) + "s";
    }, 100);
    pollStatus();
  } else {
    clearInterval(state.elapsedTimer);
    $("busy-elapsed").textContent = "";
    pollStatus();
  }
}

/* ══════════════════ Toast ══════════════════ */
function toast(message, hint = "") {
  const t = document.createElement("div");
  t.className = "toast";
  t.textContent = message;
  if (hint) {
    const h = document.createElement("div");
    h.className = "hint";
    h.textContent = hint;
    t.appendChild(h);
  }
  $("toasts").appendChild(t);
  setTimeout(() => { t.style.opacity = "0"; t.style.transition = "opacity .4s"; }, 5200);
  setTimeout(() => t.remove(), 5800);
}

/* ══════════════════ 历史回放 ══════════════════ */
function renderHistoryItems(items) {
  if (!items || !items.length) return false;
  chatEl.innerHTML = "";
  state.activity = [];
  for (const it of items) {
    if (it.kind === "user") addUserMessage(it.text);
    else if (it.kind === "assistant") makeMessage("assistant", it.text);
    else if (it.kind === "tool_call") {
      state.activity.push({
        id: it.call_id, name: it.name, args: it.args, status: "unknown",
        summary: "结果未记录（页面在执行中途打开时会这样）",
      });
    } else if (it.kind === "tool_result") {
      const a = state.activity.find((x) => x.id === it.call_id);
      if (a) {
        a.status = it.ok === false ? "bad" : "ok";
        a.summary = (it.text || "").split("\n")[0].slice(0, 80);
        a.result = { text: it.text };
      }
    }
  }
  renderActivity();
  closeAssistant();
  return true;
}

async function loadHistory() {
  try {
    const r = await fetch("/api/history");
    if (!r.ok) return false;
    return renderHistoryItems((await r.json()).history || []);
  } catch (_) {
    return false;
  }
}

/* ══════════════════ 事件流 ══════════════════ */
function handleEvent(ev) {
  const d = ev.data || {};
  switch (ev.type) {
    case "status":
      renderStatus(d);
      if (d.snapshot) renderTelemetry(d.snapshot);
      break;

    case "user":
      setBusy(true, "agent 正在处理…");
      closeAssistant();
      break;

    case "thinking_delta":
      state.thinking += d.text || "";
      $("thinking-bar").hidden = false;
      $("thinking-text").textContent = state.thinking;
      $("thinking-text").scrollTop = $("thinking-text").scrollHeight;
      break;

    case "assistant_delta": {
      const a = ensureAssistant();
      a.text += d.text || "";
      a.body.textContent = a.text;
      scrollChat();
      setBusyLabel("agent 正在输出…");
      break;
    }

    case "assistant": {
      const a = ensureAssistant();
      a.body.textContent = d.text || "";
      closeAssistant();
      break;
    }

    case "tool_call":
      toolCall(d.call_id, d.name, d.args);
      setBusyLabel(`执行 ${d.name} …`);
      break;

    case "tool_result":
      toolResult(d.call_id, d.result, d.duration_s);
      break;

    case "confirm_request":
      showConfirm(d);
      setBusyLabel("等待你确认…");
      break;

    case "confirm_resolved":
      hideConfirm();
      break;

    case "question_request":
      showQuestion(d);
      break;

    case "question_resolved":
      break;

    case "error":
      addErrorCard(d.message, d.detail, d.hint);
      if (d.hint) toast(d.message, d.hint);
      break;

    case "done":
      setBusy(false);
      closeAssistant();
      state.thinking = "";
      $("thinking-bar").hidden = true;
      $("thinking-text").textContent = "";
      // SSE 没有重放：中途打开的页面可能漏事件，收尾时以服务端历史为准
      loadHistory();
      break;
  }
}

function setBusyLabel(t) { if (state.busy) $("busy-text").textContent = t; }

function connectEvents() {
  const es = new EventSource("/api/events");
  es.onmessage = (m) => {
    try { handleEvent(JSON.parse(m.data)); } catch (e) { console.warn("bad event", m.data); }
  };
  es.onerror = () => {
    $("pill-link").classList.add("is-bad");
    setTimeout(pollStatus, 1500);
  };
  es.onopen = () => pollStatus();
}

/* ══════════════════ 确认弹窗 ══════════════════ */
function showConfirm(d) {
  hideConfirm();
  const timeout = d.timeout_s || 60;
  state.confirm = { request_id: d.request_id, timer: null, deadline: Date.now() + timeout * 1000 };

  $("modal-summary").textContent = d.summary || "动作超出安全阈值";
  $("modal-args").textContent = JSON.stringify({ tool: d.name, args: d.args }, null, 2);

  // 把最近 3 步放进弹窗：让操作员带着上下文决策
  const ctx = $("modal-context");
  ctx.innerHTML = "";
  const recent = state.activity.filter((a) => a.status !== "running").slice(-3);
  if (!recent.length) {
    const li = document.createElement("li");
    li.textContent = "（这是本轮第一个动作）";
    ctx.appendChild(li);
  } else {
    recent.forEach((a) => {
      const li = document.createElement("li");
      li.textContent = `${a.name} · ${a.summary || ""}`.slice(0, 90);
      ctx.appendChild(li);
    });
  }

  $("modal").classList.remove("hidden");
  const bar = $("modal-bar");
  bar.style.transition = "none";
  bar.style.width = "100%";
  requestAnimationFrame(() => {
    bar.style.transition = `width ${timeout}s linear`;
    bar.style.width = "0%";
  });

  state.confirm.timer = setInterval(() => {
    const left = Math.max(0, (state.confirm.deadline - Date.now()) / 1000);
    $("modal-timer").textContent = left > 0 ? `${left.toFixed(0)}s 后自动拒绝` : "已超时";
    if (left <= 0) hideConfirm();
  }, 250);
  $("modal-timer").textContent = `${timeout.toFixed(0)}s 后自动拒绝`;
}

function hideConfirm() {
  if (state.confirm?.timer) clearInterval(state.confirm.timer);
  state.confirm = null;
  $("modal").classList.add("hidden");
}

async function answerConfirm(approved) {
  if (!state.confirm) return;
  const rid = state.confirm.request_id;
  hideConfirm();
  try {
    await fetch("/api/confirm", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ request_id: rid, approved }),
    });
  } catch (_) { toast("确认请求发送失败", "检查后端是否还在运行"); }
}

/* ══════════════════ 提问卡片 ══════════════════ */
function showQuestion(d) {
  const wrap = document.createElement("div");
  wrap.className = "ask";
  const q = document.createElement("div");
  q.className = "q";
  q.textContent = "❓ " + (d.question || "");
  wrap.appendChild(q);

  const send = async (answer) => {
    try {
      await fetch("/api/answer", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ request_id: d.request_id, answer }),
      });
    } catch (_) { toast("回答发送失败"); }
    wrap.remove();
  };

  if (d.options?.length) {
    const opts = document.createElement("div");
    opts.className = "opts";
    d.options.forEach((o) => {
      const b = document.createElement("button");
      b.textContent = o;
      b.onclick = () => send(o);
      opts.appendChild(b);
    });
    wrap.appendChild(opts);
  }

  const free = document.createElement("input");
  free.placeholder = "或者直接输入回答后回车…";
  free.onkeydown = (e) => { if (e.key === "Enter") send(free.value); };
  wrap.appendChild(free);

  chatEl.appendChild(wrap);
  scrollChat();
  free.focus();
}

/* ══════════════════ 交互 ══════════════════ */
const QUICK = ["沿走廊直行到尽头", "绕开前方的障碍", "停下并告诉我你看到了什么", "你能看到什么？"];

function renderQuick() {
  QUICK.forEach((q) => {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = q;
    b.onclick = () => { inputEl.value = q; $("composer").requestSubmit(); };
    $("quick-prompts").appendChild(b);
  });
}

$("composer").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = inputEl.value.trim();
  if (!text || state.busy) return;
  inputEl.value = "";
  state.thinking = "";
  $("thinking-bar").hidden = true;
  try {
    const r = await fetch("/api/chat", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, attach_image: $("attach-image").checked }),
    });
    if (!r.ok) {
      toast("发送失败", await r.text());
      return;
    }
    setBusy(true, "agent 正在处理…");
  } catch (err) {
    toast("发送失败", "后端没有响应，检查服务是否还在运行");
  }
});

inputEl.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    $("composer").requestSubmit();
  }
});

$("btn-estop").onclick = async () => {
  try { await fetch("/api/estop", { method: "POST" }); } catch (_) { /* 忽略 */ }
  setBusy(false);
  toast("已急停", "车已停止接收新动作；需要继续请再发指令");
};

$("btn-reset").onclick = async () => {
  try {
    const r = await fetch("/api/reset", { method: "POST" });
    if (r.ok) {
      chatEl.innerHTML = "";
      state.activity = [];
      renderActivity();
      closeAssistant();
      greet();
    }
  } catch (_) { /* 忽略 */ }
};

$("modal-allow").onclick = () => answerConfirm(true);
$("modal-deny").onclick = () => answerConfirm(false);

$("thinking-toggle").onclick = () => $("thinking-bar").classList.toggle("open");

document.addEventListener("keydown", (e) => {
  if (e.code === "Space" && document.activeElement !== inputEl) {
    e.preventDefault();
    $("btn-estop").click();
  } else if (e.code === "Escape" && state.confirm) {
    answerConfirm(false);
  }
});

/* ══════════════════ 前端错误不再静默 ══════════════════ */
window.addEventListener("error", (e) => {
  console.error(e.error || e.message);
  addErrorCard("界面脚本出错", `${e.message} @ ${e.filename}:${e.lineno}`, "这是前端 bug。把这条信息发给开发者即可。");
});
window.addEventListener("unhandledrejection", (e) => {
  console.error(e.reason);
  toast("请求失败", String(e.reason?.message || e.reason || ""));
});

/* ══════════════════ 启动 ══════════════════ */
function greet() {
  makeMessage(
    "assistant",
    "我是小车 agent。告诉我目的地或要做的动作——我会先看画面和车况，再小步移动、每步确认。\n按 空格 可随时急停。"
  );
}

async function boot() {
  const injected = window.__CARAGENT_BOOT__ || null;

  renderQuick();
  if (injected) {
    // 服务端已经把状态/车况/历史塞进 HTML 了：同步渲染，首屏没有占位符闪烁
    renderStatus(injected.status || {});
    if (injected.snapshot) renderTelemetry(injected.snapshot);
  }
  renderActivity();
  connectEvents();          // 先连事件流，别漏掉用户刚好发起的动作

  // 刷新时如果还有待确认的请求，把弹窗复原（否则用户不知道 agent 在等他）
  const pend = injected?.pending?.request;
  if (pend) showConfirm(pend);

  const hadHistory = injected && injected.history
    ? renderHistoryItems(injected.history)
    : await loadHistory();
  if (!hadHistory) greet(); // 只有"空对话"才显示欢迎语

  pollStatus();
  pollFrame();
  setInterval(pollStatus, 2000);
  setInterval(pollFrame, 450);
}

boot();
