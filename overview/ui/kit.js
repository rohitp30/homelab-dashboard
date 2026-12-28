// Components: pure functions returning HTML/SVG strings.
"use strict";
const K = (() => {
  const {esc, money} = U;
  const I = {
    home: '<path d="M3.5 10.5 12 4l8.5 6.5V20h-17z"/><path d="M9.5 20v-5.5h5V20"/>',
    pulse: '<path d="M3 12.5h4l2.2-5.5 4 11 2.3-5.5H21"/>',
    agents: '<circle cx="12" cy="6" r="2.4"/><circle cx="5.5" cy="17.5" r="2.4"/><circle cx="18.5" cy="17.5" r="2.4"/><path d="m10.6 8.1-3.6 7.3M13.4 8.1l3.6 7.3M8 17.5h8"/>',
    coin: '<circle cx="12" cy="12" r="8.5"/><path d="M14.8 9.2c-.6-.9-1.6-1.4-2.8-1.4-1.6 0-2.7.8-2.7 2 0 2.8 5.7 1.4 5.7 4.3 0 1.2-1.3 2-3 2-1.4 0-2.5-.6-3-1.5M12 6v1.8M12 16.1V18"/>',
    net: '<circle cx="12" cy="12" r="2.6"/><circle cx="4.5" cy="6" r="1.8"/><circle cx="19.5" cy="6" r="1.8"/><circle cx="4.5" cy="18" r="1.8"/><circle cx="19.5" cy="18" r="1.8"/><path d="m6 7.2 4 3M18 7.2l-4 3M6 16.8l4-3M18 16.8l-4-3"/>',
    shield: '<path d="M12 3 4.5 6v5c0 4.6 2.8 7.5 7.5 10 4.7-2.5 7.5-5.4 7.5-10V6z"/><path d="m9 12 2 2 4-4"/>',
    server: '<rect x="4" y="4" width="16" height="7" rx="2"/><rect x="4" y="13" width="16" height="7" rx="2"/><path d="M7.5 7.5h.01M7.5 16.5h.01"/>',
    screen: '<rect x="3" y="4.5" width="18" height="12" rx="2"/><path d="M8 20h8m-4-3.5V20"/>',
    phone: '<rect x="7" y="3" width="10" height="18" rx="2"/><path d="M11 18h2"/>',
    flag: '<path d="M5.5 21V4M5.5 4.5h11l-2.4 4 2.4 4h-11"/>',
    spark: '<path d="M12 3v4M12 17v4M3 12h4M17 12h4M6 6l2.5 2.5M15.5 15.5 18 18M18 6l-2.5 2.5M8.5 15.5 6 18"/>',
    cloud: '<path d="M7 18.5h10.5a4 4 0 0 0 .6-7.95A5.5 5.5 0 0 0 7.4 9.1 4.7 4.7 0 0 0 7 18.5z"/>',
    gauge: '<path d="M4.5 16a7.5 7.5 0 1 1 15 0"/><path d="m12 16 3.5-4.5"/>',
    list: '<path d="M8.5 6.5h11M8.5 12h11M8.5 17.5h11M4.5 6.5h.01M4.5 12h.01M4.5 17.5h.01"/>',
    arrow: '<path d="M5 12h14M13 6l6 6-6 6"/>',
    out: '<path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
    x: '<path d="M6 6l12 12M18 6 6 18"/>',
    logo: '<path d="M4 20V10l8-6 8 6v10"/><path d="M9 20v-5.5h6V20"/><circle cx="12" cy="10.5" r="1.3"/>',
  };
  const icon = (k, cls = "i") => `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true">${I[k]}</svg>`;
  const VIEWS = [["overview", "Overview"], ["status", "Status"], ["agents", "Agents"], ["spend", "Spend"], ["network", "Network"], ["acl", "Tailscale ACL"], ["settings", "Settings"]];
  function masthead(cur, urgent, who) {
    const initials = (who?.match(/^\p{L}/u)?.[0] || "H").toUpperCase();
    return `<header class="masthead">
      <a class="brand" href="#/overview"><span class="brand-mark">${icon("logo")}</span>Homelab</a>
      <nav class="nav-tabs" aria-label="Sections">${VIEWS.map(([v, label]) => `<a href="#/${v}"${v === cur ? ' aria-current="page"' : ""}${v === "acl" ? ` aria-label="${label}"` : ""}>${v === "acl" ? `<span class="acl-nav-wide">${label}</span><span class="acl-nav-short">ACL</span>` : label}</a>`).join("")}</nav>
      <div class="utilities"><a class="icon-button" href="#/status" aria-label="Service status" title="Service status">${icon("pulse")}</a>
      <a class="icon-button alert-button" href="#attention" aria-label="Needs attention${urgent ? ` (${urgent} urgent)` : ""}" title="Needs attention">${icon("flag")}${urgent ? '<span class="alert-dot"></span>' : ""}</a>
      ${who ? `<span class="identity" title="${esc(who)}" aria-label="Signed in as ${esc(who)}">${esc(initials)}</span>` : ""}</div>
    </header>`;
  }
  const head = (ic, title, per = "", cls = "") => `<div class="ch"><span class="chip ${cls}">${icon(ic)}</span><h2>${esc(title)}</h2>${per ? `<span class="per">${per}</span>` : ""}</div>`;
  const card = (body, cls = "") => `<section class="card ${cls}">${body}</section>`;
  const skel = (n = 3) => Array.from({length: n}, (_, i) => `<div class="skel" style="width:${[100, 72, 86, 58][i % 4]}%"></div>`).join("");

  function smooth(pts) {
    if (pts.length < 2) return pts.length ? `M${pts[0][0]},${pts[0][1]}` : "";
    let d = `M${pts[0][0]},${pts[0][1]}`;
    for (let i = 0; i < pts.length - 1; i++) {
      const p0 = pts[i - 1] || pts[i], p1 = pts[i], p2 = pts[i + 1], p3 = pts[i + 2] || p2;
      d += ` C${p1[0] + (p2[0] - p0[0]) / 6},${p1[1] + (p2[1] - p0[1]) / 6} ${p2[0] - (p3[0] - p1[0]) / 6},${p2[1] - (p3[1] - p1[1]) / 6} ${p2[0]},${p2[1]}`;
    }
    return d;
  }
  // dotted bars, latest in the accent; data-tip/data-i let the page attach a tooltip
  function dotBars(values, labels, {w = 320, h = 96, rows = 9, tipKey = ""} = {}) {
    const max = Math.max(1e-9, ...values), n = values.length, cw = w / Math.max(1, n), r = Math.max(1.4, Math.min(3, cw / 5));
    let g = "";
    values.forEach((v, i) => {
      const lit = Math.max(v > 0 ? 1 : 0, Math.round(rows * v / max)), cx = cw * i + cw / 2, last = i === n - 1;
      g += `<g class="hb" data-tip="${tipKey}" data-i="${i}"><rect x="${cw * i}" y="0" width="${cw}" height="${h}" fill="transparent"/>`;
      for (let j = 0; j < rows; j++) { const cy = h - 18 - j * ((h - 24) / (rows - 1)); g += `<circle cx="${cx}" cy="${cy}" r="${r}" fill="${j < lit ? (last ? "var(--acc)" : "var(--text-2)") : "var(--stroke)"}"${j < lit && last ? ' class="glow"' : ""}/>`; }
      g += `</g>`;
      if (labels && labels[i]) g += `<text x="${cx}" y="${h}" text-anchor="middle" fill="var(--text-3)" font-size="10.5">${esc(labels[i])}</text>`;
    });
    return `<svg viewBox="0 0 ${w} ${h + 2}" role="img" aria-label="Per-period values">${g}</svg>`;
  }
  function glowLine(values, {w = 320, h = 90, color = "var(--acc)"} = {}) {
    const id = "g" + Math.random().toString(36).slice(2, 7), max = Math.max(1e-9, ...values), n = values.length;
    if (!n) return "";
    const pts = values.map((v, i) => [n === 1 ? w / 2 : i * w / (n - 1), 8 + (h - 16) * (1 - v / max)]), d = smooth(pts);
    return `<svg viewBox="0 0 ${w} ${h}" aria-hidden="true"><defs><linearGradient id="${id}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${color}" stop-opacity=".32"/><stop offset="1" stop-color="${color}" stop-opacity="0"/></linearGradient></defs>
      <path d="${d} L${w},${h} L0,${h} Z" fill="url(#${id})"/><path d="${d}" fill="none" stroke="${color}" stroke-width="2" class="glowc"/><circle cx="${pts[n - 1][0]}" cy="${pts[n - 1][1]}" r="3.5" fill="${color}"/></svg>`;
  }
  function waveform(values, {w = 320, h = 80} = {}) {
    const max = Math.max(1e-9, ...values), n = values.length, cw = w / Math.max(1, n);
    let g = `<line x1="0" x2="${w}" y1="${h / 2}" y2="${h / 2}" stroke="var(--stroke)"/>`;
    values.forEach((v, i) => { const hh = Math.max(1.5, (h / 2 - 4) * Math.sqrt(v / max)), last = i === n - 1; g += `<rect x="${i * cw + cw * .3}" y="${h / 2 - hh}" width="${Math.max(1.2, cw * .4)}" height="${hh * 2}" rx="${Math.min(2, cw * .2)}" fill="${last ? "var(--acc)" : "var(--text-2)"}" opacity="${last ? 1 : .35 + .55 * Math.sqrt(v / max)}"/>`; });
    return `<svg viewBox="0 0 ${w} ${h}" role="img" aria-label="Spend per hour, last 24 hours">${g}</svg>`;
  }
  function gauge(pct, {w = 220, label = "", value = null, ticks = 36, warnAt = 101} = {}) {
    const cx = w / 2, cy = w / 2 + 4, r1 = w / 2 - 6, r2 = r1 - 14, p = Math.min(100, Math.max(0, pct)), on = Math.round(ticks * p / 100);
    let g = "";
    for (let i = 0; i <= ticks; i++) {
      const a = Math.PI - Math.PI * i / ticks, hot = i <= on && on;
      g += `<line x1="${cx + r1 * Math.cos(a)}" y1="${cy - r1 * Math.sin(a)}" x2="${cx + r2 * Math.cos(a)}" y2="${cy - r2 * Math.sin(a)}" stroke="${hot ? (pct >= warnAt ? "var(--bad)" : "var(--acc)") : "var(--stroke-hi)"}" stroke-width="3" stroke-linecap="round"/>`;
    }
    return `<svg viewBox="0 0 ${w} ${w / 2 + 20}" role="img" aria-label="${esc(label)} ${Math.round(pct)}%">${g}<text x="${cx}" y="${cy - 12}" text-anchor="middle" fill="var(--text)" font-size="${w / 6.5}" font-weight="300" letter-spacing="-1">${value ?? Math.round(pct) + "%"}</text><text x="${cx}" y="${cy + 8}" text-anchor="middle" fill="var(--text-2)" font-size="12">${esc(label)}</text></svg>`;
  }
  const meter = (pct, warn = 85) => pct == null ? `<span class="faint">—</span>` : `<span class="meter"><span class="track"><i style="width:${Math.min(100, pct)}%;${pct >= warn ? "background:var(--bad);box-shadow:0 0 8px var(--bad)" : ""}"></i></span><b>${Math.round(pct)}%</b></span>`;
  const share = pct => `<span class="share"><i style="width:${Math.max(.5, Math.min(100, pct)).toFixed(1)}%"></i></span>`;
  const blocks = list => `<div class="blocks" style="grid-template-columns:repeat(${Math.max(1, list.length)},1fr)">${list.map(s => `<span class="${s.up ? "" : "down"}" title="${esc(s.name)}: ${esc(s.state)}"></span>`).join("")}</div>`;
  const slots = (n, busy) => `<div class="blocks" style="grid-template-columns:repeat(${n || 8},1fr)">${Array.from({length: n || 8}, (_, i) => `<span class="${i < busy ? "busy" : "free"}"></span>`).join("")}</div>`;

  function needsList(m, n = 5) {
    if (!m) return skel(3);
    if (!m.needs.length) return `<div class="empty">Nothing needs you. Down services, offline machines, credit warnings and agent escalations show up here.</div>`;
    return `<div class="rows">${m.needs.slice(0, n).map(x => `<div class="row"><div><div class="t"><a href="${esc(U.safeUrl(x.href))}"${U.safeUrl(x.href).startsWith("http") ? ' target="_blank" rel="noopener"' : ""}>${esc(x.title)}</a></div><div class="s">${esc(x.detail)}</div></div><div class="r"><span class="tag ${x.level === "urgent" ? "bad" : ""}">${x.level === "urgent" ? "Needs you" : "FYI"}</span><span>${esc(x.source)}${x.when ? " · " + U.ago(x.when) : ""}</span></div></div>`).join("")}${m.needs.length > n ? `<div class="row"><div class="s">${m.needs.length - n} more</div></div>` : ""}</div>`;
  }
  function runRow(r) {
    const title = esc(r.title || `${r.repo}#${r.number}`);
    const time = r.ended || r.started;
    return `<div class="row"><div><div class="t"><a href="${esc(U.safeUrl(r.url))}" title="${title}" target="_blank" rel="noopener">${title}</a></div><div class="s">${time ? U.ago(time) + " · " : ""}${esc(r.repo)}#${esc(r.number)}${r.runner ? " · via " + esc(r.runner) : ""}</div></div><div class="r">${U.outcome(r.outcome)}${r.cost_usd == null ? "" : `<span>${money(r.cost_usd)}</span>`}</div></div>`;
  }
  const settingsLink = (section, label) => `<a class="settings-link" href="#/settings/${encodeURIComponent(section)}">${esc(label)}</a>`;
  const pills = items => `<div class="pills">${items.map(([label, val, bad]) => `<span class="pill"><i class="dot ${bad ? "bad" : ""}"></i>${label} <b>${val}</b></span>`).join("")}</div>`;
  const dayLabel = d => new Date(d + "T12:00").toLocaleDateString([], {weekday: "short"}).slice(0, 2);
  return {icon, masthead, head, card, skel, smooth, dotBars, glowLine, waveform, gauge, meter, share, blocks, slots, needsList, runRow, settingsLink, pills, dayLabel};
})();
