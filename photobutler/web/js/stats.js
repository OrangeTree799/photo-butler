/* 年度拍照统计 */

import { esc, runJob, toast } from "./api.js";
import { $, state } from "./state.js";

function renderHBars(containerId, items) {
  const box = $(containerId);
  if (!items || !items.length) {
    box.innerHTML = `<div class="muted">暂无数据</div>`;
    return;
  }
  const maxCnt = Math.max(...items.map((x) => x.count), 1);
  box.innerHTML = items
    .map(
      (x) => `
      <div class="hbar-row">
        <div class="hbar-meta">
          <span class="hbar-name" title="${esc(x.name)}">${esc(x.name)}</span>
          <span class="muted">${x.count} 张（${x.pct}%）</span>
        </div>
        <div class="hbar-track"><div class="hbar-fill" style="width:${Math.round((x.count * 100) / maxCnt)}%"></div></div>
      </div>`
    )
    .join("");
}

export function renderStats() {
  const d = state.statsData;
  if (!d) return;

  const years = ["all", ...(d.years || [])];
  $("stats-years").innerHTML = years
    .map(
      (y) =>
        `<button class="pill ${state.statsYear === y ? "active" : ""}" data-action="select-stats-year" data-year="${esc(y)}">${y === "all" ? "全部年份" : `${esc(y)} 年`}</button>`
    )
    .join("");

  $("stats-kpis").innerHTML = `
    <div class="stat-card">
      <div class="label">总拍摄快门数</div>
      <div class="val">${d.total_shots} 张</div>
      <div class="sub">RAW+JPG 算 1 次快门 · 仅JPG ${d.jpg_only_shots}</div>
    </div>
    <div class="stat-card">
      <div class="label">拍摄批次</div>
      <div class="val">${d.batch_count} 场</div>
      <div class="sub">含 RAW 原片 ${d.raw_shots} 张</div>
    </div>
    <div class="stat-card">
      <div class="label">精选保留率</div>
      <div class="val">${d.pick_rate_pct}%</div>
      <div class="sub">已进精选 ${d.picked_shots} 张</div>
    </div>
    <div class="stat-card">
      <div class="label">成片出片率</div>
      <div class="val">${d.export_rate_pct}%</div>
      <div class="sub">已有成片 ${d.exported_shots} 张</div>
    </div>
  `;

  const monthly = d.monthly || [];
  const maxM = Math.max(...monthly.map((m) => m.count), 1);
  $("stats-monthly").innerHTML = monthly
    .map(
      (m) => `
      <div class="mbar-col">
        <div class="mbar-num">${m.count || ""}</div>
        <div class="mbar-track">
          <div class="mbar-fill" style="height:${m.count ? Math.max(4, Math.round((m.count * 100) / maxM)) : 0}%"></div>
        </div>
        <div class="mbar-lbl">${esc(m.label)}</div>
      </div>`
    )
    .join("");

  renderHBars("stats-cameras", d.cameras);
  renderHBars("stats-lenses", d.lenses);
  renderHBars("stats-focals", d.focal_buckets);
  renderHBars("stats-top-focals", d.top_focals);
  renderHBars("stats-apertures", d.aperture_buckets);
  renderHBars("stats-iso", d.iso_buckets);
}

export async function loadStats(refresh = false) {
  try {
    const data = await runJob(
      refresh ? "正在重新扫描全库 EXIF 统计…" : "正在生成拍照统计…",
      "/api/stats",
      { year: state.statsYear, refresh }
    );
    state.statsData = data;
    renderStats();
  } catch (err) {
    toast(err.message, "err");
  }
}

export function selectStatsYear(y) {
  state.statsYear = y;
  loadStats(false);
}
