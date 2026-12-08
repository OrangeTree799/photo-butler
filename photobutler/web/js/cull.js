/* 沉浸式选片室：无级缩放、HDR 包围曝光保护、XMP 互通、场景分段、并排对比与结算 */

import { api, clampPan, closeModal, esc, fitSizeFor, humanSize, imgUrl, openModal, runJob, toast } from "./api.js";
import { $, state } from "./state.js";

const _hooks = {};
let _settleUnmarkedMode = "keep";
let _enterSeq = 0;

const FTHUMB_STEP = 90;
const FTHUMB_OVERSCAN = 15;
const GRID_CHUNK = 120;

let _fthumbNodes = new Map();
let _fthumbRaf = 0;
let _fthumbScrollBound = false;
let _gridObserver = null;
let _gridLastScene = -1;

function _setCullLoading(show, text = "正在读取批次照片…") {
  state.cull.loading = show;
  const vp = $("loupe-viewport");
  if (!vp) return;
  let el = $("cull-loading");
  if (!el && show) {
    el = document.createElement("div");
    el.id = "cull-loading";
    el.className = "cull-loading hidden";
    vp.appendChild(el);
  }
  if (!el) return;
  el.textContent = text;
  el.classList.toggle("hidden", !show);
}

function _rebuildShotMap() {
  const c = state.cull;
  c.shotByKey = new Map(c.shots.map((s) => [s.key, s]));
}

function _refreshXmpMenuLabel() {
  const c = state.cull;
  const menuBtn = $("btn-xmp-menu");
  const impBtn = $("btn-import-xmp");
  const cnt = Number(c.xmpAvailableCount || 0);
  if (menuBtn) menuBtn.textContent = cnt > 0 ? `XMP (${cnt}) ▾` : "XMP ▾";
  if (impBtn) {
    impBtn.textContent =
      cnt > 0 ? `读取 .xmp 星标预填三分类（${cnt} 张）` : "读取 .xmp 星标预填三分类（当前未发现）";
  }
}

function _starBarHtml(rating, withHint = false) {
  const r = Number(rating || 0);
  const stars = [1, 2, 3, 4, 5]
    .map(
      (n) =>
        `<button type="button" class="star-btn${r >= n ? " lit" : ""}" data-action="set-xmp-rating" data-rating="${n}" title="设为 ${n} 星 (Shift+${n})">★</button>`
    )
    .join("");
  const clr = `<button type="button" class="star-btn clear" data-action="set-xmp-rating" data-rating="0" title="清除星级 (Shift+0)">×</button>`;
  return `${stars}${clr}${withHint ? `<span class="star-hint">Shift+0~5</span>` : ""}`;
}

function renderStarBar(shot) {
  const r = shot && typeof shot.xmp_rating === "number" ? shot.xmp_rating : 0;
  const bottom = $("cull-star-bar");
  if (bottom) bottom.innerHTML = shot ? _starBarHtml(r, true) : "";
  const hud = $("hud-rating");
  if (hud) {
    hud.innerHTML = shot
      ? `<span class="muted">XMP 星级</span><span class="star-bar">${_starBarHtml(r, false)}</span>`
      : "";
  }
}

export function registerCullHooks(hooks) {
  Object.assign(_hooks, hooks);
}

export function currentShot() {
  const c = state.cull;
  if (c.filteredIndexByKey.has(c.currentKey)) {
    return c.shotByKey.get(c.currentKey) || c.filtered[0] || null;
  }
  return c.filtered[0] || null;
}

export function currentIndex() {
  const c = state.cull;
  const idx = c.filteredIndexByKey.get(c.currentKey);
  return idx === undefined ? -1 : idx;
}

export async function enterCull(batchId) {
  const reqSeq = ++_enterSeq;
  const c = state.cull;
  clearTimeout(c.histTimer);
  c.histTimer = null;
  c.histAbort?.abort();
  c.histAbort = null;
  clearTimeout(c.preloadTimer);
  c.preloadTimer = null;
  c.preloadSeq += 1;

  c.batchId = batchId;
  c.shots = [];
  c.scenes = [];
  c.filtered = [];
  c.currentKey = "";
  c.shotByKey = new Map();
  c.filteredIndexByKey = new Map();
  c.listVersion += 1;

  const batchMeta = state.batches.find((b) => b.id === batchId);
  $("cull-batch-name").textContent = batchMeta ? batchMeta.name : "加载中…";
  $("cull-counters").textContent = "加载中…";
  $("loupe-img").removeAttribute("src");
  $("loupe-mark-badge").classList.add("hidden");
  $("loupe-burst-badge").classList.add("hidden");
  $("cull-loupe").classList.remove("hidden");
  $("cull-compare").classList.add("hidden");
  $("cull-grid").classList.add("hidden");
  $("filmstrip").innerHTML = "";
  _fthumbNodes.clear();
  _hooks.onSwitchView?.("cull");
  _setCullLoading(true, "正在扫描批次照片与 EXIF…");

  try {
    const data = await api(`/api/batch/${encodeURIComponent(batchId)}/photos`);
    if (reqSeq !== _enterSeq) return;
    c.batchId = batchId;
    c.name = data.name;
    c.path = data.path;
    c.pickedDir = data.picked_dir;
    c.shots = data.shots || [];
    c.scenes = data.scenes || [];
    c.xmpAvailableCount = Number(data.xmp_available_count || 0);
    c.filter = "all";
    c.mode = "loupe";
    c.zoomFactor = 1.0;
    c.isFullSrc = false;
    c.syncFactor = 1.0;
    c.syncFullSrc = false;
    c.undoStack = [];
    c.gridSelected = new Set();
    c.sharpness = {};
    c.roiSharpness = {};
    c.pendingMarks = {};
    c.viewed = new Set(c.shots.filter((s) => s.viewed).map((s) => s.key));
    c.pendingViewed = new Set();
    c.preloadCache.clear();
    _rebuildShotMap();

    _setCullLoading(false);
    $("cull-batch-name").textContent = c.name;
    _refreshXmpMenuLabel();
    document.querySelectorAll("#cull-filter-group .seg").forEach((s) => s.classList.toggle("active", s.dataset.cfilter === "all"));
    document.querySelectorAll("#cull-mode-group .seg").forEach((s) => s.classList.toggle("active", s.dataset.cmode === "loupe"));

    applyCullFilter();
    const startIdx = Math.min(Math.max(0, data.last_index || 0), Math.max(0, c.filtered.length - 1));
    c.currentKey = c.filtered[startIdx] ? c.filtered[startIdx].key : "";
    renderCullAll();
  } catch (err) {
    if (reqSeq !== _enterSeq) return;
    _setCullLoading(false);
    toast(err.message, "err");
    _hooks.onSwitchView?.("dashboard");
  }
}

function markViewedKeys(keys) {
  const c = state.cull;
  let added = false;
  for (const k of keys) {
    if (!k || c.viewed.has(k)) continue;
    c.viewed.add(k);
    c.pendingViewed.add(k);
    const shot = c.shotByKey.get(k);
    if (shot) shot.viewed = true;
    added = true;
  }
  if (added) scheduleSave();
}

export function applyCullFilter() {
  const c = state.cull;
  const f = c.filter;
  c.filtered = c.shots.filter((s) => {
    if (f === "all") return true;
    if (f === "unmarked") return !s.mark;
    if (f === "burst") return s.burst_id > 0;
    return s.mark === f;
  });
  c.filteredIndexByKey = new Map(c.filtered.map((s, i) => [s.key, i]));
  c.listVersion += 1;
  if (!c.filteredIndexByKey.has(c.currentKey)) {
    c.currentKey = c.filtered[0] ? c.filtered[0].key : "";
  }
}

