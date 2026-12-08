// Weather Station Dashboard front end: fetches pre-aggregated JSON and draws
// every metric as two side-by-side panels (one per station) on a shared y-axis.
"use strict";

const state = { range: "day", scope: "all", version: null, lastUtc: null };
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const NAMES = { wx_east_st: "East St", wx_waverly: "Waverly" };
const nameOf = (s) => NAMES[s] || s.replace(/^wx_/, "").replace(/_/g, " ");
const colorOf = (i) => css(i === 0 ? "--s1" : "--s2");
const $ = (id) => document.getElementById(id);
const COMPASS = ["N","NNE","NE","ENE","E","ESE","SE","SSE","S","SSW","SW","WSW","W","WNW","NW","NNW"];
const compass = (d) => d == null ? "" : COMPASS[Math.round(d / 22.5) % 16];
const fmt = (v, nd = 1) => v == null ? "–" : Number(v).toFixed(nd);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

async function getJSON(url) {
  const r = await fetch(url, { cache: "no-store" });
  if (!r.ok) throw new Error(`${url}: ${r.status}`);
  return r.json();
}

// ------------------------------------------------------------- plot helpers
function baseLayout(stations, opts = {}) {
  const text = css("--text"), text2 = css("--text-2"), grid = css("--grid");
  const axis = { gridcolor: grid, zerolinecolor: grid, linecolor: grid, tickfont: { color: text2, size: 11 } };
  const layout = {
    paper_bgcolor: "rgba(0,0,0,0)", plot_bgcolor: "rgba(0,0,0,0)",
    font: { family: "system-ui, -apple-system, Segoe UI, Roboto, sans-serif", color: text, size: 12 },
    margin: { l: 48, r: 12, t: 30, b: 34 },
    showlegend: true, legend: { orientation: "h", x: 1, xanchor: "right", y: 1.16, font: { color: text2 } },
    hovermode: "x unified",
    hoverlabel: { bgcolor: css("--surface"), bordercolor: grid, font: { color: text } },
    annotations: [],
  };
  stations.forEach((s, i) => {
    const sfx = i ? String(i + 1) : "";
    layout["xaxis" + sfx] = { ...axis, domain: i ? [0.53, 1] : [0, 0.47], anchor: "y" + sfx, type: "date",
      showspikes: true, spikemode: "across", spikethickness: 1, spikecolor: text2, spikedash: "dot" };
    layout["yaxis" + sfx] = { ...axis, anchor: "x" + sfx, ...(i ? { matches: "y", showticklabels: true } : {}),
      ...(opts.y || {}) };
    layout.annotations.push({ text: `<b>${esc(nameOf(s))}</b>`, xref: "paper", yref: "paper",
      x: i ? 0.53 : 0, y: 1.13, xanchor: "left", showarrow: false, font: { color: text, size: 13 } });
  });
  return layout;
}

function noData(layout, stations, series, keys) {
  stations.forEach((s, i) => {
    const d = series[s];
    if (!d || !keys.some((k) => d[k].some((v) => v != null))) {
      layout.annotations.push({ text: "No readings in this range", showarrow: false,
        xref: `x${i ? i + 1 : ""} domain`, yref: `y${i ? i + 1 : ""} domain`, x: 0.5, y: 0.5,
        font: { color: css("--text-2") } });
    }
  });
}

