"use strict";
const OverviewSettings = (() => {
  const {S} = ST, {esc} = U;
  const panels = [
    ["Access", "", [], () => null],
    ["Tailscale", "OV_TAILSCALE_ENABLED", ["OV_TAILSCALE_ENABLED"], () => S.network?.tailscale],
    ["Proxmox", "OV_PVE_URL", ["OV_PVE_URL", "OV_PVE_TOKEN"], () => S.network?.proxmox],
    ["Aperture", "OV_APERTURE_URL", ["OV_APERTURE_URL"], () => S.u24],
    ["Azure costs", "OV_AZ_SUBSCRIPTION", ["OV_AZ_TENANT", "OV_AZ_CLIENT_ID", "OV_AZ_CLIENT_SECRET", "OV_AZ_SUBSCRIPTION"], () => S.azure],
    ["Checkmk", "OV_CMK_URL", ["OV_CMK_URL", "OV_CMK_USER", "OV_CMK_SECRET"], () => S.checkmk],
    ["Service status board", "OV_STATUS_URL", ["OV_STATUS_URL"], () => S.status],
    ["Agents dashboard", "OV_AGENTS_URL", ["OV_AGENTS_URL"], () => S.agents],
    ["Access policy", "OV_ACCESS_POLICY_REPO", ["OV_ACCESS_POLICY_REPO"], () => S.acl],
  ];
  const draft = new Map(), results = new Map();
  let hosts = null, editor = -1, message = "", hostMessage = "", savingHosts = false;

  function panelId(group) {
    return group.toLowerCase().replaceAll(" ", "-");
  }

  function isAdvanced(entry) {
    return entry.advanced || entry.restart || entry.readonly ||
      S.settings.settings[`${entry.key}__environment`];
  }

  async function send(path, data) {
    const response = await fetch(path, {
      method: "POST", headers: {"Content-Type": "application/json", "X-CSRF-Token": S.auth?.csrf || ""},
      body: JSON.stringify(data),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "The request failed.");
    return result;
  }

  function signIn() {
    return `${pageTop("Sign in", "Enter the token from the admin token file named in the startup output.")}
      <section class="card setup">
        ${S.auth?.identity_headers_ignored ? "<p>Tailscale identity headers were ignored. Review Settings → Access → Trust Tailscale identity headers after signing in.</p>" : ""}
        <form id="sign-in-form" class="setting-grid">
        <label>Admin token<input name="token" type="password" required autocomplete="current-password"></label>
        <div><button class="btn primary" type="submit">Sign in</button></div>
      </form><p id="sign-in-message" role="status"></p></section>`;
  }

  function field(entry, value) {
    const key = entry.key, fixed = entry.readonly || S.settings.settings[`${key}__environment`];
    const secret = entry.type === "secret";
    const actual = draft.get(key) ?? (secret ? "" : Array.isArray(value) ? value.join(", ") : value);
    const sharedLogin = key === "OV_OWNER_LOGINS" && S.settings.settings.DASH_OWNER_LOGIN;
    const inherited = sharedLogin && !String(actual || "").split(",").some(login => login.trim() === sharedLogin)
      ? ` <span>The shared owner ${esc(sharedLogin)} is also accepted. Manage that login in the agents dashboard.</span>` : "";
    const disabled = fixed ? " disabled" : "";
    const helpId = "setting-help-" + key;
    const help = `<small id="${helpId}">${esc(entry.help)}${fixed ? " Set by the environment." : ""}${inherited}</small>`;
    if (entry.type === "bool") {
      return `<div><label class="setting-check"><input name="${key}" type="checkbox" aria-describedby="${helpId}"${actual === true ? " checked" : ""}${disabled}>${esc(entry.label)}</label>${help}</div>`;
    }
    const type = {int: "number", url: "url", secret: "password"}[entry.type] || "text";
    return `<div><label><span id="setting-label-${key}">${esc(entry.label)}</span><input name="${key}" aria-labelledby="setting-label-${key}" aria-describedby="${helpId}" type="${type}" value="${esc(actual)}"${disabled}
      ${secret ? 'autocomplete="new-password"' : ""} ${secret && value?.set ? 'placeholder="Saved"' : ""}>${help}</label>
      ${secret && value?.set && !fixed ? `<label class="setting-check"><input type="checkbox" name="clear-${key}"${draft.get(`clear-${key}`) ? " checked" : ""}>Remove saved secret</label>` : ""}</div>`;
  }

  function connectionState(group, key, requirements, getSource) {
    if (results.has(key)) return results.get(key);
    if (!key) {
      const {auth, login} = S.auth;
      return {status: auth === "tailscale" ? "Signed in via Tailscale" : "Signed in with the admin token",
              detail: auth === "tailscale" ? login : ""};
    }
    if (requirements.some(name => {
      const value = S.settings.settings[name];
      return typeof value === "object" ? !value?.set : !value;
    })) return {status: "Not connected"};
    const errorKey = {"Aperture": "u24", "Azure costs": "azure", "Checkmk": "checkmk",
      "Service status board": "status", "Agents dashboard": "agents", "Access policy": "acl"}[group];
    const source = getSource();
    if (source?.error || S.err[errorKey] && S.err[errorKey] !== "answered 403") return {status: "Problem"};
    return {status: source && source.configured !== false ? "Connected" : "Ready to test"};
  }

  function panel([group, key, requirements, getSource]) {
    const result = connectionState(group, key, requirements, getSource);
    const tone = {Connected: "ok", Problem: "bad"}[result.status] || "";
    const fields = S.settings.schema.filter(entry => entry.group === group && entry.key !== "DASH_OWNER_LOGIN" && !isAdvanced(entry));
    return `<section class="card settings-group">
      <div class="settings-heading"><h2 id="settings-${panelId(group)}" tabindex="-1">${group}</h2><span class="tag ${tone}" role="status">${esc(result.status)}${result.detail ? ` · ${esc(result.detail)}` : ""}</span>
      ${key ? `<button class="btn" type="button" data-test-setting="${key}"${result.status === "Testing…" ? " disabled" : ""}>Test connection<span class="sr"> to ${group}</span></button>` : ""}</div>
      ${fields.length ? `<div class="setting-grid">${fields.map(entry => field(entry, S.settings.settings[entry.key])).join("")}</div>` : ""}</section>`;
  }

  const listFields = new Set(["probes"]);
  function hostEditor(host) {
    const text = (key, label, options = "") => `<label>${label}<input data-host-key="${key}" value="${esc(listFields.has(key) ? (host[key] || []).join(", ") : host[key])}" ${options}></label>`;
    const options = (rows, current) => rows.map(([value, label]) =>
      `<option value="${esc(value)}"${value === current ? " selected" : ""}>${esc(label)}</option>`).join("");
    const parent = hosts.filter((_, index) => index !== editor).map(row => [row.id, row.label]);
    const featured = new Set(host.featured || []);
    const choices = [["services", "Feature as service host on Overview and Status"], ["agents", "Feature as agent host on Overview and Status"]];
    return `<div class="host-editor" id="host-editor">
      <div class="host-editor-head"><strong>Edit host</strong><button class="btn" type="button" data-host-close>Done editing</button></div>
      <div class="setting-grid">
        ${text("id", "ID", 'maxlength="80"')}${text("label", "Label", 'maxlength="160"')}
        ${text("kind", "Kind", 'maxlength="40" placeholder="host, device, service, VM"')}${text("role", "Role", 'maxlength="200"')}
        ${text("sub", "Map subtitle", 'maxlength="200"')}${text("ts", "Tailscale name", 'maxlength="200"')}
        ${text("probes", "TCP probes", 'placeholder="host:port, [IPv6]:port"')}${text("monitor", "Checkmk hostname", 'maxlength="200"')}
        ${text("check", "Service check name", 'maxlength="200"')}${text("vmid", "Proxmox VM ID", 'inputmode="numeric"')}
        ${text("pve_node", "Proxmox node name", 'maxlength="80"')}
        <label>Proxmox resource type<select data-host-key="guest">${options([["", "Any"], ["qemu", "VM"], ["lxc", "Container"], ["node", "Node"]], host.guest || "")}</select></label>
        <label>Parent host or site<select data-host-key="parent">${options([["", "None"], ...parent], host.parent || "")}</select></label>
        <label>Expected online<select data-host-key="expect">${options([["", "Unspecified"], ["always", "Always"], ["sometimes", "Sometimes"]], host.expect || "")}</select></label>
      </div>
      <fieldset class="host-options"><legend>Display and checks</legend>
        <label class="setting-check"><input type="checkbox" data-host-key="show_map"${host.show_map !== false ? " checked" : ""}>Show on the network diagram</label>
        <label class="setting-check"><input type="checkbox" data-host-key="local_checks"${host.local_checks ? " checked" : ""}>Show other service checks under this host</label>
        ${choices.map(([role, label]) => `<label class="setting-check"><input type="checkbox" data-host-role="${role}"${featured.has(role) ? " checked" : ""}>${label}</label>`).join("")}
      </fieldset>
    </div>`;
  }

  function picker(type, label, items) {
    return `<label>${label}<select data-host-picker="${type}"${items.length ? "" : " disabled"}>
      <option value="">${items.length ? "Choose a discovered device…" : "No devices available"}</option>
      ${items.map(([value, name]) => `<option value="${esc(value)}">${esc(name)}</option>`).join("")}</select></label>`;
  }

  function hostSection() {
    if (!S.hosts) return K.card(K.head("server", "Hosts") + (S.err.hosts ? `<p>${esc(S.err.hosts)}</p>` : K.skel(3)));
    hosts ??= structuredClone(S.hosts.topology.hosts || []);
    const seenPeers = new Set(hosts.map(host => ST.shortName(host.ts)));
    const peers = (S.hosts.discovery.tailscale || []).filter(peer => !seenPeers.has(ST.shortName(peer.dns)));
    const proxmox = (S.hosts.discovery.proxmox || []).filter(row => !hosts.some(host => ST.matchesResource(host, row)));
    return `<section class="card settings-group" id="hosts"${savingHosts ? " inert" : ""}><div class="settings-heading"><h2 id="settings-hosts" tabindex="-1">Hosts</h2>
      <button class="btn" type="button" data-add-host>Add host</button></div>
      <div class="setting-grid settings-pickers">
        ${picker("tailscale", "Add from Tailscale", peers.map(peer => [peer.dns, peer.dns]))}
        ${picker("proxmox", "Add from Proxmox", proxmox.map(row => [ST.resourceId(row), row.name || row.node || `Guest ${row.vmid}`]))}
      </div>
      ${editor >= 0 && hosts[editor] ? hostEditor(hosts[editor]) : ""}
      ${hosts.length ? `<ul class="settings-host-list">${hosts.map((host, i) => `<li><div><strong>${esc(host.label || host.id)}</strong><small>${esc(host.role || host.kind || host.id)}</small></div>
        <button type="button" class="btn" data-edit-host="${i}">Edit<span class="sr"> ${esc(host.label)}</span></button>
        <button type="button" class="btn" data-remove-host="${i}">Remove<span class="sr"> ${esc(host.label)}</span></button></li>`).join("")}</ul>` :
        '<p class="empty">No saved hosts. The Network page can show devices discovered by Tailscale and Proxmox.</p>'}
      <button class="btn primary" type="button" data-save-hosts>Save hosts</button>
      <p id="hosts-message" role="status">${esc(hostMessage)}</p></section>`;
  }

  function view() {
    if (!S.auth?.can_write && S.auth) return signIn();
    if (!S.settings) return pageTop("Settings", "") + K.card(S.err.settings ? `<p>${esc(S.err.settings)}</p>` : K.skel(5));
    return `${pageTop("Settings", "Manage service connections, access and hosts.")}
      <form id="settings-form">${panels.map(panel).join("")}${advancedControls()}<div class="settings-save">
      <button class="btn primary" type="submit">Save settings</button>
      <p id="settings-message" role="status">${esc(message)}</p></div></form>${hostSection()}`;
  }

  function advancedControls() {
    const controls = S.settings.schema.filter(entry => entry.key !== "DASH_OWNER_LOGIN" && isAdvanced(entry));
    return controls.length ? `<details class="card settings-group settings-advanced" data-disclosure="settings-advanced">
      <summary>Advanced</summary><div class="setting-grid">${controls.map(entry => field(entry, S.settings.settings[entry.key])).join("")}</div>
    </details>` : "";
  }

  function openEditor(index) {
    editor = index;
    render();
    document.querySelector('#host-editor [data-host-key="label"]')?.focus();
  }

  function addHost(fields) {
    const base = String(fields.id || "host").toLowerCase().replace(/[^a-z0-9_.:-]/g, "-")
      .replace(/^[^a-z0-9]+/, "").slice(0, 70) || "host";
    let id = base, suffix = 2;
    while (hosts.some(row => row.id === id)) id = `${base}-${suffix++}`;
    hosts.push({label: "New host", kind: "host", ...fields, id});
    openEditor(hosts.length - 1);
  }

  document.addEventListener("input", event => {
    const target = event.target;
    if (target.closest("#settings-form") && target.name) {
      draft.set(target.name, target.type === "checkbox" ? target.checked : target.value);
    }
    if (editor < 0) return;
    const {hostKey, hostRole} = target.dataset;
    if (hostRole) {
      const roles = new Set(hosts[editor].featured || []);
      if (target.checked) roles.add(hostRole);
      else roles.delete(hostRole);
      hosts[editor].featured = [...roles];
    }
    if (!hostKey) return;
    const host = hosts[editor];
    if (hostKey === "id") {
      for (const child of hosts) if (child.parent === host.id) child.parent = target.value;
    }
    host[hostKey] = listFields.has(hostKey) ? target.value.split(",").map(part => part.trim()).filter(Boolean)
      : target.type === "checkbox" ? target.checked : target.value;
  });

  document.addEventListener("change", event => {
    const picker = event.target;
    if (!picker.dataset.hostPicker || !picker.value) return;
    if (picker.dataset.hostPicker === "tailscale") {
      addHost({id: ST.shortName(picker.value), label: ST.shortName(picker.value), ts: picker.value, kind: "device"});
    } else {
      const row = S.hosts.discovery.proxmox.find(item => ST.resourceId(item) === picker.value);
      if (row) addHost({id: ST.resourceId(row), label: row.name || row.node || `Guest ${row.vmid}`, kind: row.type,
        vmid: row.vmid, guest: row.type, pve_node: row.node});
    }
  });

  document.addEventListener("click", async event => {
    const button = event.target.closest("button");
    if (!button || button.disabled) return;
    const {editHost, removeHost, testSetting} = button.dataset;
    if (button.hasAttribute("data-add-host")) return addHost({});
    if (editHost !== undefined) return openEditor(Number(editHost));
    if (button.hasAttribute("data-host-close")) {
      const index = editor;
      editor = -1;
      render();
      document.querySelector(`[data-edit-host="${index}"]`)?.focus();
    }
    if (removeHost !== undefined) {
      const [removed] = hosts.splice(Number(removeHost), 1);
      for (const row of hosts) if (row.parent === removed.id) delete row.parent;
      editor = -1;
      hostMessage = "Host removed from the draft. Save hosts to apply.";
      render();
      document.querySelector("[data-add-host]")?.focus();
    }
    if (button.hasAttribute("data-save-hosts")) {
      if (savingHosts) return;
      savingHosts = true;
      document.getElementById("hosts").inert = true;
      try {
        const data = await send("/api/hosts", {hosts});
        S.hosts.topology = data.topology;
        hosts = structuredClone(data.topology.hosts);
        await ST.refresh(["network"]);
        hostMessage = "Hosts saved.";
      } catch (error) {
        hostMessage = error.message;
      }
      savingHosts = false;
      render();
      document.getElementById("hosts")?.removeAttribute("inert");
      document.querySelector("[data-save-hosts]")?.focus();
    }
    if (testSetting) {
      button.disabled = true;
      results.set(testSetting, {status: "Testing…"});
      render();
      try {
        results.set(testSetting, await send("/api/test", {key: testSetting}));
      } catch (error) {
        results.set(testSetting, {status: "Problem", detail: error.message});
      }
      render();
      document.querySelector(`[data-test-setting="${testSetting}"]`)?.focus();
    }
  });

  document.addEventListener("submit", async event => {
    const form = event.target;
    if (form.id === "sign-in-form") {
      event.preventDefault();
      try {
        S.auth = await send("/api/sign-in", {token: new FormData(form).get("token")});
        if (cur() !== "settings") location.hash = "#/settings";
        await tick(false);
      } catch (error) {
        document.getElementById("sign-in-message").textContent = error.message;
      }
    }
    if (form.id === "settings-form") {
      event.preventDefault();
      const updates = {};
      for (const entry of S.settings.schema) {
        const {key, type} = entry;
        if (key === "DASH_OWNER_LOGIN" || entry.readonly || S.settings.settings[`${key}__environment`]) continue;
        if (type === "secret") {
          if (draft.get(key)) updates[key] = draft.get(key);
          else if (draft.get(`clear-${key}`)) updates[key] = "";
        } else if (draft.has(key)) {
          updates[key] = draft.get(key);
        }
      }
      if (!Object.keys(updates).length) {
        message = "No settings changed.";
        render();
        return;
      }
      const button = form.querySelector('button[type="submit"]');
      button.disabled = true;
      try {
        S.settings = await send("/api/settings", {settings: updates});
        draft.clear();
        results.clear();
        message = "Settings saved.";
        await refreshAuth();
        if (S.auth?.can_write) await ST.refresh(["hosts", "network"]);
      } catch (error) {
        message = error.message;
      }
      render();
      button.disabled = false;
      document.querySelector('#settings-form button[type="submit"]')?.focus();
    }
  });

  return {view, signIn};
})();
