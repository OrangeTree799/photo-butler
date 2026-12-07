/* 导入向导：存储卡检测、EXIF 分组预览、行内命名与复制校验 */

import { api, closeModal, esc, humanSize, imgUrl, openModal, runJob, toast } from "./api.js";
import { $, state } from "./state.js";

const _hooks = {};
let _selectedKeys = new Set();
let _importedKeys = new Set();
let _cleanupState = null;
let _verifyCounts = new Map();

export function registerImportHooks(hooks) {
  Object.assign(_hooks, hooks);
}

export async function refreshCardsUI() {
  try {
    const res = await api("/api/cards");
    state.cards = res.cards || [];
  } catch {
    // ignore
  }
  const box = $("import-cards");
  if (!state.cards.length) {
    box.innerHTML = `<span class="muted">当前未检测到含 DCIM 的存储卡（插卡后点右上角“刷新存储卡”）</span>`;
  } else {
    box.innerHTML = state.cards
      .map(
        (c) =>
          `<button type="button" class="card-chip" data-action="add-import-source" data-path="${esc(c.root)}">+ 存储卡 ${esc(c.desc)}</button>`
      )
      .join("");
  }
  renderImportSources();
}

export function addImportSource(path) {
  if (!path) return;
  if (!state.importSources.some((s) => s.toLowerCase() === path.toLowerCase())) {
    state.importSources.push(path);
    renderImportSources();
  }
}

export function removeImportSource(i) {
  state.importSources.splice(i, 1);
  renderImportSources();
}

export function renderImportSources() {
  const box = $("import-sources");
  if (!state.importSources.length) {
    box.innerHTML = `<span class="muted">还没有选择来源，请点上方存储卡或右侧「+ 添加文件夹…」</span>`;
    return;
  }
  box.innerHTML = state.importSources
    .map(
      (s, i) => `
      <span class="src-pill">
        <span>${esc(s)}</span>
        <button type="button" data-action="remove-import-source" data-idx="${i}" title="移除">✕</button>
      </span>`
    )
    .join("");
}

function setWizardStep(step) {
  document.querySelectorAll(".wstep").forEach((el) => {
    el.classList.toggle("active", Number(el.dataset.step) <= step);
  });
}

export async function scanImport() {
  if (!state.importSources.length) {
    toast("请先添加一个来源文件夹或存储卡", "err");
    return;
  }
  setWizardStep(1);
  $("import-done-panel").classList.add("hidden");
  try {
    const res = await runJob("正在读取 EXIF 并分组…", "/api/import/scan", {
      sources: state.importSources,
      gap_hours: Number($("imp-gap").value || 4),
      tz_shift: Number($("imp-tz").value || 0),
    });
    state.importScanId = res.scan_id;
    state.importGroups = res.groups || [];
    _selectedKeys = new Set(state.importGroups.map((g) => g.key));
    _importedKeys = new Set();
    _cleanupState = null;
    _verifyCounts = new Map();
    renderImportPreview();
  } catch (err) {
    toast(err.message, "err");
  }
}

function _distinctDates() {
  const byDate = new Map();
  for (const g of state.importGroups) {
    let entry = byDate.get(g.date);
    if (!entry) {
      entry = { date: g.date, count: 0, keys: [] };
      byDate.set(g.date, entry);
    }
    entry.count += g.count;
    entry.keys.push(g.key);
  }
  return Array.from(byDate.values());
}

