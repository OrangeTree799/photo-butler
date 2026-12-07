/* 空间体检、缓存管理与孤立 RAW 清理 */

import { api, closeModal, esc, humanSize, imgUrl, openModal, runJob, toast } from "./api.js";
import { $, state } from "./state.js";

export function renderHealth(reloadOverview) {
  const h = state.health || {};
  const cache = h.cache || { files: 0, human: "0 B", limit_mb: 500 };
  $("health-cards").innerHTML = `
    <div class="stat-card">
      <div class="label">${esc(h.drive || "硬盘")} 可用空间</div>
      <div class="val">${esc(h.disk_free_human || "-")}</div>
      <div class="sub">总容量 ${esc(h.disk_total_human || "-")} · 剩余 ${h.disk_free_pct || 0}%</div>
    </div>
    <div class="stat-card">
      <div class="label">原片库总占用</div>
      <div class="val">${esc(h.originals_human || "-")}</div>
      <div class="sub">${h.batch_count || 0} 个批次 · ${h.originals_files || 0} 个文件</div>
    </div>
    <div class="stat-card">
      <div class="label">预览缓存（上限 ${cache.limit_mb || 500} MB）</div>
      <div class="val">${esc(cache.human || "0 B")}</div>
      <div class="sub" style="display:flex;justify-content:space-between;align-items:center;margin-top:6px;">
        <span>${cache.files || 0} 个缓存文件</span>
        <button type="button" class="btn btn-ghost btn-xs" data-action="clear-preview-cache">一键清空</button>
      </div>
    </div>
    <div class="stat-card">
      <div class="label">空文件夹</div>
      <div class="val">${(h.empty_batches || []).length} 个</div>
      <div class="sub">${(h.empty_batches || []).length ? h.empty_batches.map((e) => esc(e.name)).join("、") : "很干净"}</div>
    </div>
    <div class="stat-card">
      <div class="label">回忆相册与成片库</div>
      <div class="val">${esc(h.memories_human || "0 B")}</div>
      <div class="sub">成片 ${h.exports_count || 0} 张（${esc(h.exports_human || "0 B")}）</div>
    </div>
  `;

  const alerts = [];
  if (h.has_split_ledger) {
    alerts.push(`
      <div class="banner info">
        <div class="banner-text"><strong>检测到历史双台账</strong><span class="muted">建议先合并台账，让清理扫描能识别近期导入的照片</span></div>
        <button type="button" class="btn btn-primary btn-sm" data-action="merge-split-ledger">立即合并台账</button>
      </div>`);
  }
  if ((h.empty_batches || []).length > 0) {
    const first = h.empty_batches[0];
    alerts.push(`
      <div class="banner warn">
        <div class="banner-text"><strong>发现空拍摄目录：${esc(first.name)}</strong></div>
        <button type="button" class="btn btn-danger btn-sm" data-action="delete-empty-batch" data-id="${esc(first.id)}">删除空目录</button>
      </div>`);
  }
  $("health-alerts").innerHTML = alerts.join("");
}

export async function clearPreviewCache(onReload) {
  try {
    const res = await api("/api/cache/clear", "POST", {});
    toast(`已清空 ${res.deleted_files} 个缓存文件，释放 ${res.bytes_freed_human}`, "ok");
    await onReload?.();
  } catch (err) {
    toast(err.message, "err");
  }
}

export function updateCleanSel() {
  let cnt = 0;
  let bytes = 0;
  document.querySelectorAll(".cln-chk").forEach((chk) => {
    if (chk.checked) {
      const c = state.cleanCandidates[Number(chk.dataset.idx)];
      if (c) {
        cnt++;
        bytes += c.size;
      }
    }
  });
  $("clean-sel-summary").textContent = `已勾选 ${cnt} 个文件（${humanSize(bytes)}）`;
}

export function renderCleanList(res) {
  const cands = state.cleanCandidates;
  const bar = $("clean-toolbar");
  const list = $("clean-list");
  if (!cands.length) {
    bar.classList.add("hidden");
    list.innerHTML = `<div class="muted" style="padding:14px">扫描完成：RAW ${res.raws} 个 · JPG ${res.keepers} 个 · <strong>没有需要清理的孤立 RAW</strong>（另有 ${res.report_only.length} 条已保护/已提示）。</div>`;
    return;
  }
  bar.classList.remove("hidden");
  list.innerHTML = cands
    .map(
      (c, idx) => `
      <div class="clean-row">
        <input type="checkbox" class="cln-chk" data-idx="${idx}" checked />
        <img src="${imgUrl("thumb", c.path)}" loading="lazy" alt="" />
        <div>
          <div class="clean-row-title">${esc(c.name)} <span class="muted">(${esc(c.size_human)})</span></div>
          <div class="clean-row-sub">${esc(c.dir)} · ${esc(c.note)}</div>
        </div>
        <button type="button" class="btn btn-ghost btn-xs" data-action="open-folder" data-path="${esc(c.dir)}">打开目录</button>
      </div>`
    )
    .join("");
  updateCleanSel();
}

export async function scanClean() {
  try {
    const res = await runJob("正在扫描全库孤立 RAW…", "/api/clean/scan", {
      search_global: $("cln-global").checked,
      allow_untracked: $("cln-untracked").checked,
    });
    state.cleanScanId = res.scan_id;
    state.cleanCandidates = res.candidates || [];
    renderCleanList(res);
  } catch (err) {
    toast(err.message, "err");
  }
}

export function execClean() {
  const paths = [];
  document.querySelectorAll(".cln-chk").forEach((chk) => {
    if (chk.checked) {
      const c = state.cleanCandidates[Number(chk.dataset.idx)];
      if (c) paths.push(c.path);
    }
  });
  if (!paths.length) {
    toast("请至少勾选一个要清理的文件", "err");
    return;
  }
  const mode = $("cln-mode").value;
  state.pendingCleanPaths = paths;
  openModal(
    mode === "delete" ? "危险：确认永久删除" : "确认移入回收站",
    `<p>将${mode === "delete" ? "<strong>永久删除</strong>" : "移入回收站"}所选的 <strong>${paths.length}</strong> 个孤立 RAW 文件。</p>`,
    `<button type="button" class="btn btn-ghost" data-action="close-modal">取消</button>
     <button type="button" class="btn ${mode === "delete" ? "btn-danger" : "btn-primary"}" data-action="confirm-exec-clean" data-mode="${esc(mode)}">确定执行</button>`
  );
}

export async function confirmExecClean(mode, onReload) {
  closeModal();
  try {
    const res = await runJob("正在清理孤立 RAW…", "/api/clean/execute", {
      scan_id: state.cleanScanId,
      paths: state.pendingCleanPaths || [],
      mode,
    });
    toast(res.summary, "ok");
    await scanClean();
    await onReload?.();
  } catch (err) {
    toast(err.message, "err");
  }
}
