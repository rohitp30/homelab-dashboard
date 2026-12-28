// Data layer: fetches the app's JSON, keeps the last good copy, and derives what every view reads.
"use strict";
const ST = (() => {
  const S = {status: null, agents: null, limits: null, network: null, u24: null, u7: null, u30: null, azure: null, checkmk: null, acl: null, settings: null, hosts: null, auth: null, who: null, err: {}, t: {}, pending: {}};
  const PATH = {status: "/api/status", agents: "/api/agents", limits: "/api/limits", network: "/api/network", u24: "/api/usage?range=24h", u7: "/api/usage?range=7d",
    u30: "/api/usage?range=30d", azure: "/api/azure", checkmk: "/api/checkmk", acl: "/api/acl", settings: "/api/settings", hosts: "/api/hosts"};
  const get = async p => {
    const r = await fetch(p, {cache: "no-store"});
    if (!r.ok) throw Object.assign(new Error(`answered ${r.status}`), {status: r.status});
    return r.json();
  };
  async function load(k) {
    try {
      const d = await get(PATH[k]);
      if (d && d.loading) { S.pending[k] = true; return; }   // the server is still fetching a slow source; ask again shortly
      if (d && d.error && !d.stale_since && (Object.keys(d).length <= 2 || k === "acl")) throw new Error(d.error);
      S[k] = d; S.err[k] = null; S.t[k] = Date.now(); delete S.pending[k];
    } catch (e) {
      if (e.status === 403 && ["settings", "hosts", "acl"].includes(k)) S[k] = null;
      S.err[k] = String(e.message || e); delete S.pending[k];
    }
  }
  const refresh = keys => Promise.all(keys.map(load));

  const shortName = value => String(value || "").split(".", 1)[0].toLowerCase();
  const resourceId = row => row.type === "node" ? "pve:" + row.node : "pve:" + row.type + ":" + row.vmid;
  function matchesResource(host, row) {
    if (host.guest && host.guest !== row.type) return false;
    if (host.vmid != null && host.vmid !== "") return Number(host.vmid) === Number(row.vmid);
    if (host.pve_node) return row.type === "node" && host.pve_node === row.node;
    const name = row.name || (row.type === "node" && row.node);
    return name && [host.id, host.ts, host.label].some(value => String(value || "").toLowerCase() === String(name).toLowerCase());
  }
  function nodes() {
    const peers = S.network?.tailscale?.peers || {};
    const hosts = S.network?.topology?.hosts || [];
    if (hosts.length) return hosts.filter(host => !host.only_discovered || Object.hasOwn(peers, shortName(host.ts)));
    const resources = S.network?.proxmox?.resources || [];
    return resources.map(row => ({
      id: resourceId(row), label: row.name || row.node || "Guest " + row.vmid, kind: row.type,
      parent: row.type !== "node" && resources.some(node => node.type === "node" && node.node === row.node)
        ? resourceId({type: "node", node: row.node}) : null,
      vmid: row.vmid, guest: row.type, pve_node: row.node,
      ts: Object.hasOwn(peers, shortName(row.name || row.node)) ? shortName(row.name || row.node) : undefined,
    }));
  }
  function nodeState(n) {
    const peers = S.network?.tailscale?.peers || {}, probes = S.network?.probes?.[n.id] || {};
    const key = shortName(n.ts);
    const p = key && Object.hasOwn(peers, key) ? peers[key] : null, pv = Object.values(probes);
    const proxmox = pveFor(n);
    let state = "na", why = "no live check";
    if (p) { state = p.online ? "on" : (n.expect === "always" ? "off" : "idle"); why = p.online ? "online on the tailnet" : "offline" + (p.last_seen ? ", last seen " + U.ago(p.last_seen) : ""); }
    else if (pv.length) { const ok = pv.every(x => x.ok); state = ok ? "on" : "off"; why = ok ? "answering on the LAN" : "not answering on the LAN"; }
    else if (proxmox?.status) { state = ["online", "running"].includes(proxmox.status) ? "on" : ["offline", "stopped"].includes(proxmox.status) ? "off" : "na"; why = "Proxmox reports " + proxmox.status; }
    else if (n.ts) why = "outside this host's live tailnet view";
    if (p?.online && pv.some(probe => !probe.ok)) { state = "off"; why = "online on the tailnet, but a LAN check failed"; }
    return {state, why, peer: p, probes};
  }
  function cmkFor(n) {
    const keys = (n.monitor ? [n.monitor] : [n.id, n.ts, shortName(n.ts), n.label])
      .filter(Boolean).map(k => String(k).toLowerCase());
    return (S.checkmk?.hosts || []).find(h => h.host && keys.includes(String(h.host).toLowerCase())) || null;
  }
  function pveFor(n) {
    return (S.network?.proxmox?.resources || []).find(row => matchesResource(n, row)) || null;
  }
  function featuredHost(...roles) {
    return nodes().find(node => (node.featured || []).some(value => roles.includes(value)));
  }
  function spendToday() {
    const s = S.u24?.series; if (!s) return null;
    const m = new Date(); m.setHours(0, 0, 0, 0);
    return s.filter(b => new Date(b.from) >= m).reduce((a, b) => a + b.cost, 0);
  }
  function summary() {
    const sv = S.status?.services || [], down = sv.filter(s => !s.up);
    const all = nodes(), devs = all.filter(n => n.ts || S.network?.probes?.[n.id]).map(n => ({...n, ...nodeState(n)}));
    const always = devs.filter(d => d.expect === "always" && d.state !== "na");
    const az = S.azure?.configured ? S.azure : null;
    const needs = [
      ...down.map(s => ({level: "urgent", title: `${s.name} is down`, detail: `${s.state}${s.detail ? " · " + s.detail : ""}`, source: "Status", href: "#/status"})),
      ...always.filter(d => d.state === "off").map(d => ({level: "urgent", title: `${d.label} is offline`, detail: d.why, source: "Network", href: "#/network"})),
      ...(az?.forecast?.over_by > 0 ? [{level: "urgent", title: `Azure credit runs out around ${U.dshort(az.forecast.runout_date)}`, detail: `At ${U.money(az.rate_per_day)}/day the credit year lands near ${U.money(az.forecast.projected_total)}, about ${U.money(az.forecast.over_by)} over. Estimate.`, source: "Azure", href: "#/spend"}] : []),
      ...((S.checkmk?.hosts || []).filter(h => h.worst >= 2).map(h => ({level: "urgent", title: `${h.host}: ${h.problems.length} critical check${h.problems.length > 1 ? "s" : ""}`, detail: h.problems.map(p => p.service).slice(0, 4).join(", "), source: "Checkmk", href: "#/status"}))),
      ...(S.agents?.attention || []).map(x => ({level: x.level === "urgent" ? "urgent" : "fyi", title: x.title, detail: x.detail || "", source: x.repo || "Agents", when: x.at, href: x.url || S.agents?.public || "#/agents"})),
    ];
    return {sv, down, devs, always, offline: always.filter(d => d.state === "off"), needs, urgent: needs.filter(n => n.level === "urgent").length, today: spendToday()};
  }
  return {S, refresh, nodes, nodeState, cmkFor, pveFor, featuredHost, summary, shortName, resourceId, matchesResource};
})();

