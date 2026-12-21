# Read-only viewer deployment

Latest owner scope (2026-12-21): keep real-time portfolio reads and account operations read-only, with phone access without Tailscale. The IBKR login form has a Paper Trading toggle; ticked logs into the Paper account through the attended Gateway flow (Paper API port 4002 by default, live 4001) and existing functionality then shows the Paper account. Trading Strategies is a separate, authenticated and CSRF-protected capability integrated with that login: strategy scope and mode follow the logged-in account (DU/DUR = PAPER, U = LIVE). Strategy execution is default-off in code and deployment for both modes. It can only be opened by explicitly setting the private per-mode opt-in flags (`strategy_execution_enabled` for Paper, `live_strategy_execution_enabled` for Live) in the private runtime config — CI and deployment never set them — then clearing the global halt in the UI with the mode's confirmation phrase and enabling a strategy. The restricted order path is MOC BUY entry / MKT SELL OPG exit on verified Nasdaq NMS stocks only, via the Gateway (TWS) API for both modes or the existing Paper Web API runtime. The old manual trading engine/journal are excluded from releases. Real broker permissions/market data remain separate acceptance gates. Use the private bridge update below for the installed Gateway. Paper login requires the updated bridge (the live wire format is unchanged, so an older bridge fails paper login cleanly instead of misrouting credentials). If execution is opted in, IBKR's Read-Only API setting must be off. A fresh resident re-login deliberately discards the old native runtime and may restore the default. For the explicitly opted-in Paper account only, the owner's Clear Global Stop confirmation permits the local native bridge to restore that exact simulated-order checkbox; Rad Trader independently rechecks real order/execution reconciliation before clearing halt. This never changes Live settings or submits an order. A missing/ambiguous native UI fails closed. Tested bridge changes are staged for the next normal Gateway startup, without interrupting the current session.

Normal relevant master pushes use Rad Trader CI to test, package and deploy through the existing private forced-command SSH transport. Unrelated monorepo commits are permitted only when the exact Rad Trader directory tree and CI workflow blob still match the tested commit. New project/workflow content rejects obsolete artifacts. No deployment secrets are sent to PRs.

## Private installation and owner-approved bridge update

Use the protected master workflow with only `refresh_bridge` selected after
the owner approves interruption of the Gateway session. Ordinary pushes do
not update the jar. The workflow verifies the release, matches its revision
to the installed application and replaces the agent atomically only when
execution is off. A failed native readiness check restores the old jar and
restarts the Gateway. The owner must log in again after a restart.

The maintenance run verifies the original TLS name with Playwright through
a temporary loopback-only connection on its disposable hosted runner. The
existing restricted jump and operator keys are separate. No keys reach
the browser process. Nothing changes on the host's HTTPS or SSH listeners.
For routine checks, the owner authorized the dedicated Rad Trader-only
HTTPS CI route. Dispatch master with only `setup_https_check` selected
and review the protected maintenance job. It compares the Caddy adapter
output to ensure the existing HTTPS servers (including Ferry) do not change,
adds one loopback-only TLS listener on the existing TLS ingress (the edge
host when the application uses the private ARM jump) with the identical
Rad Trader route, private upstream and certificate name, validates rollback and anonymous/wrong-host denial,
then installs a root-owned forced-command relay account using the existing
deploy public key. The key forbids shell, arbitrary commands, PTY and all
SSH forwarding. On routine master CI, the disposable runner uses that
identity only, connects its local browser using the actual hostname and
certificate, and checks the exact tested release. The operator key never
reaches routine acceptance. No cloud or public listener is created.
`RAD_LIVE_CHECK_RUNNER` may still designate a trusted private runner;
otherwise a failed or missing relay fails acceptance rather than bypassing
it. Do not restore public ingress to pass acceptance. Removing the
dedicated relay authorization and marked Caddy block reverses the setup
without affecting the regular deploy identity or broker runtime.

## Historical public setup (inapplicable to the private host)

The remaining public provisioning instructions describe the original
single-host installation only. Never run them on the private deployment.