function _updateSelectionUI() {
  const groups = state.importGroups || [];
  const selected = groups.filter((g) => _selectedKeys.has(g.key));
  const selCount = selected.length;
  const selFiles = selected.reduce((a, g) => a + g.count, 0);
  const selBytes = selected.reduce((a, g) => a + g.size, 0);

  const summaryEl = $("imp-preview-summary");
  if (summaryEl) {
    summaryEl.textContent = `已选 ${selCount} / ${groups.length} 个批次 · ${selFiles} 个文件 · ${humanSize(selBytes)}`;
  }

  const execBtn = $("btn-exec-import");
  if (execBtn) {
    execBtn.disabled = selCount === 0;
    execBtn.textContent = selCount === 0 ? "请先勾选要导入的批次" : `开始导入已选（${selCount} 批）`;
  }

  document.querySelectorAll(".imp-group").forEach((card) => {
    const key = card.dataset.key;
    const checked = _selectedKeys.has(key);
    card.classList.toggle("is-unchecked", !checked);
    const chk = card.querySelector(".imp-group-chk");
    if (chk && chk.checked !== checked) chk.checked = checked;
  });

  const dateMap = new Map(_distinctDates().map((d) => [d.date, d]));
  document.querySelectorAll(".imp-date-chip").forEach((btn) => {
    const d = dateMap.get(btn.dataset.date);
    if (!d) return;
    const hit = d.keys.filter((k) => _selectedKeys.has(k)).length;
    btn.classList.toggle("active", hit === d.keys.length && d.keys.length > 0);
    btn.classList.toggle("partial", hit > 0 && hit < d.keys.length);
  });
}

export function toggleImportGroup(key, checked) {
  if (!key) return;
  if (checked) _selectedKeys.add(key);
  else _selectedKeys.delete(key);
  _updateSelectionUI();
}

export function selectImportAll() {
  _selectedKeys = new Set(state.importGroups.map((g) => g.key));
  _updateSelectionUI();
}

export function selectImportNone() {
  _selectedKeys.clear();
  _updateSelectionUI();
}

export function selectImportLatestDate() {
  const dates = _distinctDates().map((d) => d.date);
  if (!dates.length) return;
  const latest = dates.reduce((a, b) => (a > b ? a : b));
  _selectedKeys = new Set(state.importGroups.filter((g) => g.date === latest).map((g) => g.key));
  _updateSelectionUI();
}

export function toggleImportDate(dateStr) {
  if (!dateStr) return;
  const keys = state.importGroups.filter((g) => g.date === dateStr).map((g) => g.key);
  if (!keys.length) return;
  const allSelected = keys.every((k) => _selectedKeys.has(k));
  for (const k of keys) {
    if (allSelected) _selectedKeys.delete(k);
    else _selectedKeys.add(k);
  }
  _updateSelectionUI();
}

export function resumeImportRemaining() {
  const remaining = state.importGroups.filter((g) => !_importedKeys.has(g.key)).map((g) => g.key);
  _selectedKeys = new Set(remaining);
  setWizardStep(2);
  $("import-done-panel").classList.add("hidden");
  $("import-preview-panel").classList.remove("hidden");
  renderImportPreview();
}

