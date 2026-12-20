# Ferry real-time activation
1. Obtain a free AT Realtime API subscription at https://dev-portal.at.govt.nz/ (35,000 requests/week). Keep AT_API_KEY in a server environment file with restricted permissions, never in GitHub Pages or the repository.
2. Run proxy.py as a dedicated unprivileged service on the Oracle host, listening only on loopback port 8095. Configure the existing HTTPS reverse proxy to expose /ferry-realtime, with request size/time limits. Set FERRY_ORIGIN to the exact Pages origin if different. Do not expose the raw local port.
3. Set the repository Actions variable FERRY_REALTIME_URL to the HTTPS endpoint. Pages stage reads it. Trigger a Pages deployment. No periodic CI refresh or GPS permission is needed.
4. Verify actual AT JSON feed shape, timestamp freshness and matching trip IDs with the live site. Simulated tests do not prove production feed availability. Trip updates are cached for 30 seconds, alerts for 60 seconds (at most 30,240 upstream calls/week while continuously used). Public feed responses are read-only; never return credentials. Failed fetches are not presented as fresh.
5. A cancelled trip is retained in the full table and excluded from next departures. Stop-specific predictions adjust countdowns; missing predictions are unknown. Alerts are route/trip/ferry-type scoped; replacement transport is shown only if the alert text describes it, not inferred.

## Frontend-only Oracle deployment
Ferry frontend changes on master publish after the independent Ferry CI job passes; a manual rerun is also available. Pull requests and test-only edits never publish. The deployment environment is restricted to master. The workflow uses the existing private SSH transport and existing Ferry site, and checks the served asset bytes after the update. It does not receive the AT API key, restart either service, change Caddy or the realtime endpoint, refresh the stored snapshot, or create OCI resources.

Full installation and service repair are separate operator actions. Do not enable them in automated frontend deployment.
