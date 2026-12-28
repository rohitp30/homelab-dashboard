# Homelab Dashboard

Homelab Dashboard is a pair of self-hosted web apps for following GitHub agent
work and checking the services and machines in a homelab. Both apps run on
Python 3.11 or later using the standard library, with no frontend build step.

![Homelab overview showing host metrics, service checks, spending, and agent activity](docs/images/overview.png)

<details>
<summary>More screenshots</summary>

![Status page showing service checks and Proxmox guest utilization](docs/images/status.png)

![Spend page showing Azure billing, Aperture estimates, and subscription limits](docs/images/spend.png)

![Network map showing a gateway, hosts, and Proxmox guests](docs/images/network.png)

![Agents Today page showing a running task, a queued task, and recent outcomes](docs/images/agents.png)

</details>

## What you get

- **Agents dashboard** shows what the GitHub agent loop is doing, what finished,
  and what needs attention. Optional connections add live sessions, model
  management, estimated costs, and subscription usage limits.
- **Homelab overview** brings service checks, tailnet peers, Proxmox guests,
  spending, and a summary of agent work into one view. It can read from the
  agents dashboard when both are installed. Each app can run on its own.

## Five-minute quick start

```sh
git clone https://github.com/rohitp30/homelab-dashboard.git "$HOME/homelab-dashboard"
cd "$HOME/homelab-dashboard"
python3 dashboard.py
```

If you're cloning a fork, use its HTTPS clone URL since the repository name may differ.