function renderImportPreview() {
  const panel = $("import-preview-panel");
  if (!state.importGroups.length) {
    panel.classList.add("hidden");
    toast("所选目录里没有找到照片或视频", "err");
    return;
  }
  setWizardStep(2);
  panel.classList.remove("hidden");
  const dates = _distinctDates();
  const latestDate = dates.length ? dates.map((d) => d.date).reduce((a, b) => (a > b ? a : b)) : "";
  const selectBar = $("imp-select-bar");
  if (selectBar) {
    const chipsHtml = dates.length > 1
      ? `<div class="imp-date-chips" id="imp-date-chips">${dates
          .map(
            (d) =>
              `<button type="button" class="imp-date-chip" data-action="imp-toggle-date" data-date="${esc(d.date)}">${esc(d.date)} · ${d.count}个</button>`
          )
          .join("")}</div>`
      : "";
    selectBar.innerHTML = `
      <div class="imp-select-actions">
        <button type="button" class="btn btn-ghost btn-xs" data-action="imp-select-all">全选</button>
        <button type="button" class="btn btn-ghost btn-xs" data-action="imp-select-none">全不选</button>
        ${dates.length > 1 ? `<button type="button" class="btn btn-ghost btn-xs" data-action="imp-select-latest">仅选最新一天（${esc(latestDate)}）</button>` : ""}
        <button type="button" class="btn btn-secondary btn-xs" data-action="verify-import-sources" title="按文件大小与首尾指纹快速核实卡里哪些照片电脑图库已有">核实卡内已存照片</button>
        <span class="imp-select-hint">勾选要导入的日期批次，未勾选的会跳过</span>
      </div>
      ${chipsHtml}`;
  }

  const origName = state.config.dir_originals || "原片";

  $("import-groups").innerHTML = state.importGroups
    .map((g, idx) => {
      const checked = _selectedKeys.has(g.key);
      const importedTag = _importedKeys.has(g.key) ? `<span class="imp-imported-tag">本次已导入</span>` : "";
      const vc = _verifyCounts.get(g.key);
      const verifyTag = vc && vc.verified_count > 0
        ? `<span class="imp-verify-tag">电脑已有 ${vc.verified_count}/${vc.total}</span>`
        : "";
      const thumbs = (g.samples || []).slice(0, 4).map((p) => `<img src="${imgUrl("thumb", p)}" alt="" />`).join("");
      return `
      <div class="imp-group${checked ? "" : " is-unchecked"}" data-key="${esc(g.key)}">
        <label class="imp-chk-wrap" title="勾选表示导入此批次">
          <input type="checkbox" class="imp-group-chk" data-key="${esc(g.key)}" ${checked ? "checked" : ""} />
        </label>
        <div class="imp-thumbs">${thumbs || `<div class="batch-cover-empty">无缩略图</div>`}</div>
        <div class="imp-info">
          <div class="imp-name-row">
            <strong>批次 ${idx + 1}：</strong>${importedTag}${verifyTag}
            <input type="text" class="input input-sm imp-name-input" data-key="${esc(g.key)}" value="${esc(g.name)}" placeholder="可补充地点，如 ${esc(g.date)}_海边" />
            <button type="button" class="btn btn-ghost btn-xs" data-action="append-topic" data-key="${esc(g.key)}" data-date="${esc(g.date)}">+ 填地点</button>
          </div>
          <div class="muted">
            拍摄时间：${esc(g.date)}（${esc(g.span)}） · RAW ${g.raw_count} · JPG ${g.keeper_count}${g.video_count ? ` · 视频 ${g.video_count}` : ""} · ${esc(g.size_human)}
          </div>
          <div class="muted">目标路径：<code>${esc(origName)}\\${esc(g.year)}\\<span id="imp-preview-path-${esc(g.key)}">${esc(g.name)}</span></code></div>
        </div>
      </div>`;
    })
    .join("");

  document.querySelectorAll(".imp-name-input").forEach((inp) => {
    inp.addEventListener("input", () => {
      const val = inp.value.trim();
      const span = document.getElementById(`imp-preview-path-${inp.dataset.key}`);
      if (span) span.textContent = val || "未命名";
      const grp = state.importGroups.find((g) => g.key === inp.dataset.key);
      if (grp) grp.name = inp.value;
    });
  });

  _updateSelectionUI();
}

export function appendTopic(key, dateStr) {
  const inp = document.querySelector(`.imp-name-input[data-key="${CSS.escape(key)}"]`);
  if (!inp) return;
  openModal(
    "填写拍摄地点或主题",
    `<div class="form-row"><label>地点/主题（例如：海边、周末公园、夜景）</label><input id="topic-val" class="input" autofocus /></div>`,
    `<button type="button" class="btn btn-ghost" data-action="close-modal">取消</button>
     <button type="button" class="btn btn-primary" data-action="apply-topic" data-key="${esc(key)}" data-date="${esc(dateStr)}">确定</button>`
  );
  setTimeout(() => $("topic-val")?.focus(), 50);
}

export function applyTopic(key, dateStr) {
  const topic = ($("topic-val")?.value || "").trim();
  closeModal();
  if (!topic) return;
  const inp = document.querySelector(`.imp-name-input[data-key="${CSS.escape(key)}"]`);
  if (inp) {
    inp.value = `${dateStr}_${topic}`;
    inp.dispatchEvent(new Event("input"));
  }
}

