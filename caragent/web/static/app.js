/* ══════════════════════════════════════════════════════════════
   UGV-AGENT · 前端
   只做三件事：发指令、渲染事件、给人工介入的按钮。
   所有决策在后端；这里不推断任何东西。
   ══════════════════════════════════════════════════════════════ */

const $ = (id) => document.getElementById(id);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const CHAT_WINDOW = 5;          // 终端里默认保留几条消息
const FLASH_MS = 1800;          // 遥测字段高亮时长
const BEV_SPAN_M = 8;           // 小地图覆盖范围（米）
const DEFAULT_STOP_FRONT = 0.2; // 安全阈值（米）兜底，启动后由后端配置覆盖

const state = {
  busy: false,
  stopFront: DEFAULT_STOP_FRONT,
  slowFront: 0.6,
  assistant: null,              // {el, textEl, text}
  thinking: "",
  activity: [],                 // [{id,name,args,status,duration,summary,result,shot}]
  chatItems: [],                // [{el}]
  confirm: null,
  poses: [],                    // [{x,y,yaw,t}] 最近路径
  startedAt: 0,
  elapsedTimer: null,
  expandAll: false,
};

/* ══════════════ 对话 ══════════════ */
function chatScroll() { const c = $("chat"); c.scrollTop = c.scrollHeight; }

function pushChatItem(el) {
  state.chatItems.push({ el });
  chatScroll();
  applyChatWindow();
}

function applyChatWindow() {
  const items = state.chatItems;
  const over = items.length > CHAT_WINDOW;
  // 旧的收起
  items.forEach((it, i) => {
    const hidden = !state.expandAll && over && i < items.length - CHAT_WINDOW;
    it.el.hidden = hidden;
  });
  let more = $("chat").querySelector(".more");
  if (over && !state.expandAll) {
    if (!more) {
      more = document.createElement("button");
      more.className = "more";
      more.onclick = () => { state.expandAll = true; applyChatWindow(); };
      $("chat").prepend(more);
    }
    more.textContent = `更早 ${items.length - CHAT_WINDOW} 条`;
    more.hidden = false;
  } else if (more) {
    more.hidden = true;
  }
}

function makeMsg(role, text) {
  const wrap = document.createElement("div");
  wrap.className = `msg ${role}`;
  const who = document.createElement("div");
  who.className = "who";
  who.textContent = role === "user" ? "OPERATOR" : role === "agent" ? "AGENT" : "SYSTEM";
  const txt = document.createElement("div");
  txt.className = "txt";
  txt.textContent = text || "";
  wrap.appendChild(who);
  wrap.appendChild(txt);
  $("chat").appendChild(wrap);
  pushChatItem(wrap);
  return { el: wrap, txt };
}

function ensureAssistant() {
  if (!state.assistant) {
    const m = makeMsg("agent", "");
    m.el.classList.add("streaming");
    state.assistant = { ...m, text: "" };
  }
  return state.assistant;
}

function closeAssistant() {
  if (state.assistant) state.assistant.el.classList.remove("streaming");
  state.assistant = null;
}

function addSystemError(message, detail, hint) {
  const wrap = document.createElement("div");
  wrap.className = "msg sys";
  wrap.innerHTML = `
    <div class="who">SYSTEM</div>
    <div class="err">
      <div class="row"><div class="k">事件</div><div class="v">${esc(message)}</div></div>
      ${detail ? `<div class="row"><div class="k">细节</div><div class="v">${esc(detail)}</div></div>` : ""}
      ${hint ? `<div class="row"><div class="k">下一步</div><div class="v hint">${esc(hint)}</div></div>` : ""}
    </div>`;
  $("chat").appendChild(wrap);
  pushChatItem(wrap);
}

