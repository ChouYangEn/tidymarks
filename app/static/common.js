// Shared helpers
async function api(url, opts = {}) {
  const o = Object.assign({ headers: { "Content-Type": "application/json" } }, opts);
  if (o.body && typeof o.body !== "string") o.body = JSON.stringify(o.body);
  let r;
  try {
    r = await fetch(url, o);
  } catch (e) {
    throw new Error("連不到伺服器（程式是否已關閉？請確認終端機裡的伺服器還在執行）");
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || r.statusText);
  return data;
}
async function pollJob(jobId, onUpdate) {
  while (true) {
    const j = await api(`/api/jobs/${jobId}`);
    onUpdate && onUpdate(j);
    if (["done", "failed", "cancelled"].includes(j.status)) return j;
    await new Promise(r => setTimeout(r, 1000));
  }
}
// A stopped classification job: show the real cause and let the user decide
// (INTEGRATION_GUIDE 2.6: never switch source silently). onNewJob(jobId, label) is called
// after "重試" / "改用<來源>重跑" created the resumed job.
function jobFailureBox(job, onNewJob) {
  const f = job.failure || {};
  const box = document.createElement("div");
  box.className = "alert alert-danger job-failure";
  box.setAttribute("role", "alert");
  const body = document.createElement("div");
  body.className = "alert-body";
  const title = document.createElement("b");
  title.textContent = `${f.source ? "「" + f.source + "」" : "LLM "}沒有完成這個工作`;
  const msg = document.createElement("div");
  msg.textContent = f.message || (job.error || "").split("\n")[0];
  const left = Math.max((job.total || 0) - (job.done || 0), 0);
  const info = document.createElement("div");
  info.className = "small muted";
  info.textContent = `已完成 ${job.done || 0}/${job.total || 0}；未完成的 ${left} 項還留著，重跑會從這裡接著做。`;
  const row = document.createElement("div");
  row.className = "row";
  const mk = (label, source, cls) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "btn-sm " + (cls || "");
    b.textContent = label;
    b.addEventListener("click", async () => {
      const cloud = source && (job.fallback_cloud || {})[source];
      if (cloud !== undefined && cloud !== null &&
          !confirm(`「${source}」是雲端服務：書籤的網址和標題會送到 ${cloud || "該公司"} 分類。確定要改用它重跑？`)) return;
      row.querySelectorAll("button").forEach((x) => (x.disabled = true));
      try {
        const r = await api(`/api/jobs/${job.id}/retry`, { method: "POST", body: source ? { source } : {} });
        box.remove();
        onNewJob && onNewJob(r.job_id, source ? `改用「${source}」重跑` : "重試");
      } catch (e) {
        alert("無法重跑：" + e.message);
        row.querySelectorAll("button").forEach((x) => (x.disabled = false));
      }
    });
    return b;
  };
  if (job.can_retry !== false) row.appendChild(mk("重試", null, "btn-primary"));
  for (const name of job.fallback_options || []) row.appendChild(mk(`改用「${name}」重跑`, name));
  const link = document.createElement("a");
  link.href = "/settings";
  link.className = "btn btn-sm btn-ghost";
  link.textContent = "LLM 設定";
  row.appendChild(link);
  body.append(title, " ", msg, info, row);
  const close = document.createElement("button");
  close.type = "button"; close.className = "alert-close"; close.setAttribute("aria-label", "關閉"); close.textContent = "×";
  close.addEventListener("click", () => box.remove());
  box.append(body, close);
  return box;
}

// Pager "跳到第 N 頁": keep every other query parameter, only change ?page=, clamp to 1..pages.
document.addEventListener("submit", (e) => {
  const f = e.target.closest && e.target.closest("form.pager-jump");
  if (!f) return;
  e.preventDefault();
  const max = parseInt(f.dataset.pages, 10) || 1;
  let n = parseInt(f.elements.page.value, 10);
  if (isNaN(n)) return;
  n = Math.min(Math.max(n, 1), max);
  const u = new URL(location.href);
  u.searchParams.set("page", String(n));
  location.href = u.toString();
});