function updateCullCounters() {
  const c = state.cull;
  const shots = c.shots;
  let pick = 0;
  let unmarked = 0;
  let jpg = 0;
  let trash = 0;
  let freed = 0;
  for (const s of shots) {
    if (s.mark === "pick") pick++;
    else if (s.mark === "jpg") {
      jpg++;
      if (s.raw_path && s.jpg_path) freed += s.raw_size;
    } else if (s.mark === "trash") {
      trash++;
      freed += s.total_size;
    } else unmarked++;
  }
  $("cull-counters").textContent =
    `${shots.length}张 · 精修 ${pick} · 未标 ${unmarked} · 留JPG ${jpg} · 废 ${trash} · 已看 ${c.viewed.size}`;
  $("btn-open-settle").textContent = freed > 0 ? `完成并结算（释放 ${humanSize(freed)}）` : "完成并结算";
}

export function renderCullAll() {
  updateCullCounters();
  const c = state.cull;
  $("cull-loupe").classList.toggle("hidden", c.mode !== "loupe");
  $("cull-compare").classList.toggle("hidden", c.mode !== "compare");
  $("cull-grid").classList.toggle("hidden", c.mode !== "grid");

  if (c.mode === "loupe") renderLoupe();
  else if (c.mode === "compare") renderCompare();
  else renderGrid();

  renderFilmstrip();
  updateBottomButtons();
}

function updateBottomButtons() {
  const cur = currentShot();
  const m = cur ? cur.mark : "";
  document.querySelectorAll(".cull-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.mark === m);
  });
  renderStarBar(cur);
}

function _runPreloadQueue(idx, seq) {
  const c = state.cull;
  if (seq !== c.preloadSeq || c.mode !== "loupe") return;
  const offsets = [1, 2, -1, 3, 4, -2];
  const queue = [];
  for (const d of offsets) {
    const s = c.filtered[idx + d];
    if (!s) continue;
    const url = imgUrl("preview", s.preview_path);
    if (!c.preloadCache.has(url)) queue.push(url);
  }
  let pos = 0;
  let active = 0;
  const pump = () => {
    if (seq !== c.preloadSeq || c.mode !== "loupe") return;
    while (active < 2 && pos < queue.length) {
      const url = queue[pos++];
      if (c.preloadCache.has(url)) continue;
      active++;
      const im = new Image();
      const done = () => {
        active--;
        pump();
      };
      im.onload = done;
      im.onerror = done;
      im.src = url;
      c.preloadCache.set(url, im);
      if (c.preloadCache.size > 40) {
        const firstKey = c.preloadCache.keys().next().value;
        c.preloadCache.delete(firstKey);
      }
    }
  };
  pump();
}

function preloadAround(idx) {
  const c = state.cull;
  clearTimeout(c.preloadTimer);
  const seq = ++c.preloadSeq;
  c.preloadTimer = setTimeout(() => {
    c.preloadTimer = null;
    _runPreloadQueue(idx, seq);
  }, 80);
}

function burstRankInfo(shot) {
  const c = state.cull;
  const sc = c.sharpness[shot.key];
  if (typeof sc !== "number") return null;
  if (shot.burst_id <= 0) return { score: sc, rank: 0, total: 0 };
  const peers = c.shots
    .filter((s) => s.burst_id === shot.burst_id && typeof c.sharpness[s.key] === "number")
    .map((s) => ({ key: s.key, score: c.sharpness[s.key] }))
    .sort((a, b) => b.score - a.score);
  const rank = peers.findIndex((p) => p.key === shot.key) + 1;
  return { score: sc, rank, total: peers.length };
}

export function applyLoupeTransform() {
  const c = state.cull;
  const shot = currentShot();
  const vp = $("loupe-viewport");
  const img = $("loupe-img");
  if (!shot || !img.naturalWidth) return;

  const vw = vp.clientWidth;
  const vh = vp.clientHeight;
  const natW = img.naturalWidth;
  const natH = img.naturalHeight;
  const { fitW, fitH } = fitSizeFor(vw, vh, natW, natH);
  c.fitW = fitW;
  c.fitH = fitH;

  const dispW = fitW * c.zoomFactor;
  const dispH = fitH * c.zoomFactor;
  if (c.zoomFactor <= 1.02) {
    c.zoomFactor = 1.0;
    c.panX = (vw - fitW) / 2;
    c.panY = (vh - fitH) / 2;
    vp.classList.remove("zoomed");
    $("loupe-zoom-hint").classList.add("hidden");
  } else {
    c.panX = clampPan(vw, dispW, c.panX);
    c.panY = clampPan(vh, dispH, c.panY);
    vp.classList.add("zoomed");
    const realW = (shot.exif && shot.exif.width) || natW;
    const pct = Math.round((dispW / realW) * 100);
    const hint = $("loupe-zoom-hint");
    hint.textContent = `${pct}% · Ctrl+滚轮缩放 · 拖拽平移 · 双击/Space 还原`;
    hint.classList.remove("hidden");
    $("loupe-clip-canvas").classList.add("hidden");
  }

  img.style.width = `${dispW}px`;
  img.style.height = `${dispH}px`;
  img.style.transform = `translate(${c.panX}px, ${c.panY}px)`;

  if (c.zoomFactor > 1.15 && !c.isFullSrc) {
    c.isFullSrc = true;
    img.src = imgUrl("full", shot.preview_path);
  }
}

function renderLoupe() {
  const c = state.cull;
  const shot = currentShot();
  const img = $("loupe-img");
  const vp = $("loupe-viewport");
  if (!shot) {
    img.removeAttribute("src");
    $("hud-filename").textContent = "当前筛选下没有照片";
    $("hud-exif").innerHTML = "";
    $("hud-advice").classList.add("hidden");
    $("loupe-mark-badge").classList.add("hidden");
    $("loupe-burst-badge").classList.add("hidden");
    return;
  }

  markViewedKeys([shot.key]);
  updateCullCounters();
  const idx = currentIndex();
  preloadAround(idx);

  c.zoomFactor = 1.0;
  c.isFullSrc = false;
  c.panX = 0;
  c.panY = 0;
  vp.classList.remove("zoomed");
  $("loupe-zoom-hint").classList.add("hidden");

  const preloadSeq = c.preloadSeq;
  img.onload = () => {
    applyLoupeTransform();
    if (c.showClip && c.zoomFactor <= 1.02) drawClippingOverlay();
    if (c.preloadTimer && preloadSeq === c.preloadSeq) {
      clearTimeout(c.preloadTimer);
      c.preloadTimer = null;
      _runPreloadQueue(idx, preloadSeq);
    }
  };
  img.src = imgUrl("preview", shot.preview_path);

  const badge = $("loupe-mark-badge");
  const markNames = { pick: "精修（RAW+JPG）", jpg: "只留 JPG", trash: "废片（将进回收站）" };
  if (shot.mark) {
    badge.className = `loupe-mark-badge ${shot.mark}`;
    badge.textContent = markNames[shot.mark];
  } else {
    badge.className = "loupe-mark-badge unmarked";
    badge.textContent = "未标（结算时可选）";
  }

  const bBadge = $("loupe-burst-badge");
  if (shot.burst_id > 0) {
    bBadge.classList.remove("hidden");
    bBadge.classList.toggle("hdr", Boolean(shot.is_bracket));
    bBadge.textContent = shot.is_bracket
      ? `🛡 ${shot.bracket_reason || "包围曝光 (HDR)"} #${shot.burst_id}（${shot.burst_index}/${shot.burst_size}）· C 对比（按 B 会二次确认）`
      : `连拍组 #${shot.burst_id}（${shot.burst_index}/${shot.burst_size}）· C 并排对比 · B 留这张其余废片`;
  } else {
    bBadge.classList.add("hidden");
    bBadge.classList.remove("hdr");
  }

  $("loupe-hud").classList.toggle("hidden", !c.showInfo);
  if (c.showInfo) renderHud(shot, idx);
}