export async function execImport() {
  const selectedKeys = state.importGroups.filter((g) => _selectedKeys.has(g.key)).map((g) => g.key);
  if (!selectedKeys.length) {
    toast("请至少勾选一个要导入的日期批次", "err");
    return;
  }
  const groupNames = {};
  document.querySelectorAll(".imp-name-input").forEach((inp) => {
    groupNames[inp.dataset.key] = inp.value.trim();
  });
  try {
    const res = await runJob("正在导入并校验文件…", "/api/import/execute", {
      scan_id: state.importScanId,
      selected_keys: selectedKeys,
      group_names: groupNames,
      copy_only: $("imp-copy").checked,
      verify: $("imp-verify").checked,
      rename_files: $("imp-rename").checked,
      gap_hours: Number($("imp-gap").value || 4),
      tz_shift: Number($("imp-tz").value || 0),
      backup_root: $("imp-backup").value.trim(),
    });
    for (const k of (res.imported_keys || selectedKeys)) {
      _importedKeys.add(k);
    }
    if (res.cleanup_id && res.cleanup_count > 0) {
      _cleanupState = {
        cleanupId: res.cleanup_id,
        title: "清理卡里本次已导入源片",
        hasRemovable: Boolean(res.cleanup_has_removable),
        drives: res.cleanup_drives || [],
        verifiedFiles: res.cleanup_files || [],
        ledgerOnlyFiles: [],
      };
    } else {
      _cleanupState = null;
    }
    setWizardStep(3);
    $("import-preview-panel").classList.add("hidden");
    $("import-done-panel").classList.remove("hidden");
    $("imp-done-summary").textContent = res.summary + (res.report_path ? `\n报告：${res.report_path}` : "");
    const btns = [];
    const created = res.created_batches || [];
    if (created.length > 0) {
      btns.push(
        `<button type="button" class="btn btn-primary" data-action="enter-cull" data-id="${esc(created[0].id)}">立即开始选这批照片（${esc(created[0].name)}）→</button>`
      );
      btns.push(`<button type="button" class="btn btn-secondary" data-action="open-folder" data-path="${esc(created[0].path)}">打开文件夹</button>`);
    }
    if (_cleanupState) {
      btns.push(
        `<button type="button" class="btn btn-danger" data-action="open-cleanup-modal">清理卡里已导入源片（${res.cleanup_count} 个 · ${esc(res.cleanup_bytes_human)}）</button>`
      );
    }
    const remaining = state.importGroups.filter((g) => !_importedKeys.has(g.key)).length;
    if (remaining > 0) {
      btns.push(
        `<button type="button" class="btn btn-secondary" data-action="resume-import-remaining">继续导入其余 ${remaining} 个批次</button>`
      );
    }
    btns.push(`<button type="button" class="btn btn-ghost" data-action="switch-view" data-view="dashboard">返回工作台</button>`);
    $("imp-done-actions").innerHTML = btns.join("");
    _hooks.onOverviewReload?.();
  } catch (err) {
    toast(err.message, "err");
  }
}

export async function verifyImportSources() {
  if (!state.importScanId) {
    toast("请先扫描来源文件夹或存储卡", "err");
    return;
  }
  try {
    const res = await runJob("正在比对电脑图库（大小 + 指纹）…", "/api/import/verify-existing", {
      scan_id: state.importScanId,
    });
    _verifyCounts = new Map((res.groups_summary || []).map((g) => [g.key, g]));
    renderImportPreview();
    const vCount = Number(res.verified_count || 0);
    const lCount = Number(res.ledger_only_count || 0);
    if (vCount === 0 && lCount === 0) {
      toast(`核实完成：卡里 ${res.new_count || 0} 个文件在电脑图库中均未找到`, "info");
      return;
    }
    _cleanupState = {
      cleanupId: res.cleanup_id,
      title: "核实与清理卡内已存照片",
      hasRemovable: Boolean(res.has_removable),
      drives: res.drives || [],
      verifiedFiles: res.verified_files || [],
      ledgerOnlyFiles: res.ledger_only_files || [],
    };
    openCleanupModal();
  } catch (err) {
    toast(err.message, "err");
  }
}

