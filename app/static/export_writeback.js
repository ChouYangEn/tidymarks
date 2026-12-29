// /export — "寫回瀏覽器" card (API: /api/export/browser/{targets,preview,apply,file,restore})
(function () {
  const $ = (id) => document.getElementById(id);
  const root = $("wb-root");
  if (!root) return;
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  };
  const filter = JSON.parse(root.dataset.filter || "{}");
  const dims = JSON.parse(root.dataset.dims || "[]");
  const form = $("wb-form"), result = $("wb-result"), status = $("wb-status");
  const profileSel = $("wb-profile");
  let profiles = [];
  let lastPreview = null;

  const radio = (name) => (document.querySelector(`input[name="${name}"]:checked`) || {}).value;
  const current = () => profiles.find((p) => p.key === profileSel.value);

  // ---------------------------------------------------------------- options
  function fillDims() {
    const opts = (sel, withNone) => {
      sel.replaceChildren();
      if (withNone) sel.append(new Option("(不使用)", ""));
      dims.forEach((d) => sel.append(new Option(d.question, d.key)));
    };
    opts($("wb-tag-dim"), false);
    opts($("wb-dim1"), false);
    opts($("wb-dim2"), true);
    if (dims.length > 1) $("wb-dim2").value = dims[1].key;
    fillValues();
  }
  function fillValues() {
    const box = $("wb-tag-values");
    box.replaceChildren();
    const d = dims.find((x) => x.key === $("wb-tag-dim").value);
    if (!d) return;
    [...d.categories, "__none__"].forEach((name) => {
      const lab = el("label", "wb-value");
      const cb = el("input");
      cb.type = "checkbox";
      cb.value = name;
      cb.addEventListener("change", () => { document.querySelector('input[name="wb-scope"][value="tags"]').checked = true; });
      lab.append(cb, " " + (name === "__none__" ? "(未標記)" : name));
      box.append(lab);
    });
  }
  $("wb-tag-dim").addEventListener("change", fillValues);
  ["wb-dim1", "wb-dim2"].forEach((id) => $(id).addEventListener("change", () => {
    document.querySelector('input[name="wb-layout"][value="tags"]').checked = true;
  }));

  function payload() {
    return {
      profile: profileSel.value,
      mode: radio("wb-mode"),
      scope: radio("wb-scope"),
      filter,
      tag_dim: $("wb-tag-dim").value,
      tag_values: [...document.querySelectorAll("#wb-tag-values input:checked")].map((c) => c.value),
      layout: radio("wb-layout"),
      dims: [$("wb-dim1").value, $("wb-dim2").value].filter(Boolean),
      keep_folder: $("wb-keep-folder").checked,
      multi: $("wb-multi").checked ? "all" : "first",
      top_folder: $("wb-top").value.trim(),
      target_root: $("wb-target").value,
      store: $("wb-store").value,
      dedupe: $("wb-dedupe").checked,
      prune_empty: $("wb-prune").checked,
      only_new: $("wb-only-new").checked,
    };
  }

  // ---------------------------------------------------------------- profiles
  function fmtTime(iso) {
    try { return new Date(iso).toLocaleString(); } catch (e) { return iso; }
  }

  function showProfile() {
    const p = current();
    result.replaceChildren();
    lastPreview = null;
    if (!p) return;
    const kind = $("wb-kind");
    kind.textContent = p.direct ? "直接寫入" : "產生檔案匯入";
    kind.className = "badge " + (p.direct ? "badge-ok" : "badge-accent");
    $("wb-profile-note").textContent = p.path + (p.note ? "　" + p.note : "");
    const hasAccount = (p.stores || []).includes("account");
    $("wb-store-row").hidden = !hasAccount;
    if (!hasAccount) $("wb-store").value = "local";
    const rb = $("wb-restore");
    rb.hidden = !p.last_backup;
    if (p.last_backup) rb.textContent = `還原上次寫回前的書籤（${fmtTime(p.last_backup.created_at)}）`;
  }
  profileSel.addEventListener("change", showProfile);
  form.addEventListener("change", (e) => {
    if (e.target !== profileSel && lastPreview) {
      lastPreview = null;
      result.replaceChildren(el("p", "small muted", "選項已變更，請重新預覽。"));
    }
  });

  async function scan() {
    const btn = $("wb-scan");
    btn.disabled = true;
    $("wb-scan-status").textContent = "掃描中…";
    try {
      const data = await api("/api/export/browser/targets");
      profiles = data.profiles || [];
      const keep = profileSel.value;
      profileSel.replaceChildren();
      const groups = {};
      profiles.forEach((p) => {
        if (!groups[p.browser]) {
          groups[p.browser] = el("optgroup");
          groups[p.browser].label = p.browser;
          profileSel.append(groups[p.browser]);
        }
        groups[p.browser].append(new Option(p.name, p.key));
      });
      if (keep && profiles.some((p) => p.key === keep)) profileSel.value = keep;
      form.hidden = profiles.length === 0;
      $("wb-scan-status").textContent = profiles.length
        ? `找到 ${profiles.length} 個設定檔`
        : "沒有找到瀏覽器設定檔。可以改用下方「下載書籤檔（HTML）」。";
      btn.textContent = "重新掃描";
      showProfile();
    } catch (e) {
      $("wb-scan-status").textContent = "掃描失敗：" + e.message;
    } finally {
      btn.disabled = false;
    }
  }
  $("wb-scan").addEventListener("click", scan);

  // ---------------------------------------------------------------- preview
  const STAT_ROWS = [
    ["add", "新增"], ["move", "搬到新位置"], ["retitle", "改名稱"], ["remove", "移除"],
    ["folders_add", "新資料夾"], ["folders_remove", "移除的資料夾"], ["already", "瀏覽器已經有"],
  ];

  function renderPreview(data) {
    lastPreview = data;
    const s = data.stats || {};
    const box = el("div", "stack");
    box.append(el("h4", null, `預覽：${data.profile.name}（${data.mode === "replace" ? "覆蓋" : "增量"}，選到 ${data.selected} 筆）`));
    const t = el("table", "wb-stats");
    STAT_ROWS.forEach(([k, lab]) => {
      if (s[k] == null || (k === "already" && !s[k])) return;
      const tr = el("tr");
      tr.append(el("th", null, lab), el("td", "num", String(s[k] || 0)));
      t.append(tr);
    });
    const tr = el("tr");
    tr.append(el("th", null, "書籤總數"), el("td", "num", `${s.before || 0} → ${s.after || 0}`));
    t.append(tr);
    box.append(t);
    (data.warnings || []).forEach((w) => box.append(el("div", "alert alert-warn small", w)));
    const ex = data.samples || {};
    const labels = { add: "新增", move: "搬移", remove: "移除" };
    Object.keys(labels).forEach((k) => {
      if (!ex[k] || !ex[k].length) return;
      const det = el("details");
      det.append(el("summary", "small", `${labels[k]}範例`));
      const ul = el("ul", "small");
      ex[k].forEach((x) => ul.append(el("li", null,
        `${x.title}　${x.from ? x.from + " → " : ""}${x.to || ""}`)));
      det.append(ul);
      box.append(det);
    });
    if (data.steps && data.steps.length) {
      const ol = el("ol", "small");
      data.steps.forEach((x) => ol.append(el("li", null, x)));
      box.append(ol);
    }
    const row = el("div", "row");
    if (data.direct) {
      const b = el("button", "btn-primary", `寫入「${data.profile.name}」`);
      b.type = "button";
      b.disabled = data.running === true;
      b.addEventListener("click", apply);
      row.append(b);
      if (data.running) row.append(el("span", "small", "請先關閉瀏覽器，再按一次「預覽」。"));
    } else {
      const b = el("button", "btn-primary", "下載檔案");
      b.type = "button";
      b.addEventListener("click", download);
      row.append(b);
    }
    box.append(row);
    result.replaceChildren(box);
  }

  async function preview() {
    status.textContent = "計算中…";
    result.replaceChildren();
    try {
      renderPreview(await api("/api/export/browser/preview", { method: "POST", body: payload() }));
      status.textContent = "";
    } catch (e) {
      status.textContent = e.message;
    }
  }
  $("wb-preview").addEventListener("click", preview);

  async function apply() {
    if (!lastPreview) return;
    const s = lastPreview.stats || {};
    const msg = lastPreview.mode === "replace"
      ? `覆蓋「${lastPreview.profile.name}」的書籤？會移除 ${s.remove || 0} 筆（寫入前會先備份）。`
      : `寫入「${lastPreview.profile.name}」？新增 ${s.add || 0}、搬移 ${s.move || 0}、移除重複 ${s.remove || 0}（寫入前會先備份）。`;
    if (!confirm(msg)) return;
    status.textContent = "寫入中…";
    try {
      const r = await fetch("/api/export/browser/apply", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(Object.assign(payload(), { token: lastPreview.token })),
      });
      const data = await r.json().catch(() => ({}));
      if (r.status === 409 && data.preview) {
        renderPreview(data.preview);
        status.textContent = data.error;
        return;
      }
      if (!r.ok) throw new Error(data.error || r.statusText);
      const done = el("div", "alert alert-ok");
      done.append(el("b", null, "已寫入。"),
        el("div", "small", `新增 ${data.stats.add || 0}、搬移 ${data.stats.move || 0}、移除 ${data.stats.remove || 0}。原本的書籤檔已備份到 ${data.backup.path}`),
        el("div", "small", "打開瀏覽器確認；不滿意可按「還原上次寫回前的書籤」。"));
      status.textContent = "";
      lastPreview = null;
      await scan();
      result.replaceChildren(done);
    } catch (e) {
      status.textContent = "寫入失敗：" + e.message;
    }
  }

  async function download() {
    status.textContent = "產生中…";
    try {
      const r = await fetch("/api/export/browser/file", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload()),
      });
      if (!r.ok) {
        const data = await r.json().catch(() => ({}));
        throw new Error(data.error || r.statusText);
      }
      const cd = r.headers.get("Content-Disposition") || "";
      const m = cd.match(/filename="([^"]+)"/);
      const url = URL.createObjectURL(await r.blob());
      const a = el("a");
      a.href = url;
      a.download = m ? m[1] : "bookmarks.html";
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
      status.textContent = "已下載，請依上面的步驟匯入。";
    } catch (e) {
      status.textContent = "下載失敗：" + e.message;
    }
  }

  // ---------------------------------------------------------------- restore
  $("wb-restore").addEventListener("click", async () => {
    const p = current();
    if (!p || !p.last_backup) return;
    if (!confirm(`把「${p.name}」的書籤還原成 ${fmtTime(p.last_backup.created_at)} 寫入前的樣子？（目前的書籤檔也會先備份）`)) return;
    status.textContent = "還原中…";
    try {
      const data = await api("/api/export/browser/restore", { method: "POST", body: { profile: p.key } });
      status.textContent = `已還原（${(data.restored || []).join("、")}）。`;
    } catch (e) {
      status.textContent = "還原失敗：" + e.message;
    }
  });

  fillDims();
})();
