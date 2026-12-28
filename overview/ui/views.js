// Dashboard views and router. Each view reads ST (data) and renders with K (components).
"use strict";
const {S} = ST, {esc, money, bare, tok, int, ago, dur, span, hhmm, dshort} = U;
const V = {range: "24h", overviewRange: "7d", trendDay: null, logs: null, serviceFilter: "all", spendGroup: "model", codexLimits: "combined", sel: null};
const NEEDS = {overview: ["status", "agents", "network", "u24", "azure", "checkmk"], status: ["status", "checkmk", "network", "agents"], agents: ["agents"],
  spend: ["u24", "u7", "u30", "azure", "limits"], network: ["network", "checkmk", "status"], acl: ["acl"], settings: ["settings", "hosts"]};
const TITLE = {overview: "Overview", status: "Status", agents: "Agents", spend: "Spend", network: "Network", acl: "Tailscale ACL", settings: "Settings"};
const cur = () => { const v = (location.hash.match(/^#\/(\w+)/) || [])[1]; return v === "usage" ? "spend" : TITLE[v] ? v : "overview"; };
const H = K.head, C = K.card, I = K.icon;
const {settingsLink} = K;
const serviceKinds = {container: "Container", "system unit": "System service", "user unit": "User service", dns: "DNS", "cron job": "Scheduled job"};
const RANGE_KEY = {"24h": "u24", "7d": "u7", "30d": "u30"};
const rangeWords = r => r === "24h" ? "24 hours" : r === "7d" ? "7 days" : "30 days";
const sources = view => view === "overview" ? [...NEEDS.overview, RANGE_KEY[V.overviewRange]] : NEEDS[view];
const usd = new Intl.NumberFormat("en-US", {style: "currency", currency: "USD"});
const usdTick = new Intl.NumberFormat("en-US", {style: "currency", currency: "USD", maximumFractionDigits: 0});

function pageTop(title, line, right = "") {
  return `<div class="top"><div><h1>${esc(title)}</h1>${line ? `<p class="subtitle">${line}</p>` : ""}</div>${right}</div>`;
}
function periodControl(options, selected, label) {
  return `<div class="seg" role="group" aria-label="${label}">${options.map(r => `<button type="button" data-range="${r}" aria-pressed="${selected === r}">${rangeWords(r)}</button>`).join("")}</div>`;
}
function viewControl(key, options, selected, label) {
  return `<div class="seg view-control" role="group" aria-label="${label}">${options.map(([value, name]) => `<button type="button" data-control="${key}" data-value="${value}" aria-pressed="${selected === value}">${name}</button>`).join("")}</div>`;
}
function banner() {
  const map = {status: "the service checks", agents: "the agents dashboard", network: "the tailnet view", u24: "Aperture", u7: "Aperture", u30: "Aperture", checkmk: "Checkmk"};
  const bad = [...new Set(sources(cur()).filter(k => map[k] && S.err[k]).map(k => map[k]))];
  return bad.length ? `<div class="setup" style="margin-bottom:18px"><b style="color:var(--bad)">Couldn't reach ${esc(bad.join(", "))}.</b> Showing the last data I had.</div>` : "";
}
function azureSnapshotNote(error, checked) {
  if (!error) return "";
  const snapshot = checked ? ` Showing billing data fetched ${new Date(checked).toLocaleString()}.` : "";
  return `<p class="section-note">${esc(error + snapshot)}</p>`;
}
function foot() {
  const t = Math.max(0, ...Object.values(S.t));
  return `<div class="foot"><span>${t ? "Updated " + new Date(t).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false}) : "Loading…"}</span><span>${esc(S.who || "")}</span></div>`;
}

/* ---------------- Overview ---------------- */
function vOverview(m) {
  const a = S.agents?.configured === false ? null : S.agents, az = S.azure;
  const azure = az?.configured ? az : null;
  const credit = azure?.credit_start && azure.credit_usd > 0 ? Math.round(100 * azure.spent / azure.credit_usd) : null;
  const description = credit != null ? `<strong>${credit}%</strong> of the ${bare(azure.credit_usd)} grant used`
    : azure ? `Since ${dshort(azure.since)}` : S.err.azure ? "Azure billing is temporarily unavailable." : az ? `Azure costs are not connected. ${settingsLink("azure-costs", "Connect Azure costs in Settings")}.` : "Waiting for Cost Management.";
  const recent = a ? (a.finished.length ? `<div class="rows">${a.finished.slice(0, 4).map(K.runRow).join("")}</div>` : `<p class="empty">No completed runs yet.</p>`) : S.agents?.configured === false ? `<p class="empty">Agents dashboard is not connected. ${settingsLink("agents-dashboard", "Connect the agents dashboard in Settings")}.</p>` : K.skel(4);
  return `${banner()}${pageTop("Homelab overview", "")}
  ${overviewOperations(m)}
  <div class="overview-panels">
    <section class="card overview-card">
      ${H("coin", "Azure spend", `<a class="overview-link" href="#/spend">Spend details ${I("out")}</a>`)}
      <div class="overview-budget">
        <div class="overview-total"><strong>${azure ? usd.format(azure.spent) : "—"}</strong><p>${description}</p></div>
        ${serviceBreakdown(azure)}
      </div>
      ${azureSnapshotNote(S.err.azure || azure?.error, azure?.checked || azure?.stale_since)}
      <div class="overview-section-head"><h3>Daily AI spend</h3>${periodControl(["7d", "30d"], V.overviewRange, "AI spend trend range")}</div>
      ${spendTrend(azure, S[RANGE_KEY[V.overviewRange]], V.overviewRange)}
    </section>
    <section class="card overview-card recent-card">
      ${H("agents", "Agent activity", `<a class="overview-link" href="#/agents">All runs ${I("out")}</a>`)}
      ${agentActivity(a)}
      <div class="overview-section-head"><h3>Recent runs</h3>${U.safeUrl(S.agents?.public, "") ? `<a class="overview-link" href="${esc(U.safeUrl(S.agents.public).replace(/\/$/, ""))}/#/swarm" target="_blank" rel="noopener">Swarm chat ${I("out")}</a>` : ""}</div>
      ${recent}
    </section>
  </div>${foot()}`;
}

function overviewOperations(m) {
  const {status, agents, checkmk} = S;
  const host = status?.host;
  const serviceNode = ST.featuredHost("services", "overview");
  const dev = ST.featuredHost("agents");
  const reachability = dev && ST.nodeState(dev);
  const devProbe = Object.values(reachability?.probes || {})[0];
  const lastPoll = ago(agents?.loop?.last_poll);
  const polling = agents?.loop?.timer === "active";
  const agentLabel = S.err.agents || agents?.error ? "Dashboard unavailable" : agents?.configured === false ? "Agents dashboard not connected" : agents ? (polling ? "Loop active" : "Loop stopped") : "Waiting for agent status";
  const agentTone = S.err.agents || agents?.error || agents && agents.configured !== false && !polling ? "bad" : polling ? "ok" : "";
  const services = [...m.down, ...m.sv.filter(service => service.up)];
  const checkLabel = m.sv.length ? `${m.sv.length - m.down.length} of ${m.sv.length} passing` : "";
  const checkTime = ago(status?.checked);
  const checks = services.map(service => `<li><button type="button" class="overview-check${service.up ? "" : " check-down"}" data-idx="${esc(service.idx)}" aria-expanded="${V.logs?.idx === service.idx}">
    <span class="check-light" aria-hidden="true">${service.up ? "" : I("x")}</span><span class="check-name">${esc(service.name).replaceAll("_", "_<wbr>")}</span><span class="sr">: ${service.up ? "Passing" : "Failing"}. ${esc(service.state)}. View logs.</span>
  </button></li>`).join("");
  const ready = status || S.network || agents || S.azure || checkmk;
  const sourcesConnected = [status, agents, S.azure, checkmk, S.network?.tailscale, S.network?.proxmox]
    .some(source => source && source.configured !== false);
  return `<section class="card overview-ops" aria-labelledby="overview-ops-title">
    <div class="overview-ops-head">
      <div><h2 id="overview-ops-title">Lab operations</h2>${checkTime ? `<p>Service checks updated ${checkTime}</p>` : ""}</div>
      <nav aria-label="Lab operations"><a class="overview-link" href="#/network">Network map ${I("out")}</a><a class="overview-link" href="#/status">Full status ${I("out")}</a></nav>
    </div>
    <div class="overview-ops-body">
      <section class="overview-svc" aria-labelledby="overview-svc-title">
        <div class="overview-host-title"><div>${I("server")}<h3 id="overview-svc-title">${esc(serviceNode?.label || "Service host")}</h3></div><p>${esc(serviceNode?.role || "Service checks")}</p></div>
        <div class="overview-check-head">
          ${checkLabel ? `<strong class="${m.down.length ? "" : "check-count-ok"}">${checkLabel}</strong>` : ""}
          ${m.down.length ? `<strong class="check-count-bad">${m.down.length} failing</strong>` : ""}
          ${checks ? `<span class="overview-check-hint">Select a check for logs</span>` : ""}
        </div>
        ${checks ? `<ul class="overview-checks">${checks}</ul>` : status ? `<p class="empty">${status.configured === false ? `Service status board is not connected. ${settingsLink("service-status-board", "Connect the status board in Settings")}.` : "No service checks reported."}</p>` : S.err.status ? `<p class="empty">Service checks are unavailable.</p>` : K.skel(3)}
        ${serviceLogPanel(services.find(s => s.idx === V.logs?.idx))}
        ${hostMeters(serviceNode?.id, "overview-resource")}
        ${host?.uptime != null ? `<p class="overview-reachability">Uptime <strong>${hostUptime(host.uptime)}</strong></p>` : ""}
      </section>
      <div class="overview-ops-side">
        <section class="overview-dev" aria-labelledby="overview-dev-title">
          <div class="overview-host-title"><div>${I("server")}<h3 id="overview-dev-title">${esc(dev?.label || "Agent host")}</h3></div><p>${esc(dev?.role || "Agent runner")}</p></div>
          <div class="overview-dev-status"><span class="tag ${agentTone}">${agentLabel}</span>${lastPoll ? `<span>Last poll ${lastPoll}</span>` : ""}</div>
          ${agents && agents.configured !== false && !agents.error ? `<dl class="overview-queue"><div><dt>Running</dt><dd>${int(agents.running.length)}</dd></div><div><dt>Queued</dt><dd>${agents.queue_error ? "—" : int(agents.queued.length)}</dd></div><div><dt>Finished today</dt><dd>${int(agents.today?.runs)}</dd></div></dl>` : ""}
          ${devProbe ? `<p class="overview-reachability">LAN dashboard <strong class="${devProbe.ok ? "" : "check-count-bad"}">${devProbe.ok ? "reachable" : "unreachable"}</strong></p>` : reachability && reachability.state !== "na" ? `<p class="overview-reachability">Tailnet <strong>${nodeStateLabel[reachability.state]}</strong></p>` : ""}
          ${hostMeters(dev?.id, "overview-resource")}
        </section>
        <section id="attention" tabindex="-1" aria-labelledby="overview-attention-title">
          <div class="overview-attention-head"><h3 id="overview-attention-title">Needs attention</h3>${m.urgent ? `<span class="tag bad">${m.urgent} urgent</span>` : ""}</div>
          ${ready && !sourcesConnected && !m.needs.length ? `<p class="empty">${settingsLink("service-status-board", "Connect sources in Settings")} to see alerts here.</p>` : K.needsList(ready ? m : null, 4)}
        </section>
      </div>
    </div>
  </section>`;
}

function serviceBreakdown(azure) {
  if (S.azure?.configured === false) return "";
  const [first, second, ...other] = azure?.services || [];
  const groups = [first, second, other.length > 1 ? {service: "Other services", cost: other.reduce((sum, item) => sum + item.cost, 0)} : other[0]].filter(Boolean);
  const max = Math.max(1, ...groups.map(item => Math.abs(item.cost)));
  const empty = azure ? "No service charges in this period." : S.azure ? "Service costs will appear after Azure setup."
    : S.err.azure ? "Service costs are unavailable." : "Loading service costs…";
  return groups.length ? `<ul class="cost-groups" aria-label="Azure spend by service">${groups.map(({service, cost}) => `<li class="cost-group"><span>${esc(service)}</span><strong>${usd.format(cost)}</strong><div class="cost-track" aria-hidden="true"><i style="--fill:${100 * Math.abs(cost) / max}%"></i></div></li>`).join("")}</ul>` : `<p class="empty">${empty}</p>`;
}

function spendTrend(azure, usage, range) {
  const days = parseInt(range, 10);
  const billed = new Map((azure?.series || []).slice(-days).map(day => [day.date, day.ai]));
  const gateway = new Map((usage?.series || []).map(day => [day.label, day.cost]));
  const dates = [...new Set([...billed.keys(), ...gateway.keys()])].sort().slice(-days);
  if (!dates.length) {
    if (usage?.configured === false && !azure) {
      const azureLink = S.azure?.configured === false ? ` or ${settingsLink("azure-costs", "connect Azure costs")}` : "";
      return `<p class="empty">${settingsLink("aperture", "Connect Aperture in Settings")}${azureLink} to see daily AI spend.</p>`;
    }
    return azure || usage ? `<p class="empty">No daily AI spend reported.</p>` : K.skel(4);
  }
  const width = 300, height = 156, floor = 129, left = 42, right = width - 6, ceiling = 10;
  const high = Math.max(1, ...billed.values(), ...gateway.values());
  const low = Math.min(0, ...billed.values(), ...gateway.values());
  const step = 10 ** Math.floor(Math.log10((high - low) / 2));
  const top = Math.ceil(high / step) * step, bottom = Math.floor(low / step) * step;
  const cell = (right - left) / dates.length;
  const x = i => left + cell * (i + .5);
  const y = v => floor - (floor - ceiling) * (v - bottom) / (top - bottom);
  const points = series => dates.flatMap((day, i) => series.has(day) ? [[x(i), y(series.get(day))]] : []);
  const path = ps => `M${ps.join(" L")}`;
  const line = (ps, css) => ps.length > 1 ? `<path class="${css}" d="${path(ps)}"/>` : ps.map(([cx, cy]) => `<circle class="${css}" cx="${cx}" cy="${cy}" r="2"/>`).join("");
  const bp = points(billed), gp = points(gateway);
  const area = gp.length > 1 ? `<path d="${path(gp)} L${gp.at(-1)[0]},${y(0)} L${gp[0][0]},${y(0)} Z" fill="url(#trend-fill)"/>` : "";
  const total = series => series.size ? usd.format(dates.reduce((sum, date) => sum + (series.get(date) ?? 0), 0)) : "—";
  const daily = (series, date) => series.has(date) ? usd.format(series.get(date)) : "unavailable";
  const ticks = [...new Set([top, Math.round((top + bottom) / 2), bottom])];
  const labels = dates.length < 3 ? dates.map((_, i) => i) : [0, Math.floor(dates.length / 2), dates.length - 1];
  return `<div class="legend trend-legend"><span><i class="legend-gateway"></i>Gateway est. <b>${total(gateway)}</b></span><span><i class="legend-billed"></i>Azure billed <b>${total(billed)}</b></span></div>
    <div class="trend-chart" role="group" tabindex="0" aria-label="Inspect daily AI spend. Use left and right arrows to browse dates."><svg viewBox="0 0 ${width} ${height}" role="img" aria-label="Daily AI spend, last ${rangeWords(range)}; gateway estimate ${total(gateway)}, Azure billed ${total(billed)}">
      <defs><linearGradient id="trend-fill" x2="0" y2="1"><stop stop-color="var(--lime)" stop-opacity=".24"/><stop offset="1" stop-color="var(--lime)" stop-opacity="0"/></linearGradient></defs>
      ${ticks.map(v => `<path class="trend-grid" d="M${left} ${y(v)}H${right}"/><text x="${left - 6}" y="${y(v) + 3}" text-anchor="end">${usdTick.format(v)}</text>`).join("")}
      <g class="trend-series" data-series="${range}:${bp.length > 0}:${gp.length > 0}">${area}${line(bp, "trend-billed")}${line(gp, "trend-gateway")}</g>
      <g class="trend-cursor" aria-hidden="true"><line y1="${ceiling}" y2="${floor}"/></g>
      ${dates.map((date, i) => `<rect class="trend-hit" x="${left + cell * i}" y="${ceiling}" width="${cell}" height="${floor - ceiling}" fill="transparent" data-day="${esc(date)}" data-x="${x(i)}" data-label="${esc(dshort(date))}" data-gateway="${esc(daily(gateway, date))}" data-billed="${esc(daily(billed, date))}"/>`).join("")}
      ${labels.map(i => `<text x="${i === 0 ? left : i === dates.length - 1 ? right : x(i)}" y="${height - 5}" text-anchor="${i === 0 ? "start" : i === dates.length - 1 ? "end" : "middle"}">${dshort(dates[i])}</text>`).join("")}
    </svg><div class="trend-readout" role="status">Hover or tap a day for costs</div></div>`;
}

function showTrendDay(hit) {
  const chart = hit.closest(".trend-chart"), {day, x, label, gateway, billed} = hit.dataset;
  V.trendDay = day;
  chart.querySelector(".trend-cursor").style.transform = `translateX(${x}px)`;
  chart.classList.add("has-day");
  const readout = chart.querySelector(".trend-readout");
  const detail = `${label} · Gateway ${gateway} · Azure ${billed}`;
  if (readout.textContent !== detail) readout.textContent = detail;
}

function agentActivity(agents) {
  if (S.agents?.configured === false) return "";
  if (!agents) return K.skel(4);
  const today = new Date();
  const days = Array.from({length: 7}, (_, i) => new Date(today.getFullYear(), today.getMonth(), today.getDate() - 6 + i));
  const weekday = new Intl.DateTimeFormat("en-US", {weekday: "short"});
  const dateLabel = new Intl.DateTimeFormat("en-US", {weekday: "long", month: "short", day: "numeric"});
  const dateIndex = new Map(days.map((day, i) => [day.toDateString(), i]));
  const hours = ["12 am", "4 am", "8 am", "12 pm", "4 pm", "8 pm"];
  const counts = hours.map(() => days.map(() => 0));
  for (const run of [...agents.finished, ...agents.running]) {
    if (!run.started) continue;
    const time = new Date(run.started);
    const day = dateIndex.get(time.toDateString());
    if (day != null && time <= today) counts[Math.floor(time.getHours() / 4)][day]++;
  }
  const peak = Math.max(1, ...counts.flat());
  return `<p class="activity-note">Recorded starts · last 7 calendar days</p>
    <table class="heatmap" aria-label="Recent agent starts, in four-hour blocks of local time"><thead><tr><td></td>${days.map(day => `<th scope="col" title="${dateLabel.format(day)}">${weekday.format(day)}</th>`).join("")}</tr></thead>
    <tbody>${counts.map((row, hour) => `<tr><th scope="row">${hours[hour]}</th>${row.map((count, day) => `<td data-heat="${Math.ceil(4 * count / peak)}" title="${dateLabel.format(days[day])}, ${hours[hour]}: ${count} starts"><span class="sr">${count}</span></td>`).join("")}</tr>`).join("")}</tbody></table>
    <div class="heat-legend" aria-hidden="true">Less ${[0, 1, 2, 3, 4].map(level => `<i data-heat="${level}"></i>`).join("")} More</div>`;
}

/* ---------------- Status ---------------- */
function hostUptime(seconds) {
  return seconds >= 86400 ? `${Math.floor(seconds / 86400)}d ${Math.floor(seconds / 3600) % 24}h` : dur(seconds);
}
function hostMeters(id, layout = "ops-meters", customMetrics = null, warn = 85) {
  const node = ST.nodes().find(item => item.id === id) || {id};
  const host = ST.cmkFor(node), pve = ST.pveFor(node);
  if (S.checkmk?.configured === false && S.network?.proxmox?.configured === false) {
    return `<p class="host-metrics-note">${settingsLink("proxmox", "Connect Proxmox in Settings")} or ${settingsLink("checkmk", "connect Checkmk")} for host metrics.</p>`;
  }
  const root = host?.disk?.find(disk => disk.mount === "/");
  const metrics = customMetrics || [["CPU utilization", host?.cpu ?? pve?.cpu_pct], ["Memory", host?.mem ?? pve?.mem_pct], ["Root disk", root?.pct]];
  const note = host || pve ? "" : S.err.checkmk ? "Checkmk is unavailable."
    : !S.checkmk ? "Waiting for Checkmk…"
    : !S.checkmk.configured && !pve ? (S.network?.proxmox?.configured ? "No Proxmox metrics for this host." : "Connect Checkmk or Proxmox to show metrics.")
    : !host && !pve ? "No metrics reported for this host." : "";
  return `<div class="${layout}" role="group" aria-label="Host metrics">
    ${metrics.map(([label, value]) => `<div class="ops-meter"><span>${label}</span>${K.meter(value, warn)}</div>`).join("")}
    ${note ? `<p class="host-metrics-note">${note}</p>` : ""}
  </div>`;
}
function proxmoxMeters() {
  const resources = S.network?.proxmox?.resources || [];
  const known = ST.nodes();
  if (!resources.length) {
    // Without a Proxmox connection, Checkmk can still cover the guests listed under a Proxmox node.
    const guests = known.filter(node => known.some(parent => parent.id === node.parent && parent.guest === "node"))
      .map(node => ({node, cmk: ST.cmkFor(node)})).filter(guest => guest.cmk);
    return guests.length ? C(H("gauge", "Guest resources", "From Checkmk") + `<div class="guest-row-list">${guests.map(({node, cmk}) => `<div class="guest-row"><strong>${esc(node.label)}</strong>
      <div class="guest-row-meters"><div class="ops-meter"><span>CPU</span>${K.meter(cmk.cpu)}</div><div class="ops-meter"><span>Memory</span>${K.meter(cmk.mem)}</div></div></div>`).join("")}</div>`) : "";
  }
  return C(H("gauge", "Proxmox resources") + `<div class="guest-row-list">${resources.map(resource => {
    const node = known.find(item => ST.matchesResource(item, resource)) || {label: resource.name || resource.node};
    const cmk = ST.cmkFor(node);
    return `<div class="guest-row"><div><strong>${esc(node.label || resource.vmid)}</strong><small class="muted"> ${esc(resource.status)}</small></div>
      <div class="guest-row-meters"><div class="ops-meter"><span>CPU</span>${K.meter(cmk?.cpu ?? resource.cpu_pct)}</div>
      <div class="ops-meter"><span>Memory</span>${K.meter(cmk?.mem ?? resource.mem_pct)}</div></div></div>`;
  }).join("")}</div>`);
}
function serviceLogPanel(service) {
  if (!service) return "";
  const state = service.state || (service.up ? "Up" : "Down");
  return `<div class="logs" id="service-log" tabindex="-1"><header><span class="strong">${esc(service.name)}</span><span class="tag ${service.up ? "ok" : "bad"}">${esc(state)}</span><span class="faint">Last 80 lines</span><button class="btn" data-close>${I("x")}Close</button></header><pre>${esc((V.logs.text ?? "Reading logs…").replace(/\x1b\[[0-9;]*[A-Za-z]/g, ""))}</pre></div>`;
}
function vStatus(m) {
  const d = S.status?.configured === false ? null : S.status, h = d?.host;
  const a = S.agents?.configured === false ? null : S.agents;
  const svcHost = ST.featuredHost("services", "status");
  const devHost = ST.featuredHost("agents");
  const devState = devHost && ST.nodeState(devHost);
  const devProbe = Object.values(devState?.probes || {})[0];
  const serviceCount = m.sv.length ? `${m.sv.length - m.down.length}/${m.sv.length} checks passing` : d ? "No service checks reported"
    : S.status?.configured === false ? `Service status board not connected. ${settingsLink("service-status-board", "Connect the status board in Settings")}.`
    : S.err.status ? "Service checks are unavailable." : "Waiting for service checks";
  const polling = a?.loop?.timer === "active";
  const devSummary = S.err.agents || a?.error ? "Agent dashboard unavailable" : a ? (polling ? "Agent loop active" : "Agent loop stopped") : S.agents?.configured === false ? `Agents dashboard not connected. ${settingsLink("agents-dashboard", "Connect the agents dashboard in Settings")}.` : "Waiting for agent status";
  const hostBadge = node => {
    const state = node ? ST.nodeState(node).state : "na";
    return `<span class="tag ${state === "on" ? "ok" : state === "off" ? "bad" : ""}">${nodeStateLabel[state]}</span>`;
  };
  const hostLink = id => id ? `<a class="ops-host-link" href="#/network/${encodeURIComponent(id)}">On the network map ${I("out")}</a>` : "";
  const filter = viewControl("serviceFilter", [["all", `All${d ? ` (${m.sv.length})` : ""}`], ["down", `Failing${d ? ` (${m.down.length})` : ""}`]], V.serviceFilter, "Filter service checks");
  const sel = m.sv.find(s => s.idx === V.logs?.idx);
  const listed = V.serviceFilter === "down" ? m.down : [...m.down, ...m.sv.filter(s => s.up)];
  const logPanel = serviceLogPanel(sel);
  const serviceRows = listed.map(s => `<button class="svc${s.up ? "" : " down"}" data-idx="${esc(s.idx)}" aria-expanded="${sel?.idx === s.idx}"><span class="no">${esc(s.dot)}</span><span><span class="t">${esc(s.name).replace(/_/g, "_<wbr>")}</span><span class="s">${esc(serviceKinds[s.kind] || s.kind)}${s.detail ? " · " + esc(s.detail) : ""}</span></span><span class="r"><span class="tag ${s.up ? "ok" : "bad"}">${esc(s.state)}</span>${s.since || s.restarts ? `<span>${s.since ? (s.up ? "up " : "down ") + span(s.since) : ""}${s.restarts > 0 ? ` · ${s.restarts} restarts` : ""}</span>` : ""}</span></button>${sel?.idx === s.idx ? logPanel : ""}`).join("");
  const boardColumns = Math.max(1, Math.min(6, Number(d?.cols) || 1));
  return `${banner()}${pageTop("Status", "Host reachability, service health, and the agent queue.")}
  <div class="ops-hosts">
    <section class="card ops-host">
      ${H("server", svcHost?.label || "Service host", hostBadge(svcHost))}
      <div class="ops-host-role">${esc(svcHost?.role || "Service checks")}</div>
      <div class="ops-signal ${m.down.length ? "signal-bad" : ""}">${serviceCount}</div>
      ${d ? K.blocks(m.sv) : ""}
      ${hostMeters(svcHost?.id)}
      ${h?.uptime != null ? `<div class="ops-host-facts"><span>Uptime <b>${hostUptime(h.uptime)}</b></span></div>` : ""}
      ${hostLink(svcHost?.id || "")}
    </section>
    <section class="card ops-host">
      ${H("server", devHost?.label || "Agent host", hostBadge(devHost))}
      <div class="ops-host-role">${esc(devHost?.role || "Agents and development")}</div>
      <div class="ops-signal ${S.err.agents || a?.error || a && !polling ? "signal-bad" : ""}">${devSummary}</div>
      ${a ? `<div class="ops-queue"><div><b>${int(a.running.length)}</b> running</div><div><b>${a.queue_error ? "—" : int(a.queued.length)}</b> queued</div><div><b>${int(a.today?.runs)}</b> finished today</div></div>` : ""}
      ${hostMeters(devHost?.id)}
      <div class="ops-host-facts">${a?.loop?.last_poll ? `<span>Last poll <b>${ago(a.loop.last_poll)}</b></span>` : ""}${devState?.peer?.ip ? `<span>Tailnet <b>${esc(devState.peer.ip)}</b></span>` : ""}${devProbe ? `<span>LAN dashboard <b>${devProbe.ok ? "reachable" : "unreachable"}</b></span>` : ""}</div>
      <div class="ops-host-facts">${hostLink(devHost?.id || "")}<a class="ops-host-link" href="#/agents">Agent activity ${I("out")}</a></div>
    </section>
  </div>
  <div class="ops-status-body">
    ${C(H("pulse", "Service checks and logs", d ? `Updated ${ago(d.checked || d.now)}` : "") + (d ? filter + (serviceRows || `<p class="empty">${V.serviceFilter === "down" ? "No checks are failing." : "No service checks reported."}</p>`) + (sel && !listed.includes(sel) ? logPanel : "") : `<p class="empty">${serviceCount}</p>`), "ops-services")}
    <div class="stack">
      ${C(H("spark", "Service status board", d ? `${boardColumns} per row` : "") + (d ? `<div class="matrix" style="grid-template-columns:repeat(${boardColumns},42px)">${m.sv.map(s => `<button class="led${s.up ? "" : " down"}" data-idx="${esc(s.idx)}" aria-pressed="${sel?.idx === s.idx}" title="${esc(s.name)}: ${esc(s.state)}"><b>${esc(s.dot)}</b><i></i><span class="sr">${esc(s.name)} ${s.up ? "up" : "down"}</span></button>`).join("")}</div><p class="lbl">Checks in their configured order. Select a light to see the log.</p>` : `<p class="empty">${serviceCount}</p>`))}
      ${proxmoxMeters()}
      ${S.checkmk && !S.checkmk.configured ? `<details class="card" data-disclosure="checkmk"><summary>Checkmk setup</summary><div class="mt">${cmkCard()}</div></details>` : ""}
    </div>
  </div>
  ${S.checkmk?.configured ? `<div class="mt">${cmkCard()}</div>` : ""}${foot()}`;
}
function cmkCard() {
  const c = S.checkmk;
  if (!c) return C(H("gauge", "Hosts, from Checkmk") + K.skel(3));
  if (!c.configured) return `<p class="empty">${settingsLink("checkmk", "Connect Checkmk in Settings")} to see host CPU, memory, disk and network metrics.</p>`;
  const st = w => w === 3 ? `<span class="tag">Unknown</span>` : w >= 2 ? `<span class="tag bad">Critical</span>` : w === 1 ? `<span class="tag warn">Warning</span>` : `<span class="tag ok">OK</span>`;
  const bps = b => b == null ? "—" : b >= 1e6 ? (b / 1e6).toFixed(1) + " MB/s" : (b / 1e3).toFixed(0) + " kB/s";
  return C(H("gauge", "Hosts, from Checkmk", `${c.hosts.length} hosts · checked ${ago(c.checked)}`) + `<div class="scroller"><table class="tbl"><thead><tr><th>Host</th><th>State</th><th style="min-width:120px">CPU</th><th style="min-width:120px">Memory</th><th class="hide-s" style="min-width:130px">Fullest disk</th><th class="n hide-s">Net in / out</th></tr></thead><tbody>
    ${c.hosts.map(h => `<tr><td class="k"><span class="strong">${esc(h.host)}</span><small>${h.services} checks${h.problems.length ? " · " + h.problems.map(p => esc(p.service)).slice(0, 3).join(", ") : ""}</small></td><td>${st(h.worst)}</td><td>${K.meter(h.cpu)}</td><td>${K.meter(h.mem)}</td><td class="hide-s">${h.disk[0] ? K.meter(h.disk[0].pct) + `<small class="faint mono">${esc(h.disk[0].mount)}</small>` : "—"}</td><td class="n hide-s">${h.net ? `${bps(h.net.in)} / ${bps(h.net.out)}` : "—"}</td></tr>`).join("")}</tbody></table></div>`);
}

/* ---------------- Agents ---------------- */
function vAgents() {
  const a = S.agents;
  if (a?.configured === false) return pageTop("Agents", "") + C(H("agents", "Agents dashboard") +
    `<p class="empty">Agents dashboard is not connected. ${settingsLink("agents-dashboard", "Connect the agents dashboard in Settings")} to see active and recent runs.</p>`);
  const agentBase = U.safeUrl(a?.public || a?.source, "").replace(/\/$/, "");
  const links = agentBase ? [["Steer an agent", "#/agents"], ["Swarm chat", "#/swarm"], ["Repos", "#/repos"], ["Skills", "#/skills"], ["Webhooks", "#/hooks"], ["Models", "#/models"]].map(([t, h]) => `<a class="btn" href="${esc(agentBase)}/${h}" target="_blank" rel="noopener">${esc(t)}${I("out")}</a>`).join("") : "";
  const line = !a ? "Reading the agents dashboard…" : `${a.loop?.timer === "active" ? "The loop is polling" : "<em>The loop is stopped</em>"}, ${a.running.length} of ${esc(a.config?.max_parallel ?? "?")} slots busy.`;
  const att = (a?.attention || []).map(x => ({level: x.level === "urgent" ? "urgent" : "fyi", title: x.title, detail: x.detail || "", source: x.repo || "Agents", when: x.at, href: x.url || agentBase}));
  const urg = att.filter(x => x.level === "urgent").length, now = Date.now(), c = a?.cost || {};
  return `${banner()}${pageTop("Agents", line, `<div class="btns">${links}</div>`)}
  <div class="grid">
    <div class="stack">
      ${C(H("agents", "Running now", a ? `${a.running.length}/${esc(a.config?.max_parallel)} slots · <span class="mono">${esc(a.config?.model || "")}</span>` : "") + (a ? K.slots(a.config?.max_parallel, a.running.length) + (a.running.length ? `<div class="rows" style="margin-top:12px">${a.running.map(r => `<div class="row"><div><div class="t"><a href="${esc(U.safeUrl(r.url))}" target="_blank" rel="noopener">${esc(r.title || "")}</a></div><div class="s">${esc(r.repo || "")}${r.number ? "#" + esc(r.number) : ""} · ${esc((r.reason || "").replace(/_/g, " "))}</div></div><div class="r">${r.waiting ? `<span class="tag bad">Waiting on you</span>` : `<span class="tag acc">Working</span>`}<span>${dur(r.started ? (now - new Date(r.started)) / 1000 : null)}</span></div></div>`).join("")}</div>` : `<div class="lbl" style="margin-top:12px">Nothing running. New mentions and review requests start within a minute of the next poll${a.loop?.next_poll ? ` (${hhmm(a.loop.next_poll)})` : ""}.</div>`) : K.skel(3)))}
      ${C(H("list", "Run log", a ? `last ${Math.min(25, a.finished.length)} runs · ≈cost matched from Aperture` : "") + (a ? `<div class="scroller"><table class="tbl"><thead><tr><th>No.</th><th>Item</th><th>Outcome</th><th class="n hide-s">Took</th><th class="n">Cost</th></tr></thead><tbody>${a.finished.slice(0, 25).map(r => { const took = r.started && r.ended ? (new Date(r.ended) - new Date(r.started)) / 1000 : null; return `<tr><td class="faint">${esc(r.seq ?? "")}</td><td class="k"><a class="strong" href="${esc(U.safeUrl(r.url))}" target="_blank" rel="noopener">${esc(r.title || r.repo + "#" + r.number)}</a><small>${hhmm(r.ended || r.started)} · ${esc(r.repo)}#${esc(r.number)} · ${esc((r.reason || "").replace(/_/g, " "))}${r.runner ? " · via " + esc(r.runner) : ""}</small></td><td>${U.outcome(r.outcome)}${r.result_url ? `<small class="faint" style="display:block;margin-top:4px"><a href="${esc(U.safeUrl(r.result_url))}" target="_blank" rel="noopener">${esc(r.result_url.replace("https://github.com/", ""))}</a></small>` : ""}</td><td class="n hide-s muted">${dur(took)}</td><td class="n">${r.cost_usd == null ? `<span class="faint">—</span>` : money(r.cost_usd)}</td></tr>`; }).join("")}</tbody></table></div>` : K.skel(8)))}
    </div>
    <div class="stack">
      ${C(H("flag", "Needs you", urg ? `<span class="tag bad">${urg} open</span>` : "", att.length ? "bad" : "ok") + (a ? K.needsList({needs: att}, 6) : K.skel(3)), urg ? "hot" : "")}
      ${C(H("coin", "Agent spend", "matched from Aperture") + (a ? `<div class="big">${bare(c.d7_usd)}<small>est., 7 days</small></div><div class="lbl">${c.runs_priced ?? 0} runs priced, ${c.runs_unpriced ?? 0} without a match · today ${money(c.today_usd)}</div>` : K.skel(2)))}
      ${C(H("list", "Up next", a ? `${a.queued.length} queued` : "") + (a ? (a.queued.length ? `<div class="rows">${a.queued.map(q => `<div class="row"><div><div class="t"><a href="${esc(U.safeUrl(q.url))}" target="_blank" rel="noopener">${esc(q.title || "")}</a></div><div class="s">${esc(q.repo || "")}</div></div><div class="r">${esc((q.reason || "").replace(/_/g, " "))}</div></div>`).join("")}</div>` : `<div class="empty">The queue is empty.</div>`) : K.skel(2)))}
      ${C(H("agents", "Repos") + (a ? `<div class="rows">${a.repos.map(r => `<div class="row"><div><div class="t"><a href="https://github.com/${esc(r.repo)}" target="_blank" rel="noopener">${esc(r.repo)}</a></div><div class="s">${r.write ? "can push" : "comments only"} · ${r.auto_post ? "posts" : "drafts"}</div></div><div class="r"><span>${r.finished_24h ?? 0} done in 24h</span><span>${r.running ?? 0} running · ${r.queued ?? 0} queued</span></div></div>`).join("")}</div>` : K.skel(2)))}
    </div>
  </div>${foot()}`;
}

/* ---------------- Spend ---------------- */
function vSpend() {
  const az = S.azure;
  return `${banner()}${pageTop("Spend", "")}
    <section class="spend-section" aria-labelledby="spend-money">
      <h2 id="spend-money" class="spend-section-title">Money</h2>
      ${azureCredit(az)}${apertureUsage()}${moneyDetails(az)}
    </section>
    <section class="spend-section" aria-labelledby="spend-subscriptions">
      <h2 id="spend-subscriptions" class="spend-section-title">Subscriptions</h2>
      ${LIMITS.view(S.limits, S.err.limits, V.codexLimits)}
    </section>${foot()}`;
}
function costDrivers(az) {
  if (!az?.configured) return `<p class="empty">${S.err.azure ? "Azure service costs are unavailable." : az ? `Azure costs are not connected. ${settingsLink("azure-costs", "Connect Azure costs in Settings")}.` : "Waiting for Azure service costs…"}</p>`;
  if (az.services.length <= 4) return azureDrivers(az);
  const ranked = [...az.services].sort((a, b) => b.cost - a.cost);
  return azureDrivers({...az, services: ranked.slice(0, 4)}) +
    `<details class="ops-disclosure" data-disclosure="azure-services"><summary>View ${ranked.length - 4} more services</summary>
      ${azureDrivers({...az, services: ranked.slice(4)}, 5)}</details>`;
}

function moneyDetails(az) {
  const period = az?.credit_start ? "Grant to date" : az?.since ? `Since ${dshort(az.since)}` : "";
  return `<div class="spend-drivers">
    <section class="card">${H("cloud", "Where Azure spend went", period)}${costDrivers(az)}</section>
    <section class="card spend-ai">${H("coin", "AI costs over the last 30 days")}
      <p class="section-note">Azure billed and Aperture estimated costs overlap. Azure charges can take a day or two to appear.</p>
      ${spendTrend(az?.configured ? az : null, S.u30, "30d")}
      ${azureSnapshotNote(az?.ai_meters_error && `Billed AI meter refresh failed. ${az.ai_meters_error}`, az?.ai_meters_checked)}
      ${az?.ai_meters?.length ? `<details class="ops-disclosure" data-disclosure="meters"><summary>View top billed AI meters</summary><table class="tbl meter-table"><thead><tr><th>Azure meter</th><th class="n">Billed</th></tr></thead><tbody>
        ${az.ai_meters.map(item => `<tr><td class="k">${esc(item.meter || item.service)}</td><td class="n">${usd.format(item.cost)}</td></tr>`).join("")}
      </tbody></table></details>` : ""}
    </section></div>`;
}

function apertureUsage() {
  const r = V.range, key = RANGE_KEY[r], u = S[key];
  const seg = periodControl(["24h", "7d", "30d"], r, "Aperture usage range");
  const header = `<div class="spend-toolbar">${H("agents", "Aperture usage")}${seg}</div>`;
  const failed = S.err[key] || u?.error;
  if (!u) return `<section class="card spend-gateway">${header}${failed ? `<p class="empty">Aperture usage is unavailable.</p>` : K.skel(2)}</section>`;
  if (u.configured === false) return `<section class="card spend-gateway">${header}<p class="empty">Aperture is not connected. ${settingsLink("aperture", "Connect Aperture in Settings")}.</p></section>`;
  const total = u.totals.total_estimated_cost_dollars;
  const updated = u.checked ? `${failed ? "Last update" : "Updated"} <time datetime="${esc(u.checked)}">${hhmm(u.checked)}</time>` : "";
  const group = viewControl("spendGroup", [["model", "Models"], ["user", "People & nodes"], ["client", "Clients"], ["session", "Sessions"]], V.spendGroup, "Break down Aperture usage by");
  return `<section class="card spend-gateway">${header}
    <div class="gateway-summary"><strong>${total == null ? "—" : usd.format(total)}</strong><span>Estimated spend</span><span>${int(u.totals.total_requests)} requests</span></div>
    ${updated ? `<p class="section-note">${updated}</p>` : ""}
    <details class="ops-disclosure" data-disclosure="gateway"><summary>Explore usage breakdown</summary>
      ${group}
      <div class="scroller">${gatewayBreakdown(u, total)}</div>
      <details class="ops-disclosure" data-disclosure="tokens"><summary>Usage timeline and token counts</summary>
        <div class="viz gateway-timeline">${r === "24h" ? K.waveform(u.series.map(b => b.cost), {w: 520, h: 92}) : K.dotBars(u.series.map(b => b.cost), u.series.map((b, i) => r === "7d" ? K.dayLabel(b.label) : i % 6 === 0 ? dshort(b.label) : ""), {w: 520, h: 92, tipKey: "range"})}</div>
        <dl class="spend-facts">${[["Input", tok(u.totals.total_input_tokens)], ["Cached", tok(u.totals.total_cached_tokens)], ["Output", tok(u.totals.total_output_tokens)], ["Reasoning", tok(u.totals.total_reasoning_tokens)]].map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("")}</dl>
      </details>
    </details>
  </section>`;
}
function whoName(login) { for (const k of ["u7", "u30", "u24"]) { const x = (S[k]?.users || []).find(e => e.login_name === login && e.display_name); if (x) return x.display_name.split(" ")[0]; } return login; }
function client(ua) { ua = ua || ""; return /^opencode/.test(ua) ? "OpenCode" : /^pi\//.test(ua) ? "Pi" : /codex/i.test(ua) ? "Codex" : /Aperture-Chat/.test(ua) ? "Aperture chat" : /Mozilla/.test(ua) ? "browser" : ua.split(/[ /]/)[0] || "unknown"; }
function shareTable(list, total, label, sub) {
  if (!list.length) return `<p class="empty">No usage in this range.</p>`;
  const cost = e => e.total_estimated_cost_dollars;
  return `<table class="tbl"><thead><tr><th>Name</th><th class="n">Est. spend</th><th class="n hide-s">Requests</th></tr></thead><tbody>${[...list].sort((a, b) => (cost(b) ?? -Infinity) - (cost(a) ?? -Infinity)).map(e => `<tr><td class="k">${label(e)}${sub ? `<small>${sub(e)}</small>` : ""}${total > 0 && cost(e) > 0 ? K.share(100 * cost(e) / total) : ""}</td><td class="n strong">${cost(e) == null ? "—" : usd.format(cost(e))}</td><td class="n hide-s muted">${int(e.total_requests)}</td></tr>`).join("")}</tbody></table>`;
}
function gatewayBreakdown(u, total) {
  if (V.spendGroup === "model") return shareTable(u.models, total, e => esc(e.key));
  if (V.spendGroup === "user") return shareTable(u.users, total, e => esc(e.display_name || e.login_name), e => esc(e.kind === "tagged" ? "Tagged node" : e.login_name));
  if (V.spendGroup === "client") return shareTable(u.clients, total, e => esc(e.key));
  if (!u.sessions?.length) return `<p class="empty">No sessions in this range.</p>`;
  return `<table class="tbl"><thead><tr><th>Costliest sessions</th><th class="hide-s">Last active</th><th class="n">Est. spend</th><th class="n hide-s">Requests</th><th class="n hide-s">Tokens</th></tr></thead><tbody>${u.sessions.map(s => `<tr><td class="k">${esc((s.models || []).join(", "))}<small>${esc(whoName(s.login_name))} · ${esc(client(s.user_agent))} · <span class="mono">${esc(s.session_id)}</span></small></td><td class="hide-s muted">${ago(s.latest_timestamp)}</td><td class="n strong">${s.total_estimated_cost_dollars == null ? "—" : usd.format(s.total_estimated_cost_dollars)}</td><td class="n hide-s">${int(s.request_count)}</td><td class="n hide-s">${tok((s.total_input_tokens || 0) + (s.total_cached_tokens || 0) + (s.total_output_tokens || 0))}</td></tr>`).join("")}</tbody></table>`;
}
function azureCredit(az) {
  if (!az?.configured && S.err.azure) return C(H("cloud", "Azure credit", "Temporarily unavailable") + azureSnapshotNote(S.err.azure));
  if (!az) return C(H("cloud", "Azure credit") + K.skel(3));
  if (!az.configured) return C(H("cloud", "Azure credit", "Needs setup") + `<p class="empty">Azure costs are not connected. ${settingsLink("azure-costs", "Connect Azure costs in Settings")} to see billed costs and grant usage.</p>`);
  const hasGrant = az.credit_start && az.credit_usd > 0;
  const yearDate = date => new Date(`${date}T12:00`).toLocaleDateString("en-US", {month: "short", day: "numeric", year: "numeric"});
  const f = az.forecast, over = f?.over_by > 0, spent = az.spent, remaining = Math.max(0, az.credit_usd - spent);
  const used = hasGrant ? Math.round(100 * spent / az.credit_usd) : 0;
  const busy = f?.busy, expired = f?.days_left === 0;
  const label = expired ? "Credit expired" : remaining <= 0 ? "Credit used up" : over && f.runout_date ? `Runs out around ${dshort(f.runout_date)}` : over ? "Projected to exceed credit" : "On pace to stay within credit";
  const notice = f ? `<div class="spend-forecast ${over || remaining === 0 ? "forecast-over" : ""}"><span>At the current pace</span><strong>${label}</strong><p>${usd.format(f.projected_total)} projected by ${dshort(az.credit_renews)}${over ? `, ${usd.format(f.over_by)} over the grant` : ""}. Based on the last 7 days of settled charges.</p>${busy && !expired && remaining > 0 ? `<p>At the 30-day average of ${usd.format(az.rate_per_day_30d)}/day, ${busy.runout_date ? `it would run out around ${dshort(busy.runout_date)}` : "it would still last"}.</p>` : ""}</div>` : "";
  const facts = [["Billed so far", usd.format(spent)], ["This month", usd.format(az.month_to_date)], ["7-day average", `${usd.format(az.rate_per_day)}/day`]];
  return `<section class="card spend-credit">
    ${H("cloud", hasGrant ? "Azure credit" : "Azure costs", hasGrant ? `${yearDate(az.credit_start)} – ${yearDate(az.credit_renews)}` : "")}
    ${azureSnapshotNote(S.err.azure || az.error, az.checked || az.stale_since)}
    <div class="credit-summary"><div><div class="credit-value">${usd.format(hasGrant ? remaining : spent)}</div><div class="credit-caption">${hasGrant ? `estimated remaining of ${usd.format(az.credit_usd)}` : "billed since " + dshort(az.since)}</div>
    ${hasGrant ? `<div class="credit-track" role="meter" aria-label="Azure grant used" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.max(0, Math.min(100, used))}" aria-valuetext="${used}% used"><i style="--fill:${Math.max(0, Math.min(100, used))}%"></i></div><span class="muted">${used}% of credit used</span>` : ""}</div>${notice}</div>
    <dl class="spend-facts">${facts.map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("")}</dl>
    ${az.series.length ? `<details class="ops-disclosure" data-disclosure="forecast"><summary>View cumulative spend${f ? " and forecast" : ""}</summary>${trajectory(az)}</details>` : ""}
  </section>`;
}
function azureDrivers(az, start = 1) {
  if (!az.services.length) return `<p class="empty">No Azure service charges in this period.</p>`;
  return `<ol class="azure-drivers" start="${start}">${[...az.services].sort((a, b) => b.cost - a.cost).map(x => {
    const share = az.spent > 0 ? 100 * x.cost / az.spent : 0;
    return `<li><div><span>${esc(x.service)}</span><strong>${usd.format(x.cost)}</strong></div>${share > 0 ? `<div>${K.share(share)}<small>${share < 1 ? "<1" : Math.round(share)}%</small></div>` : ""}</li>`;
  }).join("")}</ol>`;
}
function trajectory(az) {
  const narrow = innerWidth < 760, W = narrow ? 340 : 760, Ht = narrow ? 240 : 280, fs = narrow ? 11 : 10.5, pl = 46, pr = 14, pt = 24, pb = 28;
  const t0 = new Date((az.credit_start || az.since) + "T00:00"), t1 = new Date((az.credit_renews || az.series[az.series.length - 1].date) + "T00:00");
  const x = d => pl + (W - pl - pr) * ((new Date(d + "T00:00") - t0) / Math.max(1, t1 - t0));
  let cum = 0; const pts = az.series.map(p => { cum += p.total; return [x(p.date), cum]; });
  const f = az.forecast, last = pts[pts.length - 1], hasGrant = az.credit_start && az.credit_usd > 0;
  const topv = Math.max(1, hasGrant ? az.credit_usd * 1.1 : 0, f ? f.projected_total * 1.06 : 0, cum * 1.06), step = [100, 250, 500, 1000].find(s => topv / s <= 6) || 1000, top_ = Math.ceil(topv / step) * step;
  const y = v => pt + (Ht - pt - pb) * (1 - v / top_);
  let g = `<defs><linearGradient id="trg" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="var(--acc)" stop-opacity=".26"/><stop offset="1" stop-color="var(--acc)" stop-opacity="0"/></linearGradient></defs>`;
  for (let v = 0; v <= top_; v += step) g += `<line x1="${pl}" x2="${W - pr}" y1="${y(v)}" y2="${y(v)}" stroke="var(--stroke)"/><text x="${pl - 8}" y="${y(v) + 4}" text-anchor="end" fill="var(--text-3)" font-size="${fs}">$${int(v)}</text>`;
  for (let mo = new Date(t0.getFullYear(), t0.getMonth() + 1, 1); mo < t1; mo.setMonth(mo.getMonth() + (narrow ? 2 : 1))) { const iso = `${mo.getFullYear()}-${String(mo.getMonth() + 1).padStart(2, "0")}-01`; g += `<text x="${x(iso)}" y="${Ht - 8}" text-anchor="middle" fill="var(--text-3)" font-size="${fs}">${mo.toLocaleDateString([], {month: "short"})}</text>`; }
  const line = `M${pts.map(p => [p[0], y(p[1])]).join(" L")}`;
  if (hasGrant) g += `<line x1="${pl}" x2="${W - pr}" y1="${y(az.credit_usd)}" y2="${y(az.credit_usd)}" stroke="var(--text-2)" stroke-dasharray="4 5"/><text x="${pl + 6}" y="${y(az.credit_usd) - 7}" fill="var(--text-2)" font-size="${fs + 1}">${bare(az.credit_usd)} credit</text>`;
  g += `<path d="${line} L${last[0]},${y(0)} L${pts[0][0]},${y(0)} Z" fill="url(#trg)"/><path d="${line}" fill="none" stroke="var(--acc)" stroke-width="2.2" class="glowc"/>`;
  if (f && az.credit_renews) {
    const over = f.over_by > 0, col = over ? "var(--bad)" : "var(--text-2)";
    g += `<line x1="${last[0]}" y1="${y(last[1])}" x2="${x(az.credit_renews)}" y2="${y(f.projected_total)}" stroke="${col}" stroke-width="1.6" stroke-dasharray="6 5"/><circle cx="${x(az.credit_renews)}" cy="${y(f.projected_total)}" r="3.5" fill="${col}"/>`;
    g += `<text x="${x(az.credit_renews) - 8}" y="${y(f.projected_total) + (f.projected_total > az.credit_usd ? -9 : 16)}" text-anchor="end" fill="${col}" font-size="${fs + 1}">${money(f.projected_total)} projected</text>`;
    if (over && f.runout_date) g += `<circle cx="${x(f.runout_date)}" cy="${y(az.credit_usd)}" r="4" fill="var(--bad)"/><text x="${x(f.runout_date)}" y="${y(az.credit_usd) + 18}" text-anchor="middle" fill="var(--bad)" font-size="${fs + 1}">out ~${dshort(f.runout_date)}</text>`;
  }
  g += `<circle cx="${last[0]}" cy="${y(last[1])}" r="4.5" fill="var(--acc)" class="glowb"/><text x="${last[0] - 8}" y="${y(last[1]) - 10}" text-anchor="end" fill="var(--text)" font-size="12">${bare(last[1])} so far</text>`;
  return `<div class="viz"><svg viewBox="0 0 ${W} ${Ht}" role="img" aria-label="Cumulative Azure spend${hasGrant ? " against the credit" : ""}">${g}</svg></div><div class="legend"><span><i style="background:var(--acc)"></i>Billed so far</span>${f ? `<span><i style="background:var(--text-2)"></i>Forecast at the last 7 days' rate (estimate)</span>` : ""}<span>Billing lags a day or two</span></div>`;
}

/* ---------------- Network ---------------- */
const nodeStateLabel = {on: "Online", off: "Offline", idle: "Offline", na: "No live check"};
function vNetwork(m) {
  const nw = S.network;
  const excluded = new Set(nw?.topology?.exclude_peers || []);
  const peers = Object.fromEntries(Object.entries(nw?.tailscale?.peers || {}).filter(([name]) => !excluded.has(name)));
  const nodes = ST.nodes().filter(node => !excluded.has(ST.shortName(node.ts))).map(node => ({...node, os: ST.nodeState(node).peer?.os || node.os}));
  const mappedPeers = new Set(nodes.map(n => ST.shortName(n.ts)));
  for (const [name, peer] of Object.entries(peers)) {
    if (!mappedPeers.has(name)) nodes.push({id: `peer:${name}`, ts: name, label: name, os: peer.os});
  }
  const checks = new Map(m.sv.map(s => [s.name, s]));
  const mappedChecks = new Set(nodes.map(n => n.check));
  const local = nodes.find(n => n.local_checks);
  if (local) {
    for (const check of m.sv) {
      if (mappedChecks.has(check.name) || check.kind === "dns") continue;
      nodes.push({id: `check:${check.name}`, label: check.name, sub: serviceKinds[check.kind] || check.kind, kind: "service", parent: local.id, check: check.name, show_map: false});
    }
  }
  const byId = new Map(nodes.map(n => [n.id, n]));
  const children = new Map();
  for (const n of nodes) {
    if (!children.has(n.parent)) children.set(n.parent, []);
    children.get(n.parent).push(n);
  }
  const selected = byId.get(V.sel);
  const edges = nw?.topology?.edges || [];
  const flows = selected ? edges.filter(e => e.from === selected.id || e.to === selected.id) : edges;
  const devices = nodes.filter(n => n.show_map !== false).sort((a, b) => a.label.localeCompare(b.label));
  const line = !nw ? "Loading network…" : devices.length ? "Find a device or select it on the map to trace its connections." : "";
  const known = nodes.filter(n => n.ts).length;
  const pills = nw ? K.pills([["Known Tailscale devices", known], ["Online from this host", !nw.tailscale?.configured ? "Not connected" : nw.tailscale?.error ? "—" : `${Object.values(peers).filter(peer => peer.online).length}/${Object.keys(peers).length}`]]) : "";
  const stateFor = n => {
    const check = checks.get(n.check);
    if (ST.nodeState(n).peer) return ST.nodeState(n).state;
    return check ? (check.up ? "on" : "off") : ST.nodeState(n).state;
  };
  const endpoint = id => {
    const node = byId.get(id);
    return node ? `<button type="button" data-pick="${esc(id)}"${V.sel === id ? ' aria-pressed="true"' : ""}>${esc(node.label)}</button>` : esc(node?.label || id);
  };
  const legend = `<div class="diagram-legend"><span><i></i>Documented route</span><span><i class="dashed"></i>Inferred route</span><span>Proximity shows related roles. Shared routes are listed below.</span></div>`;
  const find = devices.length ? `<select class="network-find" aria-label="Find a device"><option value="">Find a device…</option>${devices.map(node => `<option value="${esc(node.id)}"${selected?.id === node.id ? " selected" : ""}>${esc(node.label)}</option>`).join("")}</select>` : "";
  const actions = selected ? `<button type="button" class="btn" data-device-details>View details</button><button type="button" class="btn" data-clear>${I("x")}Clear selection</button>` : "";
  return `${banner()}${pageTop("Network", line, pills)}
  <section class="network-overview card" aria-label="Network map">
    ${H("net", "Network map", `<span class="network-actions">${find}${actions}</span>`)}
    ${nw ? devices.length ? NetworkDiagram.render(edges, byId, stateFor, V.sel) + legend
      : `<p class="empty">No devices to show. ${settingsLink("tailscale", "Connect Tailscale in Settings")}, ${settingsLink("proxmox", "connect Proxmox")}, or ${settingsLink("hosts", "add hosts manually")}.</p>`
      : K.skel(4)}
  </section>
  ${!nw || nodes.length ? `<div class="network-detail" aria-label="Device details and connections">
      <section class="card" id="network-inspector" tabindex="-1" aria-labelledby="network-inspector-title">
        <div class="ch"><span class="chip">${I("server")}</span><h2 id="network-inspector-title">${selected ? esc(selected.label) : "Device details"}</h2></div>
        ${inspect(selected, byId, children, checks.get(selected?.check))}
      </section>
      ${C(H("list", "Connections", nw ? `${flows.length} documented` : "") + (flows.length ? flows.map(e => `<div class="flow"><div><div class="ends">${endpoint(e.from)}<span class="arr" aria-label="to">→</span>${endpoint(e.to)}${e.inferred ? ` <span class="tag warn">Inferred</span>` : ""}</div><div class="muted">${esc(e.label)}</div></div><div class="via">${esc(e.via || "")}</div></div>`).join("") : nw ? `<div class="empty">${selected ? "No documented connections for this device." : "No documented connections yet."}</div>` : K.skel(3)))}
  </div>` : ""}${foot()}`;
}
function inspect(n, byId, children, check) {
  if (!n) return `<div class="empty">Select a device to see its live checks, addresses, and where it runs.</div>`;
  const s = ST.nodeState(n), p = s.peer, pr = Object.entries(s.probes || {}), cmk = ST.cmkFor(n), pve = S.network?.proxmox;
  const row = (k, v) => v ? `<dt>${k}</dt><dd>${v}</dd>` : "";
  const kids = children.get(n.id) || [];
  const ancestry = [];
  for (let parent = byId.get(n.parent); parent && !ancestry.includes(parent); parent = byId.get(parent.parent)) ancestry.unshift(parent);
  const link = node => node.parent || node.ts ? `<button type="button" class="btn" data-pick="${esc(node.id)}">${esc(node.label)}</button>` : esc(node.label);
  const resource = ST.pveFor(n);
  const vm = resource ? `<span class="mono">${esc(resource.vmid ?? resource.name ?? "")}</span> ${esc(resource.name || n.label)} <span class="faint">${esc(resource.status || "")}</span>` : "";
  return `<dl class="kv net-kv">
    ${row("Service check", check ? `<span class="tag ${check.up ? "ok" : "bad"}">${esc(check.state)}</span>` : "")}
    ${row("Reachability", (n.ts || pr.length || resource) ? `<span class="tag ${s.state === "on" ? "ok" : s.state === "off" ? "bad" : ""}">${nodeStateLabel[s.state]}</span> <span class="muted">${esc(s.why)}</span>` : "")}
    ${row("Role", esc(n.role || n.sub || ""))}
    ${row("Located in", ancestry.map(link).join('<span class="net-path" aria-hidden="true">›</span>'))}
    ${row("Contains", kids.length ? kids.map(link).join("") : "")}
    ${row("Tailnet", n.ts ? `<span class="mono">${esc(n.ts)}${p?.ip ? ` · ${esc(p.ip)}` : ""}</span>${!p ? `<small class="faint"> Outside this host’s live tailnet view</small>` : ""}` : "")}
    ${row("OS", esc(p?.os || n.os))}
    ${row("Tags", p?.tags?.length ? p.tags.map(t => `<span class="tag">${esc(t)}</span>`).join(" ") : "")}
    ${row("Path", p?.online && !p.self ? (p.direct ? "direct" : p.relay ? `DERP relay <span class="mono">${esc(p.relay)}</span>` : "") : "")}
    ${row("Last seen", p && !p.online && p.last_seen ? ago(p.last_seen) : "")}
    ${row("LAN checks", pr.map(([k, v]) => `<span class="mono">${esc(k)}</span> ${v.ok ? `<span class="muted">${esc(v.ms)} ms</span>` : `<span style="color:var(--bad)">${esc(v.error || "closed")}</span>`}`).join("<br>"))}
    ${row("Metrics", cmk || resource ? `CPU ${K.meter(cmk?.cpu ?? resource?.cpu_pct)} Memory ${K.meter(cmk?.mem ?? resource?.mem_pct)}` : "")}
    ${row("Proxmox", vm || (pve?.configured ? "No matching resource" : "Not connected"))}
    ${row("Placement", n.inferred || ancestry.some(parent => parent.inferred) ? `<span class="tag warn">Inferred</span>` : "")}
  </dl>`;
}

/* ---------------- router ---------------- */
const VIEWS = {overview: vOverview, status: vStatus, agents: vAgents, spend: vSpend, network: vNetwork, acl: () => ACL.view(S.acl, S.err.acl), settings: OverviewSettings.view};
const app = document.getElementById("app");
app.innerHTML = `<div class="site-nav"></div><main id="main"></main>`;
const header = app.querySelector(".site-nav"), main = document.getElementById("main");
const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
let currentView, headerMarkup, pageMarkup, pageAnimation, settingsFocus;
const reveals = new Map();

function revealPlot(selector, key) {
  const el = main.querySelector(selector);
  if (!el || !key) return;
  const previous = reveals.get(selector), now = performance.now();
  const start = previous?.key === key ? previous.start : now;
  reveals.set(selector, {key, start});
  // A source can cause a redraw while another plot is still revealing. Keep its progress.
  if (now - start >= 620) return;
  el.style.setProperty("--reveal-delay", `${start - now}ms`);
  el.classList.add("plot-reveal");
}

function render() {
  const v = cur(), m = ST.summary();
  const navigating = currentView !== v;
  const nextHeader = K.masthead(v, m.urgent, S.who);
  const nextPage = !S.auth ? K.card(K.skel(3)) : S.auth.can_read ? VIEWS[v](m) : OverviewSettings.signIn();
  if (nextHeader === headerMarkup && nextPage === pageMarkup) { focusSettingsSection(); return; }
  const keep = window.scrollY;
  const active = document.activeElement;
  const oldDiagram = main.querySelector(".diagram-scroller");
  const diagramScroll = oldDiagram?.scrollLeft;
  const open = [...main.querySelectorAll("details[open][data-disclosure]")].map(el => el.dataset.disclosure);
  if (navigating) {
    currentView = v;
    document.title = `${TITLE[v]} · homelab`;
    reveals.clear();
    pageAnimation?.cancel();
    if (!reducedMotion.matches) pageAnimation = main.animate?.([{opacity: .25, transform: "translateY(7px)"}, {opacity: 1, transform: "none"}], {duration: 230, easing: "ease-out"});
  }
  if (nextHeader !== headerMarkup) {
    headerMarkup = nextHeader;
    header.innerHTML = nextHeader;
  }
  if (nextPage !== pageMarkup) {
    pageMarkup = nextPage;
    main.innerHTML = nextPage;
    const scroller = main.querySelector(".diagram-scroller");
    if (scroller && oldDiagram?.getAttribute("aria-label") === scroller.getAttribute("aria-label")) scroller.scrollLeft = diagramScroll;
    main.querySelectorAll("details[data-disclosure]").forEach(el => { el.open = open.includes(el.dataset.disclosure); });
    if (v === "acl") ACL.filterRules();
    if (v === "overview") {
      revealPlot(".cost-groups", S.azure?.configured && S.azure.checked || (S.azure?.configured && "costs"));
    }
    if (v === "overview" || v === "spend") {
      revealPlot(".trend-series", main.querySelector(".trend-series")?.dataset.series);
      const hit = [...main.querySelectorAll(".trend-hit")].find(h => h.dataset.day === V.trendDay);
      if (hit) showTrendDay(hit);
    }
  }
  if (!active?.isConnected) {
    const selector = "[name], [data-host-key], [data-host-role], [data-host-picker], [data-pick], [data-range], [data-idx], [data-control], [data-close], [data-clear], [data-device-details], .settings-link, .masthead a, .overview-link, .ops-host-link, .network-find, .diagram-scroller, .trend-chart, #attention, #network-inspector, #service-log, .acl-input, details[data-disclosure] summary";
    if (active?.matches(selector)) {
      const peer = [...app.querySelectorAll(selector)].find(el => el.tagName === active.tagName && el.id === active.id &&
        el.classList[0] === active.classList[0] && el.getAttribute("name") === active.getAttribute("name") &&
        el.dataset.hostKey === active.dataset.hostKey && el.dataset.hostRole === active.dataset.hostRole &&
        el.dataset.hostPicker === active.dataset.hostPicker && el.dataset.pick === active.dataset.pick && el.dataset.range === active.dataset.range && el.dataset.idx === active.dataset.idx &&
        el.dataset.control === active.dataset.control && el.dataset.value === active.dataset.value &&
        el.hasAttribute("data-device-details") === active.hasAttribute("data-device-details") && el.hasAttribute("data-clear") === active.hasAttribute("data-clear") &&
        el.parentElement.dataset.disclosure === active.parentElement.dataset.disclosure && el.getAttribute("href") === active.getAttribute("href"));
      peer?.focus({preventScroll: true});
      if (peer?.matches("input") && active.selectionStart !== null) {
        peer.setSelectionRange(active.selectionStart, active.selectionEnd);
      }
    }
  }
  window.scrollTo(0, keep);
  focusSettingsSection();
}
function focusSettingsSection() {
  if (!settingsFocus) return;
  const section = document.getElementById("settings-" + settingsFocus);
  if (!section) return;
  settingsFocus = null;
  section.focus({preventScroll: true});
  section.scrollIntoView({block: "start"});
}
async function tick(all) {
  if (!S.auth?.can_read) { render(); return; }
  const needed = sources(cur());
  const keys = all && cur() !== "settings" ? [...new Set([...needed, "status", "agents", "network", "u24", "azure", "checkmk"])] : needed;
  let pending = false;   // render as each source lands, at most once per frame
  await Promise.all(keys.map(k => ST.refresh([k]).then(() => { if (!pending) { pending = true; requestAnimationFrame(() => { pending = false; render(); }); } })));
  render();
}
function scrollToAttention() {
  if (location.hash !== "#attention") return;
  const attention = document.getElementById("attention");
  attention?.focus({preventScroll: true});
  attention?.scrollIntoView();
}
function readRoute() {
  settingsFocus = location.hash.match(/^#\/settings\/([a-z-]+)$/)?.[1] || null;
  V.logs = null;
  V.trendDay = null;
  try { V.sel = decodeURIComponent(location.hash.match(/^#\/network\/([^/]+)$/)?.[1] || "") || null; }
  catch { V.sel = null; }
}
window.addEventListener("hashchange", () => { readRoute(); window.scrollTo(0, 0); render(); scrollToAttention(); tick(false); });
document.addEventListener("change", ev => {
  if (!ev.target.matches(".network-find")) return;
  V.sel = ev.target.value || null;
  render();
  mapNode(V.sel)?.scrollIntoView({block: "nearest", inline: "center"});
});
document.addEventListener("click", async ev => {
  const t = ev.target;
  if (t.matches(".trend-hit")) { showTrendDay(t); return; }
  const control = t.closest("button[data-control]");
  if (control) {
    const {control: key, value} = control.dataset;
    if (V[key] === value) return;
    V[key] = value;
    if (key === "serviceFilter") V.logs = null;
    render();
    return;
  }
  const rb = t.closest("button[data-range]");
  if (rb) {
    const range = rb.dataset.range;
    if (cur() === "overview") { if (V.overviewRange !== range) V.trendDay = null; V.overviewRange = range; }
    else V.range = range;
    render();
    if (!S[RANGE_KEY[range]]) { await ST.refresh([RANGE_KEY[range]]); render(); }
    return;
  }
  const s = t.closest(".svc, .led, .overview-check");
  if (s) {
    const idx = Number(s.dataset.idx);
    if (V.logs?.idx === idx) { V.logs = null; render(); return; }
    const request = {idx, text: null};
    V.logs = request;
    render();
    if (s.matches(".led, .overview-check")) document.getElementById("service-log")?.focus();
    try { const r = await fetch("/api/status/logs?idx=" + idx); request.text = r.ok ? await r.text() : `Couldn't read logs (${r.status}).`; }
    catch (e) { request.text = "Couldn't read logs: " + e.message; }
    if (V.logs === request) render();
    return;
  }
  if (t.closest("[data-close]")) {
    const idx = V.logs?.idx;
    V.logs = null;
    render();
    (main.querySelector(`.svc[data-idx="${idx}"], .overview-check[data-idx="${idx}"]`) || main.querySelector(`.led[data-idx="${idx}"]`))?.focus();
    return;
  }
  if (t.closest("[data-clear]")) { clearNode(); return; }
  if (t.closest("[data-device-details]")) { showDeviceDetails(); return; }
  const p = t.closest("[data-pick]");
  if (p && cur() === "network") {
    if (V.sel !== p.dataset.pick) { V.sel = p.dataset.pick; render(); }
    if (!p.matches(".diagram-node")) showDeviceDetails();
  }
});
function showDeviceDetails() {
  const inspector = document.getElementById("network-inspector");
  inspector.focus({preventScroll: true});
  inspector.scrollIntoView({block: "start", behavior: reducedMotion.matches ? "instant" : "smooth"});
}
function mapNode(id) {
  return [...main.querySelectorAll(".diagram-node")].find(n => n.dataset.pick === id);
}
function clearNode() {
  const id = V.sel;
  V.sel = null;
  render();
  (mapNode(id) || main.querySelector(".diagram-scroller"))?.focus({preventScroll: true});
}
document.addEventListener("keydown", ev => {
  if (ev.key === "Escape" && V.sel) { clearNode(); return; }
  if (!ev.target.matches?.(".trend-chart") || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(ev.key)) return;
  ev.preventDefault();
  const hits = [...ev.target.querySelectorAll(".trend-hit")];
  const current = hits.findIndex(h => h.dataset.day === V.trendDay);
  const next = ev.key === "Home" ? 0 : ev.key === "End" || current < 0 ? hits.length - 1 : current + (ev.key === "ArrowLeft" ? -1 : 1);
  showTrendDay(hits[Math.max(0, Math.min(hits.length - 1, next))]);
});
const tipEl = document.getElementById("tip");
document.addEventListener("pointerover", ev => {
  if (ev.target.matches?.(".trend-hit")) showTrendDay(ev.target);
  const g = ev.target.closest?.("g.hb");
  if (!g) { tipEl.hidden = true; return; }
  const src = g.dataset.tip === "range" ? S[RANGE_KEY[V.range]] : S[g.dataset.tip];
  const b = src?.series?.[Number(g.dataset.i)]; if (!b) return;
  const r = g.getBoundingClientRect();
  tipEl.innerHTML = `${esc(new Date(b.label + "T12:00").toLocaleDateString([], {weekday: "short", month: "short", day: "numeric"}))} · <b>${money(b.cost)}</b> · ${int(b.requests)} requests`;
  tipEl.style.left = r.left + r.width / 2 + "px"; tipEl.style.top = r.top + "px"; tipEl.hidden = false;
});
async function refreshAuth() {
  const response = await fetch("/api/whoami", {cache: "no-store"});
  S.auth = await response.json();
  S.who = S.auth.name || S.auth.login || (S.auth.can_write ? "Owner" : "");
}
(async () => {
  readRoute();
  render();
  try { await refreshAuth(); } catch { S.auth = {can_read: false}; }
  render();
  await tick(true);
  scrollToAttention();
  setInterval(() => { if (cur() !== "settings") tick(false); }, 20000);
  setInterval(async () => { const k = Object.keys(S.pending); if (k.length) { await ST.refresh(k); render(); } }, 5000);
  setInterval(() => { if (cur() !== "settings") tick(true); }, 120000);
})();