function _groupCleanupFiles(files) {
  const byDate = new Map();
  for (const f of files) {
    const d = f.date || "未知日期";
    let g = byDate.get(d);
    if (!g) {
      g = { date: d, files: [], size: 0 };
      byDate.set(d, g);
    }
    g.files.push(f);
    g.size += Number(f.size || 0);
  }
  return Array.from(byDate.values());
}

export function openCleanupModal() {
  if (!_cleanupState || (!_cleanupState.verifiedFiles.length && !_cleanupState.ledgerOnlyFiles.length)) {
    toast("没有可清理的已核验源片", "info");
    return;
  }
  const st = _cleanupState;
  const vGroups = _groupCleanupFiles(st.verifiedFiles);
  const lGroups = _groupCleanupFiles(st.ledgerOnlyFiles);

  const vHtml = vGroups.length
    ? vGroups
        .map(
          (g) => `
          <label class="cleanup-group-row">
            <span class="chk">
              <input type="checkbox" class="cleanup-group-chk" data-date="${esc(g.date)}" checked />
              <strong>${esc(g.date)}</strong>
              <span class="muted">（实盘核实存在 · ${g.files.length} 个文件）</span>
            </span>
            <span>${esc(humanSize(g.size))}</span>
          </label>`
        )
        .join("")
    : `<div class="muted">没有在电脑图库实盘比对到的文件。</div>`;

  const lHtml = lGroups.length
    ? `
      <details class="settle-details">
        <summary>台账曾导入但电脑已删除的文件（${st.ledgerOnlyFiles.length} 个 · 默认不删除）</summary>
        <div class="settle-item-list" style="margin-top:8px">
          <div class="muted" style="margin-bottom:6px">这些照片以前导入过，但后来在电脑端通过选片/清理删掉了。如确认卡里也不要，可按日期勾选一并清理：</div>
          ${lGroups
            .map(
              (g) => `
              <label class="cleanup-group-row">
                <span class="chk">
                  <input type="checkbox" class="cleanup-ledger-chk" data-date="${esc(g.date)}" />
                  <strong>${esc(g.date)}</strong>
                  <span class="muted">（仅台账历史 · ${g.files.length} 个）</span>
                </span>
                <span>${esc(humanSize(g.size))}</span>
              </label>`
            )
            .join("")}
        </div>
      </details>`
    : "";

  const allPreviewFiles = st.verifiedFiles.slice(0, 120);
  const detailHtml = allPreviewFiles.length
    ? `
      <details class="settle-details">
        <summary>查看将删文件白名单（前 ${allPreviewFiles.length} 个，共 ${st.verifiedFiles.length} 个实盘核验文件）</summary>
        <div class="settle-item-list">
          ${allPreviewFiles.map((f) => `<div class="settle-item-row"><span>${esc(f.date)} · ${esc(f.name)}</span><span>${esc(f.size_human || humanSize(f.size))}</span></div>`).join("")}
        </div>
      </details>`
    : "";

  const drivesText = st.drives.length ? st.drives.join("、") : "来源目录";
  const warnBox = st.hasRemovable
    ? `
      <div class="danger-callout">
        <div><strong>存储卡（${esc(drivesText)}）无回收站，删除后无法恢复。</strong></div>
        <div>安全保证：仅按白名单精确删除下方勾选的单个照片/视频文件，<strong>绝不删除相机文件夹结构（DCIM）及卡内其他任何文件</strong>。</div>
        <label class="chk">
          <input type="checkbox" id="cleanup-confirm-chk" />
          <span>我已确认电脑图库已有备份，允许直接从存储卡删除勾选文件</span>
        </label>
      </div>`
    : `
      <div class="warn-callout">
        <div><strong>来源目录（${esc(drivesText)}）为本地磁盘：</strong>勾选文件将移入 Windows 回收站，不影响目录内其他文件。</div>
      </div>`;

  openModal(
    st.title,
    `
    ${warnBox}
    <div style="margin-top:10px">
      <div class="muted" style="margin-bottom:6px">实盘核验通过（电脑图库当前真实存在同大小与指纹）：</div>
      <div class="cleanup-list">${vHtml}</div>
    </div>
    ${lHtml}
    ${detailHtml}
    <div id="cleanup-sel-summary" class="muted" style="margin-top:10px"></div>
    `,
    `
    <button type="button" class="btn btn-ghost" data-action="close-modal">暂不删除</button>
    <button type="button" class="btn btn-danger" id="btn-confirm-delete-sources" data-action="confirm-delete-sources">确认删除已选</button>
    `
  );
  updateCleanupModalUI();
}