/* ══════════════ 活动轨迹 ══════════════ */
function renderActivity() {
  const list = $("activity");
  $("act-count").textContent = String(state.activity.length);
  if (!state.activity.length) {
    list.innerHTML = '<li class="empty">暂无执行记录</li>';
    return;
  }
  list.innerHTML = "";
  state.activity.forEach((a, i) => {
    const li = document.createElement("li");
    li.className = `ev ${a.status}`;
    if (a.open) li.classList.add("open");

    const head = document.createElement("div");
    head.className = "ev-head";
    head.innerHTML = `
      <span class="idx">${String(i + 1).padStart(2, "0")}</span>
      <span class="sd"></span>
      <span class="nm">${esc(a.name)}</span>
      <span class="sm">${esc(a.summary || (a.status === "run" ? "执行中…" : ""))}</span>
      <span class="du">${a.duration != null ? a.duration.toFixed(2) + "s" : ""}</span>`;
    head.onclick = () => { a.open = !a.open; renderActivity(); };

    const body = document.createElement("div");
    body.className = "ev-body";
    body.innerHTML = `<div class="lbl">参数</div><pre>${esc(JSON.stringify(a.args ?? {}, null, 2))}</pre>`;
    if (a.result) {
      body.innerHTML += `<div class="lbl">结果</div><pre>${esc(JSON.stringify(a.result, null, 2))}</pre>`;
    }
    if (a.shot) {
      body.innerHTML += `<div class="lbl">当时画面</div><img class="ev-shot" alt="car_look 当时的画面" src="${esc(a.shot)}" />`;
    }
    li.appendChild(head);
    li.appendChild(body);
    list.appendChild(li);
  });
}

function toolCall(callId, name, args) {
  if (state.activity.some((x) => x.id === callId)) return;
  state.activity.push({ id: callId, name, args, status: "run", summary: "执行中…" });
  renderActivity();
}

function toolResult(callId, result, duration) {
  const a = state.activity.find((x) => x.id === callId);
  if (!a) return;
  a.status = result && result.ok === false ? "bad" : "ok";
  a.summary = result?.summary || "";
  a.result = result;
  a.duration = duration;
  // 工具真的带了图（car_look）才贴缩略图，服务端按 call_id 存的是当时那一帧
  if (result?.images > 0 && a.name === "car_look") {
    a.shot = `/api/frame/${encodeURIComponent(callId)}.jpg`;
  }
  renderActivity();
}

/* ══════════════ 遥测 ══════════════ */
function setCell(id, text) {
  const el = $(id);
  if (el) el.textContent = text;
}

function flashCells(ids) {
  ids.forEach((id) => {
    const el = $(id);
    if (!el) return;
    el.classList.add("flash");
    clearTimeout(el._flashT);
    el._flashT = setTimeout(() => el.classList.remove("flash"), FLASH_MS);
  });
}

/** 把 agent 的文字结论锚定到仪表：提到哪个字段就闪哪个读数 */
const FIELD_RULES = [
  { re: /净空|障碍|前方|距离|空间/, ids: ["tel-front", "tel-sides"] },
  { re: /速度|车速|m\/s/, ids: ["tel-speed"] },
  { re: /角速度|转向|转弯|rad\/s/, ids: ["tel-wspeed"] },
  { re: /位置|坐标|走了|前进|后退/, ids: ["tel-pos"] },
  { re: /朝向|角度|方向|对准/, ids: ["tel-yaw"] },
];

function anchorToInstruments(text) {
  const hit = [];
  FIELD_RULES.forEach((r) => { if (r.re.test(text)) hit.push(...r.ids); });
  if (hit.length) flashCells([...new Set(hit)]);
}

function clearanceClass(m) {
  if (m == null) return "";
  if (m < state.stopFront) return "bad";
  if (m < state.slowFront) return "warn";
  return "ok";
}

/** 阈值/限幅由后端配置决定，前端不写死（换配置不用改 JS） */
function applyConfig(c) {
  if (!c) return;
  if (typeof c.stop_front_m === "number") state.stopFront = c.stop_front_m;
  if (typeof c.slow_front_m === "number") state.slowFront = c.slow_front_m;
  const th = $("hud-thresh");
  if (th) th.title = `安全阈值 ${state.stopFront} m`;
}

