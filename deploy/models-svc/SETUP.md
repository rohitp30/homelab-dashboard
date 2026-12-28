# Optional models service

Run `models_service.py` when you want a separate process or host to own your
Azure Foundry credentials. The agents dashboard sends its model requests to
that service. If both processes run on the same machine, use the default
loopback bind.

1. Install [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli).
   In Azure, assign the identity only the access it needs on the Foundry
   resource. For deployment management, the model service needs permission
   to list, create, and delete deployments.
2. Sign in to Azure CLI under the account that runs the service. The systemd
   template uses a dedicated CLI profile at `~/.config/models-svc/az`.
   Store your subscription, resource group, and account in
   `~/.config/models-svc/env` as `FOUNDRY_SUBSCRIPTION`,
   `FOUNDRY_RESOURCE_GROUP`, and `FOUNDRY_ACCOUNT`. Set permissions to 0600.
3. Optional Aperture updates require `DASH_APERTURE_URL` and
   `FOUNDRY_APERTURE_PROVIDER` in that same file. Grant the service host's
   Tailscale identity Aperture admin access if you want the service to update
   Aperture's model list.
4. From a checkout at `~/homelab-dashboard`, install and start the user service:

   ```sh
   install -Dm644 deploy/models-svc/models-svc.service \
     "$HOME/.config/systemd/user/models-svc.service"
   systemctl --user daemon-reload
   systemctl --user enable --now models-svc.service
   ```

5. In **Settings → Azure Foundry** on the agents dashboard, enter
   `http://127.0.0.1:8791` for **Models service URL** and paste the token from
   `~/.config/homelab-dashboard/models.token` into **Models service token**.
   The service creates the token on first start. Save both settings, then
   use **Test connection**.

For separate hosts, keep the models service on loopback. On the models host,
publish it to your tailnet over HTTPS using Tailscale Serve:

```sh
tailscale serve --bg http://127.0.0.1:8791
tailscale serve status
```

Use the printed HTTPS URL as **Models service URL** on the agents dashboard.
If the port is already in use by another Serve app, choose a separate HTTPS
port with `--https` and include it in the URL. Restrict that Serve endpoint
to the dashboard host using tailnet access rules. Keep the service token
configured on the dashboard. Use HTTPS for remote `DASH_APERTURE_URL` on the
models host when forwarding Aperture configuration changes.
See [deploy/env.example](../env.example) for available keys.