function _collectCleanupTargets() {
  if (!_cleanupState) return { paths: [], bytes: 0, includeLedgerOnly: false };
  const checkedDates = new Set(
    Array.from(document.querySelectorAll(".cleanup-group-chk:checked")).map((c) => c.dataset.date)
  );
  const ledgerDates = new Set(
    Array.from(document.querySelectorAll(".cleanup-ledger-chk:checked")).map((c) => c.dataset.date)
  );
  const paths = [];
  let bytes = 0;
  for (const f of _cleanupState.verifiedFiles) {
    if (checkedDates.has(f.date || "未知日期")) {
      paths.push(f.src);
      bytes += Number(f.size || 0);
    }
  }
  for (const f of _cleanupState.ledgerOnlyFiles) {
    if (ledgerDates.has(f.date || "未知日期")) {
      paths.push(f.src);
      bytes += Number(f.size || 0);
    }
  }
  return { paths, bytes, includeLedgerOnly: ledgerDates.size > 0 };
}

export function updateCleanupModalUI() {
  const { paths, bytes } = _collectCleanupTargets();
  const sumEl = $("cleanup-sel-summary");
  if (sumEl) {
    sumEl.textContent = `已选待删除：${paths.length} 个文件 · ${humanSize(bytes)}`;
  }
  const btn = $("btn-confirm-delete-sources");
  if (!btn) return;
  const needChk = Boolean(_cleanupState?.hasRemovable);
  const chkOk = !needChk || Boolean($("cleanup-confirm-chk")?.checked);
  btn.disabled = paths.length === 0 || !chkOk;
  btn.textContent = paths.length === 0 ? "请勾选要删除的日期" : `确认删除（${paths.length} 个）`;
}

export async function confirmDeleteSources() {
  if (!_cleanupState) return;
  const { paths, includeLedgerOnly } = _collectCleanupTargets();
  if (!paths.length) {
    toast("请至少勾选一个日期", "err");
    return;
  }
  closeModal();
  try {
    const res = await runJob("正在安全清理卡内源片…", "/api/import/delete-sources", {
      cleanup_id: _cleanupState.cleanupId,
      paths,
      include_ledger_only: includeLedgerOnly,
    });
    const deletedSet = new Set((res.deleted_paths || []).map((p) => p.toLowerCase()));
    _cleanupState.verifiedFiles = _cleanupState.verifiedFiles.filter((f) => !deletedSet.has(f.src.toLowerCase()));
    _cleanupState.ledgerOnlyFiles = _cleanupState.ledgerOnlyFiles.filter((f) => !deletedSet.has(f.src.toLowerCase()));
    const msg = `已安全清理 ${res.deleted} 个源片（释放 ${res.bytes_freed_human}）${res.skipped_unsafe ? `，安全跳过 ${res.skipped_unsafe} 个` : ""}`;
    toast(msg, res.failed ? "err" : "ok");
    if (res.report_path && !$("import-done-panel").classList.contains("hidden")) {
      $("imp-done-summary").textContent += `\n清理记录：${res.report_path}（删 ${res.deleted} 个，释放 ${res.bytes_freed_human}）`;
    }
    const cleanBtn = document.querySelector('[data-action="open-cleanup-modal"]');
    if (cleanBtn) {
      if (_cleanupState.verifiedFiles.length === 0) cleanBtn.remove();
      else cleanBtn.textContent = `清理卡里已导入源片（剩 ${_cleanupState.verifiedFiles.length} 个）`;
    }
  } catch (err) {
    toast(err.message, "err");
  }
}