function renderTelemetry(s) {
  if (!s || !s.pose_m) return;
  const v = s.velocity?.linear_mps ?? 0;
  const w = s.velocity?.angular_rps ?? 0;
  const front = s.clearance_m?.front;
  const left = s.clearance_m?.left;
  const right = s.clearance_m?.right;
  // 前向走廊（path.front_m）才是“能否直行”的判据；宽锥角 front 保留作参考
  const path = s.path || {};
  const hasPath = Object.prototype.hasOwnProperty.call(path, "front_m");
  const frontGap = hasPath ? (path.front_m == null ? Infinity : path.front_m) : front;

  setCell("v-speed", v.toFixed(2));
  setCell("v-wspeed", w.toFixed(2));
  setCell("v-pos", `${s.pose_m.x.toFixed(2)} ${s.pose_m.y.toFixed(2)}`);
  setCell("v-yaw", s.pose_m.yaw_deg.toFixed(0));
  setCell("v-front", frontGap == null || !Number.isFinite(frontGap) ? "—" : frontGap.toFixed(2));
  const frontCell = $("tel-front");
  if (frontCell) {
    const at = s.clearance_at_deg?.front;
    frontCell.title = `车体走廊净空；宽锥角最近点 ${front == null ? "—" : front.toFixed(2)} m` +
      (at != null ? ` @ ${at >= 0 ? "+" : ""}${Math.round(at)}°` : "");
  }
  setCell("v-sides", `${left == null ? "—" : left.toFixed(1)} / ${right == null ? "—" : right.toFixed(1)}`);

  const cls = clearanceClass(frontGap);
  const cf = $("tel-front"), cs = $("tel-sides");
  cf.classList.toggle("bad", cls === "bad");
  cf.classList.toggle("warn", cls === "warn");
  const sideMin = Math.min(
    typeof left === "number" ? left : Infinity,
    typeof right === "number" ? right : Infinity,
  );
  cs.classList.toggle("warn", sideMin < state.slowFront);
  cs.classList.toggle("bad", sideMin < state.stopFront);

  // HUD
  $("hud-speed").textContent = Math.abs(v).toFixed(2);
  $("hud-front").textContent = frontGap == null || !Number.isFinite(frontGap) ? "—" : frontGap.toFixed(2);
  $("hud-left").textContent = left == null ? "—" : left.toFixed(1);
  $("hud-right").textContent = right == null ? "—" : right.toFixed(1);
  const bar = $("hud-bar");
  bar.style.width = `${frontGap == null || !Number.isFinite(frontGap) ? 100 : Math.max(0, Math.min(100, (frontGap / 2) * 100))}%`;
  bar.className = cls;
  // 阈值线位置：stop / 2m 满量程
  $("hud-thresh").style.left = `${(state.stopFront / 2) * 100}%`;
  $("hud-time").textContent = new Date().toLocaleTimeString("zh-CN", { hour12: false });

  // 相机标定/去畸变状态（只显示真实拿到的信息）
  const cam = s.camera || null;
  const camEl = $("hud-cam");
  if (camEl) {
    const bits = [];
    if (cam?.undistorted) bits.push("已校正");
    if (cam?.fov_x_deg) bits.push(`FOV ${Math.round(cam.fov_x_deg)}°`);
    camEl.textContent = bits.join(" · ");
  }

  // 路径历史
  state.poses.push({ x: s.pose_m.x, y: s.pose_m.y, yaw: (s.pose_m.yaw_deg * Math.PI) / 180 });
  if (state.poses.length > 320) state.poses.shift();
  drawBev(s);
}

/* ══════════════ 俯视小地图 ══════════════ */
function drawBev(s) {
  const cv = $("bev");
  if (!cv || !cv.getContext) return;
  const ctx = cv.getContext("2d");
  const W = cv.width, H = cv.height, cx = W / 2, cy = H / 2;
  const scale = W / BEV_SPAN_M;          // 米 -> 像素
  ctx.clearRect(0, 0, W, H);

  // 网格（1m）
  ctx.strokeStyle = "rgba(255,255,255,0.07)";
  ctx.lineWidth = 1;
  for (let g = -BEV_SPAN_M / 2; g <= BEV_SPAN_M / 2; g += 1) {
    const p = cx + g * scale, q = cy + g * scale;
    ctx.beginPath(); ctx.moveTo(p, 0); ctx.lineTo(p, H); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(0, q); ctx.lineTo(W, q); ctx.stroke();
  }

  const yaw = (s.pose_m.yaw_deg * Math.PI) / 180;
  const cos = Math.cos(yaw), sin = Math.sin(yaw);
  const toLocal = (p) => {
    const dx = p.x - s.pose_m.x, dy = p.y - s.pose_m.y;
    const fx = cos * dx + sin * dy;        // 前向
    const fy = -sin * dx + cos * dy;       // 左向
    return [cx + fy * scale, cy - fx * scale];
  };

  // 路径
  if (state.poses.length > 1) {
    ctx.strokeStyle = "rgba(255,255,255,0.30)";
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    state.poses.forEach((p, i) => {
      const [px, py] = toLocal(p);
      i === 0 ? ctx.moveTo(px, py) : ctx.lineTo(px, py);
    });
    ctx.stroke();
  }

  // 机器人：朝上的三角
  ctx.fillStyle = "rgba(255,255,255,0.82)";
  ctx.beginPath();
  ctx.moveTo(cx, cy - 7);
  ctx.lineTo(cx - 5, cy + 5);
  ctx.lineTo(cx + 5, cy + 5);
  ctx.closePath();
  ctx.fill();
}