Run **Rad Trader CI and Oracle deploy** on master with **setup_readonly** checked and **bootstrap_host** unchecked. Tests and normal deployment must succeed first. The new setup job uses the separate operator key and verified host key, checks the exact deployed revision and read_only health flag, then installs the pinned official IB Gateway/SDK, a small GUI desktop and local-only noVNC. It measures available host RAM/storage and applies service memory limits; no paid compute fallback is allowed.

Caddy provides an ordinary trusted HTTPS address under a free sslip.io hostname for the existing public IPv4. This free external DNS service is an operational dependency; a user-owned domain is preferable for a long-lived service. Only TCP80/443 become public, in a dedicated managed NSG. Broker sockets, VNC, noVNC and the application remain private/loopback. No public SSH rule is added. Gateway URL is /gateway/vnc.html?autoconnect=1&resize=scale&path=gateway/websockify and must be protected by the same website session. Public setup disables trusting Tailscale identity headers and tests that both portfolio data and GUI return401 without login. HTTPS/certificate verification is never disabled.

Set encrypted repository Secret **RAD_VIEW_PASSWORD** to the owner's chosen independent website password. The owner explicitly declined the agent's20-character minimum; deployment, application and browser must accept the saved nonempty single-line value without a length or alphabet rule. Preserve punctuation, Unicode and spaces exactly. CR/LF/NUL are rejected for the service environment format. Enter credentials through GitHub's secret form, not chat. The setup job saves this value only in root-owned /etc/rad-trader.env. Without this secret, the existing strong host-only emergency password is preserved and owner website login remains pending; no default password is published. Rerunning setup applies the existing chosen password without reading broker credentials. HTTPS login/session/CSRF controls, password hashing and failed-login throttling remain enforced. Setup verifies a real HTTPS login, the authenticated Gateway page and logout using the encrypted Secret without logging its value, cookies or CSRF token.

After setup, open the normal HTTPS website, log in with the separate website password, then open the protected gateway verification link. The owner must log into IB Gateway and approve its phone factor. Set **Read-Only API** in the gateway settings and keep localhost access while strategy execution stays opted out (the deployed default). The hosted configuration keeps strategy order execution disabled unless the owner explicitly sets the private per-mode opt-in flags and turns Read-Only API off. A running GUI or authenticated website alone does not prove broker data is connected. Check actual NZD NAV/cash/holdings, real-time/delayed/unavailable quote labels and reconnect behavior separately. Market data requiring a subscription is not automatically purchased.

The CI setup requires the existing encrypted RAD_OCI_CONFIG, RAD_OCI_API_KEY, RAD_OCI_INSTANCE_ID, RAD_OCI_PUBLIC_HOST, RAD_OCI_ADMIN_SSH_KEY, RAD_DEPLOY_HOST, RAD_DEPLOY_KNOWN_HOSTS and scoped Tailscale OAuth credentials. Ordinary deploy uses only its dedicated constrained key and private transport. Never export these credentials or broker session files into logs, Git or artifacts. Do not reuse the consumed one-time Tailscale server key.

Once public setup has changed the origin, do not run the earlier bootstrap_host path intended for the old private-origin runtime. Preserve the existing broker configuration, historical inputs and old submission fence outside releases. Current exact outcomes and pending owner steps are recorded in ../PROGRESS.md.


### Phone input assets and host update

The four reviewed gateway assets ship in every normal tested release. The protected `/gateway/vnc.html` URL is unchanged; Caddy forwards its custom HTML/input assets to the authenticated application and the fixed `/gateway/websockify` socket plus official library assets to the loopback websockify service. The application allows same-origin framing only for the protected gateway page; its overview remains unframeable. Query arguments cannot change the remote endpoint.

Run the existing `setup_readonly=true`, `bootstrap_host=false` workflow once after this release to apply the reviewed Caddy routing, pinned noVNC library and `Xtigervnc -r`. The helper restarts changed GUI units and verifies X auto-repeat is off, actual library delivery, TLS login, authenticated native input assets and unauthenticated denial. A display restart returns the official application to its own login; it does not fill broker credentials. Ordinary future frontend changes deploy through normal relevant master pushes without another privileged setup. Never use the legacy private-origin bootstrap to update this public viewer. No public broker/VNC/app listener or expanded CI permission is required.