async function renderHud(shot, idx) {
  const ex = shot.exif || {};
  $("hud-filename").textContent = `${idx + 1}/${state.cull.filtered.length} · ${shot.stem}`;
  const resText = ex.width && ex.height ? `${ex.width}×${ex.height}` : "";
  const lines = [
    `拍摄：${shot.taken_iso}${shot.scene_id ? ` · 场景 ${shot.scene_id}` : ""}`,
    ex.camera ? `机身：${ex.camera}` : "",
    ex.lens ? `镜头：${ex.lens}` : "",
    [ex.focal_display || ex.focal, ex.fnumber, ex.exposure, ex.iso ? `ISO ${ex.iso}` : ""].filter(Boolean).join(" · "),
    [ex.exposure_program, ex.exposure_bias, ex.metering_mode].filter(Boolean).join(" · "),
    [ex.white_balance ? `白平衡 ${ex.white_balance}` : "", ex.flash, resText].filter(Boolean).join(" · "),
    `文件：${shot.jpg_path ? `JPG (${humanSize(shot.jpg_size)})` : "无 JPG"} / ${shot.raw_path ? `RAW (${humanSize(shot.raw_size)})` : "无 RAW"}`,
  ].filter(Boolean);
  $("hud-exif").innerHTML = lines.map((l) => `<div>${esc(l)}</div>`).join("");

  const badges = [];
  if (shot.in_picked) badges.push(`<span class="mini-tag good">已在精选</span>`);
  if (shot.in_exports) badges.push(`<span class="mini-tag good">已有成片</span>`);
  if (shot.is_bracket) badges.push(`<span class="mini-tag good">🛡 包围曝光 (HDR)</span>`);
  if (shot.xmp_rating !== null && shot.xmp_rating !== undefined) {
    badges.push(`<span class="mini-tag">XMP ★${shot.xmp_rating}${shot.xmp_label ? ` · ${esc(shot.xmp_label)}` : ""}</span>`);
  } else if (shot.xmp_label) {
    badges.push(`<span class="mini-tag">XMP ${esc(shot.xmp_label)}</span>`);
  }
  const rankInfo = burstRankInfo(shot);
  if (rankInfo) {
    const rankTxt =
      rankInfo.total > 1
        ? `${rankInfo.rank === 1 ? "★ 本组最锐" : "连拍锐度"} · 第 ${rankInfo.rank}/${rankInfo.total} (${rankInfo.score})`
        : `全图锐度 ${rankInfo.score}`;
    badges.push(
      `<span class="mini-tag ${rankInfo.rank === 1 ? "good" : ""}" title="仅用于同场景连拍横向对比；并排放大后点“测当前视野锐度”可做 1:1 原像素精测">${esc(rankTxt)}</span>`
    );
  }
  $("hud-badges").innerHTML = badges.join("");

  const c = state.cull;
  clearTimeout(c.histTimer);
  c.histAbort?.abort();
  const targetKey = shot.key;
  const targetPath = shot.preview_path;
  c.histTimer = setTimeout(async () => {
    c.histTimer = null;
    if (currentShot()?.key !== targetKey) return;
    const ctrl = new AbortController();
    c.histAbort = ctrl;
    try {
      const hist = await api(`/api/img/histogram?path=${encodeURIComponent(targetPath)}`, "GET", null, {
        signal: ctrl.signal,
      });
      if (currentShot()?.key === targetKey) {
        drawHistogram(hist);
        renderAdvice(hist);
      }
    } catch {
      // ignore abort or transient errors
    } finally {
      if (c.histAbort === ctrl) c.histAbort = null;
    }
  }, 120);
}

function renderAdvice(hist) {
  const box = $("hud-advice");
  if (!hist || !hist.tips || !hist.tips.length) {
    box.classList.add("hidden");
    return;
  }
  const tag = hist.tone_tag || "曝光分析";
  const cls = tag === "曝光均衡" ? "ok" : tag.includes("溢出") || tag.includes("偏暗") ? "warn" : "";
  box.classList.remove("hidden");
  box.innerHTML = `
    <div class="advice-head">
      <span>后期参考建议</span>
      <span class="advice-tag ${cls}">${esc(tag)}</span>
    </div>
    <ul class="advice-list">
      ${hist.tips.map((t) => `<li>${esc(t)}</li>`).join("")}
    </ul>
  `;
}

function drawHistogram(hist) {
  const canvas = $("hud-hist-canvas");
  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;
  ctx.clearRect(0, 0, w, h);
  const drawCurve = (arr, color) => {
    ctx.beginPath();
    ctx.moveTo(0, h);
    arr.forEach((v, i) => {
      const x = (i / (arr.length - 1)) * w;
      const y = h - (v / 100) * (h - 6);
      ctx.lineTo(x, y);
    });
    ctx.lineTo(w, h);
    ctx.closePath();
    ctx.fillStyle = color;
    ctx.fill();
  };
  drawCurve(hist.r, "rgba(244, 63, 94, 0.35)");
  drawCurve(hist.g, "rgba(34, 197, 94, 0.35)");
  drawCurve(hist.b, "rgba(56, 189, 248, 0.35)");
  drawCurve(hist.luma, "rgba(255, 255, 255, 0.25)");
  $("hud-clip-stats").textContent = `暗部死黑 ${hist.clip_low_pct}% · 高光溢出 ${hist.clip_high_pct}%`;
}

export function drawClippingOverlay() {
  const img = $("loupe-img");
  const canvas = $("loupe-clip-canvas");
  if (!state.cull.showClip || !img.naturalWidth || state.cull.zoomFactor > 1.02) {
    canvas.classList.add("hidden");
    return;
  }
  const rect = img.getBoundingClientRect();
  const vpRect = $("loupe-viewport").getBoundingClientRect();
  const w = Math.max(1, Math.round(rect.width));
  const h = Math.max(1, Math.round(rect.height));
  canvas.width = w;
  canvas.height = h;
  canvas.style.left = `${rect.left - vpRect.left}px`;
  canvas.style.top = `${rect.top - vpRect.top}px`;
  canvas.style.width = `${w}px`;
  canvas.style.height = `${h}px`;

  const off = document.createElement("canvas");
  off.width = w;
  off.height = h;
  const octx = off.getContext("2d");
  octx.drawImage(img, 0, 0, w, h);
  const imgData = octx.getImageData(0, 0, w, h);
  const d = imgData.data;
  for (let i = 0; i < d.length; i += 4) {
    const r = d[i], g = d[i + 1], b = d[i + 2];
    if (r >= 252 && g >= 252 && b >= 252) {
      d[i] = 244; d[i + 1] = 63; d[i + 2] = 94; d[i + 3] = 190;
    } else if (r <= 3 && g <= 3 && b <= 3) {
      d[i] = 56; d[i + 1] = 189; d[i + 2] = 248; d[i + 3] = 175;
    } else {
      d[i + 3] = 0;
    }
  }
  canvas.getContext("2d").putImageData(imgData, 0, 0);
  canvas.classList.remove("hidden");
}

