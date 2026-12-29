// 「在瀏覽器開啟」對話框（_open_dialog.html）。API：/api/launch/targets、/api/launch（docs/LAUNCHER.md）
// BookmarkLauncher.open({ bookmark_ids: [...] } | { groups: [{name, bookmark_ids}] , label })
(function () {
  const dlg = document.getElementById("open-dialog");
  if (!dlg) return;
  const $ = (id) => document.getElementById(id);
  const sel = $("od-target"), priv = $("od-private"), groupBy = $("od-group-by");
  const desk = $("od-desktop"), summary = $("od-summary"), cmds = $("od-cmds");
  const status = $("od-status"), notes = $("od-notes"), goBtn = $("od-go");
  const KEY = "bookmarkLauncher.last";
  let targets = null, payload = null, timer = null, seq = 0, confirmOver = 20;

  const load = () => { try { return JSON.parse(localStorage.getItem(KEY) || "{}"); } catch (e) { return {}; } };
  const save = (v) => { try { localStorage.setItem(KEY, JSON.stringify(v)); } catch (e) { /* private mode */ } };
  const radio = (name) => (dlg.querySelector(`input[name="${name}"]:checked`) || {}).value;
  const setRadio = (name, v) => { const r = dlg.querySelector(`input[name="${name}"][value="${v}"]`); if (r) r.checked = true; };
  const browserOf = (key) => targets && targets.find((t) => t.id === String(key || "").split(":")[0]);

  function options() {
    return { private: priv.checked && !priv.disabled, window: radio("od-window") || "same",
             focus: radio("od-focus") || "front", desktop: desk.checked ? "current" : "any" };
  }
  function body(extra) {
    return Object.assign({ target: sel.value, options: options(), group_by: groupBy.value }, payload, extra || {});
  }
  function remember() {
    const o = options();
    save({ target: sel.value, private: priv.disabled ? !!load().private : priv.checked, window: o.window, focus: o.focus,
           desktop: o.desktop, group_by: groupBy.value });
  }

  async function loadTargets() {
    if (targets) return;
    const r = await api("/api/launch/targets");
    targets = r.targets;
    confirmOver = r.confirm_over || 20;
    sel.textContent = "";
    for (const t of targets) {
      const og = document.createElement("optgroup");
      og.label = t.label + (t.available ? "" : "（未找到）");
      for (const p of t.profiles.length ? t.profiles : [{ key: t.id + ":", name: t.label, available: false }]) {
        const o = document.createElement("option");
        o.value = p.key;
        o.textContent = t.profiles.length > 1 || p.name !== t.label ? `${t.label} — ${p.name}` : t.label;
        o.disabled = !p.available;
        og.appendChild(o);
      }
      sel.appendChild(og);
    }
    const last = load();
    const ok = (k) => [...sel.options].some((o) => o.value === k && !o.disabled);
    sel.value = ok(last.target) ? last.target : ([...sel.options].find((o) => !o.disabled) || {}).value || "";
    priv.checked = !!last.private;
    if (last.window) setRadio("od-window", last.window);
    if (last.focus) setRadio("od-focus", last.focus);
    if (last.desktop) desk.checked = last.desktop !== "any";
    if (last.group_by && [...groupBy.options].some((o) => o.value === last.group_by)) groupBy.value = last.group_by;
  }

  function applyCaps() {
    const t = browserOf(sel.value);
    const c = (t && t.capabilities) || {};
    // 不支援時取消勾選；換回支援的瀏覽器時恢復使用者上次的選擇
    if (c.always_private) { priv.checked = true; priv.disabled = true; }
    else if (!c.private) { priv.checked = false; priv.disabled = true; }
    else { if (priv.disabled) priv.checked = !!load().private; priv.disabled = false; }
    priv.closest("label").title = c.always_private ? "這個瀏覽器一律是隱私模式" : c.private ? "" : "這個瀏覽器無法用命令列開隱私視窗";
    dlg.querySelector('input[name="od-focus"][value="background"]').disabled = !c.background;
    if (!c.background) setRadio("od-focus", "front");
    notes.textContent = "";
    for (const n of (t && t.notes) || []) { const li = document.createElement("li"); li.textContent = n; notes.appendChild(li); }
    if (t && t.capabilities && !t.capabilities.verified) {
      const li = document.createElement("li"); li.textContent = "此瀏覽器的開啟方式依文件實作，尚未在實機驗證。"; notes.appendChild(li);
    }
    const grouped = !!(payload && payload.groups);
    groupBy.hidden = grouped || radio("od-window") !== "group";
    $("od-group-fixed").hidden = !grouped || radio("od-window") !== "group";
  }

  function render(r) {
    summary.textContent = "";
    const line = document.createElement("div");
    line.textContent = `將開啟 ${r.url_count} 個網址，分 ${r.groups.length} 組，執行 ${r.commands.length} 個命令` +
      (r.target.profile ? `（${r.target.label} · ${r.target.profile}）` : `（${r.target.label}）`);
    summary.appendChild(line);
    if (r.url_count > confirmOver) {
      const d = document.createElement("div"); d.className = "od-warn";
      d.textContent = `超過 ${confirmOver} 個分頁，開啟前會再確認一次。`; summary.appendChild(d);
    }
    for (const w of r.warnings || []) { const d = document.createElement("div"); d.className = "od-warn"; d.textContent = "⚠ " + w; summary.appendChild(d); }
    if (r.skipped && r.skipped.length) {
      const d = document.createElement("div"); d.className = "od-warn";
      d.textContent = `略過 ${r.skipped.length} 個不能開的網址（例如 javascript: 書籤小程式）`; summary.appendChild(d);
    }
    cmds.textContent = r.commands.map((c) => (c.group ? `# ${c.group}\n` : "") + c.display).join("\n\n") || "（沒有命令）";
    goBtn.disabled = !r.url_count;
  }

  async function preview() {
    applyCaps();
    if (!sel.value || !payload) return;
    const my = ++seq;
    status.textContent = ""; status.className = "od-status small";
    try {
      const r = await api("/api/launch", { method: "POST", body: body({ dry_run: true }) });
      if (my === seq) render(r);
    } catch (e) {
      if (my !== seq) return;
      summary.textContent = ""; cmds.textContent = "";
      status.textContent = e.message; status.className = "od-status small err"; goBtn.disabled = true;
    }
  }
  const schedule = () => { clearTimeout(timer); timer = setTimeout(preview, 200); };

  async function go() {
    remember();
    goBtn.disabled = true;
    status.className = "od-status small"; status.textContent = "開啟中…";
    try {
      const r = await fetch("/api/launch", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body()) });
      let data = await r.json().catch(() => ({}));
      if (r.status === 409 && data.need_confirm) {
        if (!confirm(`確定要開啟 ${data.url_count} 個分頁嗎？`)) { status.textContent = "已取消"; goBtn.disabled = false; return; }
        return done(await api("/api/launch", { method: "POST", body: body({ confirm: true }) }));
      }
      if (!r.ok) throw new Error(data.error || r.statusText);
      done(data);
    } catch (e) {
      status.textContent = e.message; status.className = "od-status small err"; goBtn.disabled = false;
    }
  }
  function done(data) {
    status.className = "od-status small " + (data.errors && data.errors.length ? "err" : "ok");
    status.textContent = `已送出 ${data.launched} 個命令` + (data.errors && data.errors.length ? `；錯誤：${data.errors.join("；")}` : "");
    goBtn.disabled = false;
    if (!(data.errors && data.errors.length)) setTimeout(() => dlg.open && dlg.close(), 1200);
  }

  dlg.addEventListener("change", (e) => {
    if (e.target === priv) remember();   // 記住「隱私」的選擇，換瀏覽器時才能恢復
    schedule();
  });
  goBtn.addEventListener("click", go);

  async function open(p) {
    payload = { bookmark_ids: p.bookmark_ids, groups: p.groups };
    if (!p.groups) delete payload.groups;
    if (!p.bookmark_ids) delete payload.bookmark_ids;
    $("od-what").textContent = p.label || "";
    summary.textContent = ""; cmds.textContent = ""; status.textContent = "";
    if (!dlg.open) dlg.showModal();
    try { await loadTargets(); } catch (e) { status.textContent = e.message; status.className = "od-status small err"; return; }
    if (p.window) setRadio("od-window", p.window);
    preview();
  }
  window.BookmarkLauncher = { open };

  // ---- 表格頁：勾選的列
  document.querySelectorAll('[data-launch-from="table"]').forEach((b) => b.addEventListener("click", () => {
    const ids = [...document.querySelectorAll(".row-chk:checked")].map((c) => Number(c.value));
    if (!ids.length) { alert("請先勾選左側方框，選出要開啟的書籤。"); return; }
    open({ bookmark_ids: ids, label: `已勾選 ${ids.length} 筆` });
  }));

  // ---- 分群頁：勾選的群組（未勾選＝全部），每個群組一組
  document.querySelectorAll('[data-launch-from="clusters"]').forEach((b) => b.addEventListener("click", async () => {
    let data;
    try { data = await api(b.dataset.exportJson); } catch (e) { alert(e.message); return; }
    const chosen = new Set([...document.querySelectorAll(".sel-chk:checked")].map((c) => c.value));
    const groups = [];
    const walk = (folders, parentPicked) => {
      for (const f of folders || []) {
        const picked = chosen.size ? chosen.has(String(f.id)) : false;
        if (picked && !parentPicked) groups.push({ name: f.name || f.label || String(f.id), bookmark_ids: (f.bookmarks || []).map((x) => x.id) });
        walk(f.children, parentPicked || picked);
      }
    };
    if (chosen.size) walk(data.folders, false);
    else for (const f of data.folders || []) groups.push({ name: f.name || f.label || String(f.id), bookmark_ids: (f.bookmarks || []).map((x) => x.id) });
    const n = groups.reduce((a, g) => a + g.bookmark_ids.length, 0);
    if (!n) { alert("勾選的群組裡沒有書籤。"); return; }
    open({ groups, window: "group", label: `${groups.length} 個群組，${n} 筆` });
  }));
})();
