/* 工作台：批次列表、筛选、卡片主按钮与菜单动作 */

import { api, closeModal, esc, imgUrl, openFolder, openModal, runJob, toast } from "./api.js";
import { $, state } from "./state.js";

const _hooks = {};

export function registerDashboardHooks(hooks) {
  Object.assign(_hooks, hooks);
}

export async function loadOverview() {
  try {
    const data = await api("/api/overview");
    state.needsSetup = Boolean(data.needs_setup);
    state.config = data.config || {};
    state.dirs = data.dirs || {};
    state.health = data.health || {};
    state.batches = data.batches || [];
    state.cards = data.cards || [];
    if (state.needsSetup) {
      $("disk-free-text").textContent = "待设置图库";
      $("imp-dst-label").textContent = "尚未配置图库目录";
      renderDashboard();
      _hooks.onNeedsSetup?.();
      return;
    }
    $("disk-free-text").textContent = `${state.health.drive || ""} 可用 ${state.health.disk_free_human || "?"}`;
    const origName = state.config.dir_originals || "原片";
    $("imp-dst-label").textContent = `${state.health.library_root || ""}\\${origName}`;
    renderDashboard();
    if (state.view === "import") _hooks.onRefreshImport?.();
    if (state.view === "health") _hooks.onRenderHealth?.();
  } catch (err) {
    toast(err.message, "err");
  }
}