export function zoomLoupeToFactor(nextFactor, clientX, clientY) {
  const c = state.cull;
  const shot = currentShot();
  const vp = $("loupe-viewport");
  const img = $("loupe-img");
  if (!shot || !img.naturalWidth) return;

  const vpRect = vp.getBoundingClientRect();
  const vw = vp.clientWidth;
  const vh = vp.clientHeight;
  const natW = img.naturalWidth;
  const natH = img.naturalHeight;
  const { fitW } = fitSizeFor(vw, vh, natW, natH);
  const realW = (shot.exif && shot.exif.width) || natW;
  const maxFactor = Math.max(6.0, (realW * 4.0) / Math.max(fitW, 1));
  const clamped = Math.min(maxFactor, Math.max(1.0, nextFactor));

  const mx = clientX !== undefined ? clientX - vpRect.left : vw / 2;
  const my = clientY !== undefined ? clientY - vpRect.top : vh / 2;
  const oldW = fitW * c.zoomFactor;
  const oldH = c.fitH * c.zoomFactor;
  const u = oldW ? (mx - c.panX) / oldW : 0.5;
  const v = oldH ? (my - c.panY) / oldH : 0.5;

  c.zoomFactor = clamped;
  const newW = fitW * clamped;
  const newH = c.fitH * clamped;
  c.panX = mx - u * newW;
  c.panY = my - v * newH;
  applyLoupeTransform();
}

export function toggleLoupe100(clientX, clientY) {
  const c = state.cull;
  const shot = currentShot();
  const vp = $("loupe-viewport");
  const img = $("loupe-img");
  if (!shot || !img.naturalWidth) return;
  if (c.zoomFactor > 1.05) {
    zoomLoupeToFactor(1.0, clientX, clientY);
  } else {
    const { fitW } = fitSizeFor(vp.clientWidth, vp.clientHeight, img.naturalWidth, img.naturalHeight);
    const realW = (shot.exif && shot.exif.width) || img.naturalWidth;
    const target100 = Math.max(1.8, realW / Math.max(fitW, 1));
    zoomLoupeToFactor(target100, clientX, clientY);
  }
}

/* ---------- 并排同步对比 & 1:1 局部锐度 ---------- */

export function buildCompareKeys() {
  const c = state.cull;
  if (c.gridSelected.size >= 2) {
    c.compareKeys = Array.from(c.gridSelected).slice(0, 4);
    return;
  }
  const cur = currentShot();
  if (!cur) {
    c.compareKeys = [];
    return;
  }
  if (cur.burst_id > 0) {
    const burst = c.shots.filter((s) => s.burst_id === cur.burst_id);
    if (burst.length >= 2) {
      c.compareKeys = burst.slice(0, 4).map((s) => s.key);
      return;
    }
  }
  const idx = currentIndex();
  const picks = [];
  for (let i = idx; i < Math.min(c.filtered.length, idx + 4); i++) {
    picks.push(c.filtered[i].key);
  }
  if (picks.length < 2 && idx > 0) picks.unshift(c.filtered[idx - 1].key);
  c.compareKeys = picks;
}

function renderCompare() {
  const c = state.cull;
  if (!c.compareKeys.length) buildCompareKeys();
  const shots = c.compareKeys.map((k) => c.shots.find((s) => s.key === k)).filter(Boolean);
  markViewedKeys(shots.map((s) => s.key));
  updateCullCounters();

  const grid = $("compare-grid");
  grid.className = "compare-grid" + (shots.length === 3 ? " cols-3-row" : "");

  const useRoi = shots.some((s) => typeof c.roiSharpness[s.key] === "number");
  const scoreMap = {};
  let maxSharp = -1;
  for (const s of shots) {
    const sc = useRoi ? c.roiSharpness[s.key] : c.sharpness[s.key];
    if (typeof sc === "number") {
      scoreMap[s.key] = sc;
      if (sc > maxSharp) maxSharp = sc;
    }
  }
  const ranked = Object.entries(scoreMap).sort((a, b) => b[1] - a[1]);

  const useFull = c.syncFactor > 1.15 || c.syncFullSrc;
  if (useFull) c.syncFullSrc = true;

  grid.innerHTML = shots
    .map((s) => {
      const sc = scoreMap[s.key];
      const rank = ranked.findIndex(([k]) => k === s.key) + 1;
      const isBest = maxSharp > 0 && sc === maxSharp;
      const sharpTag =
        typeof sc === "number"
          ? `<span class="sharp-pill ${isBest ? "best" : ""}">${isBest ? "★ 最锐 " : `第${rank} `}${useRoi ? "1:1局部 " : ""}${sc}</span>`
          : "";
      const ex = s.exif || {};
      return `
      <div class="compare-pane ${s.mark ? `mark-${s.mark}` : ""}" data-key="${esc(s.key)}">
        <div class="compare-view ${c.syncFactor > 1.02 ? "zoomed" : ""}" data-key="${esc(s.key)}">
          <img class="compare-img" src="${imgUrl(useFull ? "full" : "preview", s.preview_path)}" alt="" draggable="false" />
        </div>
        <div class="compare-foot">
          <div>
            <strong>${esc(s.stem)}</strong>
            <span class="muted">${esc([ex.exposure, ex.fnumber, ex.exposure_bias, ex.iso ? `ISO${ex.iso}` : ""].filter(Boolean).join(" "))}</span>
            ${sharpTag}
          </div>
          <div style="display:flex;gap:4px;">
            <button type="button" class="btn btn-xs ${s.mark === "pick" ? "btn-primary" : "btn-ghost"}" data-action="mark-key" data-key="${esc(s.key)}" data-mark="pick">精修</button>
            <button type="button" class="btn btn-xs ${s.mark === "jpg" ? "btn-primary" : "btn-ghost"}" data-action="mark-key" data-key="${esc(s.key)}" data-mark="jpg">留JPG</button>
            <button type="button" class="btn btn-xs ${s.mark === "trash" ? "btn-danger" : "btn-ghost"}" data-action="mark-key" data-key="${esc(s.key)}" data-mark="trash">废片</button>
          </div>
        </div>
      </div>`;
    })
    .join("");

  applySyncZoomPositions();
}

export function applySyncZoomPositions() {
  const c = state.cull;
  const needFull = c.syncFactor > 1.15 && !c.syncFullSrc;
  if (needFull) c.syncFullSrc = true;

  document.querySelectorAll(".compare-view").forEach((vp) => {
    vp.classList.toggle("zoomed", c.syncFactor > 1.02);
    const img = vp.querySelector("img");
    if (!img) return;
    const key = vp.dataset.key;
    const shot = c.shots.find((s) => s.key === key);
    if (needFull && shot) img.src = imgUrl("full", shot.preview_path);

    const apply = () => {
      if (!img.naturalWidth) return;
      const vw = vp.clientWidth;
      const vh = vp.clientHeight;
      const { fitW, fitH } = fitSizeFor(vw, vh, img.naturalWidth, img.naturalHeight);
      const dispW = fitW * c.syncFactor;
      const dispH = fitH * c.syncFactor;
      const tx = clampPan(vw, dispW, vw / 2 - c.syncNormX * dispW);
      const ty = clampPan(vh, dispH, vh / 2 - c.syncNormY * dispH);
      img.style.width = `${dispW}px`;
      img.style.height = `${dispH}px`;
      img.style.transform = `translate(${tx}px, ${ty}px)`;
      vp._layout = { vw, vh, dispW, dispH, tx, ty, fitW, fitH, natW: img.naturalWidth };
    };
    if (img.complete && img.naturalWidth) apply();
    else img.onload = apply;
  });
}

export async function measureCompareRoiSharpness() {
  const c = state.cull;
  const firstVp = document.querySelector(".compare-view");
  const lay = firstVp?._layout;
  if (!lay || !lay.dispW || !lay.dispH) {
    toast("图片尚未加载完，请稍后再试", "err");
    return;
  }
  const x0 = Math.min(0.99, Math.max(0, -lay.tx / lay.dispW));
  const y0 = Math.min(0.99, Math.max(0, -lay.ty / lay.dispH));
  const x1 = Math.min(1, Math.max(x0 + 0.01, (lay.vw - lay.tx) / lay.dispW));
  const y1 = Math.min(1, Math.max(y0 + 0.01, (lay.vh - lay.ty) / lay.dispH));

  try {
    const res = await api(`/api/batch/${encodeURIComponent(c.batchId)}/roi-sharpness`, "POST", {
      keys: c.compareKeys,
      roi: [x0, y0, x1, y1],
    });
    Object.assign(c.roiSharpness, res.scores || {});
    toast("已完成当前放大视野 1:1 原像素锐度测算", "ok");
    renderCompare();
  } catch (err) {
    toast(err.message, "err");
  }
}

