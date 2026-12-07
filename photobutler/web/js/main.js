/* 入口文件：模块组装、全局 data-action 事件委托、快捷键与心跳保活 */

import {
  api,
  clampPan,
  closeModal,
  copyLibDir,
  copyPath,
  openFolder,
  openLibDir,
  runJob,
  toast,
} from "./api.js";
import {
  applyLoupeTransform,
  applySyncZoomPositions,
  buildCompareKeys,
  confirmBurstBest,
  confirmSettle,
  drawClippingOverlay,
  enterCull,
  exportXmpMarks,
  flushMarks,
  importXmpMarks,
  jumpToPhoto,
  jumpToScene,
  markBurstBest,
  markCurrent,
  markKey,
  markSceneJpg,
  measureCompareRoiSharpness,
  moveStep,
  onChangeUnmarkedMode,
  openSettleModal,
  registerCullHooks,
  renderCullAll,
  applyCullFilter,
  setCullMode,
  setShotRating,
  toggleGridSel,
  toggleLoupe100,
  undoMark,
  zoomLoupeToFactor,
} from "./cull.js";
import {
  confirmDeleteEmpty,
  confirmStripBatch,
  deleteEmptyBatch,
  loadOverview,
  mergeSplitLedger,
  registerDashboardHooks,
  renderDashboard,
  stripBatchRaws,
  toggleCardMenu,
  triggerPrimary,
} from "./dashboard.js";
import {
  applyLightboxTransform,
  backfillSingleBatch,
  closeLightbox,
  confirmAddExportToMemory,
  confirmBackfill,
  confirmPackMemory,
  currentLightboxItem,
  loadExports,
  loadGalleryView,
  loadMemories,
  manualAddToMemory,
  openAddExportToMemoryModal,
  openBackfillModal,
  openExportsLightbox,
  openMemoryDetail,
  openMemoryFromBatch,
  openMemoryLightbox,
  openPackMemoryModal,
  registerGalleryHooks,
  renderLightbox,
  renderMemoriesList,
  selectExportFolder,
  selectPackMode,
  setMemRoleFilter,
  stepLightbox,
  switchGallerySub,
  syncMemoryExports,
  toggleLightbox100,
  zoomLightboxToFactor,
} from "./gallery.js";
import { clearPreviewCache, confirmExecClean, execClean, renderHealth, scanClean, updateCleanSel } from "./health.js";
import {
  addImportSource,
  appendTopic,
  applyTopic,
  confirmDeleteSources,
  execImport,
  openCleanupModal,
  refreshCardsUI,
  registerImportHooks,
  removeImportSource,
  resumeImportRemaining,
  scanImport,
  selectImportAll,
  selectImportLatestDate,
  selectImportNone,
  toggleImportDate,
  toggleImportGroup,
  updateCleanupModalUI,
  verifyImportSources,
} from "./import.js";
import { $, state } from "./state.js";
import { loadStats, selectStatsYear } from "./stats.js";
import {
  browseSettingLib,
  browseSetupLib,
  openOnboardingModal,
  openSettingsModal,
  registerViewHooks,
  saveOnboarding,
  saveSettings,
  switchView,
} from "./ui.js";

let _onboardingShown = false;

function wireHooks() {
  registerViewHooks({
    onDashboard: loadOverview,
    onGallery: loadGalleryView,
    onImport: refreshCardsUI,
    onStats: () => loadStats(false),
    onHealth: () => renderHealth(loadOverview),
  });
  registerDashboardHooks({
    onNeedsSetup: () => {
      if (!_onboardingShown) {
        _onboardingShown = true;
        openOnboardingModal();
      }
    },
    onRefreshImport: refreshCardsUI,
    onRenderHealth: () => renderHealth(loadOverview),
    onEnterCull: enterCull,
  });
  registerImportHooks({
    onOverviewReload: loadOverview,
  });
  registerGalleryHooks({
    onOverviewReload: loadOverview,
    onSwitchView: switchView,
  });
  registerCullHooks({
    onSwitchView: switchView,
    onOpenMemory: openMemoryFromBatch,
  });
}