/* ══════════════ 轮询 ══════════════ */
let lastRtt = null;

async function pollStatus() {
  try {
    const t0 = performance.now();
    const r = await fetch("/api/status");
    if (!r.ok) return;
    const d = await r.json();
    lastRtt = performance.now() - t0;
    applyConfig(d.config);
    renderStatus(d);
    renderTelemetry(d.snapshot);
    renderLink(d);
  } catch (e) {
    console.warn("状态轮询失败", e);
    $("stat-link").textContent = "链路 —";
  }
}

async function pollFrame() {
  try {
    const r = await fetch("/api/frame", { cache: "no-store" });
    if (r.status === 204) return;
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    const img = $("frame");
    if (img.dataset.url) URL.revokeObjectURL(img.dataset.url);
    img.dataset.url = url;
    img.src = url;
    $("frame-empty").hidden = true;
  } catch (_) { /* 忽略 */ }
}

/* ══════════════ 状态栏 ══════════════ */
function renderStatus(d) {
  const st = $("stat-state");
  const label = $("stat-state-text");
  if (d.startup_error) {
    st.className = "stat bad"; label.textContent = "启动失败";
  } else if (state.busy || d.busy) {
    st.className = "stat busy"; label.textContent = "执行中";
  } else if (d.ready) {
    st.className = "stat ok"; label.textContent = "就绪";
  } else {
    st.className = "stat bad"; label.textContent = "未就绪";
  }
  const mode = d.link === "zmq" ? "实车" : "仿真";
  $("stat-mode").textContent = mode;
  $("hud-mode").textContent = mode;
  const sel = $("reasoning-effort");
  if (sel && d.reasoning_effort && sel.value !== d.reasoning_effort
      && document.activeElement !== sel) {
    sel.value = d.reasoning_effort;
  }
  if (d.startup_error) {
    addSystemError("后端启动失败", d.startup_error,
      "检查 DEEPSEEK_API_KEY 与网络；或用 CARAGENT_LLM_PROVIDER=fake 先验证界面链路。");
  }
}

/** 链路时效：实车用观测年龄，仿真显示"本地"，都拿不到就不编数字 */
function renderLink(d) {
  const el = $("stat-link");
  const age = d.snapshot?.age_s ?? d.snapshot?.extra?.age_s;
  if (d.link !== "zmq") {
    el.textContent = "链路 本地";
    return;
  }
  if (typeof age === "number") {
    el.textContent = `链路 ${Math.round(age * 1000)} ms`;
  } else if (lastRtt != null) {
    el.textContent = `链路 ${Math.round(lastRtt)} ms`;
  } else {
    el.textContent = "链路 —";
  }
}

/* ══════════════ 忙碌 ══════════════ */
function setBusy(v, label = "正在执行…") {
  state.busy = v;
  $("send").disabled = v;
  $("busy-banner").hidden = !v;
  if (v) {
    $("busy-text").textContent = label;
    state.startedAt = Date.now();
    clearInterval(state.elapsedTimer);
    state.elapsedTimer = setInterval(() => {
      $("busy-elapsed").textContent = ((Date.now() - state.startedAt) / 1000).toFixed(1) + "s";
    }, 100);
  } else {
    clearInterval(state.elapsedTimer);
    $("busy-elapsed").textContent = "";
  }
  pollStatus();
}

/* ══════════════ Toast ══════════════ */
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