/* ---------- 网格模式（含场景分段） & 胶片条 ---------- */

function _buildGridCardHtml(s) {
  const c = state.cull;
  const checked = c.gridSelected.has(s.key) ? "checked" : "";
  const active = s.key === c.currentKey ? "active" : "";
  const mcls = s.mark ? `mark-${s.mark}` : "";
  const burstBadge =
    s.burst_id > 0
      ? `<span class="gcard-burst ${s.is_bracket ? "hdr" : ""}">${s.is_bracket ? `HDR #${s.burst_id}` : `连拍 #${s.burst_id}`}</span>`
      : "";
  const starBadge = s.xmp_rating > 0 ? `<span class="star-chip">★${s.xmp_rating}</span>` : "";
  return `
    <div class="gcard ${active} ${mcls}" data-action="jump-to-photo" data-key="${esc(s.key)}" data-loupe="1">
      <input type="checkbox" class="gcard-chk" ${checked} data-key="${esc(s.key)}" />
      ${burstBadge}
      ${starBadge}
      <img src="${imgUrl("thumb", s.preview_path)}" loading="lazy" decoding="async" alt="" />
      <div class="gcard-foot">
        <span>${esc(s.stem)}</span>
        <span>${esc(s.taken_time)}</span>
      </div>
    </div>`;
}

function _appendGridUntil(targetCount) {
  const c = state.cull;
  const sentinel = $("grid-sentinel");
  if (!sentinel) return;
  const scenes = c.scenes || [];
  const limit = Math.min(targetCount, c.filtered.length);
  if (c.gridRenderedCount >= limit) {
    sentinel.classList.toggle("hidden", c.gridRenderedCount >= c.filtered.length);
    return;
  }
  const htmlParts = [];
  for (let i = c.gridRenderedCount; i < limit; i++) {
    const s = c.filtered[i];
    const scId = s.scene_id || 1;
    if (scenes.length > 1 && scId !== _gridLastScene) {
      _gridLastScene = scId;
      const meta = scenes.find((x) => x.id === scId);
      const title = meta ? `场景 ${scId}（${meta.start_time} - ${meta.end_time} · 共 ${meta.count} 张）` : `场景 ${scId}`;
      htmlParts.push(`
        <div class="scene-head" id="scene-head-${scId}">
          <strong>${esc(title)}</strong>
          <button type="button" class="btn btn-ghost btn-xs" data-action="mark-scene-jpg" data-scene-id="${scId}">本段未标全部「只留 JPG」</button>
        </div>
      `);
    }
    htmlParts.push(_buildGridCardHtml(s));
  }
  c.gridRenderedCount = limit;
  sentinel.insertAdjacentHTML("beforebegin", htmlParts.join(""));
  sentinel.classList.toggle("hidden", c.gridRenderedCount >= c.filtered.length);
}

function _patchGridNodes() {
  const c = state.cull;
  const container = $("grid-items");
  if (!container) return;
  const cards = container.querySelectorAll(".gcard[data-key]");
  for (const el of cards) {
    const key = el.dataset.key;
    const s = c.shotByKey.get(key);
    if (!s) continue;
    el.classList.toggle("active", key === c.currentKey);
    el.classList.toggle("mark-pick", s.mark === "pick");
    el.classList.toggle("mark-jpg", s.mark === "jpg");
    el.classList.toggle("mark-trash", s.mark === "trash");
    const chk = el.querySelector(".gcard-chk");
    if (chk) chk.checked = c.gridSelected.has(key);
    let starEl = el.querySelector(".star-chip");
    if (s.xmp_rating > 0) {
      if (!starEl) {
        starEl = document.createElement("span");
        starEl.className = "star-chip";
        el.appendChild(starEl);
      }
      starEl.textContent = `★${s.xmp_rating}`;
    } else if (starEl) {
      starEl.remove();
    }
  }
}

function renderGrid() {
  const c = state.cull;
  $("grid-sel-cnt").textContent = c.gridSelected.size;

  const sceneBar = $("cull-scene-bar");
  const scenes = c.scenes || [];
  if (scenes.length > 1) {
    sceneBar.classList.remove("hidden");
    if (c.gridVersion !== c.listVersion) {
      sceneBar.innerHTML = scenes
        .map(
          (sc) =>
            `<button type="button" class="scene-chip" data-action="jump-scene" data-scene-id="${sc.id}">场景 ${sc.id} · ${esc(sc.start_time)}-${esc(sc.end_time)} (${sc.count}张)</button>`
        )
        .join("");
    }
  } else {
    sceneBar.classList.add("hidden");
    sceneBar.innerHTML = "";
  }

  if (c.gridVersion === c.listVersion && $("grid-sentinel")) {
    _patchGridNodes();
    return;
  }

  if (_gridObserver) {
    _gridObserver.disconnect();
    _gridObserver = null;
  }
  const container = $("grid-items");
  container.innerHTML = `<div id="grid-sentinel" class="grid-sentinel"></div>`;
  c.gridRenderedCount = 0;
  _gridLastScene = -1;
  c.gridVersion = c.listVersion;
  _appendGridUntil(GRID_CHUNK);

  const sentinel = $("grid-sentinel");
  if (sentinel && c.gridRenderedCount < c.filtered.length && typeof IntersectionObserver === "function") {
    _gridObserver = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          _appendGridUntil(c.gridRenderedCount + GRID_CHUNK);
        }
      },
      { root: container, rootMargin: "400px" }
    );
    _gridObserver.observe(sentinel);
  }
}

export function jumpToScene(sceneId) {
  const c = state.cull;
  const sid = Number(sceneId);
  const idx = c.filtered.findIndex((s) => (s.scene_id || 1) === sid);
  if (idx >= 0 && idx >= c.gridRenderedCount) {
    _appendGridUntil(idx + 40);
  }
  const el = $(`scene-head-${sceneId}`);
  if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
}

export function markSceneJpg(sceneId) {
  const c = state.cull;
  const changes = [];
  const updates = {};
  for (const s of c.shots) {
    if ((s.scene_id || 1) === Number(sceneId) && !s.mark) {
      changes.push({ key: s.key, prev: "" });
      s.mark = "jpg";
      updates[s.key] = "jpg";
    }
  }
  if (!changes.length) {
    toast("该场景下没有未标记的照片", "info");
    return;
  }
  c.undoStack.push({ changes });
  if (c.undoStack.length > 100) c.undoStack.shift();
  queueSaveMarks(updates);
  toast(`已将场景 ${sceneId} 的 ${changes.length} 张未标照片设为「只留 JPG」`, "ok");
  if (c.filter === "unmarked") applyCullFilter();
  renderCullAll();
}

export function toggleGridSel(chk) {
  const key = chk.dataset.key;
  if (!key) return;
  const sel = state.cull.gridSelected;
  if (chk.checked) {
    if (sel.size >= 4) {
      chk.checked = false;
      toast("最多同时勾选 4 张进行并排对比", "err");
      return;
    }
    sel.add(key);
  } else {
    sel.delete(key);
  }
  $("grid-sel-cnt").textContent = sel.size;
}

function _patchFilmstripNode(el, s) {
  const c = state.cull;
  el.classList.toggle("active", s.key === c.currentKey);
  el.classList.toggle("mark-pick", s.mark === "pick");
  el.classList.toggle("mark-jpg", s.mark === "jpg");
  el.classList.toggle("mark-trash", s.mark === "trash");
  let starEl = el.querySelector(".star-chip");
  if (s.xmp_rating > 0) {
    if (!starEl) {
      starEl = document.createElement("span");
      starEl.className = "star-chip";
      el.appendChild(starEl);
    }
    starEl.textContent = `★${s.xmp_rating}`;
  } else if (starEl) {
    starEl.remove();
  }
}

