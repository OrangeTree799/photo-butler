/* 相册与成片画廊、旅游回忆相册、瘦身打包 ZIP、全屏暗色灯箱 */

import { api, clampPan, closeModal, esc, fitSizeFor, imgUrl, openModal, runJob, toast } from "./api.js";
import { $, MEM_ROLE_LABELS, state } from "./state.js";

const _hooks = {};

export function registerGalleryHooks(hooks) {
  Object.assign(_hooks, hooks);
}

export function switchGallerySub(sub) {
  state.gallery.sub = sub;
  document.querySelectorAll("#gallery-subtabs .seg").forEach((b) => {
    b.classList.toggle("active", b.dataset.gsub === sub);
  });
  $("gallery-exports-pane").classList.toggle("hidden", sub !== "exports");
  $("gallery-memories-pane").classList.toggle("hidden", sub !== "memories");
  if (sub === "exports") loadExports();
  else loadMemories();
}

export function loadGalleryView() {
  switchGallerySub(state.gallery.sub || "exports");
}

export async function loadExports() {
  try {
    const data = await api("/api/exports");
    state.gallery.exportsData = data;
    renderExports();
  } catch (err) {
    toast(err.message, "err");
  }
}

export function renderExports() {
  const d = state.gallery.exportsData;
  if (!d) return;
  const g = state.gallery;
  const folders = [{ name: "all", label: `全部 (${d.total})` }].concat(
    (d.folders || []).map((f) => ({ name: f.name, label: `${f.name} (${f.count})` }))
  );
  $("exports-folders").innerHTML = folders
    .map(
      (f) =>
        `<button type="button" class="pill ${g.expFolder === f.name ? "active" : ""}" data-action="select-export-folder" data-name="${esc(f.name)}">${esc(f.label)}</button>`
    )
    .join("");

  let list = d.items || [];
  if (g.expFolder !== "all") list = list.filter((x) => x.folder === g.expFolder);
  if (g.expSearch) {
    const q = g.expSearch.toLowerCase();
    list = list.filter((x) => x.name.toLowerCase().includes(q) || x.rel_path.toLowerCase().includes(q));
  }

  $("exports-summary").textContent = `共 ${list.length} 张成片（成片库总计 ${d.total} 张 · ${d.total_human}），点击看大图与「原片 vs 成品」对比`;

  const grid = $("exports-grid");
  const empty = $("exports-empty");
  if (!list.length) {
    grid.innerHTML = "";
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");
  state.gallery.exportsViewList = list;
  grid.innerHTML = list
    .map((x, idx) => {
      const ex = x.exif || {};
      const spec = [ex.focal_display || ex.focal, ex.fnumber, ex.exposure].filter(Boolean).join(" · ");
      return `
      <article class="pcard" data-action="open-exports-lightbox" data-idx="${idx}">
        <div class="pcard-cover">
          <img src="${imgUrl("thumb", x.path)}" loading="lazy" alt="" />
          ${x.orig_path ? `<span class="role-badge edited">可对比原片</span>` : ""}
          ${x.in_memories ? `<span class="pcard-tag-right">已在回忆</span>` : ""}
        </div>
        <div class="pcard-foot">
          <div class="pcard-name" title="${esc(x.rel_path)}">${esc(x.name)}</div>
          <div class="pcard-sub">
            <span>${esc(spec || x.folder)}</span>
            <span>${esc(x.size_human)}</span>
          </div>
        </div>
      </article>`;
    })
    .join("");
}

export function selectExportFolder(name) {
  state.gallery.expFolder = name;
  renderExports();
}

export function openExportsLightbox(idx) {
  openLightbox("exports", state.gallery.exportsViewList || [], idx);
}

export async function loadMemories() {
  try {
    const data = await api("/api/memories");
    state.gallery.memoriesData = data;
    if (state.gallery.activeMemoryId) {
      await openMemoryDetail(state.gallery.activeMemoryId, true);
    } else {
      renderMemoriesList();
    }
  } catch (err) {
    toast(err.message, "err");
  }
}

export function renderMemoriesList() {
  const d = state.gallery.memoriesData;
  if (!d) return;
  $("memories-list-wrap").classList.remove("hidden");
  $("memory-detail-wrap").classList.add("hidden");
  state.gallery.activeMemoryId = "";

  const items = d.items || [];
  const unb = d.unbackfilled || [];
  $("btn-open-backfill").textContent = unb.length
    ? `从原片补建旧批次回忆 (${unb.length})`
    : "从原片补建旧批次回忆";

  const grid = $("memories-grid");
  const empty = $("memories-empty");
  if (!items.length) {
    grid.innerHTML = "";
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");

  grid.innerHTML = items
    .map((m) => {
      const cover = m.cover_path
        ? `<img src="${imgUrl("thumb", m.cover_path)}" loading="lazy" alt="" />`
        : `<div class="batch-cover-empty">${m.zip_count ? "散图已清理 · 仅留 ZIP 包" : "空相册"}</div>`;
      const counts = `成品 ${m.edited_count} · 待修 ${m.pick_orig_count} · 留念 ${m.jpg_only_count}`;
      const zipTag = m.zip_count
        ? `<span class="badge-status badge-jpg_only">已打包 ZIP (${m.zip_count})</span>`
        : m.pending_exports_count > 0
          ? `<span class="badge-status badge-culling">有 ${m.pending_exports_count} 张新成片</span>`
          : `<span class="badge-status badge-picked">共 ${m.total_count} 张</span>`;
      const openDir = m.dir_exists
        ? m.path
        : (m.zips && m.zips[0]?.path ? m.path.replace(/\\[^\\]+$/, "") : d.memories_dir);
      return `
      <article class="batch-card">
        <div class="batch-cover" data-action="open-memory-detail" data-id="${esc(m.id)}">
          ${cover}
          ${zipTag}
        </div>
        <div class="batch-body">
          <div class="batch-name" title="${esc(m.name)}">${esc(m.name)}</div>
          <div class="batch-meta">
            <span>${counts}</span>
            <span>${esc(m.total_human)}</span>
          </div>
          <div class="batch-sub">${m.zips && m.zips.length ? `最新包：${esc(m.zips[0].name)} (${esc(m.zips[0].size_human)})` : "尚未打包 ZIP"}</div>
          <div class="batch-foot">
            <button type="button" class="btn btn-sm btn-primary primary-btn" data-action="open-memory-detail" data-id="${esc(m.id)}">${m.dir_exists ? "打开相册" : "查看归档"}</button>
            ${m.dir_exists ? `<button type="button" class="btn btn-sm btn-secondary" data-action="open-pack-modal" data-id="${esc(m.id)}">打包</button>` : ""}
            <button type="button" class="btn btn-ghost btn-sm" title="打开所在目录" data-action="open-folder" data-path="${esc(openDir)}">📁</button>
          </div>
        </div>
      </article>`;
    })
    .join("");
}

export async function openMemoryDetail(id, keepFilter = false) {
  try {
    const data = await api(`/api/memory/${encodeURIComponent(id)}/photos`);
    state.gallery.activeMemoryId = id;
    state.gallery.activeMemory = data;
    if (!keepFilter) state.gallery.memRoleFilter = "all";
    renderMemoryDetail();
  } catch (err) {
    toast(err.message, "err");
  }
}

export function openMemoryFromBatch(memId) {
  state.gallery.sub = "memories";
  state.gallery.activeMemoryId = memId;
  _hooks.onSwitchView?.("gallery");
}

export async function backfillSingleBatch(batchId) {
  try {
    const res = await runJob("正在为该批次建立回忆相册…", "/api/memory/backfill", {
      batch_ids: [batchId],
      sync_exports: true,
    });
    toast(`补建完成：移入留念 ${res.moved_jpg} 张，链接精修 ${res.linked_pick} 张，同步成片 ${res.synced_exports} 张`, "ok");
    _hooks.onOverviewReload?.();
  } catch (err) {
    toast(err.message, "err");
  }
}

function renderMemoryDetail() {
  const m = state.gallery.activeMemory;
  if (!m) return;
  $("memories-list-wrap").classList.add("hidden");
  $("memory-detail-wrap").classList.remove("hidden");

  const photos = m.photos || [];
  const edited = photos.filter((p) => p.role === "edited").length;
  const pickOrig = photos.filter((p) => p.role === "pick_orig").length;
  const jpgOnly = photos.filter((p) => p.role === "jpg_only").length;

  $("mem-detail-title").textContent = m.name;
  $("mem-detail-sub").textContent =
    `共 ${photos.length} 张 · 精修成品 ${edited} · 待修原图 ${pickOrig} · 留念JPG ${jpgOnly}` +
    (m.pending_exports_count ? ` · 成片库有 ${m.pending_exports_count} 张新成品可同步` : "");

  $("btn-mem-sync").disabled = !m.dir_exists;
  $("btn-mem-add").disabled = !m.dir_exists;
  $("btn-mem-pack").disabled = !m.dir_exists || photos.length === 0;
  $("btn-mem-sync").textContent = m.pending_exports_count
    ? `一键同步成片 (${m.pending_exports_count})`
    : "一键同步成片";

  const parentDir = m.path.replace(/\\[^\\]+$/, "");
  const zbar = $("mem-zips-bar");
  if (m.zips && m.zips.length) {
    zbar.classList.remove("hidden");
    zbar.innerHTML = `
      <span>已有打包归档：</span>
      <div class="zip-chips">
        ${m.zips
          .map(
            (z) =>
              `<button type="button" class="zip-chip" data-action="open-folder" data-path="${esc(parentDir)}">${esc(z.name)} · ${esc(z.size_human)} · ${esc(z.mtime_iso)}</button>`
          )
          .join("")}
      </div>`;
  } else {
    zbar.classList.add("hidden");
  }

  const rf = state.gallery.memRoleFilter || "all";
  const roles = [
    ["all", `全部 (${photos.length})`],
    ["edited", `精修成品 (${edited})`],
    ["pick_orig", `待修原图 (${pickOrig})`],
    ["jpg_only", `留念JPG (${jpgOnly})`],
  ];
  $("mem-role-filters").innerHTML = roles
    .map(
      ([k, lbl]) =>
        `<button type="button" class="pill ${rf === k ? "active" : ""}" data-action="set-mem-role-filter" data-role="${esc(k)}">${esc(lbl)}</button>`
    )
    .join("");

  const list = rf === "all" ? photos : photos.filter((p) => p.role === rf);
  state.gallery.memoryViewList = list;
  const grid = $("memory-photos-grid");
  if (!list.length) {
    grid.innerHTML = `<div class="muted" style="padding:24px">${m.dir_exists ? "当前筛选下没有照片" : "散图已清理，上方可查看已打包的 ZIP 文件"}</div>`;
    return;
  }
  grid.innerHTML = list
    .map((p, idx) => {
      const roleLabel = MEM_ROLE_LABELS[p.role] || p.role;
      return `
      <article class="pcard" data-action="open-memory-lightbox" data-idx="${idx}">
        <div class="pcard-cover">
          <img src="${imgUrl("thumb", p.path)}" loading="lazy" alt="" />
          <span class="role-badge ${esc(p.role)}">${esc(roleLabel)}</span>
          ${p.orig_path && p.role === "edited" ? `<span class="pcard-tag-right">可对比原片</span>` : ""}
        </div>
        <div class="pcard-foot">
          <div class="pcard-name" title="${esc(p.name)}">${esc(p.name)}</div>
          <div class="pcard-sub">
            <span>${esc(p.taken_iso.slice(5, 16))}</span>
            <span>${esc(p.size_human)}</span>
          </div>
        </div>
      </article>`;
    })
    .join("");
}

export function setMemRoleFilter(role) {
  state.gallery.memRoleFilter = role;
  renderMemoryDetail();
}

export function openMemoryLightbox(idx) {
  openLightbox("memory", state.gallery.memoryViewList || [], idx);
}

export async function openBackfillModal() {
  try {
    const data = state.gallery.memoriesData || (await api("/api/memories"));
    state.gallery.memoriesData = data;
    const unb = data.unbackfilled || [];
    if (!unb.length) {
      toast("所有含 JPG 的原片批次都已经建立过回忆相册了", "ok");
      return;
    }
    const memName = state.config.dir_memories || "回忆";
    const expName = state.config.dir_exports || "成片";
    openModal(
      "从原片补建旧批次回忆相册",
      `<p class="muted">自动把各批次中「没有同名 RAW 且未进精选」的留念 JPG <strong>移动</strong>到 <code>${esc(memName)}\\年份\\批次\\</code>，把有 RAW 或已精选的相机 JPG <strong>硬链接</strong>过去（0 额外空间）。</p>
       <div class="backfill-list">
         ${unb
           .map(
             (b) => `
           <label class="backfill-row">
             <span style="display:flex;align-items:center;gap:8px;">
               <input type="checkbox" class="bf-chk" value="${esc(b.id)}" checked />
               <strong>${esc(b.name)}</strong>
             </span>
             <span class="muted">JPG ${b.jpg_count} · RAW ${b.raw_count} · 精选 ${b.picked_count}</span>
           </label>`
           )
           .join("")}
       </div>
       <label class="chk"><input type="checkbox" id="bf-sync-exp" checked /> 补建后顺手从「${esc(expName)}」自动匹配替换精修成品</label>`,
      `<button type="button" class="btn btn-ghost" data-action="close-modal">取消</button>
       <button type="button" class="btn btn-primary" data-action="confirm-backfill">开始补建</button>`
    );
  } catch (err) {
    toast(err.message, "err");
  }
}

export async function confirmBackfill() {
  const ids = Array.from(document.querySelectorAll(".bf-chk:checked")).map((c) => c.value);
  if (!ids.length) {
    toast("请至少勾选一个批次", "err");
    return;
  }
  const syncExports = Boolean($("bf-sync-exp")?.checked);
  closeModal();
  try {
    const res = await runJob("正在补建回忆相册…", "/api/memory/backfill", {
      batch_ids: ids,
      sync_exports: syncExports,
    });
    toast(`补建 ${res.count} 个批次：移入留念 ${res.moved_jpg} 张、链接精修 ${res.linked_pick} 张、同步成片 ${res.synced_exports} 张`, "ok");
    loadMemories();
    _hooks.onOverviewReload?.();
  } catch (err) {
    toast(err.message, "err");
  }
}

export async function syncMemoryExports(id) {
  try {
    const res = await runJob("正在从成片目录匹配并同步…", `/api/memory/${encodeURIComponent(id)}/sync-exports`, {});
    const msg = `同步完成：匹配 ${res.matched} 张（替换旧图 ${res.replaced}、新增 ${res.added}、已最新 ${res.skipped_same}）`;
    toast(msg, "ok");
    if (res.ambiguous && res.ambiguous.length) {
      toast(`有 ${res.ambiguous.length} 张同名成片无法确定年份，建议点「手动加入成品」确认`, "info");
    }
    await openMemoryDetail(id, true);
  } catch (err) {
    toast(err.message, "err");
  }
}

export async function manualAddToMemory(id) {
  try {
    const pick = await api("/api/pick-files", "POST", { title: "选择要加入该回忆相册的精修成品" });
    const paths = pick.paths || [];
    if (!paths.length) return;
    const res = await api(`/api/memory/${encodeURIComponent(id)}/add-files`, "POST", {
      paths,
      replace_existing: true,
    });
    toast(`已加入成品：新增 ${res.added} 张、替换旧图 ${res.replaced} 张`, "ok");
    await openMemoryDetail(id, true);
  } catch (err) {
    toast(err.message, "err");
  }
}

export async function openPackMemoryModal(id) {
  try {
    const m = (state.gallery.activeMemory && state.gallery.activeMemory.memory_id === id)
      ? state.gallery.activeMemory
      : await api(`/api/memory/${encodeURIComponent(id)}/photos`);
    const cfg = state.config || {};
    const maxDim = Number(cfg.pack_max_dim || 2560);
    const quality = Number(cfg.pack_quality || 82);
    const shrinkEdited = Boolean(cfg.pack_shrink_edited);

    openModal(
      `打包回忆相册：${m.name}`,
      `<p class="muted">共 <strong>${(m.photos || []).length}</strong> 张图片 · 输出至 <code>${esc(m.default_zip_path)}</code></p>
       <div class="pack-preset-row">
         <button type="button" class="pack-card active" id="pack-mode-slim" data-action="select-pack-mode" data-mode="slim">
           <strong>轻度瘦身打包（推荐）</strong>
           <small>长边缩至 ${maxDim}px / 画质 ${quality}% / 保留 EXIF，省 70%~80% 空间</small>
         </button>
         <button type="button" class="pack-card" id="pack-mode-orig" data-action="select-pack-mode" data-mode="original">
           <strong>原图无损收纳</strong>
           <small>不重编码、100% 原始像素（ZIP 仅存储模式秒打）</small>
         </button>
       </div>
       <div id="pack-slim-opts" class="adv-grid" style="margin-top:4px;">
         <label class="field-inline"><span>最大长边</span><input id="pack-dim" type="number" class="input input-xs" value="${maxDim}" min="800" max="12000" step="100" /><span>px</span></label>
         <label class="field-inline"><span>JPEG 画质</span><input id="pack-qual" type="number" class="input input-xs" value="${quality}" min="50" max="98" step="1" /><span>%</span></label>
         <label class="chk full-span"><input id="pack-shrink-edited" type="checkbox" ${shrinkEdited ? "checked" : ""} /> 精修成品也一并瘦身（不勾选则精修成品保留原分辨率）</label>
       </div>
       ${m.zip_exists ? `<label class="chk"><input type="checkbox" id="pack-overwrite" /> 覆盖已存在的同名 .zip（不勾选则自动按时间新起文件名）</label>` : ""}
       <label class="chk"><input type="checkbox" id="pack-recycle" /> 校验 ZIP 无误后，将本回忆文件夹散图移入回收站（绝不碰原片和成片）</label>`,
      `<button type="button" class="btn btn-ghost" data-action="close-modal">取消</button>
       <button type="button" class="btn btn-primary" data-action="confirm-pack-memory" data-id="${esc(id)}">开始打包并校验</button>`
    );
    state.gallery.packMode = "slim";
  } catch (err) {
    toast(err.message, "err");
  }
}

export function selectPackMode(mode) {
  state.gallery.packMode = mode;
  $("pack-mode-slim")?.classList.toggle("active", mode === "slim");
  $("pack-mode-orig")?.classList.toggle("active", mode === "original");
  $("pack-slim-opts")?.classList.toggle("hidden", mode !== "slim");
}

export async function confirmPackMemory(id) {
  const mode = state.gallery.packMode || "slim";
  const maxDim = Number($("pack-dim")?.value || 2560);
  const quality = Number($("pack-qual")?.value || 82);
  const shrinkEdited = Boolean($("pack-shrink-edited")?.checked);
  const overwrite = Boolean($("pack-overwrite")?.checked);
  const recycleAfter = Boolean($("pack-recycle")?.checked);
  closeModal();
  try {
    const res = await runJob("正在打包回忆相册并校验完整性…", `/api/memory/${encodeURIComponent(id)}/pack`, {
      mode,
      max_dim: maxDim,
      quality,
      shrink_edited: shrinkEdited,
      overwrite,
      recycle_after_pack: recycleAfter,
      save_defaults: true,
    });
    const parentDir = res.zip_path.replace(/\\[^\\]+$/, "");
    openModal(
      "打包完成并校验通过",
      `<div class="done-box" style="padding:8px 0">
        <div class="done-icon">✓</div>
        <div class="settle-rows" style="text-align:left;margin-top:10px">
          <div class="settle-row pick"><span>包内照片</span><strong>${res.count} 张（瘦身 ${res.slim_count} / 原图 ${res.orig_count}）</strong></div>
          <div class="settle-row jpg"><span>体积变化</span><strong>${esc(res.src_human)} → ${esc(res.zip_human)}（省 ${esc(res.saved_human)} / ${res.saved_pct}%）</strong></div>
          ${res.recycled_count ? `<div class="settle-row trash"><span>散图已移入回收站</span><strong>${res.recycled_count} 张</strong></div>` : ""}
        </div>
        <p class="muted" style="margin-top:10px">压缩包：<code>${esc(res.zip_path)}</code></p>
      </div>`,
      `<button type="button" class="btn btn-ghost" data-action="close-modal">关闭</button>
       <button type="button" class="btn btn-primary" data-action="open-folder" data-path="${esc(parentDir)}">打开所在文件夹</button>`
    );
    loadMemories();
    _hooks.onOverviewReload?.();
  } catch (err) {
    toast(err.message, "err");
  }
}

export async function openAddExportToMemoryModal(exportPath) {
  try {
    const data = await api("/api/memories");
    const items = (data.items || []).filter((m) => m.dir_exists);
    if (!items.length) {
      toast("还没有可用的回忆相册，请先结算或补建一个回忆相册", "err");
      return;
    }
    openModal(
      "将成片加入回忆相册",
      `<div class="form-row">
         <label>选择目标回忆相册</label>
         <select id="add-exp-mem-id" class="input">
           ${items.map((m) => `<option value="${esc(m.id)}">${esc(m.name)}（${m.total_count} 张）</option>`).join("")}
         </select>
       </div>
       <label class="chk"><input type="checkbox" id="add-exp-replace" checked /> 自动替换相册里同名的未修相机 JPG（不伤原片）</label>`,
      `<button type="button" class="btn btn-ghost" data-action="close-modal">取消</button>
       <button type="button" class="btn btn-primary" data-action="confirm-add-export-to-memory" data-path="${esc(exportPath)}">加入相册</button>`
    );
  } catch (err) {
    toast(err.message, "err");
  }
}

export async function confirmAddExportToMemory(exportPath) {
  const memId = $("add-exp-mem-id")?.value;
  const replace = Boolean($("add-exp-replace")?.checked);
  if (!memId) return;
  closeModal();
  try {
    const res = await api(`/api/memory/${encodeURIComponent(memId)}/add-files`, "POST", {
      paths: [exportPath],
      replace_existing: replace,
    });
    toast(`已加入回忆相册（新增 ${res.added} / 替换 ${res.replaced}）`, "ok");
    if (state.gallery.sub === "exports") loadExports();
  } catch (err) {
    toast(err.message, "err");
  }
}

/* ---------- 全屏暗色灯箱 ---------- */

export function openLightbox(sourceType, items, index) {
  if (!items || !items.length) return;
  const lb = state.lightbox;
  lb.open = true;
  lb.sourceType = sourceType;
  lb.items = items;
  lb.index = Math.min(Math.max(0, index), items.length - 1);
  lb.showOrig = false;
  $("gallery-lightbox").classList.remove("hidden");
  renderLightbox();
}

export function closeLightbox() {
  state.lightbox.open = false;
  $("gallery-lightbox").classList.add("hidden");
}

export function currentLightboxItem() {
  const lb = state.lightbox;
  return lb.items[lb.index] || null;
}

export function applyLightboxTransform() {
  const lb = state.lightbox;
  const item = currentLightboxItem();
  const vp = $("lb-viewport");
  const img = $("lb-img");
  if (!item || !img.naturalWidth) return;

  const vw = vp.clientWidth;
  const vh = vp.clientHeight;
  const natW = img.naturalWidth;
  const natH = img.naturalHeight;
  const { fitW, fitH } = fitSizeFor(vw, vh, natW, natH);
  lb.fitW = fitW;
  lb.fitH = fitH;

  const dispW = fitW * lb.zoomFactor;
  const dispH = fitH * lb.zoomFactor;
  if (lb.zoomFactor <= 1.02) {
    lb.zoomFactor = 1.0;
    lb.panX = (vw - fitW) / 2;
    lb.panY = (vh - fitH) / 2;
    vp.classList.remove("zoomed");
    $("lb-zoom-hint").classList.add("hidden");
  } else {
    lb.panX = clampPan(vw, dispW, lb.panX);
    lb.panY = clampPan(vh, dispH, lb.panY);
    vp.classList.add("zoomed");
    const realW = (item.exif && item.exif.width) || natW;
    const pct = Math.round((dispW / realW) * 100);
    const hint = $("lb-zoom-hint");
    hint.textContent = `${pct}% · Ctrl+滚轮缩放 · 拖拽平移 · 双击/Space 还原`;
    hint.classList.remove("hidden");
  }
  img.style.width = `${dispW}px`;
  img.style.height = `${dispH}px`;
  img.style.transform = `translate(${lb.panX}px, ${lb.panY}px)`;

  if (lb.zoomFactor > 1.15 && !lb.isFullSrc) {
    lb.isFullSrc = true;
    const targetPath = lb.showOrig && item.orig_path ? item.orig_path : item.path;
    img.src = imgUrl("full", targetPath);
  }
}

export function zoomLightboxToFactor(nextFactor, clientX, clientY) {
  const lb = state.lightbox;
  const item = currentLightboxItem();
  const vp = $("lb-viewport");
  const img = $("lb-img");
  if (!item || !img.naturalWidth) return;

  const vpRect = vp.getBoundingClientRect();
  const vw = vp.clientWidth;
  const vh = vp.clientHeight;
  const { fitW } = fitSizeFor(vw, vh, img.naturalWidth, img.naturalHeight);
  const realW = (item.exif && item.exif.width) || img.naturalWidth;
  const maxFactor = Math.max(6.0, (realW * 4.0) / Math.max(fitW, 1));
  const clamped = Math.min(maxFactor, Math.max(1.0, nextFactor));

  const mx = clientX !== undefined ? clientX - vpRect.left : vw / 2;
  const my = clientY !== undefined ? clientY - vpRect.top : vh / 2;
  const oldW = fitW * lb.zoomFactor;
  const oldH = lb.fitH * lb.zoomFactor;
  const u = oldW ? (mx - lb.panX) / oldW : 0.5;
  const v = oldH ? (my - lb.panY) / oldH : 0.5;

  lb.zoomFactor = clamped;
  const newW = fitW * clamped;
  const newH = lb.fitH * clamped;
  lb.panX = mx - u * newW;
  lb.panY = my - v * newH;
  applyLightboxTransform();
}

export function toggleLightbox100(clientX, clientY) {
  const lb = state.lightbox;
  const item = currentLightboxItem();
  const vp = $("lb-viewport");
  const img = $("lb-img");
  if (!item || !img.naturalWidth) return;
  if (lb.zoomFactor > 1.05) {
    zoomLightboxToFactor(1.0, clientX, clientY);
  } else {
    const { fitW } = fitSizeFor(vp.clientWidth, vp.clientHeight, img.naturalWidth, img.naturalHeight);
    const realW = (item.exif && item.exif.width) || img.naturalWidth;
    zoomLightboxToFactor(Math.max(1.8, realW / Math.max(fitW, 1)), clientX, clientY);
  }
}

export function renderLightbox() {
  const lb = state.lightbox;
  const item = currentLightboxItem();
  if (!item) return;

  lb.zoomFactor = 1.0;
  lb.isFullSrc = false;
  lb.panX = 0;
  lb.panY = 0;
  $("lb-viewport").classList.remove("zoomed");
  $("lb-zoom-hint").classList.add("hidden");

  const activePath = lb.showOrig && item.orig_path ? item.orig_path : item.path;
  const img = $("lb-img");
  img.onload = () => applyLightboxTransform();
  img.src = imgUrl("preview", activePath);

  $("lb-title").textContent = `${lb.index + 1}/${lb.items.length} · ${item.name}`;
  const roleEl = $("lb-role");
  if (item.role && MEM_ROLE_LABELS[item.role]) {
    roleEl.className = `role-badge ${item.role}`;
    roleEl.textContent = MEM_ROLE_LABELS[item.role];
    roleEl.classList.remove("hidden");
  } else {
    roleEl.classList.add("hidden");
  }

  const cmpBtn = $("lb-compare-btn");
  const cmpPill = $("lb-compare-pill");
  if (item.orig_path) {
    cmpBtn.classList.remove("hidden");
    cmpBtn.textContent = lb.showOrig ? "切回精修成品 (\\)" : "对比原片 (\\)";
    cmpPill.classList.remove("hidden");
    cmpPill.textContent = lb.showOrig ? "当前显示：未修原片" : "当前显示：精修成品";
  } else {
    cmpBtn.classList.add("hidden");
    cmpPill.classList.add("hidden");
  }

  $("lb-add-mem-btn").classList.toggle("hidden", lb.sourceType !== "exports");

  const ex = item.exif || {};
  const parts = [
    item.taken_iso ? `拍摄：${item.taken_iso}` : "",
    ex.camera ? `机身：${ex.camera}` : "",
    ex.lens ? `镜头：${ex.lens}` : "",
    [ex.focal_display || ex.focal, ex.fnumber, ex.exposure, ex.iso ? `ISO ${ex.iso}` : ""].filter(Boolean).join(" · "),
    ex.width && ex.height ? `${ex.width}×${ex.height}` : "",
    item.size_human || "",
  ].filter(Boolean);
  $("lb-foot").innerHTML = `<span>${esc(parts.join("  |  "))}</span><span>←/→ 翻页 · Ctrl+滚轮缩放 · Esc 关闭</span>`;
}

export function stepLightbox(delta) {
  const lb = state.lightbox;
  if (!lb.items.length) return;
  const next = Math.min(lb.items.length - 1, Math.max(0, lb.index + delta));
  if (next !== lb.index) {
    lb.index = next;
    lb.showOrig = false;
    renderLightbox();
  }
}
