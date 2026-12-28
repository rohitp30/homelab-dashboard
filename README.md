# Homelab Dashboard

A customizable, self-hosted homelab dashboard template for bringing service health, hosts, costs, and GitHub agent work into one place. It runs from a Python checkout with no frontend build step, so you can start with the included example and adapt the services, hosts, widgets, labels, and layout to your own homelab.

![Homelab overview showing host metrics, service checks, spending, and agent activity](docs/images/overview.png)

<details>
<summary>More screenshots</summary>

![Status page showing service checks and Proxmox guest utilization](docs/images/status.png)

![Spend page showing Azure billing, Aperture estimates, and subscription limits](docs/images/spend.png)

![Network map showing a gateway, hosts, and Proxmox guests](docs/images/network.png)

![Agents Today page showing a running task, a queued task, and recent outcomes](docs/images/agents.png)

</details>

## What is included

- **Agents Dashboard** shows agent runs, drafts, escalations, model management, estimated costs, and supported account usage limits. The GitHub agent loop and external services are optional.
- **Homelab Overview** combines service checks, Tailscale peers, Proxmox guests, spending, and agent activity. It can read from Agents Dashboard, or run independently.
- Both apps use Python 3.11+ and the standard library. The included configuration reflects one homelab as a reference example, not a required setup.

## Quick start

Prerequisites are Python 3.11 or newer and a local checkout. There are no third-party Python packages or frontend build tools required.

```sh
git clone https://github.com/rohitp30/homelab-dashboard.git "$HOME/homelab-dashboard"
cd "$HOME/homelab-dashboard"
python3 dashboard.py
```