/* ══════════════ 历史回放 ══════════════ */
function renderHistoryItems(items) {
  if (!items || !items.length) return false;
  $("chat").innerHTML = "";
  state.chatItems = [];
  state.activity = [];
  for (const it of items) {
    if (it.kind === "user") makeMsg("user", it.text);
    else if (it.kind === "assistant") makeMsg("agent", it.text);
    else if (it.kind === "tool_call") {
      state.activity.push({
        id: it.call_id, name: it.name, args: it.args, status: "unknown",
        summary: "结果未记录（页面在执行中途打开时会这样）",
      });
    } else if (it.kind === "limit") {
      showLimitCard(it);
    } else if (it.kind === "tool_result") {
      const a = state.activity.find((x) => x.id === it.call_id);
      if (a) {
        a.status = it.ok === false ? "bad" : "ok";
        a.summary = (it.text || "").split("\n")[0].slice(0, 90);
        a.result = { text: it.text };
        if (it.duration_s != null) a.duration = it.duration_s;
        if (a.name === "car_look") a.shot = `/api/frame/${encodeURIComponent(it.call_id)}.jpg?v=1`;
      }
    }
  }
  renderActivity();
  closeAssistant();
  applyChatWindow();
  chatScroll();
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

/* ══════════════ 事件流 ══════════════ */
function handleEvent(ev) {
  const d = ev.data || {};
  switch (ev.type) {
    case "status":
      renderStatus(d);
      if (d.snapshot) renderTelemetry(d.snapshot);
      if (d.pending?.request) showConfirm(d.pending.request);
      break;

    case "user":
      setBusy(true, "AGENT 处理中");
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
      a.txt.textContent = a.text;
      chatScroll();
      if (state.busy) $("busy-text").textContent = "AGENT 输出中";
      break;
    }

    case "assistant": {
      const a = ensureAssistant();
      a.txt.textContent = d.text || "";
      a.text = d.text || "";
      closeAssistant();
      anchorToInstruments(a.text);
      break;
    }

    case "tool_call":
      toolCall(d.call_id, d.name, d.args);
      if (state.busy) $("busy-text").textContent = `执行 ${d.name}`;
      break;

    case "tool_result":
      toolResult(d.call_id, d.result, d.duration_s);
      break;

    case "confirm_request":
      showConfirm(d);
      if (state.busy) $("busy-text").textContent = "等待确认";
      break;

    case "confirm_resolved":
      hideConfirm();
      break;

    case "question_request":
      showQuestion(d);
      break;

    case "question_resolved":
      break;

    case "limit":
      showLimitCard(d);
      break;

    case "error":
      addSystemError(d.message, d.detail, d.hint);
      if (d.hint) toast(d.message, d.hint);
      break;

    case "done":
      setBusy(false);
      closeAssistant();
      state.thinking = "";
      $("thinking-bar").hidden = true;
      $("thinking-text").textContent = "";
      $("thinking-bar").classList.remove("open");
      loadHistory();          // SSE 无重放：收尾以服务端历史为准
      break;
  }
}

function connectEvents() {
  const es = new EventSource("/api/events");
  es.onmessage = (m) => {
    try { handleEvent(JSON.parse(m.data)); } catch (e) { console.warn("bad event", m.data); }
  };
  es.onerror = () => { setTimeout(pollStatus, 1500); };
  es.onopen = () => pollStatus();
}

/* ══════════════ 确认弹窗 ══════════════ */
function showConfirm(d) {
  hideConfirm();
  const timeout = d.timeout_s || 60;
  state.confirm = { request_id: d.request_id, timer: null, deadline: Date.now() + timeout * 1000 };

  $("modal-summary").textContent = d.summary || "动作超出安全阈值";
  $("modal-args").textContent = JSON.stringify({ tool: d.name, args: d.args }, null, 2);

  const ctx = $("modal-context");
  ctx.innerHTML = "";
  const recent = state.activity.filter((a) => a.status === "ok" || a.status === "bad").slice(-3);
  if (!recent.length) {
    const li = document.createElement("li");
    li.textContent = "这是本轮第一个动作";
    ctx.appendChild(li);
  } else {
    recent.forEach((a) => {
      const li = document.createElement("li");
      li.textContent = `${a.name} · ${a.summary || ""}`.slice(0, 90);
      ctx.appendChild(li);
    });
  }

  $("modal").hidden = false;
  const bar = $("modal-bar");
  bar.style.transition = "none";
  bar.style.width = "100%";
  requestAnimationFrame(() => {
    bar.style.transition = `width ${timeout}s linear`;
    bar.style.width = "0%";
  });

  state.confirm.timer = setInterval(() => {
    const left = Math.max(0, (state.confirm.deadline - Date.now()) / 1000);
    $("modal-timer").textContent = `${left.toFixed(0)}s 后自动拒绝`;
    if (left <= 0) hideConfirm();
  }, 250);
  $("modal-timer").textContent = `${timeout.toFixed(0)}s 后自动拒绝`;
}