1. Open [http://127.0.0.1:8790/](http://127.0.0.1:8790/).
2. Open the admin token file shown at startup. It is
   `~/.config/homelab-dashboard/admin.token` with the default configuration.
   Paste the token into the sign-in form.
3. Open **Settings**. Save only the integrations you intend to use. **Today**
   shows the remaining steps for setting up the optional GitHub agent loop.
4. To start the overview, open another terminal in the same checkout and run
   `python3 overview/overview.py`. Open [http://127.0.0.1:8792/](http://127.0.0.1:8792/)
   and use the admin token from the path printed for that app. Open **Settings**
   to connect sources and **Settings → Hosts** to add hosts.

To try both apps with invented runs, hosts, and costs, run `python3 demo.py`
and open the two loopback URLs printed at startup. Sign in to Agents with the
demo admin token file named in the startup output. The demo uses temporary
state and local fixtures. Stop it with Ctrl+C.

## Optional integrations

### Tailscale

On the agents dashboard host, sign in to Tailscale and keep the dashboard
bound to loopback. In **Settings → Access**, set **Owner login** to the login
shown in the Tailscale admin console. On the dashboard host, run:

```sh
tailscale serve --bg http://127.0.0.1:8790
tailscale serve status
```

Once Serve or a trusted proxy is the only path to the listener, enable
**Trust Tailscale identity headers** in **Settings → Access**
(`DASH_TRUST_TAILSCALE_HEADERS`). Any program on the dashboard host can fake
these headers. If you lose access, open the dashboard directly on its
loopback address and use the admin token file named in the startup output.

Open the HTTPS address printed by Serve. Your tailnet's access rules determine
who can reach that address. Set **Public URL** to that address if you use
dashboard notifications. To serve the overview through the same node, use a
separate HTTPS port and configure its owner logins as described in the
overview Settings. Enable **Discover Tailscale devices** there to show peers.
For an overview listening on its default port:

```sh
tailscale serve --bg --https=8443 http://127.0.0.1:8792
```
[Tailscale Serve reference](https://tailscale.com/docs/reference/tailscale-cli/serve)

### Aperture

In the agents dashboard, enter your Aperture API base URL under
**Settings → Aperture**. The request comes from the dashboard host, so grant
that machine's Tailscale identity the needed Aperture access. Set the optional
Aperture login filter to restrict which sessions are used for agent cost
estimates. Save the endpoint before using **Test connection**. In the overview,
enter the Aperture admin base URL and any required token under
**Settings → Aperture**.

### Azure Foundry

Install Azure CLI on the machine making Foundry calls. Sign in there with an
Azure identity scoped to the Foundry resource. In **Settings → Azure Foundry**,
enter the subscription, resource group, and account name from the Azure portal.
If you use Aperture with Foundry, enter its provider name for the resource.
The **Models** page reads the configured resource and can create or remove
model deployments if the Azure identity has permission. A separate
[models service](deploy/models-svc/SETUP.md) is optional. To use it, save its URL
and token under **Azure Foundry**. Azure billing in the overview is a separate
optional connection described in the [overview guide](overview/README.md).

### Proxmox and the overview

Make a read-only API token with the access needed to list hosts and guests,
such as `PVEAuditor` on the relevant scope. In the overview, enter the web
interface URL and token under **Settings → Proxmox**, then save and test the
connection. Under **Settings → Hosts**, select discovered devices or add
hosts manually. The optional
[example topology](overview/topology.example.json) shows the file format.
Save a file as `topology.json` beside the settings file to start with a
hand-written layout. See the [overview guide](overview/README.md) for service
checks, TLS settings, and the optional agents dashboard endpoint.

### Orchestrator and OpenCode

The optional GitHub loop needs GitHub CLI signed in on its host and an
OpenCode installation with the provided profiles. Use the
[GitHub agent loop guide](agent/README.md) to install the profiles and timer.
In dashboard settings, choose the read, write, and swarm roles and add an
explicit repository. Start in draft mode. The read role uses OpenCode.
The local OpenCode runner can run without Orchestrator. To see live
Orchestrator sessions, start Orchestrator on the dashboard host, sign in to
the accounts you want to use, and select the Orchestrator runner under
**Settings**. Set a model and, where applicable, an account and effort for
each role. The usage limits view shows limits for supported signed-in
Orchestrator accounts.

To customize the labels shown on the overview's **Spend** page, open
**Settings → AI agents** in the agents dashboard and enter a JSON object
under **Subscription account aliases**. Each key is the part of an email
address before `@`, matched case-insensitively. You can also set
`DASH_ACCOUNT_ALIASES` in the settings file:

```dotenv
DASH_ACCOUNT_ALIASES='{"demo-builder":"Build account","demo-reviewer":"Review account"}'
```

`demo-builder@example.com` appears as **Build account**. An account without
a matching alias uses its email local part, or a plan label when no email is
available. Labels can be visible to dashboard readers.

## Run as systemd user services

The templates below assume the checkout is at `~/homelab-dashboard` and
`/usr/bin/python3` is Python 3.11 or later. Stop any foreground copy first.
Run from the repository root:

```sh
install -Dm644 deploy/gh-agent-dashboard.service \
  "$HOME/.config/systemd/user/gh-agent-dashboard.service"
systemctl --user daemon-reload
systemctl --user enable --now gh-agent-dashboard.service
journalctl --user -u gh-agent-dashboard.service -n 30
```

Both templates load `~/.config/homelab-dashboard/env`. Install the overview
unit with an override pointing to this checkout:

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

Install the optional GitHub polling timer separately using the
[agent loop guide](agent/README.md).

## Configuration reference

See [deploy/env.example](deploy/env.example) for the agents dashboard and
models service keys. Dashboard Settings saves `KEY=value` entries in
`~/.config/homelab-dashboard/env`, with mode 0600. Set `HOMELAB_ENV_FILE`
before startup to use another location. Process environment values generally
take precedence and appear read-only in Settings. Values loaded from the same
file at startup can be updated there. Restart the service after changing a
setting marked as requiring a restart. Keep executable paths in the process
environment.

See [overview/deploy/env.example](overview/deploy/env.example) for the
overview keys. Both apps share the settings file by default. The overview
keeps the network map in `topology.json` next to it. Use `OV_TOPOLOGY` for a
different file. Leave unused integration values empty.

### Poke notifications

Save a Poke API key under **Settings → Notifications**. In **Webhooks → Poke**,
turn on **Send notifications to Poke** and choose the events to forward.
Poke receives the titles, text, and links for enabled events. Agent escalations
always appear under **Today** and have a separate Poke toggle. Existing
installs with a saved notification file keep their previous choices.

## Access and security

Both dashboards listen on loopback by default and ignore Tailscale identity
headers until explicitly enabled. With header trust enabled and an owner login
configured, the agents app accepts other authenticated tailnet users as readers.
The overview accepts only its configured owner logins. In both apps, an
admin-token session can manage settings. Allowing a proxy IP permits it to
reach the agents listener. Server-to-server overview reads use the separate
read-only service token (`OV_AGENTS_TOKEN` on a separate host).

The agents dashboard stores its admin token next to the settings file. Keep
both files private. The browser sees whether a stored secret is set. Owner
writes require a same-origin request with a CSRF token. Settings changes
record the affected key names in the audit log. Changing a saved endpoint
clears its associated stored credential unless you re-enter it as part of
the same save.

Use HTTPS for remote integrations that receive credentials. Loopback HTTP
still works for services on the same host. **Allow credentials over insecure
HTTP** in Advanced settings (`DASH_ALLOW_INSECURE_HTTP`) is a compatibility
option that lets anyone on the network path read the credentials and request
data. For a remote models service, see the [HTTPS setup](deploy/models-svc/SETUP.md).

Keep both web apps, the models service, and webhook endpoints off the public
internet. Use Tailscale Serve with tailnet access rules. A write agent can
execute code under the service's OS account. The GitHub wrapper can publish
with the permissions of its GitHub CLI account when configured to do so.
Limit repository access and leave auto-posting and write access off until
you've reviewed the [agent loop trust model](agent/README.md).

## Limits

Agent costs are estimates matched by time and model against the Aperture
session data available to the dashboard. Subscription usage limits depend on
the supported accounts reported by the local Orchestrator API. The combined
Codex display averages the matching accounts' percentages equally. Service
checks describe the configured sources and probes.

## Development

```sh
python3 -m unittest discover -s tests
python3 -m compileall -q .
python3 tools/check_private.py
```

See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE). The bundled fonts have separate
[third-party notices](THIRD_PARTY.md).