const CONFIG = { responsive: true, displaylogo: false, modeBarButtonsToRemove: ["select2d", "lasso2d", "autoScale2d"] };
const ax = (i) => ({ xaxis: "x" + (i ? i + 1 : ""), yaxis: "y" + (i ? i + 1 : "") });
const alpha = (hex, a) => {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${a})`;
};

function drawTemp(data, stations) {
  const traces = [];
  stations.forEach((s, i) => {
    const d = data.series[s], c = colorOf(i), first = i === 0;
    // min-max band (filled between two invisible lines), then the average line
    traces.push({ x: d.t, y: d.tmax, ...ax(i), mode: "lines", line: { width: 0 }, hoverinfo: "skip",
      showlegend: false, legendgroup: s });
    traces.push({ x: d.t, y: d.tmin, ...ax(i), mode: "lines", line: { width: 0 }, fill: "tonexty",
      fillcolor: alpha(c, 0.18), name: `${nameOf(s)} min–max`, legendgroup: s, hoverinfo: "skip" });
    traces.push({ x: d.t, y: d.temp, ...ax(i), mode: "lines", line: { color: c, width: 2 },
      name: `${nameOf(s)} average`, legendgroup: s,
      customdata: d.t.map((_, k) => [d.tmin[k], d.tmax[k]]),
      hovertemplate: "%{y:.1f} °F <span style='opacity:.7'>(low %{customdata[0]:.1f}, high %{customdata[1]:.1f})</span><extra>" + esc(nameOf(s)) + "</extra>" });
  });
  const layout = baseLayout(stations, { y: { ticksuffix: "°" } });
  noData(layout, stations, data.series, ["temp"]);
  Plotly.react("c-temp", traces, layout, CONFIG);
}

function drawWind(data, stations) {
  const traces = [];
  stations.forEach((s, i) => {
    const d = data.series[s], c = colorOf(i);
    traces.push({ x: d.t, y: d.gust, ...ax(i), mode: "lines", line: { color: alpha(c, 0.45), width: 1 },
      name: `${nameOf(s)} gust`, legendgroup: s, hovertemplate: "gust %{y:.1f} mph<extra>" + esc(nameOf(s)) + "</extra>" });
    traces.push({ x: d.t, y: d.wind, ...ax(i), mode: "lines", line: { color: c, width: 2 },
      name: `${nameOf(s)} average`, legendgroup: s, hovertemplate: "avg %{y:.1f} mph<extra>" + esc(nameOf(s)) + "</extra>" });
  });
  const layout = baseLayout(stations, { y: { rangemode: "tozero" } });
  noData(layout, stations, data.series, ["wind"]);
  Plotly.react("c-wind", traces, layout, CONFIG);
}

function drawLux(data, stations) {
  const traces = stations.map((s, i) => ({
    x: data.series[s].t, y: data.series[s].lux, ...ax(i), mode: "lines", fill: "tozeroy",
    line: { color: colorOf(i), width: 2 }, fillcolor: alpha(colorOf(i), 0.12),
    name: nameOf(s), hovertemplate: "%{y:,.0f} lx<extra>" + esc(nameOf(s)) + "</extra>" }));
  const layout = baseLayout(stations, { y: { rangemode: "tozero", tickformat: "~s" } });
  layout.showlegend = false;   // one series per panel: the panel title names it
  noData(layout, stations, data.series, ["lux"]);
  Plotly.react("c-lux", traces, layout, CONFIG);
}

function drawRain(data, stations) {
  const traces = stations.map((s, i) => ({
    x: data.series[s].t, y: data.series[s].rain, ...ax(i), type: "bar",
    marker: { color: colorOf(i), line: { width: 0 } },
    name: nameOf(s), hovertemplate: "%{y:.2f} in<extra>" + esc(nameOf(s)) + "</extra>" }));
  const layout = baseLayout(stations, { y: { rangemode: "tozero", range: [0, Math.max(0.05, ...stations.flatMap((s) => data.series[s].rain.filter((v) => v != null))) * 1.1] } });
  layout.bargap = 0.15;
  layout.showlegend = false;
  // Rain total for the visible range, appended to each panel title.
  stations.forEach((s, i) => {
    const tot = data.series[s].rain.reduce((a, v) => a + (v || 0), 0);
    layout.annotations[i].text += `<span style="color:${css("--text-2")}">  ·  total ${tot.toFixed(2)} in</span>`;
  });
  Plotly.react("c-rain", traces, layout, CONFIG);
}

function drawRose(data, stations) {
  const bands = ["< 2 mph", "2–5", "5–10", "10–15", "≥ 15"];
  const traces = [];
  stations.forEach((s, i) => {
    const grid = data.rose[s] || bands.map(() => Array(16).fill(0));
    bands.forEach((b, k) => traces.push({
      type: "barpolar", r: grid[k], theta: COMPASS, name: b, legendgroup: b, showlegend: i === 0,
      subplot: i ? "polar2" : "polar", marker: { color: css(`--rose-${k}`), line: { color: css("--surface"), width: 1 } },
      hovertemplate: `%{theta} · ${b}: %{r:.1f}%<extra>${esc(nameOf(s))}</extra>` }));
  });
  const text2 = css("--text-2"), gridc = css("--grid");
  const polar = (dom) => ({ domain: { x: dom, y: [0, 0.92] }, bgcolor: "rgba(0,0,0,0)",
    angularaxis: { direction: "clockwise", rotation: 90, gridcolor: gridc, linecolor: gridc, tickfont: { color: text2, size: 10 } },
    radialaxis: { ticksuffix: "%", gridcolor: gridc, linecolor: gridc, tickfont: { color: text2, size: 9 }, angle: 90, tickangle: 90 } });
  const layout = {
    paper_bgcolor: "rgba(0,0,0,0)", font: { color: css("--text"), size: 12 },
    margin: { l: 20, r: 20, t: 34, b: 20 }, barmode: "stack",
    legend: { orientation: "h", x: 0.5, xanchor: "center", y: -0.04, font: { color: text2 }, title: { text: "speed  " } },
    polar: polar([0, 0.46]), polar2: polar([0.54, 1]),
    annotations: stations.map((s, i) => ({ text: `<b>${esc(nameOf(s))}</b>`, xref: "paper", yref: "paper",
      x: i ? 0.77 : 0.23, y: 1.06, xanchor: "center", showarrow: false, font: { size: 13 } })),
  };
  // keep both roses on the same radial scale so they compare honestly
  const maxR = Math.max(1, ...stations.map((s) => {
    const g = data.rose[s]; if (!g) return 0;
    return Math.max(...g[0].map((_, j) => g.reduce((a, row) => a + row[j], 0)));
  }));
  layout.polar.radialaxis.range = layout.polar2.radialaxis.range = [0, maxR * 1.05];
  Plotly.react("c-dir", traces, layout, CONFIG);
}

// ---------------------------------------------------------------- sections
async function loadCharts() {
  const box = document.querySelector(".charts");
  box.classList.add("loading");
  try {
    const data = await getJSON(`/api/charts/${state.range}`);
    const stations = Object.keys(data.series).sort();
    drawTemp(data, stations); drawWind(data, stations); drawRose(data, stations);
    drawLux(data, stations); drawRain(data, stations);
  } finally { box.classList.remove("loading"); }
}

async function loadCurrent() {
  const data = await getJSON("/api/current");
  const changed = data.version !== state.version;
  state.version = data.version;
  const latest = data.stations.map((s) => s.utc).sort().pop();
  state.lastUtc = latest ? new Date(latest) : null;
  $("now").innerHTML = data.stations.map((s, i) => `
    <div class="station">
      <header><span class="swatch" style="background:${colorOf(i)}"></span>${esc(nameOf(s.station))}
        <time>last reading ${esc(s.ts)}</time></header>
      <div class="metrics">
        <div class="metric"><b>${fmt(s.temp)}°F</b><span>temperature</span></div>
        <div class="metric"><b>${fmt(s.wind)}</b><span>mph wind · gust ${fmt(s.gust)}</span></div>
        <div class="metric"><b>${s.dir == null ? "–" : compass(s.dir)}</b><span>direction ${s.dir == null ? "" : Math.round(s.dir) + "°"}</span></div>
        <div class="metric"><b>${s.lux == null ? "–" : Math.round(s.lux).toLocaleString()}</b><span>lux</span></div>
        <div class="metric"><b>${fmt(s.rain_today, 2)}</b><span>in rain today</span></div>
        <div class="metric"><b>${fmt(s.hum, 0)}%</b><span>humidity</span></div>
      </div>
    </div>`).join("");
  tick();
  return changed;
}

function cell(x, unit, rowUnit) {
  if (!x || x.v == null) return `<td class="na">no data</td>`;
  const u = rowUnit || unit;
  if (x.v === 0 && u === "in" && !x.at && rowUnit == null) return `<td class="na">no rain</td>`;
  const dir = x.dir != null ? ` from ${compass(x.dir)}` : "";
  return `<td><span class="v">${x.v} ${esc(u)}</span>${x.at ? `<span class="at">${esc(x.at)}${dir}</span>` : ""}</td>`;
}

async function loadExtremes() {
  const e = await getJSON(`/api/extremes/${state.scope}`);
  const st = e.stations;
  const head = (first) => `<tr><th>${first}</th>${st.map((s, i) =>
    `<th><span class="swatch" style="background:${colorOf(i)}"></span> ${esc(nameOf(s))}</th>`).join("")}</tr>`;
  $("records").innerHTML = e.reports.map((r) => `
    <article class="card"><h3>${esc(r.title)}</h3><table>
      <thead>${head("Record")}</thead>
      <tbody>${r.rows.map((row) => `<tr><td>${esc(row.label)}</td>${st.map((s) => cell(row.s[s], r.unit, row.unit)).join("")}</tr>`).join("")}</tbody>
    </table></article>`).join("");
  const units = { "Hottest days (high)": "°F", "Coldest days (low)": "°F", "Windiest days (peak gust)": "mph", "Wettest days": "in" };
  $("top").innerHTML = Object.entries(e.top).map(([name, rows]) => `
    <div><h4>${esc(name)}</h4><table><tbody>${rows.length ? rows.map((r, k) => `
      <tr><td>${k + 1}.</td><td><span class="swatch" style="background:${colorOf(st.indexOf(r.station))}"></span> ${esc(nameOf(r.station))}</td>
      <td>${esc(r.day)}</td><td class="num"><b>${r.v}</b> ${units[name]}</td></tr>`).join("")
      : `<tr><td class="na">none in this range</td></tr>`}</tbody></table></div>`).join("");
  $("monthly").innerHTML = `<thead><tr><th>Month</th><th>Station</th><th class="num">High °F</th><th class="num">Low °F</th>
      <th class="num">Peak gust mph</th><th class="num">Rain in</th><th class="num">Days</th></tr></thead><tbody>` +
    e.monthly.map((m) => `<tr><td>${esc(m.month)}</td><td><span class="swatch" style="background:${colorOf(st.indexOf(m.station))}"></span> ${esc(nameOf(m.station))}</td>
      <td class="num">${fmt(m.hi)}</td><td class="num">${fmt(m.lo)}</td><td class="num">${fmt(m.gust)}</td>
      <td class="num">${fmt(m.rain, 2)}</td><td class="num">${m.days}</td></tr>`).join("") + "</tbody>";
  $("coverage").textContent = "Data covered: " + Object.entries(e.coverage).map(([s, c]) =>
    `${nameOf(s)} ${c.first} → ${c.last} (${c.days} days)`).join(" · ") +
    ". Readings outside sensor limits are excluded; daily means need ≥ 12 h of readings.";
}

function tick() {
  const el = $("live"), txt = $("live-text");
  if (!state.lastUtc) { txt.textContent = "No data yet"; return; }
  const age = Math.max(0, Math.round((Date.now() - state.lastUtc) / 1000));
  const ago = age < 120 ? `${age}s ago` : age < 7200 ? `${Math.round(age / 60)} min ago` : `${Math.round(age / 3600)} h ago`;
  txt.textContent = `Live · newest reading ${ago}`;
  el.classList.toggle("ok", age < 180);
  el.classList.toggle("stale", age >= 180);
}

function tabs(id, key, load) {
  $(id).addEventListener("click", (ev) => {
    const b = ev.target.closest("button"); if (!b) return;
    $(id).querySelectorAll("button").forEach((x) => x.setAttribute("aria-selected", x === b));
    state[key] = b.dataset[key];
    load().catch(console.error);
  });
}

// Poll our own server (never the upstream) every 15 s; redraw only when new
// data has been ingested.
async function poll() {
  try {
    if (await loadCurrent()) await Promise.all([loadCharts(), loadExtremes()]);
  } catch (e) { console.error(e); $("live-text").textContent = "Connection problem – retrying"; }
}

window.addEventListener("DOMContentLoaded", () => {
  tabs("range-tabs", "range", loadCharts);
  tabs("scope-tabs", "scope", loadExtremes);
  poll();
  setInterval(poll, 15000);
  setInterval(tick, 1000);
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => loadCharts());
});
