// Read-only policy browser and local rule matcher. No connections are made by the checker.
"use strict";
const ACL = (() => {
  const {esc} = U;
  const repo = () => U.safeUrl(ST.S.acl?.repository, "").replace(/\/$/, "");
  const types = {all: "All rules", network: "Network", ssh: "SSH", app: "App capabilities"};
  const form = {src: "", dst: "", proto: "tcp", port: "443", category: "all", filter: ""};
  let checked = null;

  const list = value => Array.isArray(value) ? value.filter(item => typeof item === "string") : [];
  function rules(policy) {
    return [["grants", "Grant"], ["acls", "ACL"], ["ssh", "SSH"]].flatMap(([key, label]) =>
      (Array.isArray(policy[key]) ? policy[key] : []).map((rule, index) => {
        const apps = Object.keys(rule.app || {});
        const category = key === "ssh" ? "ssh" : key === "grants" && !list(rule.ip).length ? "app" : "network";
        const conditional = Boolean(list(rule.srcPosture).length || list(rule.via).length || list(policy.defaultSrcPosture).length);
        return {...rule, label: `${label} ${index + 1}`, category, apps, conditional};
      }));
  }

  function selectorMatches(rule, value, hosts) {
    if (rule === "*") return !value.startsWith("svc:") && value !== "autogroup:internet";
    if (rule === "autogroup:tagged" && value.startsWith("tag:")) return true;
    const resolve = key => (Object.hasOwn(hosts, key) ? hosts[key] : key);
    return resolve(rule) === resolve(value);
  }

  function portMatches(selection, port) {
    return selection.split(",").some(value => {
      if (value === "*") return true;
      const match = value.match(/^(\d+)(?:-(\d+))?$/);
      return match && Number(match[1]) <= port && port <= Number(match[2] ?? match[1]);
    });
  }

  function matchRules(policy, {src, dst, proto, port}) {
    const hosts = policy.hosts || {};
    const protocolNumber = proto === "tcp" ? "6" : "17";
    return rules(policy).filter(rule => {
      if (rule.category !== "network" || !list(rule.src).some(key => selectorMatches(key, src, hosts))) return false;
      if (rule.label.startsWith("ACL")) {
        if (rule.action !== "accept" || (rule.proto && ![proto, protocolNumber].includes(rule.proto))) return false;
        return list(rule.dst).some(target => {
          const split = target.lastIndexOf(":");
          return split >= 0 && selectorMatches(target.slice(0, split), dst, hosts) && portMatches(target.slice(split + 1), port);
        });
      }
      return list(rule.dst).some(key => selectorMatches(key, dst, hosts)) && list(rule.ip).some(capability => {
        const [first, ports] = capability.split(":");
        return ports === undefined ? portMatches(first, port) : [proto, protocolNumber].includes(first) && portMatches(ports, port);
      });
    });
  }

  function selectors(values) {
    return `<span class="acl-selectors">${values.map(value => `<code>${esc(value)}</code>`).join(" ")}</span>`;
  }

  function ruleRow(rule, matches) {
    const transport = rule.category === "ssh" ? [rule.action, ...list(rule.users)] : list(rule.ip);
    const conditions = [...list(rule.srcPosture).map(x => `posture: ${x}`), ...list(rule.via).map(x => `via: ${x}`)];
    return `<li class="acl-rule${matches.has(rule.label) ? " is-match" : ""}" data-acl-category="${rule.category}"${rule.apps.length ? " data-acl-app" : ""}>
      <span class="acl-rule-id">${rule.label}${rule.label.startsWith("ACL") && rule.proto ? `<small>${esc(rule.proto)}</small>` : ""}</span>
      <div class="acl-flow"><div><span class="sr">From </span>${selectors(list(rule.src))}</div><span class="acl-arrow">${K.icon("arrow")}</span>
      <div><span class="sr">To </span>${selectors(list(rule.dst))}</div></div>
      <div class="acl-caps">${selectors([...transport.filter(Boolean), ...rule.apps, ...conditions])}</div>
    </li>`;
  }

  function githubJob(snapshot, key, label) {
    const job = snapshot.jobs?.[key], status = job?.status;
    const names = {success: "Passed", failure: "Failed", skipped: "Skipped", in_progress: "Running", queued: "Queued", cancelled: "Cancelled", timed_out: "Timed out"};
    const text = esc(names[status] || status || (snapshot.jobs ? "Not reported" : "Unavailable"));
    const color = status === "success" ? "" : ["failure", "timed_out"].includes(status) ? "bad" : ["queued", "in_progress"].includes(status) ? "warn" : "idle";
    const statusLabel = `<span class="acl-job-status"><span class="dot ${color}" aria-hidden="true"></span>${text}</span>`;
    return `<div><dt>${label}</dt><dd>${Number.isSafeInteger(job?.run) && repo() ? `<a href="${esc(repo())}/actions/runs/${job.run}" target="_blank" rel="noopener" aria-label="${label}: ${text} on GitHub">${statusLabel}</a>` : statusLabel}</dd></div>`;
  }

  function assertions(tests, key, title) {
    return `<details class="acl-disclosure" data-disclosure="acl-${key}"><summary>${title}<span>${tests.length}</span></summary>
      ${tests.length ? `<ul class="acl-assertions">${tests.map(test => `<li><div>${selectors([test.src])}
      ${Array.isArray(test.dst) ? `${K.icon("arrow")}${selectors(list(test.dst))}` : ""}</div>
      ${list(test.accept).length ? `<div><span class="acl-expect-allow">Expect allow</span>${selectors(list(test.accept))}</div>` : ""}
      ${list(test.deny).length ? `<div><span class="acl-expect-deny">Expect deny</span>${selectors(list(test.deny))}</div>` : ""}</li>`).join("")}</ul>` : `<p class="empty">No cases in this revision.</p>`}</details>`;
  }

  function uniqueOptions(values) {
    return [...new Set(values.filter(x => x && x !== "*"))].sort().map(x => `<option value="${esc(x)}"></option>`).join("");
  }

  function checker(snapshot, allRules, matches) {
    const network = allRules.filter(rule => rule.category === "network");
    const sources = uniqueOptions(network.flatMap(rule => list(rule.src)));
    const destinations = uniqueOptions([...Object.keys(snapshot.policy.hosts || {}), ...network.flatMap(rule =>
      rule.label.startsWith("ACL") ? list(rule.dst).map(dst => dst.slice(0, dst.lastIndexOf(":"))) : list(rule.dst))]);
    const report = checked ? `<div class="acl-result" role="status">
      <b>${matches.length ? `${matches.length} matching ${matches.length === 1 ? "rule" : "rules"}` : "No direct rule match"}</b>
      <span><code>${esc(checked.src)}</code> ${K.icon("arrow")} <code>${esc(checked.dst)}</code> <span>${esc(checked.proto.toUpperCase())} ${esc(checked.port)}</span></span>
      ${matches.length ? `<span>${matches.map(rule => rule.label + (rule.conditional ? " (conditional)" : "")).join(", ")}</span>` : ""}
    </div>` : "";
    return `<section class="acl-check">${K.head("pulse", "What-if check")}
      <form id="acl-check" aria-describedby="acl-scope">
        <label>Source selector<input class="acl-input" id="acl-src" name="src" list="acl-sources" placeholder="tag:example" value="${esc(form.src)}" maxlength="160" required></label>
        <label>Destination selector<input class="acl-input" id="acl-dst" name="dst" list="acl-destinations" placeholder="svc:example" value="${esc(form.dst)}" maxlength="160" required></label>
        <label>Protocol<select class="acl-input" id="acl-proto" name="proto"><option value="tcp">TCP</option><option value="udp"${form.proto === "udp" ? " selected" : ""}>UDP</option></select></label>
        <label>Port<input class="acl-input" id="acl-port" name="port" type="number" min="1" max="65535" value="${esc(form.port)}" required></label>
        <button class="btn primary acl-input" id="acl-submit" type="submit">Check rules</button>
        <datalist id="acl-sources">${sources}</datalist><datalist id="acl-destinations">${destinations}</datalist>
      </form>${report}
      <p id="acl-scope" class="acl-note">Checks selectors and ports only. It doesn’t resolve device membership or send traffic.</p>
    </section>`;
  }

  function view(snapshot, error) {
    const title = () => pageTop("Tailscale ACL", "");
    if (error === "answered 403") return title() + K.card(`<p class="empty">Sign in through Tailscale as a configured owner to view the policy. ${K.settingsLink("access", "Configure Tailscale owners in Settings")}.</p>`);
    if (snapshot?.configured === false) return title() + K.card(`<p class="empty">Access policy repository is not connected. ${K.settingsLink("access-policy", "Set the policy repository in Settings")}.</p>`);
    if (!snapshot?.policy) {
      const message = error || snapshot?.error;
      return title() + K.card(message ? `<p class="empty">${esc(message)} ${K.settingsLink("access-policy", "Open access policy settings")}.</p>` : K.skel());
    }
    const {policy, revision, synced} = snapshot;
    const allRules = rules(policy), matches = checked ? matchRules(policy, checked) : [];
    const matchingLabels = new Set(matches.map(match => match.label));
    const stale = error || Date.now() - new Date(synced).getTime() > 15 * 60000;
    const sourceLink = repo() ? `${repo()}/blob/${encodeURIComponent(revision)}/policy.hujson` : "#";
    const testList = Array.isArray(policy.tests) ? policy.tests : [];
    const sshList = Array.isArray(policy.sshTests) ? policy.sshTests : [];
    const syncTime = new Date(synced);
    const meta = `<span>Read-only</span><span class="${stale ? "acl-stale" : ""}">${stale ? "Stale snapshot. Last synced" : "Synced"} <time datetime="${esc(synced)}" title="${esc(syncTime.toLocaleString())}">${esc(stale ? syncTime.toLocaleString() : U.hhmm(synced))}</time></span>`;
    const link = repo() ? `<a class="btn acl-revision" href="${esc(sourceLink)}" target="_blank" rel="noopener" aria-label="View policy source at ${esc(revision.slice(0, 12))}"><span>source</span><code>${esc(revision.slice(0, 12))}</code>${K.icon("out")}</a>` : `<span class="tag">Policy source not connected</span>`;
    return `${pageTop("Tailscale ACL", `<span class="acl-meta">${meta}</span>`, link)}
    <div class="card acl-policy">${checker(snapshot, allRules, matches)}
    <div class="acl-policy-body">
      <section class="acl-tests">${K.head("shield", "Policy tests", "GitHub Actions")}
        <dl class="acl-jobs">${githubJob(snapshot, "syntax", "Policy syntax")}${githubJob(snapshot, "tests", "Tailscale validation")}${githubJob(snapshot, "apply", "GitHub apply")}</dl>
        <p class="acl-note">For this revision. Live policy isn’t checked.</p>
        ${assertions(testList, "net", "Network assertions")}${assertions(sshList, "ssh", "SSH assertions")}
      </section>
    <section class="acl-rules">${K.head("net", "Rule flows", '<span id="acl-count" role="status"></span>')}
      <div class="acl-filters">
        <select aria-label="Rule type" class="acl-input" id="acl-category" name="category">${Object.entries(types).map(([key, label]) => `<option value="${key}"${form.category === key ? " selected" : ""}>${label}</option>`).join("")}</select>
        <input aria-label="Filter rules" class="acl-input" id="acl-filter" name="filter" type="search" value="${esc(form.filter)}" placeholder="Filter by selector or port">
      </div>
      <div class="acl-flow-head" aria-hidden="true"><span>Rule</span><div class="acl-flow"><span>Source</span><span></span><span>Destination</span></div><span>Access</span></div>
      <ol aria-label="Access rule flows">${allRules.map(rule => ruleRow(rule, matchingLabels)).join("")}</ol>
      <p class="empty" id="acl-no-matches" hidden>No rules match these filters.</p>
    </section>
    </div>
    <details class="acl-disclosure acl-source" data-disclosure="acl-source"><summary>Policy source<span><code>policy.hujson</code></span></summary>
      <pre tabindex="0" aria-label="Raw policy source">${esc(snapshot.source)}</pre>
    </details></div>`;
  }

  function filterRules() {
    const count = document.getElementById("acl-count");
    if (!count) return;
    const rows = [...document.querySelectorAll(".acl-rule")];
    const query = form.filter.trim().toLowerCase();
    for (const row of rows) {
      const category = form.category === "all" || row.dataset.aclCategory === form.category || (form.category === "app" && row.hasAttribute("data-acl-app"));
      row.hidden = !category || !row.textContent.toLowerCase().includes(query);
    }
    const visible = rows.filter(row => !row.hidden).length;
    count.textContent = `${visible} of ${rows.length} rules`;
    document.getElementById("acl-no-matches").hidden = visible !== 0;
  }

  document.addEventListener("input", event => {
    const input = event.target;
    if (!input.matches(".acl-input[name]")) return;
    form[input.name] = input.value;
    if (input.name === "filter" || input.name === "category") filterRules();
  });
  document.addEventListener("submit", event => {
    if (event.target.id !== "acl-check") return;
    event.preventDefault();
    const fields = new FormData(event.target);
    const src = fields.get("src").trim(), dst = fields.get("dst").trim();
    const port = Number(fields.get("port")), proto = fields.get("proto");
    if (!src || !dst || !Number.isInteger(port) || port < 1 || port > 65535 || !["tcp", "udp"].includes(proto)) return;
    checked = {src, dst, port, proto};
    form.category = "network";
    form.filter = "";
    render();
  });

  return {view, filterRules};
})();