function _createFilmstripNode(s, idx) {
  const el = document.createElement("div");
  el.className = "fthumb";
  el.dataset.action = "jump-to-photo";
  el.dataset.key = s.key;
  el.dataset.loupe = "0";
  el.style.transform = `translateX(${idx * FTHUMB_STEP}px)`;

  const img = document.createElement("img");
  img.src = imgUrl("thumb", s.preview_path);
  img.loading = "lazy";
  img.decoding = "async";
  img.alt = "";
  el.appendChild(img);

  const dot = document.createElement("span");
  dot.className = "fdot";
  el.appendChild(dot);

  _patchFilmstripNode(el, s);
  return el;
}

function _renderFilmstripWindow() {
  const c = state.cull;
  const strip = $("filmstrip");
  const track = strip?.querySelector(".filmstrip-track");
  if (!track) return;
  const total = c.filtered.length;
  if (!total) {
    for (const node of _fthumbNodes.values()) node.remove();
    _fthumbNodes.clear();
    return;
  }
  const viewW = strip.clientWidth || 800;
  const sl = strip.scrollLeft || 0;
  const start = Math.max(0, Math.floor(sl / FTHUMB_STEP) - FTHUMB_OVERSCAN);
  const end = Math.min(total - 1, Math.ceil((sl + viewW) / FTHUMB_STEP) + FTHUMB_OVERSCAN);

  for (const [idx, node] of _fthumbNodes.entries()) {
    if (idx < start || idx > end) {
      node.remove();
      _fthumbNodes.delete(idx);
    }
  }
  const frag = document.createDocumentFragment();
  for (let i = start; i <= end; i++) {
    const s = c.filtered[i];
    let node = _fthumbNodes.get(i);
    if (!node) {
      node = _createFilmstripNode(s, i);
      _fthumbNodes.set(i, node);
      frag.appendChild(node);
    } else {
      _patchFilmstripNode(node, s);
    }
  }
  if (frag.childNodes.length) track.appendChild(frag);
}

function _bindFilmstripScroll() {
  if (_fthumbScrollBound) return;
  const strip = $("filmstrip");
  if (!strip) return;
  _fthumbScrollBound = true;
  strip.addEventListener("scroll", () => {
    if (_fthumbRaf) return;
    _fthumbRaf = requestAnimationFrame(() => {
      _fthumbRaf = 0;
      _renderFilmstripWindow();
    });
  });
}

function renderFilmstrip() {
  const c = state.cull;
  const strip = $("filmstrip");
  if (!strip) return;
  _bindFilmstripScroll();

  if (c.filmstripVersion !== c.listVersion || !strip.querySelector(".filmstrip-track")) {
    _fthumbNodes.clear();
    const totalW = Math.max(0, c.filtered.length * FTHUMB_STEP - 6);
    strip.innerHTML = `<div class="filmstrip-track" style="width:${totalW}px"></div>`;
    c.filmstripVersion = c.listVersion;
  }

  const curIdx = currentIndex();
  if (curIdx >= 0) {
    const itemLeft = curIdx * FTHUMB_STEP;
    const itemRight = itemLeft + 84;
    const viewW = strip.clientWidth || 800;
    const sl = strip.scrollLeft;
    if (itemLeft < sl + 40 || itemRight > sl + viewW - 40) {
      const target = Math.max(0, itemLeft - (viewW - 84) / 2);
      strip.scrollLeft = target;
    }
  }
  _renderFilmstripWindow();
}

export function jumpToPhoto(key, enterLoupe) {
  state.cull.currentKey = key;
  if (enterLoupe) {
    state.cull.mode = "loupe";
    document.querySelectorAll("#cull-mode-group .seg").forEach((s) => s.classList.toggle("active", s.dataset.cmode === "loupe"));
  }
  renderCullAll();
}

export function setCullMode(mode) {
  state.cull.mode = mode;
  if (mode === "compare") {
    state.cull.syncFactor = 1.0;
    state.cull.syncNormX = 0.5;
    state.cull.syncNormY = 0.5;
    state.cull.syncFullSrc = false;
    buildCompareKeys();
  }
  document.querySelectorAll("#cull-mode-group .seg").forEach((s) => s.classList.toggle("active", s.dataset.cmode === mode));
  renderCullAll();
}

/* ---------- 标片、HDR保护、XMP导入与自动保存 ---------- */

function scheduleSave() {
  const c = state.cull;
  clearTimeout(c.saveTimer);
  c.saveTimer = setTimeout(flushMarks, 220);
}

function queueSaveMarks(updates) {
  Object.assign(state.cull.pendingMarks, updates);
  scheduleSave();
}

export async function flushMarks(opts = {}) {
  const c = state.cull;
  const batchId = c.batchId;
  const payload = { ...c.pendingMarks };
  const viewed = Array.from(c.pendingViewed);
  const lastIdx = Math.max(0, currentIndex());
  c.pendingMarks = {};
  c.pendingViewed.clear();
  if (!batchId || (Object.keys(payload).length === 0 && viewed.length === 0)) return;
  const url = `/api/batch/${encodeURIComponent(batchId)}/marks`;
  const bodyObj = { updates: payload, viewed, last_index: lastIdx };
  if (opts && opts.beacon && typeof navigator !== "undefined" && navigator.sendBeacon) {
    try {
      const blob = new Blob([JSON.stringify(bodyObj)], { type: "application/json" });
      if (navigator.sendBeacon(url, blob)) return;
    } catch {
      // 退回普通 fetch
    }
  }
  try {
    await api(url, "POST", bodyObj);
  } catch (err) {
    if (state.cull.batchId === batchId) {
      for (const [k, v] of Object.entries(payload)) {
        if (!(k in state.cull.pendingMarks)) state.cull.pendingMarks[k] = v;
      }
      for (const k of viewed) state.cull.pendingViewed.add(k);
    }
    toast("保存标记失败：" + err.message, "err");
  }
}

export function markKey(key, mark) {
  const c = state.cull;
  const shot = c.shotByKey.get(key);
  if (!shot) return;
  const prev = shot.mark || "";
  if (prev === mark) return;
  c.undoStack.push({ changes: [{ key, prev }] });
  if (c.undoStack.length > 100) c.undoStack.shift();
  shot.mark = mark;
  queueSaveMarks({ [key]: mark });
  renderCullAll();
}

export function markCurrent(mark) {
  const c = state.cull;
  const shot = currentShot();
  if (!shot) return;
  const prev = shot.mark || "";
  c.undoStack.push({ changes: [{ key: shot.key, prev }] });
  if (c.undoStack.length > 100) c.undoStack.shift();
  shot.mark = mark;
  queueSaveMarks({ [shot.key]: mark });

  if (c.autoNext && mark !== "") {
    const idx = currentIndex();
    if (idx + 1 < c.filtered.length) {
      c.currentKey = c.filtered[idx + 1].key;
    }
  }
  if (c.filter === "unmarked") applyCullFilter();
  renderCullAll();
}

function applyBurstBestForShot(shot) {
  const c = state.cull;
  const peers = c.shots.filter((s) => s.burst_id === shot.burst_id);
  const changes = [];
  const updates = {};
  for (const p of peers) {
    const target = p.key === shot.key ? "pick" : "trash";
    if ((p.mark || "") !== target) {
      changes.push({ key: p.key, prev: p.mark || "" });
      p.mark = target;
      updates[p.key] = target;
    }
  }
  if (!changes.length) return;
  c.undoStack.push({ changes });
  if (c.undoStack.length > 100) c.undoStack.shift();
  queueSaveMarks(updates);
  toast(`连拍 #${shot.burst_id}：保留 ${shot.stem}，其余 ${peers.length - 1} 张已标为废片`, "ok");

  const curIdx = currentIndex();
  const nextOutside = c.filtered.slice(curIdx + 1).find((s) => s.burst_id !== shot.burst_id);
  if (nextOutside) c.currentKey = nextOutside.key;
  renderCullAll();
}

