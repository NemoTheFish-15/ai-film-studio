/* 共享脚本：导航、请求、设置抽屉、提示 */

const fmt = (n) => (typeof n === "number" ? n.toFixed(2) : n);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[c]));

function fileToDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("图片读取失败"));
    reader.readAsDataURL(file);
  });
}

async function api(path, body) {
  const res = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || ("请求失败 " + res.status));
  return data;
}

function toast(msg, kind) {
  let el = document.getElementById("toast");
  if (!el) {
    el = document.createElement("div");
    el.id = "toast";
    el.className = "toast";
    document.body.appendChild(el);
  }
  const palette = {
    error: ["var(--bad)", "#f5cdcd"],
    ok: ["var(--ok)", "#cfe3d6"],
  };
  const [color, border] = palette[kind || "error"];
  el.style.color = color;
  el.style.borderColor = border;
  el.style.borderLeftColor = color;
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove("show"), 4000);
}

/* ---------- 导航 ---------- */
function renderNav(nav) {
  const host = document.getElementById("nav");
  if (!host) return;
  const current = location.pathname.replace(/\/$/, "") || "/script";
  host.innerHTML = nav.pages
    .map((p) => {
      const isCurrent = p.path === current;
      const cls = ["tab", isCurrent ? "current" : "", p.status === "locked" ? "locked" : ""]
        .filter(Boolean).join(" ");
      const inner = `<span class="num">${p.num}</span><span>${p.label}</span>`
        + (p.status === "locked" ? '<span class="lock">🔒</span>' : "");
      return p.status === "locked"
        ? `<a class="${cls}" title="${p.reason || "尚未解锁"}">${inner}</a>`
        : `<a class="${cls}" href="${p.path}">${inner}</a>`;
    })
    .join("");
}

/* ---------- 设置抽屉（所有页面共用一份） ---------- */
const SETTINGS_FIELDS = [
  ["llm_base_url", "llmBase", "Base URL", "https://api.deepseek.com/v1", "text"],
  ["llm_api_key", "llmKey", "API Key", "sk-...", "password"],
  ["llm_model", "llmModel", "模型", "deepseek-chat", "text"],
  ["image_base_url", "imageBase", "图片模型 Base URL", "用于生成人物三视图", "text"],
  ["image_api_key", "imageKey", "图片模型 API Key", "不配置可选占位图", "password"],
  ["image_model", "imageModel", "图片模型", "可选", "text"],
  ["video_base_url", "videoBase", "Base URL", "填入后用于生成链路", "text"],
  ["video_api_key", "videoKey", "API Key", "未接入时留空", "password"],
  ["video_model", "videoModel", "模型", "可选", "text"],
];

function mountSettings(state) {
  const overlay = document.createElement("div");
  overlay.className = "overlay";
  overlay.id = "overlay";
  overlay.innerHTML = `
    <div class="panel">
      <h3>设置</h3>
      <div class="desc">密钥只保存在本机，接口返回一律掩码。保存后后端记住，不会每次生成重新读取。</div>
      <div class="group">
        <div class="group-title">剧本解析（OpenAI 兼容接口）</div>
        ${SETTINGS_FIELDS.slice(0, 3).map(fieldHTML).join("")}
      </div>
      <div class="group">
        <div class="group-title">图片模型 <span class="tag">填好即生成三视图</span></div>
        ${SETTINGS_FIELDS.slice(3, 6).map(fieldHTML).join("")}
        <div class="muted" style="margin-top:2px">用于按第一步选定的画风生成人物三视图；不配置可选本地占位图跑通流程。</div>
      </div>
      <div class="group">
        <div class="group-title">视频生成 <span class="tag">填好即启用真实调用</span></div>
        ${SETTINGS_FIELDS.slice(6).map(fieldHTML).join("")}
      </div>
      <label class="check"><input type="checkbox" id="persistChk" checked /> 记住到本机（写入 .secrets.json，已 gitignore）</label>
      <div class="tip">留空不覆盖已保存的值；输入框里的 <span class="mono">****abcd</span> 表示已配置。</div>
      <div class="actions">
        <button class="btn danger" id="setClear">清空</button>
        <button class="btn" id="setCancel">取消</button>
        <button class="btn primary" id="setSave">保存</button>
      </div>
    </div>`;
  document.body.appendChild(overlay);
  overlay.addEventListener("click", (e) => { if (e.target === overlay) closeSettings(); });
  document.getElementById("setCancel").onclick = closeSettings;
  document.getElementById("setSave").onclick = saveSettings;
  document.getElementById("setClear").onclick = clearSettings;
  document.getElementById("llmModelProbe").onclick = () =>
    probeModels("llm", "llmBase", "llmKey", "llmModel");
  document.getElementById("imageModelProbe").onclick = () =>
    probeModels("image", "imageBase", "imageKey", "imageModel");
  document.getElementById("videoModelProbe").onclick = () =>
    probeModels("video", "videoBase", "videoKey", "videoModel");
  updateKeyPill(state);
}

