# Homelab overview

Homelab Overview is a Python 3.11+ dashboard for optional status, agent, cost, monitoring and network sources. It uses the standard library and needs no build step.

## Start

From a clone, run `python3 overview/overview.py`. For a flat deployment, put the repository's `settings.py` and `access.py` beside `overview.py`, `sources.py`, `index.html`, `ui/`, and `static/`.

Open `http://127.0.0.1:8792`. The server prints the path to `admin.token` at startup. Read the token on the host and enter it in the sign-in form. Settings use `~/.config/homelab-dashboard/env` by default. Set `HOMELAB_ENV_FILE` to keep using an existing env file or run with an isolated configuration. Values set directly in the service environment are shown as read-only. The optional systemd unit uses the default env file.

Set the exact owner logins and any trusted proxy IPs in Settings. Enable **Trust Tailscale identity headers** only when Tailscale Serve or a trusted proxy is the only path to the listener. Local programs can fake these headers. The ACL page requires a matching trusted Tailscale owner login. To recover access or manage Settings and Hosts, sign in directly on the loopback address using the admin token file named in the startup output. To allow anonymous loopback reads explicitly, set `OV_ALLOW_ANON=true` in the service environment.

## Connect sources

- **Tailscale** reads device discovery from `tailscale status --json` after you enable it. Sign in to Tailscale on the overview host first.
- **Proxmox** uses the web interface base URL and a read-only API token with the PVEAuditor role. It reads CPU utilization, memory use and state from `cluster/resources` for nodes, VMs and containers. Use a trusted certificate or configure the environment-only `OV_PVE_CA_FILE`. The optional Allow self-signed switch disables certificate and hostname verification.
- **Checkmk** uses a site URL and read-only automation account. Its reported CPU and memory values take precedence over Proxmox values for matching hosts.
- **Aperture** uses the admin interface base URL. Use the optional bearer token when required.
- **Azure costs** uses a service principal with Cost Management Reader. The grant dates and amount are optional. Azure billing is cached locally.
- **Service status board** reads `/services` and `/logs` from the configured URL. **Agents dashboard** reads `/api/status` and subscription limits from the agents app. Its optional browser URL controls where the overview links. When both apps share this host and env file, set the agents URL to `http://127.0.0.1:8790`. The agents dashboard creates a read-only `service.token` next to the env file, which overview reads automatically for loopback connections. For a separate trusted host, use an HTTPS agents URL and set `OV_AGENTS_TOKEN` to the service token. The token authorizes only the two data endpoints.
- **Access policy** uses a GitHub repository URL and a locally synced policy snapshot. See the sync instructions below.

Save each connection before you use its Test connection button. Missing connections appear as **Not connected**.

## Topology and hosts

The default topology file is `topology.json` next to the settings file. Start with `topology.example.json` or let the Network page show devices discovered by Tailscale and Proxmox. Use Settings → Hosts to add devices from either source, edit or remove them, and choose the hosts featured on Overview and Status. Host saves retain one previous copy as `topology.json.bak`.

Host entries use a unique `id` and `label`. Optional fields include `kind`, `role`, `sub` for map subtitles, `ts` for the Tailscale name, `probes` for TCP targets, `monitor` for a Checkmk hostname, `check` for a service check, `vmid`, `guest` for Proxmox resource type, `pve_node`, `parent`, `featured`, and `show_map`. Probes accept a DNS name or IPv4 followed by a port, or bracketed IPv6 such as `[2001:db8::10]:443`.

Edges use `from`, `to`, and `label`, with optional `via` text, `inferred`, `show_map`, and `ports` for diagram routing. The port hints are pixels from the top of each card, with an optional horizontal lane as a third value. A host can specify a `pos` as `[x, y]`; the map places other hosts automatically. `exclude_peers` lists Tailscale short names to omit.

For existing installs, set `OV_TOPOLOGY` to a topology file outside the clone. Existing nested `groups` and `nodes` can be read and are converted to `hosts` on save. Enable Tailscale and review the Proxmox TLS settings when migrating.

## Access policy snapshot

For a GitHub-backed policy, set `OV_ACCESS_POLICY_REPO` in Settings. Run `python3 overview/deploy/sync_acl.py` from the clone on a host with `gh` authenticated for read access. The helper reads `policy.hujson` from `main`, includes applicable workflow job results, and writes a mode-0600 snapshot under `${XDG_CACHE_HOME:-~/.cache}/homelab-overview`. Point the sample timer at the clone to refresh periodically. To sync from a separate host, set the optional environment variable `OV_ACL_SYNC_TARGET` to an SSH destination. This helper reads the repository and writes the snapshot. The dashboard's rule checker runs locally in the browser.