export function markBurstBest() {
  const shot = currentShot();
  if (!shot || shot.burst_id <= 0) {
    toast("当前照片不属于连拍组（仅连拍组支持 B 一键留优）");
    return;
  }
  if (shot.is_bracket) {
    openModal(
      "包围曝光 (HDR) 保护提示",
      `<p>连拍组 <strong>#${shot.burst_id}</strong>（共 ${shot.burst_size} 张）检测到光圈/焦距一致且曝光呈阶梯变化，疑似用于 <strong>HDR 合成的包围曝光序列</strong>。</p>
       <p class="muted">若使用「B 留这张」，同组另外 ${shot.burst_size - 1} 张不同曝光底片会被标为废片。请确认是否继续？</p>`,
      `<button type="button" class="btn btn-ghost" data-action="close-modal">取消（保留全部）</button>
       <button type="button" class="btn btn-danger" data-action="confirm-burst-best" data-key="${esc(shot.key)}">仍然只留这一张</button>`
    );
    return;
  }
  applyBurstBestForShot(shot);
}

export function confirmBurstBest(key) {
  closeModal();
  const shot = state.cull.shotByKey.get(key);
  if (shot && shot.burst_id > 0) applyBurstBestForShot(shot);
}

export async function setShotRating(rating) {
  const c = state.cull;
  const shot = currentShot();
  if (!c.batchId || !shot) return;
  let target = Number(rating);
  if (Number.isNaN(target) || target < 0 || target > 5) return;
  const prevRating = shot.xmp_rating;
  if (target > 0 && prevRating === target) target = 0;

  shot.xmp_rating = target;
  renderStarBar(shot);
  if (c.showInfo) renderHud(shot, currentIndex());
  renderFilmstrip();
  if (c.mode === "grid") renderGrid();

  try {
    const res = await api(`/api/batch/${encodeURIComponent(c.batchId)}/xmp-rating`, "POST", {
      key: shot.key,
      rating: target,
    });
    shot.xmp_rating = res.xmp_rating;
    shot.xmp_suggested_mark = res.xmp_suggested_mark || "";
    c.xmpAvailableCount = c.shots.filter((s) => Boolean(s.xmp_suggested_mark)).length;
    _refreshXmpMenuLabel();
    toast(target > 0 ? `已写入 .xmp：★${target}` : "已清除 .xmp 星级", "ok");
  } catch (err) {
    shot.xmp_rating = prevRating;
    renderStarBar(shot);
    if (c.showInfo) renderHud(shot, currentIndex());
    renderFilmstrip();
    if (c.mode === "grid") renderGrid();
    toast(err.message, "err");
  }
}

export async function exportXmpMarks() {
  const c = state.cull;
  if (!c.batchId) return;
  await flushMarks();
  try {
    const res = await api(`/api/batch/${encodeURIComponent(c.batchId)}/export-xmp`, "POST", {
      overwrite_existing: true,
    });
    if (res.total_marked === 0) {
      toast("当前还没有标记精修/只留JPG/废片（也可用 Shift+1~5 直接打星）", "info");
      return;
    }
    const fresh = await api(`/api/batch/${encodeURIComponent(c.batchId)}/photos`);
    c.shots = fresh.shots || [];
    c.scenes = fresh.scenes || [];
    c.xmpAvailableCount = Number(fresh.xmp_available_count || 0);
    _refreshXmpMenuLabel();
    renderCullAll();
    toast(`已把 ${res.written} 张照片的分类写入 .xmp 侧车（精修 5★ / 留JPG 3★ / 废片 拒绝）`, "ok");
  } catch (err) {
    toast(err.message, "err");
  }
}

export async function importXmpMarks() {
  const c = state.cull;
  if (!c.batchId) return;
  await flushMarks();
  try {
    const res = await api(`/api/batch/${encodeURIComponent(c.batchId)}/import-xmp`, "POST", {
      overwrite_existing: false,
    });
    if (res.imported === 0 && res.skipped === 0) {
      toast("当前目录暂未检测到含星标/色标的 .xmp 文件，可用 Shift+1~5 打星即时生成", "info");
      return;
    }
    const fresh = await api(`/api/batch/${encodeURIComponent(c.batchId)}/photos`);
    c.shots = fresh.shots || [];
    c.scenes = fresh.scenes || [];
    c.xmpAvailableCount = Number(fresh.xmp_available_count || 0);
    c.viewed = new Set(c.shots.filter((s) => s.viewed).map((s) => s.key));
    _rebuildShotMap();
    _refreshXmpMenuLabel();
    applyCullFilter();
    renderCullAll();
    toast(`已从 .xmp 导入 ${res.imported} 张标记（跳过已有手动标记 ${res.skipped} 张）`, "ok");
  } catch (err) {
    toast(err.message, "err");
  }
}

export function undoMark() {
  const c = state.cull;
  const entry = c.undoStack.pop();
  if (!entry || !entry.changes?.length) {
    toast("没有可撤销的标记");
    return;
  }
  const updates = {};
  for (const ch of entry.changes) {
    const shot = c.shotByKey.get(ch.key);
    if (shot) {
      shot.mark = ch.prev;
      updates[ch.key] = ch.prev;
    }
  }
  queueSaveMarks(updates);
  c.currentKey = entry.changes[0].key;
  applyCullFilter();
  renderCullAll();
}

export function moveStep(delta) {
  const c = state.cull;
  if (!c.filtered.length) return;
  const idx = currentIndex();
  const next = Math.min(c.filtered.length - 1, Math.max(0, idx + delta));
  if (next !== idx) {
    c.currentKey = c.filtered[next].key;
    renderCullAll();
  }
}

/* ---------- 结算弹窗 ---------- */