function dispatchAction(el, e) {
  const action = el.dataset.action;
  if (!action) return;

  switch (action) {
    case "close-modal":
      closeModal();
      break;
    case "open-onboarding":
      openOnboardingModal();
      break;
    case "browse-setup-lib":
      browseSetupLib();
      break;
    case "save-onboarding":
      saveOnboarding();
      break;
    case "browse-setting-lib":
      browseSettingLib();
      break;
    case "save-settings":
      saveSettings();
      break;
    case "open-lib-dir":
      openLibDir(el.dataset.key);
      break;
    case "copy-lib-dir":
      copyLibDir(el.dataset.key);
      break;
    case "open-folder":
      openFolder(el.dataset.path);
      break;
    case "copy-path":
      copyPath(el.dataset.path);
      break;
    case "switch-view":
      switchView(el.dataset.view);
      break;
    case "trigger-primary":
      triggerPrimary(el.dataset.id);
      break;
    case "toggle-card-menu":
      e.stopPropagation();
      toggleCardMenu(el.dataset.id);
      break;
    case "enter-cull":
      enterCull(el.dataset.id);
      break;
    case "open-memory-from-batch":
      openMemoryFromBatch(el.dataset.id);
      break;
    case "backfill-single-batch":
      backfillSingleBatch(el.dataset.id);
      break;
    case "strip-batch-raws":
      stripBatchRaws(el.dataset.id);
      break;
    case "confirm-strip-batch":
      confirmStripBatch(el.dataset.id);
      break;
    case "delete-empty-batch":
      deleteEmptyBatch(el.dataset.id);
      break;
    case "confirm-delete-empty":
      confirmDeleteEmpty(el.dataset.id);
      break;
    case "merge-split-ledger":
      mergeSplitLedger();
      break;
    case "quick-import-card":
      switchView("import");
      addImportSource(el.dataset.path);
      break;
    case "add-import-source":
      addImportSource(el.dataset.path);
      break;
    case "remove-import-source":
      removeImportSource(Number(el.dataset.idx));
      break;
    case "append-topic":
      appendTopic(el.dataset.key, el.dataset.date);
      break;
    case "apply-topic":
      applyTopic(el.dataset.key, el.dataset.date);
      break;
    case "imp-select-all":
      selectImportAll();
      break;
    case "imp-select-none":
      selectImportNone();
      break;
    case "imp-select-latest":
      selectImportLatestDate();
      break;
    case "imp-toggle-date":
      toggleImportDate(el.dataset.date);
      break;
    case "resume-import-remaining":
      resumeImportRemaining();
      break;
    case "verify-import-sources":
      verifyImportSources();
      break;
    case "open-cleanup-modal":
      openCleanupModal();
      break;
    case "confirm-delete-sources":
      confirmDeleteSources();
      break;
    case "import-xmp":
      importXmpMarks();
      break;
    case "export-xmp":
      exportXmpMarks();
      break;
    case "set-xmp-rating":
      setShotRating(Number(el.dataset.rating));
      break;
    case "mark-key":
      markKey(el.dataset.key, el.dataset.mark);
      break;
    case "jump-to-photo":
      if (!e.target.classList.contains("gcard-chk")) {
        jumpToPhoto(el.dataset.key, el.dataset.loupe === "1");
      }
      break;
    case "jump-scene":
      jumpToScene(el.dataset.sceneId);
      break;
    case "mark-scene-jpg":
      markSceneJpg(el.dataset.sceneId);
      break;
    case "confirm-burst-best":
      confirmBurstBest(el.dataset.key);
      break;
    case "confirm-settle":
      confirmSettle();
      break;
    case "settle-back-dashboard":
      closeModal();
      switchView("dashboard");
      break;
    case "settle-open-memory":
      closeModal();
      openMemoryFromBatch(el.dataset.id);
      break;
    case "select-export-folder":
      selectExportFolder(el.dataset.name);
      break;
    case "open-exports-lightbox":
      openExportsLightbox(Number(el.dataset.idx));
      break;
    case "open-backfill-modal":
      openBackfillModal();
      break;
    case "confirm-backfill":
      confirmBackfill();
      break;
    case "open-memory-detail":
      openMemoryDetail(el.dataset.id);
      break;
    case "open-pack-modal":
      openPackMemoryModal(el.dataset.id);
      break;
    case "select-pack-mode":
      selectPackMode(el.dataset.mode);
      break;
    case "confirm-pack-memory":
      confirmPackMemory(el.dataset.id);
      break;
    case "set-mem-role-filter":
      setMemRoleFilter(el.dataset.role);
      break;
    case "open-memory-lightbox":
      openMemoryLightbox(Number(el.dataset.idx));
      break;
    case "confirm-add-export-to-memory":
      confirmAddExportToMemory(el.dataset.path);
      break;
    case "select-stats-year":
      selectStatsYear(el.dataset.year);
      break;
    case "clear-preview-cache":
      clearPreviewCache(loadOverview);
      break;
    case "confirm-exec-clean":
      confirmExecClean(el.dataset.mode, loadOverview);
      break;
    default:
      break;
  }
}

