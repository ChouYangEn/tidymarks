// Big table interactions (Agent A)
(function () {
  const statusEl = document.getElementById("job-status");
  const setStatus = (t) => { if (statusEl) statusEl.textContent = t; };
  const progEl = document.getElementById("job-progress");
  const setProgress = (j) => {
    if (!progEl) return;
    if (!j) { progEl.hidden = true; return; }
    progEl.hidden = false;
    progEl.max = Math.max(j.total || 0, 1);
    progEl.value = j.done || 0;
  };

  const SOURCES = ["ai", "manual", "rule", "default"];
  const SRC_LABEL = { ai: "AI", manual: "手動", rule: "規則", default: "預設值" };
  function tipOf(tag) {
    if (!tag) return "未標記";
    return "來源：" + (SRC_LABEL[tag.source] || tag.source) +
      (tag.source === "rule" && tag.rule_id ? `（${tag.rule_id}）` : "") +
      (tag.confidence != null ? " · 信心 " + Number(tag.confidence).toFixed(2) : "") +
      (tag.locked ? " · 🔒 已鎖定（一般重算不會更動）" : " · 未鎖定");
  }
  function applySource(td, tag) {
    td.classList.remove(...SOURCES, "locked");
    const sel = td.querySelector("select, summary");
    if (sel) sel.classList.remove(...SOURCES);
    const lock = td.querySelector(".lock-btn");
    if (tag) {
      td.classList.add(tag.source);
      if (tag.locked) td.classList.add("locked");
      if (sel) sel.classList.add(tag.source);
    }
    td.title = tipOf(tag);
    if (lock) {
      lock.hidden = !tag;
      lock.textContent = tag && tag.locked ? "🔒" : "🔓";
      lock.title = tag && tag.locked ? "已鎖定：點一下解除鎖定" : "點一下鎖定（之後的重算不會更動）";
    }
  }

  // per-cell lock toggle
  document.querySelectorAll("td.tag-cell .lock-btn").forEach((btn) => {
    btn.addEventListener("click", async (ev) => {
      ev.preventDefault();
      const td = btn.closest("td");
      const locked = !td.classList.contains("locked");
      try {
        const r = await api("/api/table/lock", { method: "POST",
          body: { bookmark_id: Number(td.closest("tr").dataset.id), dim_key: td.dataset.dim, locked } });
        applySource(td, r.tag);
      } catch (e) { alert("無法變更鎖定：" + e.message); }
    });
  });

  async function saveTag(td, value) {
    const tr = td.closest("tr");
    try {
      const res = await api("/api/table/tag", {
        method: "POST",
        body: { bookmark_id: Number(tr.dataset.id), dim_key: td.dataset.dim, value: value },
      });
      applySource(td, res.tag);
      flashSaved(td, true);
      setStatus("已儲存（已上鎖 🔒）");
      return res.tag;
    } catch (e) {
      flashSaved(td, false);
      alert("儲存失敗：" + e.message);
    }
  }

  // single-valued dims
  document.querySelectorAll("select.tag-select").forEach((sel) => {
    sel.addEventListener("change", () => saveTag(sel.closest("td"), sel.value || null));
  });

  // multi-valued dims
  document.querySelectorAll("details.multi-edit").forEach((det) => {
    det.addEventListener("change", async (ev) => {
      if (!ev.target.classList.contains("multi-chk")) return;
      const vals = [...det.querySelectorAll("input.multi-chk:checked:not(:disabled)")].map((c) => c.value);
      const tag = await saveTag(det.closest("td"), vals.length ? vals : null);
      det.querySelector("summary").textContent = vals.length ? vals.join("、") : "—";
      if (tag === undefined) return;
    });
  });

  // selection
  const chkAll = document.getElementById("chk-all");
  const rowChecks = () => [...document.querySelectorAll("input.row-chk")];
  const selectedIds = () => rowChecks().filter((c) => c.checked).map((c) => Number(c.value));
  const selCount = document.getElementById("sel-count-inline");
  const selEmpty = document.getElementById("sel-empty");
  const btnDelete = document.getElementById("btn-delete");
  const updateCount = () => {
    const n = selectedIds().length;
    if (selCount) selCount.textContent = String(n);
    document.querySelectorAll(".sel-empty-hint").forEach((p) => (p.hidden = n > 0));
    document.querySelectorAll("#sel-menu .menu-item, #btn-set-apply").forEach((b) => (b.disabled = n === 0));
    if (btnDelete) btnDelete.disabled = n === 0;
    rowChecks().forEach((c) => c.closest("tr").classList.toggle("row-selected", c.checked));
  };
  updateCount();
  if (chkAll) chkAll.addEventListener("change", () => { rowChecks().forEach((c) => (c.checked = chkAll.checked)); updateCount(); });
  // Shift+click checks/unchecks the whole range since the last clicked box
  let lastChk = null;
  rowChecks().forEach((c) => {
    c.addEventListener("click", (ev) => {
      const all = rowChecks();
      if (ev.shiftKey && lastChk && lastChk !== c) {
        const [a, b] = [all.indexOf(lastChk), all.indexOf(c)].sort((x, y) => x - y);
        for (let i = a; i <= b; i++) all[i].checked = c.checked;
      }
      lastChk = c;
      updateCount();
    });
  });
  // a small "已儲存" flash on manual edits
  function flashSaved(td, ok) {
    td.classList.remove("flash-ok", "flash-err");
    void td.offsetWidth;
    td.classList.add(ok ? "flash-ok" : "flash-err");
  }

  // jobs
  const fetchPages = () => !!(document.getElementById("opt-fetch-pages") || {}).checked;
  const STATUS_LABEL = { queued: "排隊中", pending: "排隊中", running: "執行中", done: "完成", failed: "失敗", cancelled: "已取消" };
  let running = false;
  const failHost = document.getElementById("job-failure");
  async function startJob(body, label) {
    if (running) { alert("已有工作在執行中"); return; }
    running = true;
    body.fetch_pages = fetchPages();
    setStatus(label + "：送出中…");
    let job_id;
    try {
      ({ job_id } = await api("/api/jobs/classify", { method: "POST", body }));
    } catch (e) {
      setStatus(`${label}：失敗 ${e.message}`);
      setProgress(null);
      running = false;
      return;
    }
    await watch(job_id, label);
  }
  async function watch(job_id, label) {
    running = true;
    if (failHost) failHost.textContent = "";
    try {
      const j = await pollJob(job_id, (j) => {
        setStatus(`${label}：${STATUS_LABEL[j.status] || j.status} ${j.done || 0}/${j.total || 0}` + (j.note ? `（${j.note}）` : ""));
        setProgress(j);
      });
      if (j.status === "done") {
        setStatus(`${label}：完成 ${j.done || 0}/${j.total || 0}，重新整理中…`);
        rememberToast(label, j.batch);
        location.reload();
      } else if (j.status === "failed" && j.failure && failHost) {
        setStatus(`${label}：失敗`);
        failHost.appendChild(jobFailureBox(j, (newId, how) => watch(newId, `${label}（${how}）`)));
      } else {
        setStatus(`${label}：${STATUS_LABEL[j.status] || j.status}${j.error ? "（" + j.error + "）" : ""}`);
      }
    } catch (e) {
      setStatus(`${label}：失敗 ${e.message}`);
      setProgress(null);
    } finally {
      running = false;
    }
  }

  document.querySelectorAll(".btn-rerun").forEach((b) =>
    b.addEventListener("click", () => {
      if (!confirm(`把「全部」書籤的「${b.dataset.dim}」欄重新分類（先看規則，沒命中再問 AI）？\n\n不只這一頁、也不管目前的篩選。\n🔒 的格子（包含你手動改的）不會動。`)) return;
      startJob({ dim_key: b.dataset.dim, only_missing: false }, `整欄重算 ${b.dataset.dim}`);
    }));
  document.querySelectorAll(".btn-rules").forEach((b) =>
    b.addEventListener("click", () =>
      startJob({ dim_key: b.dataset.dim, only_missing: false, resolvers: ["rules"] }, `只跑規則 ${b.dataset.dim}`)));
  document.querySelectorAll(".btn-fill").forEach((b) =>
    b.addEventListener("click", () =>
      startJob({ dim_key: b.dataset.dim, only_missing: true }, `只填空白 ${b.dataset.dim}`)));

  const btnMissing = document.getElementById("btn-ai-missing");
  if (btnMissing) btnMissing.addEventListener("click", () =>
    startJob({ dim_key: null, only_missing: true }, "填滿所有空白格"));

  // close dropdown menus on outside click; only one open at a time
  const menus = [...document.querySelectorAll("details.menu")];
  document.addEventListener("click", (ev) => menus.forEach((m) => { if (m.open && !m.contains(ev.target)) m.open = false; }));
  menus.forEach((m) => m.addEventListener("toggle", () => { if (m.open) menus.forEach((o) => { if (o !== m) o.open = false; }); }));

  // per-row AI re-run
  document.querySelectorAll(".row-ai").forEach((b) => b.addEventListener("click", () => {
    const id = Number(b.closest("tr").dataset.id);
    startJob({ dim_key: null, bookmark_ids: [id], only_missing: false }, `重新分類 #${id}`);
  }));

  // bulk manual set
  const setMenu = document.getElementById("set-menu");
  const setDim = document.getElementById("set-dim");
  const setVal = () => document.querySelector(`select.set-val[data-dim="${CSS.escape(setDim.value)}"]`);
  if (setDim) setDim.addEventListener("change", () =>
    document.querySelectorAll("select.set-val").forEach((s) => (s.hidden = s.dataset.dim !== setDim.value)));
  const btnSet = document.getElementById("btn-set-apply");
  if (btnSet) btnSet.addEventListener("click", async () => {
    const ids = selectedIds();
    if (!ids.length) return;
    const v = setVal().value;
    const label = v ? `「${v}」` : "空白";
    if (!confirm(`把 ${ids.length} 筆的「${setDim.value}」改成${label}，並上鎖 🔒？`)) return;
    try {
      const r = await api("/api/table/tag", { method: "POST",
        body: { bookmark_ids: ids, dim_key: setDim.value, value: v ? [v] : null } });
      setMenu.open = false;
      rememberToast(`手動設定 ${ids.length} 筆`, { id: r.batch_id, count: r.changed });
      location.reload();
    } catch (e) { alert("設定失敗：" + e.message); }
  });

  // selection action menu (user-directed override)
  const menu = document.getElementById("sel-menu");
  if (menu) {
    menu.querySelectorAll(".menu-item").forEach((b) => b.addEventListener("click", async () => {
      const ids = selectedIds();
      if (!ids.length) { alert("請先勾選書籤"); return; }
      const dim = document.getElementById("sel-dim").value || null;
      const overwriteLocked = document.getElementById("opt-overwrite-locked").checked;
      const where = dim ? `欄位「${dim}」` : "全部欄位";
      menu.open = false;
      const base = { dim_key: dim, bookmark_ids: ids, only_missing: false, overwrite_locked: overwriteLocked };
      const act = b.dataset.action;
      if (act === "ai-lock") {
        if (!confirm(`無視規則，讓 AI 重新判斷 ${ids.length} 筆的${where}，並把結果上鎖 🔒？` +
                     (overwriteLocked ? "\n你勾了「連 🔒 的格子也一起改」：手動改過的也會被換掉。" : "\n已經 🔒 的格子（例如手動改過的）不會動。"))) return;
        startJob(Object.assign(base, { resolvers: ["ai"], lock: true }), `AI 判斷並上鎖 ${ids.length} 筆`);
      } else if (act === "rules") {
        startJob(Object.assign(base, { resolvers: ["rules"] }), `只跑規則 ${ids.length} 筆`);
      } else if (act === "default") {
        startJob(base, `重新分類 ${ids.length} 筆`);
      } else if (act === "unlock") {
        if (!confirm(`解除 ${ids.length} 筆在${where}的 🔒，並立刻跑一次規則？（規則沒命中的格子保留原值）`)) return;
        try {
          const r = await api("/api/table/lock", { method: "POST", body: { bookmark_ids: ids, dim_key: dim, locked: false } });
          setStatus(`已解除 ${r.changed} 格的鎖定，套用規則中…`);
          startJob({ dim_key: dim, bookmark_ids: ids, only_missing: false, resolvers: ["rules"] }, `解除鎖定並套用規則 ${ids.length} 筆`);
        } catch (e) { alert("解除鎖定失敗：" + e.message); }
      }
    }));
  }

  // "查看這次的變更 / 還原" toast after a run (survives the reload)
  function rememberToast(label, batch) {
    if (!batch) return;
    try { sessionStorage.setItem("bt_toast", JSON.stringify({ label, batch })); } catch (e) { /* ignore */ }
  }
  (function showToast() {
    let t = null;
    try { t = JSON.parse(sessionStorage.getItem("bt_toast") || "null"); sessionStorage.removeItem("bt_toast"); } catch (e) { t = null; }
    if (!t || !t.batch) return;
    const box = document.createElement("div");
    box.className = "toast";
    box.setAttribute("role", "status");
    const text = document.createElement("span");
    text.textContent = `${t.label}：完成，共 ${t.batch.count} 項變更。`;
    const a = document.createElement("a");
    a.href = `/history?batch=${t.batch.id}`;
    a.textContent = "查看這次的變更 / 還原";
    const close = document.createElement("button");
    close.type = "button"; close.className = "alert-close"; close.setAttribute("aria-label", "關閉"); close.textContent = "×";
    close.addEventListener("click", () => box.remove());
    box.append(text, " ", a, close);
    document.body.appendChild(box);
    setTimeout(() => box.classList.add("fade"), 15000);
  })();

  const btnDel = document.getElementById("btn-delete");
  if (btnDel) btnDel.addEventListener("click", async () => {
    const ids = selectedIds();
    if (!ids.length) { alert("請先勾選書籤"); return; }
    if (!confirm(`確定刪除 ${ids.length} 筆書籤（含其標籤）？`)) return;
    try {
      const r = await api("/api/table/delete", { method: "POST", body: { ids } });
      setStatus(`已刪除 ${r.deleted} 筆`);
      if (r.batch_id) rememberToast(`已刪除 ${r.deleted} 筆書籤`, { id: r.batch_id, count: r.deleted });
      location.reload();
    } catch (e) {
      alert("刪除失敗：" + e.message);
    }
  });
})();
