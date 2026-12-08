/* 公共工具、API 请求、目录打开与数学辅助 */

import { $, state } from "./state.js";

export function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function humanSize(bytes) {
  let v = Number(bytes || 0);
  const units = ["B", "KB", "MB", "GB", "TB"];
  for (const u of units) {
    if (v < 1024 || u === "TB") return u === "B" ? `${Math.round(v)} B` : `${v.toFixed(1)} ${u}`;
    v /= 1024;
  }
  return `${v.toFixed(1)} TB`;
}

export function imgUrl(kind, path) {
  return `/api/img/${kind}?path=${encodeURIComponent(path)}`;
}

export function toast(msg, type = "info") {
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  $("toast-box").appendChild(el);
  setTimeout(() => el.remove(), 3500);
}

export function showProgress(title, text) {
  $("progress-title").textContent = title;
  $("progress-text").textContent = text || "";
  $("progress-overlay").classList.remove("hidden");
}

export function hideProgress() {
  $("progress-overlay").classList.add("hidden");
}

export function openModal(title, bodyHtml, footHtml) {
  $("modal-title").textContent = title;
  $("modal-body").innerHTML = bodyHtml;
  $("modal-foot").innerHTML = footHtml || "";
  $("modal-backdrop").classList.remove("hidden");
}

export function closeModal() {
  $("modal-backdrop").classList.add("hidden");
}

export async function api(url, method = "GET", body = null, extra = null) {
  const opts = { method, credentials: "same-origin", headers: {} };
  if (extra && extra.signal) {
    opts.signal = extra.signal;
  }
  if (body !== null) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  let resp;
  try {
    resp = await fetch(url, opts);
  } catch (err) {
    if (err && err.name === "AbortError") throw err;
    throw new Error("与本地服务断开连接，请关闭窗口后重新双击「照片管家」启动");
  }
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.error || `请求失败 (${resp.status})`);
  return data;
}

export async function runJob(title, url, body) {
  showProgress(title, "正在启动…");
  try {
    const { job_id } = await api(url, "POST", body || {});
    while (true) {
      await new Promise((r) => setTimeout(r, 200));
      const job = await api(`/api/job/${job_id}`);
      $("progress-text").textContent = job.progress || "处理中…";
      if (job.status === "done") return job.result;
      if (job.status === "error") throw new Error(job.error || "执行失败");
    }
  } finally {
    hideProgress();
  }
}

export async function copyPath(text, hint = "已复制路径，在 Lightroom 导入框按 Ctrl+V 即可直达") {
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    toast(hint, "ok");
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
    toast(hint, "ok");
  }
}

export async function openFolder(path) {
  if (!path) return;
  try {
    await api("/api/open-folder", "POST", { path });
  } catch (err) {
    toast(err.message, "err");
  }
}

export function openLibDir(key) {
  $("quick-folders-menu").classList.add("hidden");
  const target = (state.dirs && state.dirs[key]) || state.health.library_root;
  if (target) openFolder(target);
  else toast("请先在设置中指定图库根目录", "err");
}

export function copyLibDir(key) {
  $("quick-folders-menu").classList.add("hidden");
  const target = (state.dirs && state.dirs[key]) || state.health.library_root;
  if (target) copyPath(target);
  else toast("请先在设置中指定图库根目录", "err");
}

export function clampPan(viewLen, dispLen, desired) {
  if (dispLen <= viewLen) return (viewLen - dispLen) / 2;
  return Math.min(0, Math.max(viewLen - dispLen, desired));
}

export function fitSizeFor(vpW, vpH, natW, natH) {
  if (!vpW || !vpH || !natW || !natH) return { fitW: vpW || 100, fitH: vpH || 100 };
  const ratio = Math.min(vpW / natW, vpH / natH);
  return { fitW: natW * ratio, fitH: natH * ratio };
}