function bindEvents() {
  // 全局 data-action 事件委托（同时关闭已打开的卡片下拉菜单）
  document.addEventListener("click", (e) => {
    const actionEl = e.target.closest("[data-action]");
    if (!actionEl || actionEl.dataset.action !== "toggle-card-menu") {
      document.querySelectorAll(".dropdown-menu").forEach((m) => m.classList.add("hidden"));
    }
    if (actionEl) {
      dispatchAction(actionEl, e);
    }
  });

  document.addEventListener("change", (e) => {
    const t = e.target;
    if (t.classList.contains("gcard-chk")) {
      toggleGridSel(t);
    } else if (t.classList.contains("cln-chk")) {
      updateCleanSel();
    } else if (t.classList.contains("imp-group-chk")) {
      toggleImportGroup(t.dataset.key, t.checked);
    } else if (t.name === "settle-unmarked-mode") {
      onChangeUnmarkedMode(t.value);
    } else if (
      t.classList.contains("cleanup-group-chk") ||
      t.classList.contains("cleanup-ledger-chk") ||
      t.id === "cleanup-confirm-chk"
    ) {
      updateCleanupModalUI();
    }
  });

  document.querySelectorAll(".nav-tab").forEach((b) => {
    b.addEventListener("click", () => switchView(b.dataset.view));
  });
  $("btn-quick-folders").addEventListener("click", (e) => {
    e.stopPropagation();
    $("quick-folders-menu").classList.toggle("hidden");
  });
  $("disk-pill").addEventListener("click", () => switchView("health"));
  $("btn-recycle-bin").addEventListener("click", () => api("/api/open-recycle-bin", "POST", {}));
  $("btn-settings").addEventListener("click", openSettingsModal);
  $("modal-close").addEventListener("click", closeModal);

  $("btn-refresh-dashboard").addEventListener("click", loadOverview);
  $("btn-go-import").addEventListener("click", () => switchView("import"));
  $("btn-empty-import").addEventListener("click", () => switchView("import"));
  document.querySelectorAll("#batch-filters .pill").forEach((p) => {
    p.addEventListener("click", () => {
      document.querySelectorAll("#batch-filters .pill").forEach((x) => x.classList.remove("active"));
      p.classList.add("active");
      state.batchFilter = p.dataset.filter;
      renderDashboard();
    });
  });
  $("batch-search").addEventListener("input", (e) => {
    state.searchText = e.target.value.trim();
    renderDashboard();
  });

  // 导入
  $("btn-refresh-cards").addEventListener("click", refreshCardsUI);
  $("btn-add-source").addEventListener("click", async () => {
    const res = await api("/api/pick-folder", "POST", { title: "选择来源文件夹或存储卡" });
    if (res.path) addImportSource(res.path);
  });
  $("btn-pick-backup").addEventListener("click", async () => {
    const res = await api("/api/pick-folder", "POST", { title: "选择第二份备份目录" });
    if (res.path) $("imp-backup").value = res.path;
  });
  $("btn-scan-import").addEventListener("click", scanImport);
  $("btn-exec-import").addEventListener("click", execImport);

  // 统计
  $("btn-stats-refresh").addEventListener("click", () => loadStats(true));

  // 选片室
  $("btn-cull-back").addEventListener("click", async () => {
    await flushMarks();
    switchView("dashboard");
  });
  $("btn-xmp-menu")?.addEventListener("click", (e) => {
    e.stopPropagation();
    $("xmp-dropdown")?.classList.toggle("hidden");
  });
  $("btn-cull-open-dir").addEventListener("click", () => {
    if (state.cull.path) openFolder(state.cull.path);
  });
  document.querySelectorAll("#cull-filter-group .seg").forEach((s) => {
    s.addEventListener("click", () => {
      document.querySelectorAll("#cull-filter-group .seg").forEach((x) => x.classList.remove("active"));
      s.classList.add("active");
      state.cull.filter = s.dataset.cfilter;
      applyCullFilter();
      renderCullAll();
    });
  });
  document.querySelectorAll("#cull-mode-group .seg").forEach((s) => {
    s.addEventListener("click", () => setCullMode(s.dataset.cmode));
  });

  $("btn-toggle-info").addEventListener("click", () => {
    state.cull.showInfo = !state.cull.showInfo;
    $("btn-toggle-info").classList.toggle("active", state.cull.showInfo);
    renderCullAll();
  });
  $("btn-toggle-clip").addEventListener("click", () => {
    state.cull.showClip = !state.cull.showClip;
    $("btn-toggle-clip").classList.toggle("active", state.cull.showClip);
    drawClippingOverlay();
  });
  $("btn-calc-sharpness").addEventListener("click", async () => {
    try {
      const res = await runJob("正在本地评估连拍清晰度…", `/api/batch/${encodeURIComponent(state.cull.batchId)}/sharpness`, {});
      Object.assign(state.cull.sharpness, res.scores || {});
      toast("连拍全图清晰度评估完成", "ok");
      renderCullAll();
    } catch (err) {
      toast(err.message, "err");
    }
  });
  $("btn-open-settle").addEventListener("click", openSettleModal);

  $("btn-prev-photo").addEventListener("click", (e) => {
    e.stopPropagation();
    moveStep(-1);
  });
  $("btn-next-photo").addEventListener("click", (e) => {
    e.stopPropagation();
    moveStep(1);
  });
  $("loupe-burst-badge").addEventListener("click", () => setCullMode("compare"));
  $("btn-compare-exit").addEventListener("click", () => setCullMode("loupe"));
  $("btn-compare-reset").addEventListener("click", () => {
    state.cull.syncFactor = 1.0;
    state.cull.syncNormX = 0.5;
    state.cull.syncNormY = 0.5;
    applySyncZoomPositions();
  });
  $("btn-compare-100").addEventListener("click", () => {
    const firstVp = document.querySelector(".compare-view");
    const lay = firstVp?._layout;
    const shot = state.cull.shots.find((s) => s.key === state.cull.compareKeys[0]);
    if (lay && lay.fitW) {
      const realW = (shot?.exif?.width) || lay.natW || lay.fitW;
      state.cull.syncFactor = Math.max(1.8, realW / lay.fitW);
    } else {
      state.cull.syncFactor = 4.0;
    }
    applySyncZoomPositions();
  });
  $("btn-compare-roi-sharp").addEventListener("click", measureCompareRoiSharpness);

  $("btn-grid-compare").addEventListener("click", () => {
    if (state.cull.gridSelected.size < 2) {
      toast("请先勾选至少 2 张照片", "err");
      return;
    }
    buildCompareKeys();
    setCullMode("compare");
  });
  $("btn-grid-clear").addEventListener("click", () => {
    state.cull.gridSelected.clear();
    renderCullAll();
  });

  document.querySelectorAll(".cull-btn").forEach((b) => {
    b.addEventListener("click", () => markCurrent(b.dataset.mark));
  });
  $("btn-cull-burst-best").addEventListener("click", markBurstBest);
  $("btn-cull-unmark").addEventListener("click", () => markCurrent(""));
  $("btn-cull-undo").addEventListener("click", undoMark);
  $("btn-cull-zoom").addEventListener("click", () => toggleLoupe100());
  $("btn-cull-ext").addEventListener("click", () => {
    const s = state.cull.filtered.find((x) => x.key === state.cull.currentKey) || state.cull.filtered[0];
    if (s) api("/api/open-external", "POST", { path: s.preview_path }).catch((e) => toast(e.message, "err"));
  });
  $("chk-auto-next").addEventListener("change", (e) => {
    state.cull.autoNext = e.target.checked;
  });

  // 单张大图滚轮缩放/翻页与拖拽平移
  let lastWheelStep = 0;
  $("loupe-viewport").addEventListener("wheel", (e) => {
    if (e.ctrlKey) {
      e.preventDefault();
      const mult = e.deltaY < 0 ? 1.18 : 1 / 1.18;
      zoomLoupeToFactor(state.cull.zoomFactor * mult, e.clientX, e.clientY);
      return;
    }
    e.preventDefault();
    const now = performance.now();
    if (now - lastWheelStep < 80) return;
    lastWheelStep = now;
    moveStep(e.deltaY > 0 ? 1 : -1);
  }, { passive: false });

  $("loupe-viewport").addEventListener("dblclick", (e) => {
    if (e.target.closest("button")) return;
    toggleLoupe100(e.clientX, e.clientY);
  });

  let drag = null;
  $("loupe-viewport").addEventListener("mousedown", (e) => {
    if (e.target.closest("button") || state.cull.zoomFactor <= 1.02) return;
    drag = { startX: e.clientX, startY: e.clientY, origX: state.cull.panX, origY: state.cull.panY };
  });
  window.addEventListener("mousemove", (e) => {
    if (!drag) return;
    const dx = e.clientX - drag.startX;
    const dy = e.clientY - drag.startY;
    const vp = $("loupe-viewport");
    const c = state.cull;
    const dispW = c.fitW * c.zoomFactor;
    const dispH = c.fitH * c.zoomFactor;
    c.panX = clampPan(vp.clientWidth, dispW, drag.origX + dx);
    c.panY = clampPan(vp.clientHeight, dispH, drag.origY + dy);
    $("loupe-img").style.transform = `translate(${c.panX}px, ${c.panY}px)`;
  });
  window.addEventListener("mouseup", () => {
    drag = null;
  });

  // 并排对比同步缩放与拖拽
  $("compare-grid").addEventListener("wheel", (e) => {
    const vp = e.target.closest(".compare-view");
    if (!vp) return;
    if (e.ctrlKey) {
      e.preventDefault();
      const lay = vp._layout;
      const c = state.cull;
      if (lay && lay.dispW && lay.dispH) {
        const rect = vp.getBoundingClientRect();
        const mx = e.clientX - rect.left;
        const my = e.clientY - rect.top;
        c.syncNormX = Math.min(1, Math.max(0, (mx - lay.tx) / lay.dispW));
        c.syncNormY = Math.min(1, Math.max(0, (my - lay.ty) / lay.dispH));
      }
      const mult = e.deltaY < 0 ? 1.18 : 1 / 1.18;
      c.syncFactor = Math.min(12.0, Math.max(1.0, c.syncFactor * mult));
      applySyncZoomPositions();
    }
  }, { passive: false });

  $("compare-grid").addEventListener("dblclick", (e) => {
    const vp = e.target.closest(".compare-view");
    if (!vp) return;
    const c = state.cull;
    const lay = vp._layout;
    if (lay && lay.dispW && lay.dispH) {
      const rect = vp.getBoundingClientRect();
      c.syncNormX = Math.min(1, Math.max(0, (e.clientX - rect.left - lay.tx) / lay.dispW));
      c.syncNormY = Math.min(1, Math.max(0, (e.clientY - rect.top - lay.ty) / lay.dispH));
    }
    if (c.syncFactor > 1.05) {
      c.syncFactor = 1.0;
      c.syncNormX = 0.5;
      c.syncNormY = 0.5;
    } else if (lay && lay.fitW) {
      const shot = c.shots.find((s) => s.key === vp.dataset.key);
      const realW = (shot?.exif?.width) || lay.natW || lay.fitW;
      c.syncFactor = Math.max(1.8, realW / lay.fitW);
    } else {
      c.syncFactor = 4.0;
    }
    applySyncZoomPositions();
  });

  let cdrag = null;
  $("compare-grid").addEventListener("mousedown", (e) => {
    const vp = e.target.closest(".compare-view");
    if (!vp || state.cull.syncFactor <= 1.02) return;
    cdrag = { vp, startX: e.clientX, startY: e.clientY, normX: state.cull.syncNormX, normY: state.cull.syncNormY };
  });
  window.addEventListener("mousemove", (e) => {
    if (!cdrag) return;
    const lay = cdrag.vp._layout;
    const dispW = lay?.dispW || 2000;
    const dispH = lay?.dispH || 1500;
    const dx = e.clientX - cdrag.startX;
    const dy = e.clientY - cdrag.startY;
    state.cull.syncNormX = Math.min(1, Math.max(0, cdrag.normX - dx / dispW));
    state.cull.syncNormY = Math.min(1, Math.max(0, cdrag.normY - dy / dispH));
    applySyncZoomPositions();
  });
  window.addEventListener("mouseup", () => {
    cdrag = null;
  });

  window.addEventListener("resize", () => {
    if (state.view === "cull") {
      if (state.cull.mode === "loupe") applyLoupeTransform();
      else if (state.cull.mode === "compare") applySyncZoomPositions();
    }
    if (state.lightbox.open) applyLightboxTransform();
  });

  // 体检页
  $("btn-clean-scan").addEventListener("click", scanClean);
  $("btn-cln-all").addEventListener("click", () => {
    document.querySelectorAll(".cln-chk").forEach((c) => {
      c.checked = true;
    });
    updateCleanSel();
  });
  $("btn-cln-none").addEventListener("click", () => {
    document.querySelectorAll(".cln-chk").forEach((c) => {
      c.checked = false;
    });
    updateCleanSel();
  });
  $("btn-clean-exec").addEventListener("click", execClean);
  $("btn-clean-baseline").addEventListener("click", async () => {
    try {
      const res = await runJob("正在同步图库基线…", "/api/clean/baseline", { mark_orphans: false });
      toast(`基线完成：RAW ${res.raws}，配对 ${res.with_keeper}，纯RAW保护 ${res.without_keeper}`, "ok");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // 相册与成片 + 暗色灯箱
  document.querySelectorAll("#gallery-subtabs .seg").forEach((b) => {
    b.addEventListener("click", () => switchGallerySub(b.dataset.gsub));
  });
  $("exports-search").addEventListener("input", (e) => {
    state.gallery.expSearch = e.target.value.trim();
    import("./gallery.js").then((g) => g.renderExports());
  });
  $("btn-refresh-exports").addEventListener("click", loadExports);
  $("btn-refresh-memories").addEventListener("click", loadMemories);
  $("btn-open-backfill").addEventListener("click", openBackfillModal);
  $("btn-mem-back").addEventListener("click", renderMemoriesList);
  $("btn-mem-sync").addEventListener("click", () => {
    if (state.gallery.activeMemoryId) syncMemoryExports(state.gallery.activeMemoryId);
  });
  $("btn-mem-add").addEventListener("click", () => {
    if (state.gallery.activeMemoryId) manualAddToMemory(state.gallery.activeMemoryId);
  });
  $("btn-mem-pack").addEventListener("click", () => {
    if (state.gallery.activeMemoryId) openPackMemoryModal(state.gallery.activeMemoryId);
  });
  $("btn-mem-open").addEventListener("click", () => {
    const m = state.gallery.activeMemory;
    if (m) openFolder(m.dir_exists ? m.path : m.path.replace(/\\[^\\]+$/, ""));
  });

  $("lb-close-btn").addEventListener("click", closeLightbox);
  $("lb-prev").addEventListener("click", (e) => {
    e.stopPropagation();
    stepLightbox(-1);
  });
  $("lb-next").addEventListener("click", (e) => {
    e.stopPropagation();
    stepLightbox(1);
  });
  $("lb-zoom-btn").addEventListener("click", () => toggleLightbox100());
  $("lb-compare-btn").addEventListener("click", () => {
    const item = currentLightboxItem();
    if (!item || !item.orig_path) return;
    state.lightbox.showOrig = !state.lightbox.showOrig;
    renderLightbox();
  });
  $("lb-add-mem-btn").addEventListener("click", () => {
    const item = currentLightboxItem();
    if (item) openAddExportToMemoryModal(item.path);
  });
  $("lb-ext-btn").addEventListener("click", () => {
    const item = currentLightboxItem();
    if (item) api("/api/open-external", "POST", { path: item.path }).catch((e) => toast(e.message, "err"));
  });
  $("lb-dir-btn").addEventListener("click", () => {
    const item = currentLightboxItem();
    if (item) openFolder(item.path.replace(/\\[^\\]+$/, ""));
  });

  let lbWheelStep = 0;
  $("lb-viewport").addEventListener("wheel", (e) => {
    if (!state.lightbox.open) return;
    if (e.ctrlKey) {
      e.preventDefault();
      const mult = e.deltaY < 0 ? 1.18 : 1 / 1.18;
      zoomLightboxToFactor(state.lightbox.zoomFactor * mult, e.clientX, e.clientY);
      return;
    }
    e.preventDefault();
    const now = performance.now();
    if (now - lbWheelStep < 80) return;
    lbWheelStep = now;
    stepLightbox(e.deltaY > 0 ? 1 : -1);
  }, { passive: false });

  $("lb-viewport").addEventListener("dblclick", (e) => {
    if (e.target.closest("button")) return;
    toggleLightbox100(e.clientX, e.clientY);
  });

  let lbDrag = null;
  $("lb-viewport").addEventListener("mousedown", (e) => {
    if (e.target.closest("button") || state.lightbox.zoomFactor <= 1.02) return;
    lbDrag = { startX: e.clientX, startY: e.clientY, origX: state.lightbox.panX, origY: state.lightbox.panY };
  });
  window.addEventListener("mousemove", (e) => {
    if (!lbDrag) return;
    const lb = state.lightbox;
    const vp = $("lb-viewport");
    const dispW = lb.fitW * lb.zoomFactor;
    const dispH = lb.fitH * lb.zoomFactor;
    lb.panX = clampPan(vp.clientWidth, dispW, lbDrag.origX + e.clientX - lbDrag.startX);
    lb.panY = clampPan(vp.clientHeight, dispH, lbDrag.origY + e.clientY - lbDrag.startY);
    $("lb-img").style.transform = `translate(${lb.panX}px, ${lb.panY}px)`;
  });
  window.addEventListener("mouseup", () => {
    lbDrag = null;
  });

  // 键盘快捷键
  window.addEventListener("keydown", (e) => {
    if (state.lightbox.open) {
      if (!$("modal-backdrop").classList.contains("hidden")) {
        if (e.key === "Escape") closeModal();
        return;
      }
      if (e.key === "Escape") { e.preventDefault(); closeLightbox(); }
      else if (e.key === "ArrowLeft") { e.preventDefault(); stepLightbox(-1); }
      else if (e.key === "ArrowRight") { e.preventDefault(); stepLightbox(1); }
      else if (e.key === " ") { e.preventDefault(); toggleLightbox100(); }
      else if (e.key === "\\") {
        const item = currentLightboxItem();
        if (item && item.orig_path) {
          e.preventDefault();
          state.lightbox.showOrig = !state.lightbox.showOrig;
          renderLightbox();
        }
      }
      return;
    }

    if (state.view !== "cull") return;
    if (!$("modal-backdrop").classList.contains("hidden")) {
      if (e.key === "Escape") closeModal();
      return;
    }
    if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) return;

    if (e.shiftKey && /^Digit[0-5]$/.test(e.code)) {
      e.preventDefault();
      setShotRating(Number(e.code.slice(5)));
      return;
    }

    const k = e.key.toLowerCase();
    if (e.key === "ArrowLeft" || k === "a") { e.preventDefault(); moveStep(-1); }
    else if (e.key === "ArrowRight" || k === "d") { e.preventDefault(); moveStep(1); }
    else if (k === "1" || k === "p") { e.preventDefault(); markCurrent("pick"); }
    else if (k === "2" || k === "j") { e.preventDefault(); markCurrent("jpg"); }
    else if (k === "3" || k === "x" || e.key === "Delete") { e.preventDefault(); markCurrent("trash"); }
    else if (k === "b") { e.preventDefault(); markBurstBest(); }
    else if (k === "0") { e.preventDefault(); markCurrent(""); }
    else if (k === "z") { e.preventDefault(); undoMark(); }
    else if (k === " ") { e.preventDefault(); toggleLoupe100(); }
    else if (k === "c") {
      e.preventDefault();
      setCullMode(state.cull.mode === "compare" ? "loupe" : "compare");
    } else if (k === "g") {
      e.preventDefault();
      setCullMode(state.cull.mode === "grid" ? "loupe" : "grid");
    } else if (k === "i") {
      e.preventDefault();
      $("btn-toggle-info").click();
    } else if (k === "o") {
      e.preventDefault();
      $("btn-toggle-clip").click();
    } else if (k === "h") {
      e.preventDefault();
      $("btn-cull-ext").click();
    }
  });
}

function startHeartbeat() {
  const beat = () => fetch("/api/heartbeat", { method: "POST", credentials: "same-origin", body: "{}" }).catch(() => {});
  beat();
  setInterval(beat, 15000);

  let es = null;
  let esErrors = 0;
  let byeSent = false;

  const connectStream = () => {
    if (typeof EventSource === "undefined" || byeSent) return;
    if (es && es.readyState !== EventSource.CLOSED) return;
    try {
      es = new EventSource("/api/events");
      es.onopen = () => {
        esErrors = 0;
      };
      es.onerror = () => {
        esErrors += 1;
        if (esErrors >= 5 && es) {
          es.close();
          es = null;
        }
      };
    } catch {
      es = null;
    }
  };

  connectStream();

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      byeSent = false;
      beat();
      connectStream();
    }
  });

  window.addEventListener("pageshow", () => {
    byeSent = false;
    beat();
    connectStream();
  });

  const sendBye = () => {
    if (byeSent) return;
    byeSent = true;
    flushMarks({ beacon: true });
    if (es) {
      es.close();
      es = null;
    }
    if (navigator.sendBeacon) navigator.sendBeacon("/api/bye", "{}");
  };

  window.addEventListener("pagehide", sendBye);
  window.addEventListener("beforeunload", sendBye);
}

window.addEventListener("DOMContentLoaded", async () => {
  wireHooks();
  bindEvents();
  startHeartbeat();
  await loadOverview();
  const m = window.location.hash.match(/^#cull=([A-Za-z0-9_-]+)$/);
  if (m) {
    enterCull(m[1]);
  }
});