function fieldHTML([key, id, label, ph, type]) {
  if (key.endsWith("_model")) {
    return `<div class="field">
      <label>${label} <span class="muted" id="${id}Hint"></span></label>
      <div style="display:flex;gap:6px">
        <input id="${id}" list="${id}List" placeholder="${ph}" autocomplete="off" />
        <button class="btn sm" type="button" id="${id}Probe">拉取</button>
      </div>
      <datalist id="${id}List"></datalist></div>`;
  }
  return `<div class="field"><label>${label}</label>
    <input id="${id}" type="${type}" placeholder="${ph}" autocomplete="off" /></div>`;
}

const val = (id) => {
  const el = document.getElementById(id);
  return el ? el.value.trim() : "";
};

async function probeModels(kind, baseId, keyId, modelId) {
  const hint = document.getElementById(modelId + "Hint");
  if (hint) hint.textContent = "拉取中…";
  try {
    const data = await api("/api/settings/probe", {
      kind,
      base_url: val(baseId),
      api_key: val(keyId),
    });
    const list = document.getElementById(modelId + "List");
    list.innerHTML = data.models.map((m) => `<option value="${m}"></option>`).join("");
    if (hint) {
      hint.textContent = data.source === "hint"
        ? `（${data.models.length} 个候选，仅供参考）`
        : `（已拉取 ${data.models.length} 个）`;
    }
    const input = document.getElementById(modelId);
    if (!input.value && data.models.length) input.value = data.models[0];
  } catch (e) {
    if (hint) hint.textContent = "";
    toast(e.message);
  }
}

function updateKeyPill(state) {
  const pill = document.getElementById("keyPill");
  if (!pill || !state || !state.settings) return;
  const st = state.settings;
  const llm = st.llm_ready ? "LLM 已配置" : "LLM 兜底";
  const video = st.video_ready ? "视频已接入" : "视频演示";
  pill.textContent = llm + " · " + video;
  pill.className = "badge " + (st.llm_ready ? "ok" : "wait");
}

function openSettings() {
  const state = window.STATE;
  const m = (state && state.settings && state.settings.masked) || {};
  SETTINGS_FIELDS.forEach(([key, id]) => {
    const el = document.getElementById(id);
    if (el) el.value = m[key] || "";
  });
  document.getElementById("persistChk").checked = !(state && state.settings && state.settings.persisted === false);
  document.getElementById("overlay").classList.add("show");
}
function closeSettings() {
  const el = document.getElementById("overlay");
  if (el) el.classList.remove("show");
}

async function saveSettings() {
  const body = { persist: document.getElementById("persistChk").checked };
  SETTINGS_FIELDS.forEach(([key, id]) => {
    const el = document.getElementById(id);
    if (el) body[key] = el.value.trim();
  });
  try {
    const full = await api("/api/settings", body);
    // 后端返回完整 state（含 settings.masked），整份合并，不能只塞进 settings
    window.STATE = Object.assign({}, window.STATE, full);
    updateKeyPill(window.STATE);
    closeSettings();
    toast("已保存：重新打开设置仍会显示", "ok");
  } catch (e) { toast(e.message); }
}

async function clearSettings() {
  try {
    const full = await api("/api/settings/clear", {});
    window.STATE = Object.assign({}, window.STATE, full);
    updateKeyPill(window.STATE);
    closeSettings();
    toast("已清空配置", "ok");
  } catch (e) { toast(e.message); }
}

/* ---------- 启动 ---------- */
async function boot() {
  try {
    const [state, nav] = await Promise.all([api("/api/state"), api("/api/nav")]);
    window.STATE = state;
    renderNav(nav);
    mountSettings(state);
    if (window.initPage) await window.initPage(state, nav);
  } catch (e) {
    toast("加载失败：" + e.message);
  }
}

document.addEventListener("DOMContentLoaded", boot);
