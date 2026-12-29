// /import — "從這台電腦的瀏覽器匯入" card (API: /api/import/sources, /api/import/local)
(function () {
  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  };
  const list = $("li-list"), options = $("li-options"), result = $("li-result");
  const scanStatus = $("li-scan-status"), status = $("li-status");
  if (!list) return;

  function accountPayload() {
    const mode = (document.querySelector('input[name="li-account-mode"]:checked') || {}).value || "auto";
    return { account_mode: mode, account: $("li-account").value.trim() };
  }
  const importMode = () =>
    (document.querySelector('input[name="li-mode"]:checked') || {}).value || "add";

  // replace mode deletes everything first: make the user type 取代
  function confirmReplace(what) {
    const total = Number($("local-import").dataset.total || 0);
    const msg = `【取代全部資料】\n\n會先刪除目前全部 ${total} 筆書籤與它們的標籤，再只匯入：${what}。\n` +
      "刪除的資料會記在「變更紀錄」，之後可以整批還原。\n\n確定要取代，請輸入「取代」：";
    const ans = window.prompt(msg, "");
    return ans != null && ans.trim() === "取代";
  }

  function renderBrowser(b) {
    const found = b.profiles && b.profiles.length;
    const box = el("div", "li-browser" + (found ? "" : " is-empty"));
    const head = el("div", "li-browser-head");
    head.append(el("b", null, b.label || b.source));
    head.append(el("span", "badge " + (found ? "badge-ok" : "no-icon"),
      found ? `${b.profiles.length} 個設定檔` : "未找到"));
    box.append(head);
    if (b.error) box.append(el("div", "small li-error", `讀取失敗：${b.error}`));
    if (found) {
      b.profiles.forEach((p) => {
        const lab = el("label", "li-profile");
        const cb = el("input");
        cb.type = "checkbox";
        cb.value = p.key;
        cb.checked = true;
        cb.className = "li-cb";
        const txt = el("span", "li-profile-text");
        const line = el("span", null, p.name);
        if (p.account_hint && p.account_hint !== p.name) {
          line.append(" ", el("span", "muted small", `→ 帳號「${p.account_hint}」`));
        }
        txt.append(line, el("span", "li-path mono", p.path));
        if (p.note) txt.append(el("span", "muted small", p.note));
        lab.append(cb, txt);
        box.append(lab);
      });
    } else if (!b.error && b.help) {
      box.append(el("div", "small muted", b.help));
    }
    return box;
  }

  async function scan() {
    const btn = $("li-scan");
    btn.disabled = true;
    scanStatus.textContent = "掃描中…";
    try {
      const data = await api("/api/import/sources");
      const browsers = data.browsers || [];
      list.replaceChildren(...browsers.map(renderBrowser));
      list.hidden = false;
      const n = browsers.reduce((s, b) => s + (b.profiles ? b.profiles.length : 0), 0);
      options.hidden = n === 0;
      scanStatus.textContent = n ? `找到 ${n} 個設定檔` : "沒有找到可讀取的瀏覽器設定檔，可用下方「手動指定路徑」或上傳匯出的 HTML。";
      btn.textContent = "重新掃描";
    } catch (e) {
      scanStatus.textContent = "掃描失敗：" + e.message;
    } finally {
      btn.disabled = false;
    }
  }

  function renderResult(data) {
    const preview = data.preview;
    const table = el("table", "li-table");
    const thead = el("thead");
    const hr = el("tr");
    const cols = preview ? ["設定檔", "帳號", "書籤數", "範例"]
      : ["設定檔", "帳號", "解析", "新增書籤", "新增位置", "已存在", "標記為已移除"];
    cols.forEach((c, i) => hr.append(el("th", i >= 2 && (!preview || i === 2) ? "num" : null, c)));
    thead.append(hr);
    const tbody = el("tbody");
    data.results.forEach((r) => {
      const tr = el("tr");
      tr.append(el("td", null, r.name));
      tr.append(el("td", "small", r.account == null ? "" : (r.account || "(未指定)")));
      if (r.error) {
        const td = el("td", "li-error small", r.error);
        td.colSpan = cols.length - 2;
        tr.append(td);
      } else if (preview) {
        tr.append(el("td", "num", r.parsed));
        tr.append(el("td", "small muted truncate li-samples", (r.samples || []).join("、")));
      } else {
        tr.append(el("td", "num", r.parsed), el("td", "num", r.inserted),
          el("td", "num", r.new_locations), el("td", "num", r.existing), el("td", "num", r.missing));
      }
      tbody.append(tr);
    });
    table.append(thead, tbody);
    const t = data.totals;
    const summary = el("div", "alert " + (preview ? "alert-warn" : "alert-ok"));
    const body = el("div", "alert-body");
    if (preview) {
      body.textContent = `預覽：共 ${t.parsed} 筆書籤（尚未寫入）。` +
        (data.mode === "replace" ? `正式執行時會先刪除目前的 ${data.current_bookmarks} 筆書籤。` : "");
    } else {
      body.textContent = (data.mode === "replace" ? `已取代：刪除 ${data.deleted} 筆舊書籤；` : "已匯入：") +
        `新增書籤 ${t.inserted} 筆、新增位置 ${t.new_locations} 處、已存在 ${t.existing} 筆` +
        (t.missing ? `、標記為已從瀏覽器移除 ${t.missing} 處` : "") + "。";
      const a = el("a", null, "到表格頁查看 →");
      a.href = data.table_url;
      body.append(" ", a);
      if (data.batch_id) {
        const h = el("a", null, "反悔？到變更紀錄還原 →");
        h.href = `/history?batch=${encodeURIComponent(data.batch_id)}`;
        body.append(" ", h);
      }
    }
    summary.append(body);
    result.replaceChildren(summary, table);
    result.hidden = false;
  }

  async function run(payload, preview, statusEl) {
    const buttons = document.querySelectorAll("#local-import button");
    buttons.forEach((b) => (b.disabled = true));
    statusEl.textContent = preview ? "讀取中…" : "匯入中…";
    try {
      const data = await api("/api/import/local", {
        method: "POST",
        body: Object.assign({ preview, mode: importMode() }, accountPayload(), payload),
      });
      renderResult(data);
      statusEl.textContent = "";
    } catch (e) {
      statusEl.textContent = (preview ? "預覽失敗：" : "匯入失敗：") + e.message;
    } finally {
      buttons.forEach((b) => (b.disabled = false));
    }
  }

  function checkedProfiles() {
    return [...list.querySelectorAll(".li-cb:checked")].map((c) => c.value);
  }

  function runChecked(preview) {
    const profiles = checkedProfiles();
    if (!profiles.length) { status.textContent = "請至少勾選一個設定檔"; return; }
    const acc = accountPayload();
    if (acc.account_mode === "fixed" && !acc.account &&
        !confirm("帳號是空白的，所有書籤會歸到「(未指定)」。要繼續嗎？")) return;
    if (!preview && importMode() === "replace" && !confirmReplace(`${profiles.length} 個勾選的設定檔`)) return;
    run({ profiles }, preview, status);
  }

  function runManual(preview) {
    const path = $("li-man-path").value.trim();
    if (!path) { $("li-man-path").focus(); return; }
    if (!preview && importMode() === "replace" && !confirmReplace(path)) return;
    run({ source: $("li-man-source").value, path }, preview, $("li-man-status"));
  }

  $("li-scan").addEventListener("click", scan);
  $("li-preview").addEventListener("click", () => runChecked(true));
  $("li-import").addEventListener("click", () => runChecked(false));
  $("li-man-preview").addEventListener("click", () => runManual(true));
  $("li-man-import").addEventListener("click", () => runManual(false));
  $("li-account").addEventListener("focus", () => {
    const r = document.querySelector('input[name="li-account-mode"][value="fixed"]');
    if (r) r.checked = true;
  });
})();