async function renderSettleModalBody(mode) {
  const c = state.cull;
  _settleUnmarkedMode = mode || "keep";
  const autoPick = _settleUnmarkedMode === "keep" ? 0 : 1;
  const onlyViewed = _settleUnmarkedMode === "pick_viewed" ? 1 : 0;
  const p = await api(
    `/api/batch/${encodeURIComponent(c.batchId)}/settle-preview?auto_pick_unmarked=${autoPick}&only_viewed=${onlyViewed}`
  );
  const cnt = p.counts;
  const writeXmpChecked = state.config.write_xmp ? "checked" : "";
  const totalUnmarked = Number(p.total_unmarked_count ?? cnt.unmarked ?? 0);
  const viewedUnmarked = Number(p.viewed_unmarked_count ?? 0);
  const unviewedUnmarked = Number(p.unviewed_unmarked_count ?? 0);
  const items = p.items || { pick: [], jpg: [], trash: [], unmarked: [] };
  const totalExec = cnt.pick + cnt.jpg + cnt.trash;

  let unmarkedBoxHtml = "";
  if (totalUnmarked > 0) {
    unmarkedBoxHtml = `
      <div class="warn-callout">
        <div><strong>有 ${totalUnmarked} 张照片在选片时未打标记</strong>（其中已浏览 ${viewedUnmarked} 张，未浏览 ${unviewedUnmarked} 张），请选择如何处理：</div>
        <div class="settle-mode-box">
          <label class="settle-radio${_settleUnmarkedMode === "keep" ? " active" : ""}">
            <input type="radio" name="settle-unmarked-mode" value="keep" ${_settleUnmarkedMode === "keep" ? "checked" : ""} />
            <div><strong>暂时不动（推荐）</strong> · 保持原样不进精选，只结算明确标记的照片</div>
          </label>
          <label class="settle-radio${_settleUnmarkedMode === "pick_viewed" ? " active" : ""}">
            <input type="radio" name="settle-unmarked-mode" value="pick_viewed" ${_settleUnmarkedMode === "pick_viewed" ? "checked" : ""} />
            <div><strong>仅已浏览的未标归为精选</strong> · 已看未标 +${viewedUnmarked} 张进精选，未浏览的 ${unviewedUnmarked} 张暂时不动</div>
          </label>
          <label class="settle-radio${_settleUnmarkedMode === "pick_all" ? " active" : ""}">
            <input type="radio" name="settle-unmarked-mode" value="pick_all" ${_settleUnmarkedMode === "pick_all" ? "checked" : ""} />
            <div><strong>未标记照片全部归为精选</strong> · 所有未标 +${totalUnmarked} 张一起硬链接进精选</div>
          </label>
        </div>
      </div>`;
  }

  const renderGroup = (cls, title, rows, mapper) => {
    if (!rows.length) return "";
    return `
      <div class="settle-item-group ${cls}">
        <strong>${title}（${rows.length}）</strong>
        ${rows.map(mapper).join("")}
      </div>`;
  };
  const detailHtml = totalExec > 0 ? `
    <details class="settle-details">
      <summary>查看逐张文件核对清单（废片 ${cnt.trash} / 只留JPG ${cnt.jpg} / 精修 ${cnt.pick}）</summary>
      <div class="settle-item-list">
        ${renderGroup("trash", "将移入回收站的废片", items.trash || [], (r) => `<div class="settle-item-row"><span>${esc(r.files)}</span><span>${esc(r.size_human)}</span></div>`)}
        ${renderGroup("jpg", "只留 JPG（以下 RAW 将进回收站）", items.jpg || [], (r) => `<div class="settle-item-row"><span>${esc(r.raw_name || r.stem)}</span><span>${esc(r.size_human)}</span></div>`)}
        ${renderGroup("pick", "将进精选（硬链接）", items.pick || [], (r) => `<div class="settle-item-row"><span>${esc(r.files)}</span><span>${r.auto ? "未标自动精修" : "已标精修"}</span></div>`)}
      </div>
    </details>` : "";

  const memDirName = state.config.dir_memories || "回忆";
  $("modal-title").textContent = `结算确认：${p.name}`;
  $("modal-body").innerHTML = `
    ${unmarkedBoxHtml}
    <div class="settle-rows">
      <div class="settle-row pick"><span>🟩 精修（硬链接进精选，0 额外空间）</span><strong>${cnt.pick} 张${p.auto_picked_count ? `（含未标 ${p.auto_picked_count}）` : ""}</strong></div>
      <div class="settle-row jpg"><span>🟦 只留 JPG（保留 JPG，RAW 进回收站）</span><strong>${cnt.jpg} 张（可删 ${p.raw_strip_eligible} 个 RAW）</strong></div>
      <div class="settle-row trash"><span>🟥 废片（JPG+RAW 一起进回收站）</span><strong>${cnt.trash} 张</strong></div>
      ${cnt.unmarked > 0 ? `<div class="settle-row"><span>⬜ 暂不处理（保持原样，下次继续选）</span><strong>${cnt.unmarked} 张</strong></div>` : ""}
    </div>
    ${detailHtml}
    <div class="muted">预计释放空间：<strong>${esc(p.total_freed_human)}</strong>（删除文件全部进入 Windows 回收站，可随时还原）</div>
    <div class="muted">精选目录：<code>${esc(p.picked_dir)}</code></div>
    ${p.memory_dir ? `<div class="muted">回忆目录：<code>${esc(p.memory_dir)}</code></div>` : ""}
    <label class="chk"><input type="checkbox" id="settle-memories" checked /> 同时归档 JPG 到「${esc(memDirName)}」相册（只留JPG移入，精修相机JPG硬链接）</label>
    <label class="chk"><input type="checkbox" id="settle-xmp" ${writeXmpChecked} /> 同时给精选 RAW 写 Lightroom 5星标记 (.xmp)</label>
  `;
  $("modal-foot").innerHTML = `
    <button type="button" class="btn btn-ghost" data-action="close-modal">返回继续挑</button>
    <button type="button" class="btn btn-primary" ${totalExec === 0 ? "disabled" : ""} data-action="confirm-settle">${totalExec === 0 ? "没有可结算的照片" : "确认执行结算"}</button>
  `;
}

export async function onChangeUnmarkedMode(mode) {
  try {
    await renderSettleModalBody(mode);
  } catch (err) {
    toast(err.message, "err");
  }
}

export async function openSettleModal() {
  await flushMarks();
  try {
    openModal("正在统计结算清单…", `<div class="muted">请稍候…</div>`, "");
    await renderSettleModalBody("keep");
  } catch (err) {
    closeModal();
    toast(err.message, "err");
  }
}

export async function confirmSettle() {
  const writeXmp = Boolean($("settle-xmp")?.checked);
  const archiveToMemories = Boolean($("settle-memories")?.checked);
  const autoPick = _settleUnmarkedMode !== "keep";
  const onlyViewed = _settleUnmarkedMode === "pick_viewed";
  closeModal();
  const c = state.cull;
  try {
    const res = await runJob("正在执行结算…", `/api/batch/${encodeURIComponent(c.batchId)}/settle`, {
      write_xmp: writeXmp,
      auto_pick_unmarked: autoPick,
      only_viewed: onlyViewed,
      archive_to_memories: archiveToMemories,
    });
    openModal(
      "结算完成",
      `<div class="done-box" style="padding:8px 0">
        <div class="done-icon">✓</div>
        <div class="settle-rows" style="text-align:left;margin-top:10px">
          <div class="settle-row pick"><span>已放进精选</span><strong>${res.picked} 张</strong></div>
          <div class="settle-row jpg"><span>只留 JPG（已删 RAW）</span><strong>${res.stripped_raw} 张</strong></div>
          <div class="settle-row trash"><span>废片已进回收站</span><strong>${res.trashed_shots} 组</strong></div>
          ${res.memory_archived ? `<div class="settle-row jpg"><span>已归档进回忆相册</span><strong>${res.memory_archived} 张（移入 ${res.memory_moved_jpg} / 链接 ${res.memory_linked_pick}）</strong></div>` : ""}
        </div>
        <p style="margin-top:12px">本次释放空间：<strong>${esc(res.bytes_freed_human)}</strong></p>
        ${res.report_path ? `<p class="muted">清单：<code>${esc(res.report_path)}</code></p>` : ""}
      </div>`,
      `<button type="button" class="btn btn-ghost" data-action="settle-back-dashboard">返回工作台</button>
       ${res.memory_id && res.memory_archived ? `<button type="button" class="btn btn-secondary" data-action="settle-open-memory" data-id="${esc(res.memory_id)}">去回忆相册查看</button>` : ""}
       ${res.picked > 0 ? `<button type="button" class="btn btn-secondary" data-action="copy-path" data-path="${esc(res.picked_dir)}">复制精选路径（粘贴到 LR）</button>` : ""}
       ${res.picked > 0 ? `<button type="button" class="btn btn-primary" data-action="open-folder" data-path="${esc(res.picked_dir)}">打开精选文件夹（拖进 LR）</button>` : ""}`
    );
    const fresh = await api(`/api/batch/${encodeURIComponent(c.batchId)}/photos`);
    c.shots = fresh.shots || [];
    c.scenes = fresh.scenes || [];
    c.viewed = new Set(c.shots.filter((s) => s.viewed).map((s) => s.key));
    applyCullFilter();
    renderCullAll();
  } catch (err) {
    toast(err.message, "err");
  }
}