const U = (() => {
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  function safeUrl(value, fallback = "#") {
    if (typeof value !== "string") return fallback;
    if (value.startsWith("#")) return value;
    try {
      const url = new URL(value);
      if (["http:", "https:"].includes(url.protocol) && !url.username && !url.password) return url.href;
    } catch { /* Ignore malformed links from upstream. */ }
    return fallback;
  }
  function money(v, approx = true) {
    if (v == null || isNaN(v)) return "—";
    const n = Number(v); if (n > 0 && n < 0.01) return "<$0.01";
    const s = n >= 100 ? n.toFixed(0) : n.toFixed(2);   // whole dollars from $100, cents below
    return (approx ? "≈$" : "$") + s.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  }
  const bare = v => money(v, false);
  function tok(n) { n = Number(n || 0); return n >= 1e9 ? (n / 1e9).toFixed(1) + "B" : n >= 1e6 ? (n / 1e6).toFixed(n >= 1e8 ? 0 : 1) + "M" : n >= 1e3 ? (n / 1e3).toFixed(n >= 1e5 ? 0 : 1) + "k" : String(n); }
  const int = n => Number(n || 0).toLocaleString("en-US");
  function ago(t) {
    if (!t) return "";
    const s = Math.max(0, Math.round((Date.now() - (typeof t === "number" ? t * 1000 : new Date(t).getTime())) / 1000));
    return s < 60 ? s + "s ago" : s < 3600 ? Math.round(s / 60) + "m ago" : s < 86400 ? Math.round(s / 3600) + "h ago" : Math.round(s / 86400) + "d ago";
  }
  function dur(sec) { if (sec == null) return "—"; sec = Math.max(0, Math.round(sec)); return sec < 60 ? sec + "s" : sec < 3600 ? Math.floor(sec / 60) + "m " + String(sec % 60).padStart(2, "0") + "s" : Math.floor(sec / 3600) + "h " + String(Math.floor(sec % 3600 / 60)).padStart(2, "0") + "m"; }
  const span = ts => { const s = Date.now() / 1000 - ts; return s < 3600 ? Math.round(s / 60) + "m" : s < 86400 ? Math.round(s / 3600) + "h" : Math.round(s / 86400) + "d"; };
  const hhmm = iso => iso ? new Date(iso).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", hour12: false}) : "—";
  const dshort = d => d ? new Date(d + "T12:00").toLocaleDateString([], {month: "short", day: "numeric"}) : "—";
  const OUT = {commented: ["Commented", "ok"], "update-pr": ["Pushed to PR", "ok"], "new-pr": ["Opened PR", "ok"], comment: ["Commented", "ok"],
    none: ["No reply needed", ""], skipped: ["Skipped, closed", ""], skip: ["Skipped, closed", ""], draft: ["Draft saved", "acc"],
    lost: ["No outcome", "warn"], error: ["Error", "bad"], secret: ["Blocked, secret", "bad"]};
  const outcome = o => { const [l, c] = OUT[o] || [String(o || "—").replace(/[-_]/g, " "), ""]; return `<span class="tag ${c}">${esc(l)}</span>`; };
  return {safeUrl, esc, money, bare, tok, int, ago, dur, span, hhmm, dshort, outcome};
})();