1. Open [http://127.0.0.1:8790/](http://127.0.0.1:8790/).
2. Read the admin token from the path printed at startup. The default path is `~/.config/homelab-dashboard/admin.token`.
3. Sign in, open **Settings**, and save only the integrations you use. **Today** lists the remaining setup steps for the optional GitHub agent loop.
4. Start the overview in another terminal when you want it:

   ```sh
   python3 overview/overview.py
   ```

   Open [http://127.0.0.1:8792/](http://127.0.0.1:8792/) and use the admin token path printed for that app. Configure connections in **Settings** and hosts in **Settings → Hosts**.

To explore the interface without external services, run `python3 demo.py`. It starts both apps with synthetic data, temporary state, and the loopback URLs printed at startup. Stop it with Ctrl+C. Demo ports are separate from the normal 8790 and 8792 listeners.

## Make it yours

Start with the included settings UI, then use the files below when you need repeatable or service-level configuration.

- **Connections and access**. Configure Agents Dashboard integrations under **Settings**, including Tailscale, Aperture, Azure Foundry, Poke notifications, GitHub, and agent roles. Configure Overview sources under **Settings**, including Tailscale, Proxmox, Checkmk, Aperture, Azure costs, service status, Agents Dashboard, and access policy. The complete key lists are in [deploy/env.example](deploy/env.example) and [overview/deploy/env.example](overview/deploy/env.example).
- **Environment file**. Dashboard Settings writes `KEY=value` entries to `~/.config/homelab-dashboard/env` with mode 0600. Set `HOMELAB_ENV_FILE` before startup to use another location. Values supplied directly by the process environment remain read-only in Settings.
- **Hosts and network map**. Edit hosts in **Settings → Hosts**, or create `topology.json` beside the settings file using [overview/topology.example.json](overview/topology.example.json) as a starting point. Set `OV_TOPOLOGY` for a different path. Hosts support labels, roles, Tailscale names, TCP probes, Checkmk names, Proxmox guests, featured pages, map visibility, positions, and edges.
- **Account labels**. Set **Settings → AI agents → Subscription account aliases** or `DASH_ACCOUNT_ALIASES` to map the part of an email before `@` to a display label.
- **Branding and layout**. The UI is served directly from the repository. Edit [index.html](index.html), [overview/index.html](overview/index.html), and the related files under [overview/ui](overview/ui) to tailor labels, cards, navigation, and presentation.
- **Agent loop**. Follow [agent/README.md](agent/README.md) to choose repositories, roles, harnesses, models, and posting behavior. Keep draft mode enabled while adapting the trust settings.

Leave unused integration values empty. Keep credentials in the environment file or Settings instead of committing them.

## Architecture and project structure

- `dashboard.py` starts Agents Dashboard on `127.0.0.1:8790` by default.
- `overview/overview.py` starts Homelab Overview on `127.0.0.1:8792` by default.
- `models_service.py` is an optional Azure Foundry service on `127.0.0.1:8791`.
- `settings.py` provides shared file-backed settings, access control, secrets, and topology paths.
- `index.html`, `overview/index.html`, and `overview/ui/` contain the no-build browser interfaces.
- `agent/` contains the optional GitHub polling and draft workflow.
- `deploy/` and `overview/deploy/` contain environment examples, systemd units, and the access-policy sync helper.
- `demo.py` runs both apps against local synthetic fixtures.

## Optional integrations

The included reference setup uses some or all of these integrations. Each is optional.

### Tailscale

Keep the dashboard bound to loopback and publish it with Tailscale Serve or a trusted proxy. In **Settings → Access**, set the owner login and enable **Trust Tailscale identity headers** only when Serve or the proxy is the only path to the listener. Any program on the dashboard host can fake these headers. If you lose access, use the loopback URL and the admin token file.

```sh
tailscale serve --bg http://127.0.0.1:8790
tailscale serve status
tailscale serve --bg --https=8443 http://127.0.0.1:8792
```

The tailnet access rules control who can reach the published URLs. Set **Public URL** when notifications need a browser address. See the [Tailscale Serve reference](https://tailscale.com/docs/reference/tailscale-cli/serve).

### Aperture, Azure Foundry, and models service

Enter the relevant Aperture URL in Agents Dashboard or Overview Settings. For Azure Foundry, configure the subscription, resource group, and account in Agents Dashboard Settings. The optional [models service setup](deploy/models-svc/SETUP.md) keeps Foundry credentials in a separate process or host. Its default local port is 8791.

### Proxmox and monitoring sources

Use a read-only Proxmox API token with the `PVEAuditor` role, then configure Proxmox in Overview Settings. Overview can also read Tailscale discovery, Checkmk, Azure costs, a service status board, an Agents Dashboard endpoint, and a GitHub-backed access-policy snapshot. The detailed source behavior and TLS settings are in the [overview guide](overview/README.md).

### GitHub agent loop

The optional loop uses GitHub CLI and OpenCode profiles to poll selected repositories, save drafts, and optionally publish after review. Configure trusted users, repositories, roles, and posting in the dashboard and [agent loop guide](agent/README.md). A write agent can execute code under its service account, so keep repository access and auto-posting restricted.

## Run as systemd user services

The templates assume the checkout is `~/homelab-dashboard` and `/usr/bin/python3` is Python 3.11 or newer. Stop foreground copies first.

```sh
install -Dm644 deploy/gh-agent-dashboard.service \
  "$HOME/.config/systemd/user/gh-agent-dashboard.service"
systemctl --user daemon-reload
systemctl --user enable --now gh-agent-dashboard.service
journalctl --user -u gh-agent-dashboard.service -n 30
```

Install the overview unit with a drop-in that points to this checkout:

```sh
install -Dm644 overview/deploy/homelab-overview.service \
  "$HOME/.config/systemd/user/homelab-overview.service"
mkdir -p "$HOME/.config/systemd/user/homelab-overview.service.d"
cat > "$HOME/.config/systemd/user/homelab-overview.service.d/checkout.conf" <<'UNIT'
[Service]
ExecStart=
ExecStart=/usr/bin/python3 %h/homelab-dashboard/overview/overview.py
UNIT
systemctl --user daemon-reload
systemctl --user enable --now homelab-overview.service
journalctl --user -u homelab-overview.service -n 30
```

Install the optional GitHub polling timer separately using [agent/README.md](agent/README.md).

## Access and security

Both dashboards listen on loopback by default and ignore Tailscale identity headers until explicitly enabled. An admin-token session can manage settings. Keep the admin token, environment file, service tokens, and webhook credentials private. Use HTTPS for remote integrations that receive credentials. Loopback HTTP is suitable for same-host services.

The **Allow credentials over insecure HTTP** setting (`DASH_ALLOW_INSECURE_HTTP`) is a compatibility option that can expose credentials and authenticated request data to anyone on the network path. Keep both web apps, the models service, and webhook endpoints off the public internet. Use Tailscale Serve with restrictive tailnet rules. A write agent runs code under its service account, and the GitHub wrapper can publish with the permissions of its GitHub CLI account.

For the full security model and private vulnerability reporting, read [SECURITY.md](SECURITY.md) and the [agent loop trust model](agent/README.md).

## Limits

Agent costs are estimates matched by time and model against Aperture session data available to the dashboard. Subscription usage limits depend on the supported accounts reported by the local Orchestrator API. The combined Codex display averages matching account percentages equally. Service checks describe configured sources and probes.

## Development

```sh
python3 -m unittest discover -s tests
python3 -m compileall -q .
python3 tools/check_private.py
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for contribution guidance.

## License

[MIT](LICENSE). Bundled fonts have separate [third-party notices](THIRD_PARTY.md).