function hideConfirm() {
  if (state.confirm?.timer) clearInterval(state.confirm.timer);
  state.confirm = null;
  $("modal").hidden = true;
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

/* ══════════════ 轮数用尽：给一个真的能点的"继续" ══════════════ */
function showLimitCard(d) {
  const wrap = document.createElement("div");
  wrap.className = "limit-card";
  const txt = document.createElement("div");
  txt.className = "limit-text";
  txt.textContent =
    `本轮已连续调用 ${d.rounds} 次工具（上限 ${d.max_rounds}），已停在当前状态——` +
    `不是在等你确认动作，是这一轮做完了。`;
  const btn = document.createElement("button");
  btn.type = "button";
  btn.textContent = "继续执行";
  btn.onclick = () => {
    $("input").value = "继续";
    $("composer").requestSubmit();
    wrap.remove();
  };
  wrap.appendChild(txt);
  wrap.appendChild(btn);
  $("chat").appendChild(wrap);
  pushChatItem(wrap);
  chatScroll();
}

/* ══════════════ 提问卡片 ══════════════ */
function showQuestion(d) {
  const wrap = document.createElement("div");
  wrap.className = "ask";
  const q = document.createElement("div");
  q.className = "q";
  q.textContent = d.question || "";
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
  free.placeholder = "或直接输入回答后回车";
  free.onkeydown = (e) => { if (e.key === "Enter") send(free.value); };
  wrap.appendChild(free);

  $("chat").appendChild(wrap);
  pushChatItem(wrap);
  free.focus();
}

/* ══════════════ 交互 ══════════════ */
const QUICK = ["沿走廊直行到尽头", "绕开前方障碍", "停下并报告路况", "你看到了什么？"];

function renderQuick() {
  QUICK.forEach((q) => {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = q;
    b.onclick = () => { $("input").value = q; $("composer").requestSubmit(); };
    $("quick-chips").appendChild(b);
  });
}

$("composer").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = $("input").value.trim();
  if (!text || state.busy) return;
  $("input").value = "";
  state.thinking = "";
  $("thinking-bar").hidden = true;
  try {
    const r = await fetch("/api/chat", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, attach_image: $("attach-image").checked }),
    });
    if (!r.ok) { toast("发送失败", await r.text()); return; }
    setBusy(true, "AGENT 处理中");
  } catch (_) {
    toast("发送失败", "后端没有响应，检查服务是否还在运行");
  }
});

$("input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    $("composer").requestSubmit();
  }
});

$("btn-estop").onclick = async () => {
  try { await fetch("/api/estop", { method: "POST" }); } catch (_) { /* 忽略 */ }
  setBusy(false);
  toast("已急停", "车已停止接收新动作");
};

$("reasoning-effort").addEventListener("change", async (e) => {
  const level = e.target.value;
  try {
    const r = await fetch("/api/reasoning", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ level }),
    });
    if (!r.ok) throw new Error((await r.text()).slice(0, 200));
    toast(`推理强度已切换为 ${level}`);
  } catch (err) {
    toast("切换推理强度失败", String(err.message || err));
    pollStatus();
  }
});

$("btn-reset").onclick = async () => {
  try {
    const r = await fetch("/api/reset", { method: "POST" });
    if (r.ok) {
      $("chat").innerHTML = "";
      state.chatItems = [];
      state.activity = [];
      state.expandAll = false;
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
  if (e.code === "Space" && document.activeElement !== $("input")) {
    e.preventDefault();
    $("btn-estop").click();
  } else if (e.code === "Escape" && state.confirm) {
    answerConfirm(false);
  }
});

/* ══════════════ 前端错误不再静默 ══════════════ */
window.addEventListener("error", (e) => {
  console.error(e.error || e.message);
  addSystemError("界面脚本错误", `${e.message} @ ${e.filename}:${e.lineno}`, "这是前端 bug，把这条信息发给开发者。");
});
window.addEventListener("unhandledrejection", (e) => {
  console.error(e.reason);
  toast("请求失败", String(e.reason?.message || e.reason || ""));
});

/* ══════════════ 启动 ══════════════ */
function greet() {
  makeMsg("agent", "操作台就绪。下达指令后我会先看画面与车况，再小步移动、每步回报。空格键急停。");
  state.expandAll = true;
  applyChatWindow();
}

async function boot() {
  const injected = window.__CARAGENT_BOOT__ || null;

  renderQuick();
  if (injected) {
    applyConfig(injected.config);
    renderStatus(injected.status || {});
    if (injected.snapshot) renderTelemetry(injected.snapshot);
    if (injected.pending?.request) showConfirm(injected.pending.request);
  }
  renderActivity();
  connectEvents();

  const hadHistory = injected && injected.history
    ? renderHistoryItems(injected.history)
    : await loadHistory();
  if (!hadHistory) greet();

  pollStatus();
  pollFrame();
  setInterval(pollStatus, 2000);
  setInterval(pollFrame, 450);
}

boot();
