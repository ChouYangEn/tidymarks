// AI 模型設定 page (/settings): the ordered list of LLM sources stored in data/llm_settings.json.
// Main view in plain words (provider, key, model, 試問一句); 進階 / 技術細節 folds keep the
// fallback order, Q6/Q8, timeouts, the five-step connection test and call stats.
(function () {
  const $ = (s) => document.querySelector(s);
  let S = null;              // settings (public view: secrets masked)
  let META = null;           // catalog, types, defaults, sdk (profiles), stats, path
  let dirty = false;
  const expanded = new Set();   // source ids whose edit form is open
  const testState = {};         // id -> {send, running, result}
  const modelState = {};        // id -> {loading, models, error}
  const statusState = {};       // id -> {status, label} from the last 試問 / test
  const keyHelpOpen = new Set();
  const foldOpen = new Set();     // "<id>:adv" / "<id>:tech" folds kept open across re-renders
  const profilesByHome = {};    // llmop_home ("" = default) -> sdk info
  const linkMsgs = {};          // id -> {ok, text}
  let savedIds = new Set();     // ids that exist in the saved file
  const ask = { source: null, question: "", running: false, result: null };

  // ------------------------------------------------------------------ helpers
  function h(tag, attrs = {}, ...children) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === undefined || v === null || v === false) continue;
      if (k === "class") e.className = v;
      else if (k === "text") e.textContent = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else if (k === "value") e.value = v;
      else if (k === "checked") e.checked = !!v;
      else e.setAttribute(k, v === true ? "" : v);
    }
    for (const c of children.flat()) {
      if (c === null || c === undefined || c === false) continue;
      e.appendChild(typeof c === "string" || typeof c === "number" ? document.createTextNode(String(c)) : c);
    }
    return e;
  }
  const rid = () => Math.random().toString(16).slice(2, 10);
  const isLocalUrl = (u) => /^https?:\/\/(localhost|127\.[0-9.]+|\[::1\])(:|\/|$)/i.test(u || "");
  const urlOk = (u) => /^https?:\/\/[^\s/]+(\/\S*)?$/i.test(u || "");
  const CAT = () => (META && META.catalog) || { providers: [], compat_presets: [], local_presets: [], privacy_note: "" };
  const PROV = (t) => CAT().providers.find((p) => p.type === t) || { type: t, label: t === "fake" ? "測試用" : t, where: "local", models: [] };
  const COMPAT = (id) => CAT().compat_presets.find((p) => p.id === id);
  const isCloud = (src) => !!PROV(src.type).cloud;
  const KEY_TYPES = new Set(["openai", "anthropic", "gemini", "openai_compatible", "llmop_http", "local_openai"]);
  const NO_TEMPERATURE = new Set(["openai", "anthropic"]);

  function companyOf(src) {
    if (!isCloud(src)) return "";
    if (src.type === "openai_compatible") { const c = COMPAT(src.provider); if (c && c.id !== "custom") return c.label; }
    return PROV(src.type).company || "該服務";
  }
  function keyInfo(src) {
    if (src.type === "openai_compatible") {
      const c = COMPAT(src.provider) || {};
      return { url: c.key_url || "", help: c.key_help || "向服務提供者拿 API 金鑰。", placeholder: "貼上金鑰" };
    }
    const p = PROV(src.type);
    return { url: p.key_url || "", help: p.key_help || "", placeholder: p.key_placeholder || "貼上金鑰" };
  }
  function presetModels(src) {
    if (src.type === "openai_compatible") { const c = COMPAT(src.provider); return c ? c.models : []; }
    return PROV(src.type).models || [];
  }

  function setDirty(v = true) {
    dirty = v;
    const st = $("#save-status");
    st.textContent = v ? "有未儲存的變更" : "";
    st.style.color = v ? "var(--warn)" : "";
    $("#btn-save-settings").classList.toggle("pulse", v);
  }
  window.addEventListener("beforeunload", (e) => { if (dirty) { e.preventDefault(); e.returnValue = ""; } });

  function sdkFor(src) {
    return profilesByHome[src.llmop_home || ""] || (src.llmop_home ? null : META.sdk);
  }
  function profileInfo(src) {
    const sdk = sdkFor(src);
    return sdk && (sdk.profiles || []).find((p) => p.name === src.profile);
  }
  function transportOf(src) {
    const p = src.type === "llmop_profile" ? profileInfo(src) : null;
    return p ? p.transport : null;
  }
  function timeoutInfo(src) {
    const d = META.defaults.timeouts;
    if (isCloud(src)) return { def: d.cloud, max: d.cloud_max, hint: `雲端服務：預設 ${d.cloud} 秒，最多 ${d.cloud_max} 秒。` };
    if (src.type === "llmop_http") {
      if (isLocalUrl(src.base_url)) return { def: d.local, max: d.local_max, hint: `本機閘道不經通道：預設 ${d.local} 秒。` };
      return { def: d.plain_tunnel, max: d.plain_tunnel_max, plain: true,
        hint: `明文經 Cloudflare 通道：超過約 100 秒一定被切斷（524），設再長也沒有用，所以最多 ${d.plain_tunnel_max} 秒（預設 ${d.plain_tunnel}）。長回答請改用加密設定檔。` };
    }
    if (src.type === "llmop_profile") {
      const p = profileInfo(src);
      if (p && p.transport === "plain" && !p.local)
        return { def: d.plain_tunnel, max: d.plain_tunnel_max, plain: true,
          hint: `明文設定檔：經 Cloudflare 超過約 100 秒一定被切斷，最多 ${d.plain_tunnel_max} 秒（預設 ${d.plain_tunnel}）。長回答請改用加密設定檔。` };
      if (p && p.transport === "e2e")
        return { def: d.e2e, max: d.e2e_max, hint: `加密走輪詢，不受 100 秒限制：預設 ${d.e2e} 秒，最多 ${d.e2e_max} 秒。` };
      return { def: null, max: d.e2e_max, hint: `留空＝自動：明文 ${d.plain_tunnel} 秒、加密 ${d.e2e} 秒。` };
    }
    return { def: d.local, max: d.local_max, hint: `本機伺服器沒有中繼站：預設 ${d.local} 秒（大模型第一次載入會比較久）。` };
  }
  function effModel(src) {
    const slot = src.active_slot;
    if ((slot === "q6" || slot === "q8") && (src["model_" + slot] || "").trim()) return src["model_" + slot].trim();
    return (src.model || "").trim();
  }
  function whereText(src) {
    if (src.type === "llmop_profile") {
      const p = profileInfo(src);
      return src.profile ? `設定檔 ${src.profile}` + (p && p.api_link_host ? `（${p.api_link_host}）` : "") : "（還沒選設定檔）";
    }
    if (src.type === "fake") return "測試用假模型";
    return src.base_url || "（沒有網址）";
  }
  function modelText(src) {
    const m = effModel(src);
    if (m) return m;
    if (src.type === "fake") return "fake";
    return src.type === "local_openai" ? "目前載入的模型" : "由服務決定";
  }
  function uniqueName(base) {
    const names = new Set(S.sources.map((s) => s.name));
    if (!names.has(base)) return base;
    for (let i = 2; ; i++) if (!names.has(`${base} ${i}`)) return `${base} ${i}`;
  }
  function payloadSource(src) {
    const out = {};
    for (const [k, v] of Object.entries(src)) if (!k.startsWith("_")) out[k] = v;
    for (const k of ["api_key_masked", "api_key_set", "api_key_env_present", "effective_model", "type_label", "where", "cloud", "company", "privacy_note"]) delete out[k];
    out.api_key = src._newKey || null;
    if (src._clearKey) out.api_key_clear = true;
    if (src._copyKeyFrom) out.copy_key_from = src._copyKeyFrom;
    return out;
  }

  function alerts(items) {
    const box = $("#settings-alerts");
    box.textContent = "";
    for (const it of items) {
      const close = h("button", { type: "button", class: "alert-close", "aria-label": "關閉", onclick: (e) => e.target.parentElement.remove() }, "×");
      box.appendChild(h("div", { class: `alert alert-${it.kind || "warn"}`, role: "status" },
        h("div", { class: "alert-body" }, it.title ? h("b", {}, it.title) : null, it.title ? " " : null,
          Array.isArray(it.list) ? h("ul", { class: "tight" }, it.list.map((x) => h("li", {}, x))) : (it.text || "")), close));
    }
  }

  // ------------------------------------------------------------------ load / save
  async function load() {
    const r = await api("/api/llm/settings");
    apply(r);
    const notes = [];
    if (S.load_error) notes.push({ kind: "danger", text: S.load_error });
    if (S.seeded) notes.push({ kind: "warn", title: "還沒存過設定。", text: "目前顯示的是從環境變數／.env 帶入的初始值；按「儲存設定」後就以這一頁為準（只存在這台電腦）。" });
    if (S.migrated_from) notes.push({ kind: "ok", text: "舊的設定已經自動換成新格式，原本的模型和金鑰都還在；按一次「儲存設定」就會寫回。" });
    alerts(notes);
  }
  function apply(r) {
    S = r.settings; META = r;
    savedIds = new Set(S.seeded ? [] : S.sources.map((x) => x.id));
    profilesByHome[""] = r.sdk;
    $("#opt-auto-fallback").checked = !!S.auto_fallback;
    $("#settings-path").textContent = `設定檔位置：${r.path}（只存在這台電腦，不會上傳；金鑰也只存在這裡）`;
    for (const s of S.sources) {
      if ((s.type === "llmop_profile" && !s.profile) || (s.type !== "fake" && s.type !== "llmop_profile" && !s.base_url)) expanded.add(s.id);
    }
    if (!ask.source || !S.sources.some((x) => x.id === ask.source)) ask.source = S.primary;
    setDirty(false);
    renderPicker();
    render();
  }

  function clientValidate() {
    const errs = [];
    const names = S.sources.map((s) => s.name);
    S.sources.forEach((s) => {
      const label = `「${s.name || "(未命名)"}」`;
      if (!s.name) errs.push(`${label}：請填名稱`);
      if (names.filter((n) => n === s.name).length > 1) errs.push(`${label}：名稱重複`);
      if ((s.type === "local_openai" || s.type === "llmop_http") && !urlOk(s.base_url)) errs.push(`${label}：網址格式不對（要像 http://127.0.0.1:1234/v1）`);
      if (isCloud(s)) {
        if (!urlOk(s.base_url)) errs.push(`${label}：服務網址格式不對`);
        if (PROV(s.type).key === "required" && s.type !== "anthropic" && !s.api_key_set && !s._newKey && !s.api_key_env) errs.push(`${label}：請貼上 API 金鑰`);
        if (s._clearKey && !s._newKey && !s.api_key_env && s.type !== "anthropic") errs.push(`${label}：清除金鑰後要貼一把新的，或在「進階」填環境變數`);
        if (!(s.model || "").trim()) errs.push(`${label}：請選一個模型`);
      }
      if (s.type === "llmop_profile" && !s.profile) errs.push(`${label}：請選擇 LLMOP 設定檔`);
      const ti = timeoutInfo(s);
      if (s.timeout !== null && s.timeout !== "" && s.timeout !== undefined) {
        const t = Number(s.timeout);
        if (!(t >= 5 && t <= ti.max)) errs.push(`${label}：逾時要在 5～${ti.max} 秒之間` + (ti.plain ? "（明文經 Cloudflare 超過約 100 秒一定被切斷）" : ""));
      }
      const mt = Number(s.max_tokens);
      if (!(mt >= 1 && mt <= 262144)) errs.push(`${label}：max_tokens 要在 1～262144 之間`);
    });
    return errs;
  }

  async function save() {
    const errs = clientValidate();
    if (errs.length) { alerts([{ kind: "danger", title: "還不能儲存：", list: errs }]); return false; }
    const body = { primary: S.primary, auto_fallback: $("#opt-auto-fallback").checked, sources: S.sources.map(payloadSource) };
    const btn = $("#btn-save-settings");
    btn.disabled = true;
    try {
      const r = await fetch("/api/llm/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const data = await r.json();
      if (!data.ok) { alerts([{ kind: "danger", title: "沒有儲存：", list: data.errors || ["未知錯誤"] }]); return false; }
      apply(data);
      alerts([{ kind: "ok", text: "已儲存，下一個工作就會用新設定。" }]);
      return true;
    } catch (e) {
      alerts([{ kind: "danger", text: "儲存失敗：" + e.message }]);
      return false;
    } finally { btn.disabled = false; }
  }
  $("#btn-save-settings").addEventListener("click", save);
  $("#opt-auto-fallback").addEventListener("change", () => setDirty());

  // ------------------------------------------------------------------ add (provider picker) / reorder
  function newSource(type) {
    const d = META.defaults;
    const p = PROV(type);
    const base = { id: rid(), type, provider: "", enabled: true, base_url: p.base_url || "", api_key_set: false, api_key_masked: "", api_key_env: "",
      profile: "", llmop_home: "", model: p.default_model || "", model_q6: "", model_q8: "", active_slot: "", timeout: d.timeouts.local,
      max_tokens: d.max_tokens, temperature: 0, allow_as_fallback: false };
    if (type === "local_openai") { base.name = uniqueName("LM Studio"); base.provider = "lmstudio"; base.base_url = d.urls.lmstudio; }
    if (type === "llmop_http") { base.name = uniqueName("LLMOP 閘道"); base.base_url = d.urls.llmop_local; }
    if (type === "llmop_profile") {
      const profs = (META.sdk.profiles || []);
      base.profile = profs.length ? profs[0].name : "";
      base.name = uniqueName(base.profile ? `LLMOP（${base.profile}）` : "LLMOP");
      base.timeout = null;
    }
    if (p.cloud) {
      base.timeout = d.timeouts.cloud;
      base.name = uniqueName(p.label);
      if (type === "openai_compatible") {
        const c = COMPAT("openrouter");
        base.provider = c.id; base.base_url = c.base_url; base.model = c.default_model; base.name = uniqueName(c.label);
      }
    }
    return base;
  }
  function addSource(type) {
    const s = newSource(type);
    S.sources.push(s);
    if (!S.primary || !S.sources.some((x) => x.id === S.primary)) S.primary = s.id;
    expanded.add(s.id);
    testState[s.id] = { send: s.type === "local_openai" };
    if (isCloud(s)) keyHelpOpen.add(s.id);
    togglePicker(false);
    setDirty(); render();
    document.getElementById("src-" + s.id).scrollIntoView({ behavior: "smooth", block: "start" });
  }
  function renderPicker() {
    const grid = $("#provider-grid");
    grid.textContent = "";
    for (const p of CAT().providers) {
      grid.appendChild(h("button", { type: "button", class: "provider-card", onclick: () => addSource(p.type) },
        h("span", { class: "row gap-sm" }, h("b", {}, p.label), whereBadge(p.where, p.cloud ? p.company : ""),
          ...(p.tags || []).map((t) => badge(t, "badge-ok"))),
        h("span", { class: "muted small" }, p.blurb)));
    }
  }
  function togglePicker(force) {
    const pick = $("#provider-picker");
    const open = force === undefined ? pick.hidden : force;
    pick.hidden = !open;
    $("#btn-add-model").setAttribute("aria-expanded", open ? "true" : "false");
    if (open) pick.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
  $("#btn-add-model").addEventListener("click", () => togglePicker());

  function move(idx, d) {
    const j = idx + d;
    if (j < 0 || j >= S.sources.length) return;
    [S.sources[idx], S.sources[j]] = [S.sources[j], S.sources[idx]];
    setDirty(); render();
  }
  function remove(idx) {
    const s = S.sources[idx];
    if (S.sources.length === 1) { alert("至少要留一個模型"); return; }
    if (!confirm(`刪除「${s.name}」？（存檔後生效）`)) return;
    S.sources.splice(idx, 1);
    if (S.primary === s.id) S.primary = (S.sources.find((x) => x.enabled) || S.sources[0]).id;
    setDirty(); render();
  }
  function duplicate(idx) {
    const s = S.sources[idx];
    const c = JSON.parse(JSON.stringify(s));
    c.id = rid(); c.name = uniqueName(s.name + "（複本）");
    if (s.api_key_set) c._copyKeyFrom = s.id;
    S.sources.splice(idx + 1, 0, c);
    expanded.add(c.id);
    setDirty(); render();
  }
  function makePrimary(src) {
    const cur = S.sources.find((x) => x.id === S.primary);
    if (isCloud(src) && cur && !isCloud(cur) &&
        !confirm(`「${src.name}」是雲端服務：${CAT().privacy_note}（${companyOf(src)}）。確定要用它分類？`)) return;
    S.primary = src.id; src.enabled = true; setDirty(); render();
  }

  // ------------------------------------------------------------------ rendering
  function render() {
    renderAsk();
    const box = $("#sources");
    box.textContent = "";
    S.sources.forEach((src, idx) => box.appendChild(card(src, idx)));
  }

  function badge(text, cls = "", title) { return h("span", { class: "badge " + cls, title }, text); }
  function whereBadge(where, company) {
    if (where === "cloud") return badge(company ? `雲端・${company}` : "雲端", "badge-warn", "書籤的網址和標題會送到這家公司");
    if (where === "llmop") return badge("LLMOP", "");
    return badge("在這台電腦", "badge-ok", "書籤不會離開這台電腦");
  }
  const STATUS_CLS = { ok: "badge-ok", quota: "badge-warn", timeout: "badge-warn" };
  function statusPill(st) {
    if (!st) return badge("還沒試過", "", "按「試問一句」看看能不能用");
    return badge(st.label, STATUS_CLS[st.status] || "badge-danger");
  }

  function headBadges(src) {
    const out = [];
    if (src.id === S.primary) out.push(badge("分類用", "badge-accent"));
    out.push(whereBadge(PROV(src.type).where, companyOf(src)));
    if (!src.enabled) out.push(badge("停用", "badge-danger"));
    if (src.allow_as_fallback && src.id !== S.primary) out.push(badge("可當備用", ""));
    const tr = transportOf(src);
    if (tr) out.push(badge(tr === "e2e" ? "加密" : "不加密", tr === "e2e" ? "badge-ok" : "badge-warn"));
    if (src.type !== "fake") out.push(statusPill(statusState[src.id]));
    return out;
  }

  function refreshHead(cardEl, src) {
    if (!cardEl) return;
    cardEl.querySelector(".src-name").textContent = src.name || "(未命名)";
    const b = cardEl.querySelector(".src-badges"); b.textContent = ""; headBadges(src).forEach((x) => b.appendChild(x));
    cardEl.querySelector(".src-provider").textContent = PROV(src.type).label;
    cardEl.querySelector(".src-model").textContent = modelText(src);
    const seg = cardEl.querySelector(".slot-host");
    if (seg) { seg.textContent = ""; const t = slotToggle(src); if (t) seg.appendChild(t); }
  }

  function card(src, idx) {
    const isPrimary = src.id === S.primary;
    const open = expanded.has(src.id);
    const c = h("section", { class: "card src-card" + (isPrimary ? " is-primary" : "") + (src.enabled ? "" : " is-disabled"), id: "src-" + src.id });
    const actions = h("div", { class: "src-actions row gap-sm" },
      isPrimary ? null : h("button", { type: "button", class: "btn-sm", onclick: () => makePrimary(src) }, "用它分類"),
      src.type === "fake" ? null : h("button", { type: "button", class: "btn-sm", onclick: () => { ask.source = src.id; ask.result = null; renderAsk(); $("#ask-box").scrollIntoView({ behavior: "smooth", block: "start" }); const q = $("#ask-q"); if (q) q.focus(); } }, "試問一句"),
      h("button", { type: "button", class: "btn-sm" + (open ? " btn-primary" : ""), "aria-expanded": open ? "true" : "false",
        onclick: () => { open ? expanded.delete(src.id) : expanded.add(src.id); render(); } }, open ? "收合" : "編輯"),
      h("button", { type: "button", class: "btn-sm btn-ghost btn-outline-danger", onclick: () => remove(idx) }, "刪除"));
    c.appendChild(h("div", { class: "src-head" },
      h("div", { class: "src-title" },
        h("div", { class: "row gap-sm" }, h("b", { class: "src-name" }, src.name || "(未命名)"), h("span", { class: "src-badges row gap-sm" }, headBadges(src))),
        h("div", { class: "src-sub small" }, h("span", { class: "src-provider" }, PROV(src.type).label), h("span", { class: "muted" }, " · 模型 "),
          h("span", { class: "src-model mono" }, modelText(src)))),
      actions));
    const slot = src.type === "local_openai" ? slotToggle(src) : null;
    if (slot) c.appendChild(h("div", { class: "row src-quick" }, h("span", { class: "slot-host" }, slot)));
    if (open) c.appendChild(form(src, c));
    return c;
  }

  function slotToggle(src) {
    const opts = [["", "主要", src.model]];
    if ((src.model_q6 || "").trim()) opts.push(["q6", "Q6", src.model_q6]);
    if ((src.model_q8 || "").trim()) opts.push(["q8", "Q8", src.model_q8]);
    if (opts.length === 1) return null;
    const seg = h("span", { class: "seg", role: "radiogroup", "aria-label": "使用中的模型" });
    for (const [slot, label, model] of opts) {
      const active = (src.active_slot || "") === slot;
      seg.appendChild(h("button", { type: "button", role: "radio", "aria-checked": active ? "true" : "false", class: active ? "active" : "",
        title: model || "(空白)", onclick: () => switchSlot(src, slot) }, h("b", {}, label), " ", h("span", { class: "mono" }, model || "—")));
    }
    return seg;
  }
  async function switchSlot(src, slot) {
    if (!dirty && savedIds.has(src.id)) {
      try {
        const r = await api("/api/llm/slot", { method: "POST", body: { source: src.id, slot } });
        apply(r);
        return;
      } catch (e) { /* not saved yet: fall back to local edit */ }
    }
    src.active_slot = slot; setDirty();
    refreshHead(document.getElementById("src-" + src.id), src);
  }

  function statsLine(src) {
    const st = (META.stats || {})[src.name];
    if (!st) return h("span", { class: "muted small" }, "還沒有呼叫紀錄");
    const parts = [`呼叫 ${st.calls} 次`, `成功率 ${st.ok_rate == null ? "—" : Math.round(st.ok_rate * 100) + "%"}`,
      `平均 ${st.avg_seconds == null ? "—" : st.avg_seconds.toFixed(1) + " 秒"}`, `${st.tokens_per_second == null ? "—" : st.tokens_per_second} tok/s`];
    const line = h("span", { class: "muted small num" }, parts.join(" · "));
    if (st.last_error) {
      const e = st.last_error;
      line.appendChild(h("span", { class: "stats-err", title: e.ts }, ` · 最近錯誤：${e.kind_hint || "?"}${e.code ? "/" + e.code : ""}（${(e.ts || "").replace("T", " ").slice(0, 16)}）`));
    }
    return line;
  }

  // ------------------------------------------------------------------ 試問一句
  function renderAsk() {
    const box = $("#ask-body");
    box.textContent = "";
    const prim = S.sources.find((x) => x.id === S.primary);
    if (prim) {
      box.appendChild(h("p", { class: "ask-current" }, "目前分類用：", h("b", {}, prim.name), " · ", PROV(prim.type).label, " · ",
        h("span", { class: "mono" }, modelText(prim)), " ", whereBadge(PROV(prim.type).where, companyOf(prim)), " ", statusPill(statusState[prim.id])));
    }
    const sel = h("select", { id: "ask-source", "aria-label": "要問哪個模型" });
    for (const s of S.sources) if (s.type !== "fake") sel.appendChild(h("option", { value: s.id }, `${s.name}（${modelText(s)}）`));
    sel.value = ask.source || S.primary;
    sel.addEventListener("change", () => { ask.source = sel.value; ask.result = null; renderAsk(); });
    const q = h("textarea", { id: "ask-q", rows: 2, placeholder: "用一句話介紹你自己，並說出你是哪個模型。", "aria-label": "問題" });
    q.value = ask.question;
    q.addEventListener("input", () => { ask.question = q.value; });
    q.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) runAsk(); });
    const btn = h("button", { type: "button", class: "btn-primary", disabled: ask.running, onclick: runAsk }, ask.running ? "等待回答…" : "試問一句");
    const target = S.sources.find((x) => x.id === sel.value);
    box.appendChild(h("div", { class: "ask-form" },
      h("label", { class: "field" }, h("span", {}, "問哪個模型"), sel),
      h("label", { class: "field ask-q" }, h("span", {}, "問題（留空會問「介紹你自己」）"), q),
      h("div", { class: "ask-go" }, btn)));
    if (target && isCloud(target)) box.appendChild(h("p", { class: "muted small" }, `這一句會送到 ${companyOf(target)}，會用掉一點點額度。`));
    else if (target && target.type === "llmop_profile") box.appendChild(h("p", { class: "muted small" }, "這一句會送到 LLMOP 服務，會用掉一點點額度。"));
    const r = ask.result;
    if (r) {
      const res = h("div", { class: "ask-result " + (r.ok ? "is-ok" : "is-fail"), role: "status" },
        h("div", { class: "row gap-sm" }, statusPill(r), r.seconds != null ? h("span", { class: "muted small num" }, `花了 ${Number(r.seconds).toFixed(1)} 秒`) : null,
          r.model ? h("span", { class: "muted small" }, `· ${r.source || ""}／${r.model}`) : null));
      if (r.ok) res.appendChild(h("div", { class: "ask-answer" }, r.answer || "（模型回了空白）"));
      else res.appendChild(h("div", { class: "small" }, r.hint || r.error || ""));
      if (r.detail || r.error) {
        res.appendChild(h("details", { class: "tech" }, h("summary", { class: "small muted" }, "技術細節"),
          h("pre", { class: "small" }, JSON.stringify(r.detail || { error: r.error }, null, 2))));
      }
      box.appendChild(res);
    }
  }
  async function runAsk() {
    const src = S.sources.find((x) => x.id === ($("#ask-source") || {}).value) || S.sources.find((x) => x.id === S.primary);
    if (!src || ask.running) return;
    ask.source = src.id; ask.running = true; ask.result = null; renderAsk();
    try {
      const r = await fetch("/api/llm/ask", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source: payloadSource(src), question: ask.question }) });
      ask.result = await r.json();
      if (ask.result.status) statusState[src.id] = { status: ask.result.status, label: ask.result.label };
      try { META.stats = (await api("/api/llm/stats")).stats; } catch (e) { /* ignore */ }
    } catch (e) { ask.result = { ok: false, status: "error", label: "出了問題", error: e.message }; }
    ask.running = false;
    render();
  }

  // ------------------------------------------------------------------ form
  function fold(key, summary) {
    const d = h("details", { class: "src-fold", open: foldOpen.has(key) }, h("summary", {}, summary));
    d.addEventListener("toggle", () => { d.open ? foldOpen.add(key) : foldOpen.delete(key); });
    return d;
  }
  function field(label, control, hint, cls = "") {
    return h("label", { class: "field " + cls }, h("span", {}, label), control, hint ? h("span", { class: "hint" }, hint) : null);
  }
  function bindText(src, key, cardEl, attrs = {}) {
    const inp = h("input", Object.assign({ type: "text", value: src[key] ?? "", spellcheck: "false" }, attrs));
    inp.addEventListener("input", () => { src[key] = inp.value.trim(); setDirty(); refreshHead(cardEl, src); });
    return inp;
  }
  function bindNum(src, key, attrs = {}) {
    const inp = h("input", Object.assign({ type: "number", value: src[key] ?? "" }, attrs));
    inp.addEventListener("input", () => { src[key] = inp.value === "" ? null : Number(inp.value); setDirty(); });
    return inp;
  }
  function bindCheck(src, key, label, cardEl) {
    const inp = h("input", { type: "checkbox", checked: !!src[key] });
    inp.addEventListener("change", () => { src[key] = inp.checked; setDirty(); refreshHead(cardEl, src); cardEl.classList.toggle("is-disabled", !src.enabled); });
    return h("label", {}, inp, " " + label);
  }

  function form(src, cardEl) {
    const f = h("div", { class: "src-form" });
    f.appendChild(h("div", { class: "grid-2 form-grid" },
      field("名稱", bindText(src, "name", cardEl, { maxlength: 64 }), "自己看得懂就好，工作失敗時按鈕上會顯示這個名稱")));
    if (isCloud(src)) f.appendChild(cloudFields(src, cardEl));
    if (src.type === "local_openai") f.appendChild(localFields(src, cardEl));
    if (src.type === "llmop_http") f.appendChild(httpFields(src, cardEl));
    if (src.type === "llmop_profile") f.appendChild(profileFields(src, cardEl));
    if (src.type !== "fake") f.appendChild(modelFields(src, cardEl));
    f.appendChild(advanced(src, cardEl));
    f.appendChild(techDetails(src));
    return f;
  }

  function keyInput(src) {
    const info = keyInfo(src);
    const keyInp = h("input", { type: "password", autocomplete: "off", spellcheck: "false",
      placeholder: src.api_key_set ? `已存好：${src.api_key_masked}（留空＝不變）` : (info.placeholder || "貼上金鑰") });
    keyInp.addEventListener("input", () => { src._newKey = keyInp.value.trim(); src._clearKey = false; setDirty(); });
    const clear = src.api_key_set ? (() => {
      const cb = h("input", { type: "checkbox" });
      cb.addEventListener("change", () => { src._clearKey = cb.checked; if (cb.checked) { keyInp.value = ""; src._newKey = ""; } setDirty(); });
      return h("label", { class: "small" }, cb, " 刪掉已存的金鑰");
    })() : null;
    return h("div", { class: "stack gap-sm" }, keyInp, clear);
  }

  function cloudFields(src, cardEl) {
    const wrap = h("div", { class: "stack" });
    wrap.appendChild(h("div", { class: "alert alert-warn small" }, h("div", { class: "alert-body" },
      `${CAT().privacy_note}（這裡是 ${companyOf(src)}）。只想讓書籤留在這台電腦，請改用「這台電腦（LM Studio／Ollama）」。`)));
    const grid = h("div", { class: "grid-2 form-grid" });
    if (src.type === "openai_compatible") {
      const sel = h("select", {});
      for (const c of CAT().compat_presets) sel.appendChild(h("option", { value: c.id }, c.label));
      sel.value = src.provider || "custom";
      sel.addEventListener("change", () => {
        const old = COMPAT(src.provider);
        const c = COMPAT(sel.value);
        src.provider = c.id;
        if (c.base_url) src.base_url = c.base_url;
        if (!src.model || (old && src.model === old.default_model)) src.model = c.default_model || "";
        if (!src.name || (old && src.name.startsWith(old.label))) src.name = uniqueName(c.id === "custom" ? "相容服務" : c.label);
        delete modelState[src.id];
        setDirty(); render();
      });
      grid.appendChild(field("服務", sel, "OpenRouter 一把金鑰可以用很多家的模型"));
      grid.appendChild(field("服務網址（Base URL）", bindText(src, "base_url", cardEl, { type: "url", placeholder: "https://…/v1" }),
        src.provider === "custom" ? "照服務說明填，通常以 /v1 結尾" : "已經幫你填好，不用改"));
    }
    const info = keyInfo(src);
    const helpOpen = keyHelpOpen.has(src.id);
    const helpBtn = h("button", { type: "button", class: "btn-sm btn-ghost link-btn", "aria-expanded": helpOpen ? "true" : "false",
      onclick: () => { helpOpen ? keyHelpOpen.delete(src.id) : keyHelpOpen.add(src.id); render(); } }, "怎麼拿到金鑰？");
    const help = helpOpen ? h("div", { class: "help-box small" }, info.help || "",
      info.url ? h("div", {}, h("a", { href: info.url, target: "_blank", rel: "noopener noreferrer" }, "打開金鑰頁面 ↗")) : null,
      h("div", { class: "muted" }, "金鑰就像密碼：只存在這台電腦，畫面上只顯示頭尾幾個字，不要貼到別的地方。")) : null;
    grid.appendChild(h("div", { class: "field" }, h("span", { class: "row gap-sm" }, "API 金鑰", helpBtn), keyInput(src),
      src.api_key_env && !src._newKey ? h("span", { class: "hint" }, src.api_key_env_present ? `從環境變數 ${src.api_key_env} 讀取` : `注意：找不到環境變數 ${src.api_key_env}`) : null, help));
    wrap.appendChild(grid);
    return wrap;
  }

  function presetBtn(src, label, url, note) {
    return h("button", { type: "button", class: "btn-sm", title: note || url, onclick: () => {
      src.base_url = url; setDirty(); render();
    } }, label);
  }

  function localFields(src, cardEl) {
    const u = META.defaults.urls;
    const urlInp = bindText(src, "base_url", cardEl, { placeholder: u.lmstudio, type: "url" });
    return h("div", { class: "stack" },
      h("div", { class: "grid-2 form-grid" },
        field("伺服器網址", h("div", { class: "stack gap-sm" }, urlInp,
          h("div", { class: "row gap-sm" }, CAT().local_presets.map((p) => presetBtn(src, p.label, p.base_url)))),
          "先開好 LM Studio（Developer → Start Server）或 Ollama。埠號以畫面上顯示的為準，網址要以 /v1 結尾。")));
  }

  function httpFields(src, cardEl) {
    const u = META.defaults.urls;
    const urlInp = bindText(src, "base_url", cardEl, { placeholder: u.llmop_local, type: "url" });
    return h("div", { class: "stack" },
      h("p", { class: "muted small" }, "建議改用「LLMOP 設定檔」：金鑰存在使用者資料夾、也能加密。這種明文連線適合沒裝 llmop 套件、或用本機閘道（127.0.0.1:8781）的時候。"),
      h("div", { class: "grid-2 form-grid" },
        field("閘道網址", h("div", { class: "stack gap-sm" }, urlInp,
          h("div", { class: "row gap-sm" },
            presetBtn(src, "本機閘道 8781", u.llmop_local),
            h("button", { type: "button", class: "btn-sm", onclick: () => {
              const link = prompt("貼上服務提供者給的 API 連結（https://…/<秘密路徑>，不用加 /v1）");
              if (link) { src.base_url = link.trim().replace(/\/+$/, "") + "/v1"; setDirty(); render(); }
            } }, "貼上 API 連結"))),
          isLocalUrl(src.base_url) ? "本機閘道（llmop serve 同一台電腦）通常不用金鑰。" : "經通道時要填金鑰；不加密時，閘道與 Cloudflare 看得到內容。"),
        field("API 金鑰", keyInput(src), "只存在這台電腦，畫面上只顯示遮罩。")));
  }

  function profileFields(src) {
    const wrap = h("div", { class: "stack" });
    const sdk = sdkFor(src);
    if (META.sdk && !META.sdk.installed) {
      wrap.appendChild(h("div", { class: "alert alert-danger small" }, h("div", { class: "alert-body" },
        h("b", {}, "還沒安裝 llmop 套件。"), " ", META.sdk.install_hint)));
    }
    const sel = h("select", {});
    const profs = (sdk && sdk.profiles) || [];
    sel.appendChild(h("option", { value: "" }, profs.length ? "— 選擇設定檔 —" : "（找不到任何設定檔）"));
    for (const p of profs) {
      const tr = p.transport === "e2e" ? "加密" : p.transport === "plain" ? "不加密" : "?";
      sel.appendChild(h("option", { value: p.name }, `${p.name}（${tr}${p.api_link_host ? "，" + p.api_link_host : ""}${p.status && p.status !== "ready" ? "，" + p.status : ""}）`));
    }
    if (src.profile && !profs.some((p) => p.name === src.profile)) sel.appendChild(h("option", { value: src.profile }, `${src.profile}（找不到這個設定檔）`));
    sel.value = src.profile || "";
    sel.addEventListener("change", () => {
      const old = src.profile;
      src.profile = sel.value;
      if (!src.name || src.name === "LLMOP" || src.name === `LLMOP（${old}）`) src.name = uniqueName(src.profile ? `LLMOP（${src.profile}）` : "LLMOP");
      src.timeout = null; // re-derive from the profile's transport
      setDirty(); render();
    });
    const refresh = h("button", { type: "button", class: "btn-sm", onclick: () => refreshProfiles(src) }, "重新整理清單");
    const p = profileInfo(src);
    const trText = p ? (p.transport === "e2e" ? "加密：內容只有對方的解密端看得到，沒有 100 秒限制。" : "不加密：閘道與 Cloudflare 看得到內容，約 100 秒會被切斷。") : "";
    wrap.appendChild(h("div", { class: "grid-2 form-grid" },
      field("LLMOP 設定檔", h("div", { class: "row gap-sm nowrap-row" }, sel, refresh),
        h("span", {}, "這裡只存名稱；連結和金鑰留在 llmop 自己的資料夾。", trText ? h("br") : null, trText))));
    if (sdk && sdk.error) wrap.appendChild(h("div", { class: "alert alert-danger small" }, h("div", { class: "alert-body" }, sdk.error)));
    if (META.sdk && META.sdk.installed && !profs.length) {
      wrap.appendChild(h("div", { class: "help-box" },
        h("b", {}, "還沒有設定檔：在終端機（用跑本程式的同一個使用者）建立一個，再按「重新整理清單」。"),
        h("div", { class: "small muted" }, "不加密（服務提供者給你 API 連結＋key）："),
        h("pre", {}, "llmop client add-plain --profile home --api-link <API_LINK>"),
        h("div", { class: "small muted" }, "加密（建議；先把 public_key 交給服務提供者，拿回 API 連結、key 與解密端指紋）："),
        h("pre", {}, "llmop client prepare --profile home\nllmop client add --profile home --api-link <API_LINK> --fingerprint <指紋> --test"),
        h("div", { class: "small muted" }, "key 會在終端機提示輸入，不會出現在本程式裡。")));
    }
    return wrap;
  }
  async function refreshProfiles(src) {
    try {
      const r = await api("/api/llm/profiles" + (src.llmop_home ? "?home=" + encodeURIComponent(src.llmop_home) : ""));
      profilesByHome[src.llmop_home || ""] = r;
      if (!src.llmop_home) META.sdk = r;
      render();
    } catch (e) { alert("讀取設定檔失敗：" + e.message); }
  }

  function modelFields(src, cardEl) {
    const ms = modelState[src.id] || {};
    const fetched = ms.models && ms.models.length ? ms.models : null;
    const list = fetched || presetModels(src).map((id) => ({ id }));
    const dlId = "dl-" + src.id;
    const sel = h("select", { "aria-label": "從清單選模型" });
    sel.appendChild(h("option", { value: "" }, list.length ? (fetched ? `— 從 ${list.length} 個模型裡選 —` : "— 常用模型 —") : "（還沒有清單）"));
    for (const m of list) sel.appendChild(h("option", { value: m.id }, m.display_name && m.display_name !== m.id ? `${m.display_name}（${m.id}）` : m.id));
    if (list.some((m) => m.id === src.model)) sel.value = src.model;
    sel.addEventListener("change", () => { if (sel.value) { src.model = sel.value; src.active_slot = ""; setDirty(); render(); } });
    const placeholder = src.type === "llmop_profile" ? "留空＝由服務決定" : (src.type === "local_openai" ? "留空＝LM Studio 目前載入的模型" : (isCloud(src) ? "例如 " + (PROV(src.type).default_model || "模型名稱") : "留空＝閘道設定的模型"));
    const main = bindText(src, "model", cardEl, { list: dlId, placeholder });
    const dl = h("datalist", { id: dlId }, list.map((m) => h("option", { value: m.id })));
    const loadBtn = h("button", { type: "button", class: "btn-sm", disabled: ms.loading, onclick: () => loadModels(src) },
      ms.loading ? "取得中…" : (fetched ? "重新取得清單" : "取得模型清單"));
    let note = null;
    if (ms.error) note = h("span", { class: "small", style: "color: var(--danger)" }, ms.error);
    else if (fetched) note = h("span", { class: "muted small" }, `找到 ${fetched.length} 個模型`);
    else if (ms.models) note = h("span", { class: "muted small" }, "這個服務沒有列出模型，請直接打模型名稱");
    else if (isCloud(src)) note = h("span", { class: "muted small" }, "貼好金鑰後按「取得模型清單」，會列出這把金鑰能用的模型");
    return h("div", { class: "stack gap-sm" },
      h("div", { class: "grid-2 form-grid" },
        field("模型", sel, "從清單選，或在右邊直接打名稱"),
        field("模型名稱", main, src.type === "anthropic" ? "建議 claude-opus-5-5；要省錢可選 claude-haiku-5-5" : null)),
      dl, h("div", { class: "row gap-sm" }, loadBtn, note));
  }

  async function loadModels(src) {
    modelState[src.id] = { loading: true };
    render();
    try {
      const r = await fetch("/api/llm/models", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ source: payloadSource(src) }) });
      const data = await r.json();
      if (data.ok) {
        modelState[src.id] = { models: data.models };
        statusState[src.id] = statusState[src.id] && statusState[src.id].status === "ok" ? statusState[src.id] : null;
      } else {
        modelState[src.id] = { error: `取不到清單：${data.label || "出了問題"}。${data.hint || data.error || ""}`, models: null };
        if (data.status) statusState[src.id] = { status: data.status, label: data.label };
      }
    } catch (e) { modelState[src.id] = { error: "取不到清單：" + e.message }; }
    render();
  }

  // ------------------------------------------------------------------ 進階 / 技術細節
  function advanced(src, cardEl) {
    const idx = S.sources.indexOf(src);
    const ti = timeoutInfo(src);
    const d = fold(src.id + ":adv", "進階");
    const body = h("div", { class: "stack" });
    if (KEY_TYPES.has(src.type)) {
      body.appendChild(h("div", { class: "grid-2 form-grid" },
        src.type === "local_openai" ? field("API 金鑰（選填）", keyInput(src), "本機伺服器通常不需要") : null,
        field("金鑰改從環境變數讀（選填）", bindText(src, "api_key_env", cardEl, { placeholder: src.type === "anthropic" ? "例如 ANTHROPIC_API_KEY" : "例如 MY_OPENAI_KEY" }),
          src.api_key_env ? (src.api_key_env_present ? `目前有設定 ${src.api_key_env}` : `注意：目前沒有 ${src.api_key_env} 這個環境變數`) :
            "上面的金鑰留空時才用；設定檔裡就只記變數名稱（和 ntu_easy_llm 的 api_key_env 一樣）"),
        src.type === "anthropic" ? h("p", { class: "muted small" }, "已經在這台電腦用 ant auth login 登入、或設了 ANTHROPIC_API_KEY，金鑰欄可以留空。") : null));
    }
    if (src.type === "local_openai") {
      const dlId = "dl-" + src.id;
      body.appendChild(h("div", { class: "grid-2 form-grid" },
        field("Q6 模型（選填）", bindText(src, "model_q6", cardEl, { list: dlId, placeholder: "例如 qwen3-8b@q6_k" }), "填了之後卡片上可以一鍵切換 Q6／Q8"),
        field("Q8 模型（選填）", bindText(src, "model_q8", cardEl, { list: dlId, placeholder: "例如 qwen3-8b@q8_0" }), "同一個模型的不同量化通常是不同的名稱，照清單填")));
    }
    if (src.type === "llmop_profile") body.appendChild(profileAdvanced(src, cardEl));
    body.appendChild(h("div", { class: "grid-3 form-grid" },
      field("逾時（秒）", bindNum(src, "timeout", { min: 5, max: ti.max, step: 1, placeholder: ti.def ? String(ti.def) : "自動" }), ti.hint),
      field("max_tokens（單次回覆上限）", bindNum(src, "max_tokens", { min: 1, max: 262144, step: 1 }),
        "預設 8192：會先思考的模型簡單問題也常先想 1500–3500 個 token。回空白時會自動用 16384、32768 重試。"),
      NO_TEMPERATURE.has(src.type) ? field("temperature", h("input", { type: "text", value: "不使用", disabled: true }), "這個服務的新模型不接受 temperature，不會送出") :
        field("temperature", bindNum(src, "temperature", { min: 0, max: 2, step: 0.1 }), "分類建議 0（每次結果一致）")));
    body.appendChild(h("div", { class: "row gap-lg" },
      bindCheck(src, "enabled", "啟用", cardEl),
      bindCheck(src, "allow_as_fallback", "可當備用（分類用的模型失敗時可以改用它）", cardEl)));
    body.appendChild(h("div", { class: "row gap-sm" },
      h("span", { class: "muted small" }, `備用順序：第 ${idx + 1} 個`),
      h("button", { type: "button", class: "btn-sm", disabled: idx === 0, onclick: () => move(idx, -1) }, "↑ 往前"),
      h("button", { type: "button", class: "btn-sm", disabled: idx === S.sources.length - 1, onclick: () => move(idx, 1) }, "↓ 往後"),
      h("button", { type: "button", class: "btn-sm btn-ghost", onclick: () => duplicate(idx) }, "複製一份")));
    d.appendChild(body);
    return d;
  }

  function profileAdvanced(src, cardEl) {
    const wrap = h("div", { class: "stack" });
    wrap.appendChild(h("div", { class: "grid-2 form-grid" },
      field("LLMOP_HOME（選填）", bindText(src, "llmop_home", cardEl, { placeholder: "預設：家目錄下的 .llmop" }),
        "只有設定檔放在別的資料夾、或本程式用別的使用者執行時才要填；改完按「重新整理清單」")));
    if (src.profile) {
      const linkInp = h("input", { type: "url", placeholder: "https://<新的主機>/<秘密路徑>（不用加 /v1）", spellcheck: "false" });
      const msg = linkMsgs[src.id];
      wrap.appendChild(field("更換 API 連結（服務提供者換了網址時）",
        h("div", { class: "stack gap-sm" },
          h("div", { class: "row gap-sm nowrap-row" }, linkInp, h("button", { type: "button", class: "btn-sm", onclick: async () => {
            const url = linkInp.value.trim();
            if (!url) { linkInp.focus(); return; }
            try {
              const r = await api("/api/llm/profiles/set_link", { method: "POST", body: { profile: src.profile, url, home: src.llmop_home || null } });
              linkMsgs[src.id] = { ok: r.link_ok, text: r.message };
            } catch (e) { linkMsgs[src.id] = { ok: false, text: e.message }; }
            render();
          } }, "更換連結")),
          msg ? h("span", { class: "small", style: `color: var(${msg.ok ? "--ok" : "--danger"})` }, msg.text) : null),
        `等同 llmop client set-link --profile ${src.profile} <新連結>；key、指紋、簽章金鑰都不用動。`));
    }
    return wrap;
  }

  function techDetails(src) {
    const d = fold(src.id + ":tech", "技術細節（連線測試、呼叫紀錄）");
    const p = PROV(src.type);
    d.appendChild(h("div", { class: "stack gap-sm" },
      h("div", { class: "small muted" }, `類型 ${src.type}${p.ntu_source ? "（ntu_easy_llm：" + p.ntu_source + "）" : ""} · `, h("code", {}, whereText(src))),
      statsLine(src),
      testPanel(src)));
    return d;
  }

  // ------------------------------------------------------------------ five-step test
  function testPanel(src) {
    const ts = testState[src.id] || (testState[src.id] = { send: src.type === "local_openai" || src.type === "fake" });
    const cb = h("input", { type: "checkbox", checked: ts.send });
    cb.addEventListener("change", () => { ts.send = cb.checked; });
    const btn = h("button", { type: "button", class: "btn-sm", disabled: ts.running, onclick: () => runTest(src) }, ts.running ? "測試中…" : "五步連線測試");
    const panel = h("div", { class: "src-test" },
      h("div", { class: "row" }, btn, h("label", { class: "small" }, cb, " 包含實際送出測試"),
        h("span", { class: "muted small" }, src.type === "local_openai" ? "（送 1 個 token 的 ping）" : "（第 5 步會送一個很短的 ping，花一點點額度）")));
    if (ts.result) panel.appendChild(stepList(ts.result));
    return panel;
  }
  function stepList(r) {
    const icon = { pass: "✓", fail: "✗", skip: "–", warn: "!" };
    const ol = h("ol", { class: "test-steps" });
    for (const s of r.steps) {
      ol.appendChild(h("li", { class: "step-" + s.status },
        h("span", { class: "step-icon", "aria-hidden": "true" }, icon[s.status] || "?"),
        h("span", { class: "step-name" }, `${s.n}. ${s.name}`),
        h("span", { class: "step-msg" }, s.message)));
    }
    const done = new Set(r.steps.map((s) => s.n));
    for (let n = 1; n <= 5; n++) if (!done.has(n) && !r.ok) {
      const names = { 1: "設定檔存在", 2: "連得到、連結沒換", 3: "key 有效", 4: "有模型", 5: "真的送得出去" };
      ol.appendChild(h("li", { class: "step-pending" }, h("span", { class: "step-icon" }, "·"), h("span", { class: "step-name" }, `${n}. ${names[n]}`), h("span", { class: "step-msg muted" }, "前一步沒過，沒有測")));
    }
    return h("div", { class: "stack gap-sm" },
      h("div", { class: "small " + (r.ok ? "test-ok" : "test-fail") }, r.ok ? "連線測試通過" : (r.error || "連線測試沒過")), ol);
  }
  async function runTest(src) {
    const ts = testState[src.id];
    ts.running = true; ts.result = null; render();
    try {
      const r = await fetch("/api/llm/test", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source: payloadSource(src), send: ts.send }) });
      ts.result = await r.json();
      if (ts.result.models && ts.result.models.length) modelState[src.id] = { models: ts.result.models };
      if (ts.result.status) statusState[src.id] = { status: ts.result.status, label: ts.result.label };
      try { META.stats = (await api("/api/llm/stats")).stats; } catch (e) { /* ignore */ }
    } catch (e) { ts.result = { ok: false, steps: [], error: "測試失敗：" + e.message }; }
    ts.running = false; render();
  }

  load().catch((e) => alerts([{ kind: "danger", text: "載入設定失敗：" + e.message }]));
})();