export function renderDashboard() {
  const banners = [];
  if (state.needsSetup) {
    banners.push(`
      <div class="banner warn">
        <div class="banner-text">
          <strong>欢迎使用照片管家：请先选择你的照片图库根目录</strong>
          <span class="muted">设置后即可扫描批次、导入存储卡、极速选片与安全清理 RAW</span>
        </div>
        <div class="banner-actions">
          <button type="button" class="btn btn-primary btn-sm" data-action="open-onboarding">立即设置图库</button>
        </div>
      </div>
    `);
  }
  if (state.cards.length > 0) {
    const label = state.cards.map((c) => c.desc).join("、");
    banners.push(`
      <div class="banner warn">
        <div class="banner-text">
          <strong>检测到存储卡：${esc(label)}</strong>
          <span class="muted">可以直接把新拍的照片按日期建夹导入原片库</span>
        </div>
        <div class="banner-actions">
          <button type="button" class="btn btn-primary btn-sm" data-action="quick-import-card" data-path="${esc(state.cards[0].root)}">立即导入</button>
        </div>
      </div>
    `);
  }
  if (state.health.has_split_ledger) {
    banners.push(`
      <div class="banner info">
        <div class="banner-text">
          <strong>发现历史双台账记录（原片目录下有一份独立导入记录）</strong>
          <span class="muted">合并后，清理 RAW 与选片就能看到所有新导入的照片，原记录会自动备份</span>
        </div>
        <div class="banner-actions">
          <button type="button" class="btn btn-secondary btn-sm" data-action="merge-split-ledger">一键安全合并</button>
        </div>
      </div>
    `);
  }
  $("dashboard-banners").innerHTML = banners.join("");

  const all = state.batches;
  const todo = all.filter((b) => b.status === "new" || b.status === "culling" || b.status === "empty");
  const picked = all.filter((b) => b.status === "picked");
  const done = all.filter((b) => b.status === "jpg_only" || (b.status === "picked" && b.exported_count >= b.picked_count && b.picked_count > 0));
  $("cnt-all").textContent = all.length;
  $("cnt-todo").textContent = todo.length;
  $("cnt-picked").textContent = picked.length;
  $("cnt-done").textContent = done.length;

  let list = all;
  if (state.batchFilter === "todo") list = todo;
  else if (state.batchFilter === "picked") list = picked;
  else if (state.batchFilter === "done") list = done;
  if (state.searchText) {
    const q = state.searchText.toLowerCase();
    list = list.filter((b) => b.name.toLowerCase().includes(q) || b.rel_path.toLowerCase().includes(q));
  }

  const grid = $("batch-grid");
  const empty = $("batch-empty");
  if (!list.length) {
    grid.innerHTML = "";
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");

  grid.innerHTML = list
    .map((b) => {
      const cover = b.cover_path
        ? `<img src="${imgUrl("thumb", b.cover_path)}" loading="lazy" alt="" />`
        : `<div class="batch-cover-empty">空文件夹</div>`;
      const counts = `RAW ${b.raw_count} · JPG ${b.jpg_count}${b.video_count ? ` · 视频 ${b.video_count}` : ""}`;
      let sub = "";
      if (b.marks && b.marks.total > 0) {
        sub = `已标：精修 ${b.marks.pick} · 只留JPG ${b.marks.jpg} · 废片 ${b.marks.trash}`;
      } else if (b.picked_count > 0) {
        sub = `精选 ${b.picked_count} 张${b.exported_count ? ` · 成片已出 ${b.exported_count}` : ""}`;
      } else if (b.raw_count > 0) {
        sub = "尚未挑选（进入后按 1/2/3 三分类标片）";
      } else if (b.jpg_count > 0) {
        sub = "已仅留 JPG（无 RAW）";
      }

      const primaryBtnClass =
        b.primary_action === "cull" ? "btn-primary" :
        b.primary_action === "delete_empty" ? "btn-danger" : "btn-secondary";
      const quickDir = b.picked_dir || b.path;

      return `
      <article class="batch-card" data-id="${esc(b.id)}">
        <div class="batch-cover" data-action="trigger-primary" data-id="${esc(b.id)}">
          ${cover}
          <span class="badge-status badge-${esc(b.status)}">${esc(b.status_label)}</span>
        </div>
        <div class="batch-body">
          <div class="batch-name" title="${esc(b.name)}">${esc(b.name)}</div>
          <div class="batch-meta">
            <span>${counts}</span>
            <span>${esc(b.total_human)}</span>
          </div>
          <div class="batch-sub">${esc(sub)}</div>
          <div class="batch-foot">
            <button type="button" class="btn btn-sm primary-btn ${primaryBtnClass}" data-action="trigger-primary" data-id="${esc(b.id)}">${esc(b.primary_label)}</button>
            <button type="button" class="btn btn-ghost btn-sm" title="一键打开文件夹" data-action="open-folder" data-path="${esc(quickDir)}">📁</button>
            <div class="menu-wrap">
              <button type="button" class="btn btn-ghost btn-sm" data-action="toggle-card-menu" data-id="${esc(b.id)}">⋯</button>
              <div id="menu-${esc(b.id)}" class="dropdown-menu hidden">
                ${b.status !== "empty" ? `<button type="button" class="dropdown-item" data-action="enter-cull" data-id="${esc(b.id)}">进入选片室</button>` : ""}
                ${b.memory_dir ? `<button type="button" class="dropdown-item" data-action="open-memory-from-batch" data-id="${esc(b.memory_id)}">打开回忆相册 (${b.memory_count})</button>` : `<button type="button" class="dropdown-item" data-action="backfill-single-batch" data-id="${esc(b.id)}">提取/补建回忆相册</button>`}
                ${b.raw_count > 0 && b.jpg_count > 0 ? `<button type="button" class="dropdown-item" data-action="strip-batch-raws" data-id="${esc(b.id)}">整批只留 JPG（删 RAW）</button>` : ""}
                <button type="button" class="dropdown-item" data-action="open-folder" data-path="${esc(b.path)}">打开原片目录</button>
                ${b.picked_dir ? `<button type="button" class="dropdown-item" data-action="open-folder" data-path="${esc(b.picked_dir)}">打开精选目录</button>` : ""}
                ${b.memory_dir ? `<button type="button" class="dropdown-item" data-action="open-folder" data-path="${esc(b.memory_dir)}">打开回忆目录</button>` : ""}
                <button type="button" class="dropdown-item" data-action="copy-path" data-path="${esc(quickDir)}">复制目录路径</button>
                ${b.status === "empty" ? `<button type="button" class="dropdown-item danger" data-action="delete-empty-batch" data-id="${esc(b.id)}">删除空目录</button>` : ""}
              </div>
            </div>
          </div>
        </div>
      </article>`;
    })
    .join("");
}

export function toggleCardMenu(id) {
  document.querySelectorAll(".dropdown-menu").forEach((m) => {
    if (m.id !== `menu-${id}`) m.classList.add("hidden");
  });
  $(`menu-${id}`)?.classList.toggle("hidden");
}

export function triggerPrimary(id) {
  const b = state.batches.find((x) => x.id === id);
  if (!b) return;
  if (b.primary_action === "open_picked" && b.picked_dir) openFolder(b.picked_dir);
  else if (b.primary_action === "delete_empty") deleteEmptyBatch(id);
  else _hooks.onEnterCull?.(id);
}

export function deleteEmptyBatch(id) {
  const b = state.batches.find((x) => x.id === id);
  if (!b) return;
  openModal(
    "删除空文件夹",
    `<p>确定删除空目录 <code>${esc(b.name)}</code> 吗？（目录里没有任何文件）</p>`,
    `<button type="button" class="btn btn-ghost" data-action="close-modal">取消</button>
     <button type="button" class="btn btn-danger" data-action="confirm-delete-empty" data-id="${esc(id)}">确认删除</button>`
  );
}

export async function confirmDeleteEmpty(id) {
  closeModal();
  try {
    await api(`/api/batch/${encodeURIComponent(id)}/delete-empty`, "POST", {});
    toast("已删除空目录", "ok");
    loadOverview();
  } catch (err) {
    toast(err.message, "err");
  }
}

export function stripBatchRaws(id) {
  const b = state.batches.find((x) => x.id === id);
  if (!b) return;
  openModal(
    "整批只留 JPG（仅删 RAW）",
    `<p>将对批次 <strong>${esc(b.name)}</strong> 中「同时有 JPG 的 RAW」移入回收站，保留所有 JPG。</p>
     <p class="muted">• 纯 RAW 拍摄（没有同名 JPG）的不会动。<br/>• 已经放进精选的照片会保留 RAW，不被误删。</p>`,
    `<button type="button" class="btn btn-ghost" data-action="close-modal">取消</button>
     <button type="button" class="btn btn-primary" data-action="confirm-strip-batch" data-id="${esc(id)}">确认只留 JPG</button>`
  );
}

export async function confirmStripBatch(id) {
  closeModal();
  try {
    const res = await runJob("正在清理 RAW（保留 JPG）…", `/api/batch/${encodeURIComponent(id)}/strip-raws`, { keep_picked: true });
    toast(`完成：${res.deleted} 个 RAW 已进回收站（释放 ${res.bytes_freed_human}）`, "ok");
    loadOverview();
  } catch (err) {
    toast(err.message, "err");
  }
}

export async function mergeSplitLedger() {
  try {
    const res = await api("/api/clean/merge-ledger", "POST", {});
    toast(`合并成功：补入 ${res.files} 条文件记录、${res.batches} 个批次`, "ok");
    loadOverview();
  } catch (err) {
    toast(err.message, "err");
  }
}
