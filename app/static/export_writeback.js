// /export — "寫回瀏覽器" guided wizard
// API: /api/export/browser/{targets,preview,check,apply,file,restore}
// Steps: 1 選瀏覽器 → 2 選書籤 → 3 預覽 → 4 準備（或下載並匯入） → 5 完成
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
  const btn = (cls, text, onClick) => {
    const b = el("button", cls, text);
    b.type = "button";
    if (onClick) b.addEventListener("click", onClick);
    return b;
  };
  const filter = JSON.parse(root.dataset.filter || "{}");
  const dims = JSON.parse(root.dataset.dims || "[]");
  const status = $("wb-status");
  const say = (t) => { status.textContent = t || ""; };

  let profiles = [];
  let sel = null;          // chosen profile (from /targets)
  let lastPreview = null;  // /preview result
  let check = null;        // /check result
  const confirmed = new Set();   // checklist items the user ticked by hand

  const radio = (name) => (document.querySelector(`input[name="${name}"]:checked`) || {}).value;
  const setRadio = (name, v) => {
    const r = document.querySelector(`input[name="${name}"][value="${v}"]`);
    if (r) r.checked = true;
  };
  const fmtTime = (iso) => { try { return new Date(iso).toLocaleString(); } catch (e) { return iso; } };

  // ---------------------------------------------------------------- steps
  function goStep(n) {
    root.querySelectorAll(".wb-step").forEach((d) => { d.hidden = Number(d.dataset.step) !== n; });
    root.querySelectorAll("#wb-stepbar li").forEach((li) => {
      const s = Number(li.dataset.step);
      li.classList.toggle("is-current", s === n);
      li.classList.toggle("is-done", s < n);
    });
    say("");
  }
  root.querySelectorAll("[data-go]").forEach((b) => b.addEventListener("click", () => goStep(Number(b.dataset.go))));

  function setFileFlow(isFile) {
    const bar = $("wb-stepbar");
    bar.querySelector('[data-step="4"]').textContent = isFile ? "下載並匯入" : "準備";
    bar.querySelector('[data-step="5"]').hidden = isFile;
  }

  // ---------------------------------------------------------------- step 1
  function syncBadge(p) {
    const s = p.sync || { state: "unknown", label: "不確定有沒有同步" };
    const cls = { on: "badge badge-warn", off: "badge badge-ok", unknown: "badge" }[s.state] || "badge";
    return el("span", cls + " no-icon", s.label);
  }

  function card(p) {
    const c = btn("wb-card", null, () => choose(p));
    c.append(el("b", null, p.friendly || p.name));
    const badges = el("span", "row");
    badges.append(syncBadge(p));
    if (p.running) badges.append(el("span", "badge badge-warn no-icon", "瀏覽器開著"));
    c.append(badges);
    c.append(el("span", "small muted", p.direct
      ? "直接放回去（會先自動備份）"
      : "會產生一個檔案，照步驟匯入就好"));
    if (p.last_backup) c.append(el("span", "small muted", `上次寫回：${fmtTime(p.last_backup.created_at)}`));
    return c;
  }

  async function scan() {
    const b = $("wb-scan");
    b.disabled = true;
    $("wb-scan-status").textContent = "找找看…";
    try {
      const data = await api("/api/export/browser/targets");
      profiles = data.profiles || [];
      const box = $("wb-cards");
      box.replaceChildren(...profiles.map(card));
      $("wb-scan-status").textContent = profiles.length
        ? "點一個要放回去的瀏覽器："
        : "這台電腦上沒有找到瀏覽器。可以改用下面的「下載書籤檔（HTML）」。";
      b.textContent = "重新找一次";
      b.classList.remove("btn-primary");
    } catch (e) {
      $("wb-scan-status").textContent = "找不到：" + e.message;
    } finally {
      b.disabled = false;
    }
  }
  $("wb-scan").addEventListener("click", scan);

  function choose(p) {
    sel = p;
    lastPreview = null;
    check = null;
    confirmed.clear();
    setFileFlow(!p.direct);
    const syncOn = p.sync && p.sync.state === "on";
    $("wb-add-badge").hidden = !syncOn;
    renderChosen();
    goStep(2);
  }

  function renderChosen() {
    let head = $("wb-chosen");
    if (!head) {
      head = el("div", "row");
      head.id = "wb-chosen";
      root.querySelector('.wb-step[data-step="2"]').prepend(head);
    }
    head.replaceChildren(el("span", null, "放回："), el("b", null, sel.friendly || sel.name), syncBadge(sel),
      btn("btn-ghost btn-sm", "換一個", () => goStep(1)));
    if (sel.last_backup) head.append(btn("btn-ghost btn-sm", "還原成上次寫回前的樣子", () => restore(sel.last_backup)));
  }

  // ---------------------------------------------------------------- step 2 options
  function fillDims() {
    const opts = (s, withNone) => {
      s.replaceChildren();
      if (withNone) s.append(new Option("(不使用)", ""));
      dims.forEach((d) => s.append(new Option(d.question, d.key)));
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
      cb.addEventListener("change", () => setRadio("wb-scope", "tags"));
      lab.append(cb, " " + (name === "__none__" ? "(未標記)" : name));
      box.append(lab);
    });
  }
  $("wb-tag-dim").addEventListener("change", () => { setRadio("wb-scope", "tags"); fillValues(); });
  ["wb-dim1", "wb-dim2"].forEach((id) => $(id).addEventListener("change", () => setRadio("wb-layout", "tags")));

  function payload() {
    return {
      profile: sel ? sel.key : "",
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
      dedupe: $("wb-dedupe").checked,
      prune_empty: $("wb-prune").checked,
    };
  }

  // ---------------------------------------------------------------- step 3 preview
  function techDetails(lines) {
    const det = el("details", "small wb-tech");
    det.append(el("summary", null, "技術細節"));
    const ul = el("ul");
    lines.filter(Boolean).forEach((x) => ul.append(el("li", null, x)));
    det.append(ul);
    return det;
  }

  function summaryText(d) {
    const s = d.stats || {};
    const n = (k) => s[k] || 0;
    const app = sel.browser_short || "瀏覽器";
    if (!d.direct) {
      if (d.mode === "replace") return `匯入後，${app} 的書籤會換成這 ${n("after")} 個（原本有、但這次沒選到的 ${n("remove")} 個會被拿掉）。`;
      const already = n("already") ? `；另外 ${n("already")} 個${app}裡已經有了，不會重複放` : "";
      return `會產生一個檔案，匯入後會新增 ${n("add")} 個書籤${already}。原本的書籤不會動。`;
    }
    if (d.mode === "add") {
      const already = n("already") ? `另外 ${n("already")} 個瀏覽器裡已經有了，不會動。` : "";
      return `會新增 ${n("add")} 個書籤。${already}會先自動備份，隨時可以一鍵還原。`;
    }
    const parts = [`會新增 ${n("add")} 個`, `搬動 ${n("move")} 個`, `刪除 ${n("remove")} 個`];
    if (n("retitle")) parts.push(`改名 ${n("retitle")} 個`);
    return parts.join("、") + "；會先自動備份，隨時可以一鍵還原。";
  }

  function renderPreview(d) {
    lastPreview = d;
    const s = d.stats || {};
    const box = $("wb-preview-box");
    box.replaceChildren();
    box.append(el("p", "wb-q", `放回「${d.friendly || d.profile.name}」會變成這樣：`));
    box.append(el("p", "wb-summary", summaryText(d)));
    const nothing = !(s.add || s.move || s.remove || s.retitle);
    if (nothing) box.append(el("div", "alert alert-ok small", "瀏覽器裡已經是這個樣子了，沒有需要改的地方。"));
    if (d.direct && d.account_untouched != null) {
      box.append(el("div", "alert small",
        `這個瀏覽器的書籤存在 Google 帳戶裡。為了不被雲端蓋掉，整理好的書籤會放在「只存在這台電腦」的區域；帳戶裡原本的 ${d.account_untouched} 個書籤不會被改動。` +
        (d.mode === "add" ? "" : "所以瀏覽器裡會暫時有兩份（新的整理版 + 帳戶裡的舊版）；確認沒問題後，可以自己在書籤管理員刪掉舊的。")));
    }
    if (d.mode === "replace" && s.remove) {
      box.append(el("div", "alert alert-warn small", `有 ${s.remove} 個書籤不在你選的範圍內，會從瀏覽器拿掉${d.direct ? "（寫入前會先備份）" : ""}。`));
    }
    const ex = d.samples || {};
    const labels = { add: "會新增的", move: "會搬動的", remove: "會刪除的" };
    Object.keys(labels).forEach((k) => {
      if (!ex[k] || !ex[k].length) return;
      const det = el("details");
      det.append(el("summary", "small", `看看${labels[k]}（舉幾個例子）`));
      const ul = el("ul", "small");
      ex[k].forEach((x) => ul.append(el("li", null, `${x.title}　${x.from ? x.from + " → " : ""}${x.to || ""}`)));
      det.append(ul);
      box.append(det);
    });
    const tech = [`選到 ${d.selected} 筆；模式 ${d.mode}；書籤總數 ${s.before || 0} → ${s.after || 0}`,
      `新資料夾 ${s.folders_add || 0}、移除資料夾 ${s.folders_remove || 0}`,
      d.file ? `寫入檔案：${d.file}（儲存區 ${d.store}）` : `設定檔：${d.profile.path}`,
      ...(d.warnings || []),
      ...((d.sync && d.sync.reasons) || []).map((r) => "同步偵測：" + r)];
    box.append(techDetails(tech));
    $("wb-to-check").disabled = nothing && d.direct;
    $("wb-to-check").textContent = d.direct ? "下一步：準備寫入" : "下一步：下載並匯入";
  }

  async function preview() {
    if (!sel) return goStep(1);
    say("計算中…");
    try {
      renderPreview(await api("/api/export/browser/preview", { method: "POST", body: payload() }));
      goStep(3);
    } catch (e) {
      say(e.message);
    }
  }
  $("wb-preview").addEventListener("click", preview);
  $("wb-to-check").addEventListener("click", () => (lastPreview && lastPreview.direct ? openCheck() : openDownload()));

  // ---------------------------------------------------------------- step 4 checklist (direct)
  async function openCheck() {
    confirmed.clear();
    await refreshCheck();
    goStep(4);
  }

  async function refreshCheck(itemId) {
    say(itemId ? "檢查中…" : "");
    try {
      check = await api("/api/export/browser/check", { method: "POST", body: { profile: sel.key, mode: lastPreview.mode } });
      renderCheck();
      if (itemId) {
        const it = check.items.find((x) => x.id === itemId);
        say(it ? (it.ok ? "好了 ✓" : it.status) : "");
      }
    } catch (e) {
      say("檢查失敗：" + e.message);
    }
  }

  const manual = (it) => !it.checkable || it.ok === null || it.override;
  const itemDone = (it) => it.ok === true || (manual(it) && confirmed.has(it.id));

  function copyBox(text) {
    const w = el("span", "wb-copy");
    w.append(el("span", null, text), btn("btn-sm", "複製", async (ev) => {
      try { await navigator.clipboard.writeText(text); ev.target.textContent = "已複製"; } catch (e) { ev.target.textContent = "請手動選取複製"; }
    }));
    return w;
  }

  function renderCheck() {
    const box = $("wb-check-box");
    box.replaceChildren(el("p", "wb-q", "寫入前，照順序做完這幾件事："));
    (check.notes || []).forEach((n) => box.append(el("div", "alert small", n)));
    if (check.alternative) {
      const a = el("div", "alert alert-ok small");
      a.append(el("span", null, check.alternative.text + " "),
        btn("btn-sm", check.alternative.label, () => { setRadio("wb-mode", check.alternative.mode); preview(); }));
      box.append(a);
    }
    const ol = el("ol", "wb-check");
    check.items.forEach((it) => {
      const li = el("li", itemDone(it) ? "is-ok" : "");
      li.append(el("h4", null, (itemDone(it) ? "✓ " : "") + it.title));
      if (it.why) li.append(el("p", "small", it.why));
      const how = el("ol", "small");
      (it.how || []).forEach((h) => {
        const step = el("li");
        step.append(h === it.copy ? copyBox(h) : h);
        how.append(step);
      });
      li.append(how);
      if (it.note) li.append(el("p", "small muted", it.note));
      if (it.links && it.links.length) {
        const p = el("p", "small");
        it.links.forEach((l, i) => {
          const a = el("a", null, l.label);
          a.href = l.url;
          a.target = "_blank";
          a.rel = "noopener";
          if (i) p.append("　");
          p.append(a);
        });
        li.append(p);
      }
      const row = el("div", "row");
      if (it.checkable) row.append(btn("btn-sm", "幫我檢查", () => refreshCheck(it.id)));
      if (it.ok !== true && manual(it)) {
        row.append(btn("btn-sm" + (confirmed.has(it.id) ? "" : " btn-primary"),
          confirmed.has(it.id) ? "取消" : "我做好了", () => {
            confirmed.has(it.id) ? confirmed.delete(it.id) : confirmed.add(it.id);
            renderCheck();
          }));
      }
      if (it.checkable && it.status) row.append(el("span", "small " + (it.ok ? "" : "muted"), it.status));
      li.append(row);
      ol.append(li);
    });
    box.append(ol);
    const all = check.items.every(itemDone);
    const ap = $("wb-apply");
    ap.hidden = false;
    $("wb-download").hidden = true;
    ap.disabled = !all;
    ap.textContent = all ? `寫入「${lastPreview.friendly || lastPreview.profile.name}」` : "做完上面的事才能寫入";
  }

  async function apply() {
    if (!lastPreview) return;
    if (lastPreview.mode === "replace" && !confirm("確定要把瀏覽器的書籤整個換成整理好的版本嗎？（寫入前會先自動備份）")) return;
    say("寫入中…");
    try {
      const r = await fetch("/api/export/browser/apply", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(Object.assign(payload(), { token: lastPreview.token })),
      });
      const data = await r.json().catch(() => ({}));
      if (r.status === 409 && data.preview) {
        renderPreview(data.preview);
        goStep(3);
        say("瀏覽器裡的書籤在預覽之後有變動，請再看一次預覽。");
        return;
      }
      if (r.status === 409) {
        await refreshCheck();
        say(data.error || "瀏覽器還開著。");
        return;
      }
      if (!r.ok) throw new Error(data.error || r.statusText);
      renderDone(data);
      goStep(5);
    } catch (e) {
      say("寫入失敗：" + e.message);
    }
  }
  $("wb-apply").addEventListener("click", apply);

  // ---------------------------------------------------------------- step 5 done
  function renderDone(data) {
    const s = data.stats || {};
    const box = $("wb-done-box");
    const ok = el("div", "alert alert-ok");
    ok.append(el("b", null, "寫好了！"),
      el("div", null, `新增 ${s.add || 0} 個、搬動 ${s.move || 0} 個、刪除 ${s.remove || 0} 個。原本的書籤已經自動備份。`));
    box.replaceChildren(ok, el("p", "wb-q", "接下來："));
    const ol = el("ol");
    ((check && check.after) || ["重新打開瀏覽器，看看書籤是不是整理好的樣子。"]).forEach((x) => ol.append(el("li", null, x)));
    box.append(ol);
    box.append(el("p", "small", "不喜歡結果？先把瀏覽器關掉，再按這個按鈕，就會回到寫入前的樣子："));
    box.append(btn("wb-big", "還原成寫回前的樣子", () => restore(data.backup)));
    box.append(techDetails([`備份位置：${data.backup && data.backup.path}`, `寫入檔案：${data.file}（${data.store}）`]));
    lastPreview = null;
    sel.last_backup = data.backup;
  }

  async function restore(backup) {
    if (!sel || !backup) return;
    if (!confirm(`把「${sel.friendly || sel.name}」的書籤還原成 ${fmtTime(backup.created_at)} 寫入前的樣子？（請先把瀏覽器關掉；現在的書籤也會先備份）`)) return;
    say("還原中…");
    try {
      await api("/api/export/browser/restore", { method: "POST", body: { profile: sel.key, backup: backup.id } });
      say("已還原。重新打開瀏覽器就會看到原本的書籤。");
    } catch (e) {
      say("還原失敗：" + e.message);
    }
  }

  // ---------------------------------------------------------------- step 4 download (file browsers)
  function openDownload() {
    const box = $("wb-check-box");
    box.replaceChildren(el("p", "wb-q", "先按「下載檔案」，再照下面的步驟匯入："));
    const ol = el("ol", "wb-summary");
    (lastPreview.steps || []).forEach((x) => ol.append(el("li", null, x)));
    box.append(ol);
    $("wb-apply").hidden = true;
    $("wb-download").hidden = false;
    goStep(4);
  }

  async function download() {
    say("產生中…");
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
      say(`已下載「${a.download}」。照上面的步驟匯入就完成了。`);
    } catch (e) {
      say("下載失敗：" + e.message);
    }
  }
  $("wb-download").addEventListener("click", download);

  fillDims();
  goStep(1);
})();
