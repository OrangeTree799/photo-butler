/* 视图切换、首次引导弹窗、图库与偏好设置弹窗 */

import { api, closeModal, esc, openModal, toast } from "./api.js";
import { $, state } from "./state.js";

const _viewHooks = {};

export function registerViewHooks(hooks) {
  Object.assign(_viewHooks, hooks);
}

export function switchView(name) {
  state.view = name;
  document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
  $(`view-${name}`).classList.add("active");
  $("main-header").classList.toggle("hidden", name === "cull");
  document.querySelectorAll(".nav-tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.view === name);
  });
  if (name === "dashboard") _viewHooks.onDashboard?.();
  if (name === "gallery") _viewHooks.onGallery?.();
  if (name === "import") _viewHooks.onImport?.();
  if (name === "stats") _viewHooks.onStats?.();
  if (name === "health") _viewHooks.onHealth?.();
}

export function openOnboardingModal() {
  const cfg = state.config || {};
  openModal(
    "欢迎使用照片管家 · 选择你的图库根目录",
    `<div class="setup-card">
      <p class="muted">选一个本地文件夹作为你的照片总库（会按需要自动创建 4 个标准子目录，不移动已有老文件）：</p>
      <div class="form-row">
        <label>图库根目录</label>
        <div class="form-inline">
          <input id="setup-lib" class="input flex1" value="${esc(cfg.library_root || "")}" placeholder="例如 D:\\Photos 或 E:\\MyLibrary" />
          <button type="button" class="btn btn-secondary btn-sm" data-action="browse-setup-lib">浏览…</button>
        </div>
      </div>
      <details class="advanced-box">
        <summary>自定义子目录名称（可选，默认使用中文标准命名）</summary>
        <div class="setup-dirs-grid" style="margin-top:8px;">
          <label class="form-row"><span>原片目录</span><input id="setup-dir-orig" class="input input-sm" value="${esc(cfg.dir_originals || "原片")}" /></label>
          <label class="form-row"><span>精选目录</span><input id="setup-dir-pick" class="input input-sm" value="${esc(cfg.dir_picked || "精选")}" /></label>
          <label class="form-row"><span>成片目录</span><input id="setup-dir-exp" class="input input-sm" value="${esc(cfg.dir_exports || "成片")}" /></label>
          <label class="form-row"><span>回忆目录</span><input id="setup-dir-mem" class="input input-sm" value="${esc(cfg.dir_memories || "回忆")}" /></label>
        </div>
      </details>
    </div>`,
    `<button type="button" class="btn btn-primary" data-action="save-onboarding">确认并开始使用</button>`
  );
}

export async function browseSetupLib() {
  const res = await api("/api/pick-folder", "POST", {
    title: "选择照片图库根目录",
    initial: $("setup-lib")?.value || "",
  });
  if (res.path && $("setup-lib")) $("setup-lib").value = res.path;
}

export async function saveOnboarding() {
  const lib = ($("setup-lib")?.value || "").trim();
  if (!lib) {
    toast("请先选择或输入图库目录", "err");
    return;
  }
  try {
    await api("/api/settings", "POST", {
      library_root: lib,
      init_dirs: true,
      dir_originals: ($("setup-dir-orig")?.value || "原片").trim(),
      dir_picked: ($("setup-dir-pick")?.value || "精选").trim(),
      dir_exports: ($("setup-dir-exp")?.value || "成片").trim(),
      dir_memories: ($("setup-dir-mem")?.value || "回忆").trim(),
    });
    closeModal();
    toast("图库初始化完成", "ok");
    _viewHooks.onDashboard?.();
  } catch (err) {
    toast(err.message, "err");
  }
}

export function openSettingsModal() {
  const cfg = state.config || {};
  openModal(
    "图库与偏好设置",
    `<div class="form-row">
      <label>照片图库根目录</label>
      <div class="form-inline">
        <input id="set-lib" class="input flex1" value="${esc(cfg.library_root || "")}" />
        <button type="button" class="btn btn-secondary btn-sm" data-action="browse-setting-lib">浏览…</button>
      </div>
    </div>
    <div class="setup-dirs-grid">
      <div class="form-row">
        <label>连拍成组间隔（秒）</label>
        <input id="set-burst" type="number" class="input" value="${esc(cfg.burst_gap_sec ?? 2.5)}" min="0.5" max="30" step="0.5" />
      </div>
      <div class="form-row">
        <label>场景分段间隔（分钟，0关闭）</label>
        <input id="set-scene" type="number" class="input" value="${esc(cfg.scene_gap_min ?? 30)}" min="0" max="720" step="5" />
      </div>
    </div>
    <label class="chk"><input id="set-xmp" type="checkbox" ${cfg.write_xmp ? "checked" : ""} /> 结算精修时默认写入 Lightroom 5星标记 (.xmp)</label>
    <div class="form-row">
      <label>外部看图软件路径（留空则用系统默认看图，按 H 调用）</label>
      <input id="set-viewer" class="input" value="${esc(cfg.external_viewer || "")}" placeholder="可选，例如 C:\\Program Files\\JPEGView\\JPEGView.exe" />
    </div>
    <details class="advanced-box">
      <summary>自定义图库四层子目录名</summary>
      <div class="setup-dirs-grid" style="margin-top:8px;">
        <label class="form-row"><span>原片目录</span><input id="set-dir-orig" class="input input-sm" value="${esc(cfg.dir_originals || "原片")}" /></label>
        <label class="form-row"><span>精选目录</span><input id="set-dir-pick" class="input input-sm" value="${esc(cfg.dir_picked || "精选")}" /></label>
        <label class="form-row"><span>成片目录</span><input id="set-dir-exp" class="input input-sm" value="${esc(cfg.dir_exports || "成片")}" /></label>
        <label class="form-row"><span>回忆目录</span><input id="set-dir-mem" class="input input-sm" value="${esc(cfg.dir_memories || "回忆")}" /></label>
      </div>
    </details>`,
    `<button type="button" class="btn btn-ghost" data-action="close-modal">取消</button>
     <button type="button" class="btn btn-primary" data-action="save-settings">保存设置</button>`
  );
}

export async function browseSettingLib() {
  const res = await api("/api/pick-folder", "POST", {
    title: "选择照片图库根目录",
    initial: $("set-lib")?.value || "",
  });
  if (res.path && $("set-lib")) $("set-lib").value = res.path;
}

export async function saveSettings() {
  try {
    await api("/api/settings", "POST", {
      library_root: $("set-lib").value.trim(),
      burst_gap_sec: Number($("set-burst").value || 2.5),
      scene_gap_min: Number($("set-scene").value ?? 30),
      write_xmp: $("set-xmp").checked,
      external_viewer: $("set-viewer").value.trim(),
      dir_originals: ($("set-dir-orig")?.value || "原片").trim(),
      dir_picked: ($("set-dir-pick")?.value || "精选").trim(),
      dir_exports: ($("set-dir-exp")?.value || "成片").trim(),
      dir_memories: ($("set-dir-mem")?.value || "回忆").trim(),
    });
    closeModal();
    toast("设置已保存", "ok");
    _viewHooks.onDashboard?.();
  } catch (err) {
    toast(err.message, "err");
  }
}
