// Explicit coordinates reserve space before remaining hosts are placed on the grid.
"use strict";
const NetworkDiagram = (() => {
  const {esc} = U;
  const width = 1110, nodeWidth = 224, nodeHeight = 60;
  const columns = [28, 306, 582, 858];

  function layout(nodes) {
    const positions = new Map();
    const overlaps = ([x, y]) => [...positions.values()].some(([otherX, otherY]) =>
      Math.abs(x - otherX) < nodeWidth && Math.abs(y - otherY) < nodeHeight);
    for (const node of nodes) {
      const pos = node.pos;
      if (Array.isArray(pos) && pos.length === 2 && pos.every(Number.isFinite) &&
          pos[0] >= 0 && pos[0] + nodeWidth <= width && pos[1] >= 0 && pos[1] <= 50000 && !overlaps(pos)) {
        positions.set(node.id, pos);
      }
    }
    let index = 0;
    for (const {id} of nodes) {
      if (positions.has(id)) continue;
      let pos;
      do {
        pos = [columns[index % columns.length], 24 + 84 * Math.floor(index / columns.length)];
        index++;
      } while (overlaps(pos));
      positions.set(id, pos);
    }
    return positions;
  }

  function rounded(points) {
    const toward = ([x, y], [tx, ty], r) => [x + Math.sign(tx - x) * r, y + Math.sign(ty - y) * r];
    const distance = ([x, y], [tx, ty]) => Math.abs(tx - x) + Math.abs(ty - y);
    let path = `M${points[0]}`;
    for (let i = 1; i < points.length - 1; i++) {
      const p = points[i], before = points[i - 1], after = points[i + 1];
      const r = Math.min(16, distance(p, before) / 2, distance(p, after) / 2);
      path += ` L${toward(p, before, r)} Q${p} ${toward(p, after, r)}`;
    }
    return `${path} L${points.at(-1)}`;
  }

  function wirePath(edge, positions) {
    const [fx, fy] = positions.get(edge.from), [tx, ty] = positions.get(edge.to);
    if (edge.direction === "bottom") {
      const start = fx + nodeWidth / 2, end = tx + nodeWidth / 2, lane = ty - 28;
      return rounded([[start, fy + nodeHeight + 3], [start, lane], [end, lane], [end, ty - 7]]);
    }
    const ports = edge.ports;
    if (Array.isArray(ports) && [2, 3].includes(ports.length) && ports.every(Number.isFinite)) {
      const [out, into, lane] = ports;
      const a = [fx + nodeWidth + 3, fy + out], b = [tx - 7, ty + into];
      return rounded(lane == null ? [a, b] : [a, [lane, a[1]], [lane, b[1]], b]);
    }
    if (Math.abs(tx - fx) >= nodeWidth) {
      const right = tx > fx;
      const a = [fx + (right ? nodeWidth + 3 : -3), fy + nodeHeight / 2];
      const b = [tx + (right ? -7 : nodeWidth + 7), ty + nodeHeight / 2];
      const lane = (a[0] + b[0]) / 2;
      return rounded([a, [lane, a[1]], [lane, b[1]], b]);
    }
    const down = ty > fy;
    const a = [fx + nodeWidth / 2, fy + (down ? nodeHeight + 3 : -3)];
    const b = [tx + nodeWidth / 2, ty + (down ? -7 : nodeHeight + 7)];
    const lane = (a[1] + b[1]) / 2;
    return rounded([a, [a[0], lane], [b[0], lane], b]);
  }

  function render(edges, nodes, stateFor, selected) {
    const visible = [...nodes.values()].filter(node => node.show_map !== false);
    const positions = layout(visible);
    const links = edges.filter(edge => edge.show_map !== false && edge.from !== edge.to &&
      positions.has(edge.from) && positions.has(edge.to));
    const active = edge => edge.from === selected || edge.to === selected;
    const neighbors = new Set(links.filter(active).flatMap(edge => [edge.from, edge.to]));
    const paths = links.sort((a, b) => Number(active(a)) - Number(active(b))).map(edge => {
      const d = wirePath(edge, positions);
      const emphasis = active(edge) ? " route-active" : neighbors.size ? " route-muted" : "";
      return `<g class="route${edge.inferred ? " route-inferred" : ""}${emphasis}" data-from="${esc(edge.from)}" data-to="${esc(edge.to)}">
        <title>${esc(nodes.get(edge.from).label)} → ${esc(nodes.get(edge.to).label)}: ${esc(edge.label)}${edge.via ? ` (${esc(edge.via)})` : ""}</title>
        <path class="route-halo" d="${d}"/><path class="route-line" d="${d}" marker-end="url(#network-arrow${active(edge) ? "-active" : ""})"/><path class="route-hit" d="${d}"/>
      </g>`;
    }).join("");
    function device(node, position) {
      const state = stateFor(node), status = nodeStateLabel[state];
      const vetted = ["server", "net", "spark", "cloud", "flag", "phone", "screen"].includes(node.icon);
      const icon = vetted ? node.icon : /^(iOS|Android)$/i.test(node.os) ? "phone" : /^(macOS|tvOS)$/i.test(node.os) ? "screen" : "server";
      const placement = position ? ` style="left:${100 * position[0] / width}%;top:${position[1]}px;width:${100 * nodeWidth / width}%"` : "";
      const subtitle = node.sub || node.role || node.os || node.kind || "Host";
      const hub = (node.featured || []).includes("services");
      return `<button type="button" class="diagram-node${position ? " diagram-positioned" : ""}${hub ? " diagram-hub" : ""}${neighbors.has(node.id) ? " diagram-neighbor" : ""}"${placement} data-pick="${esc(node.id)}" aria-pressed="${selected === node.id}" title="${esc(node.label)}">
        <span class="diagram-icon">${K.icon(icon)}</span><span class="diagram-node-copy"><strong>${esc(node.label)}</strong><small>${esc(subtitle)}</small></span>
        <span class="node-state" data-state="${state}" title="${status}"><span class="sr">${status}</span></span></button>`;
    }
    if (!visible.length) return '<p class="empty">No devices to show. Add hosts or connect Tailscale or Proxmox in Settings.</p>';
    if (!links.length && !visible.some(node => node.pos)) {
      return `<div class="diagram-board diagram-devices">${visible.map(node => device(node)).join("")}</div>`;
    }
    const height = Math.max(...[...positions.values()].map(([, y]) => y + nodeHeight)) + 24;
    visible.sort((a, b) => positions.get(a.id)[1] - positions.get(b.id)[1] || positions.get(a.id)[0] - positions.get(b.id)[0]);
    return `<div class="diagram-board">
      <p class="diagram-scroll-note">Swipe across to follow the arrows.</p>
      <div class="diagram-scroller" tabindex="0" aria-label="Network diagram">
        <div class="diagram-stage" style="height:${height}px">
          <svg class="diagram-wires" viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" aria-hidden="true">
            <defs>${["", "-active"].map(suffix => `<marker id="network-arrow${suffix}" class="route-arrow${suffix}" markerWidth="14" markerHeight="14" refX="9" refY="7" orient="auto" markerUnits="userSpaceOnUse"><path d="M4 2l5 5-5 5"/></marker>`).join("")}</defs>
            ${paths}
          </svg>
          ${visible.map(node => device(node, positions.get(node.id))).join("")}
        </div>
      </div>
    </div>`;
  }
  return {render};
})();
