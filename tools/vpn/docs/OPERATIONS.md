# Offline operations and release gate

This phase is local-only. No SSH, Oracle changes, provider credentials, server enrollment, charge or traffic enforcement is authorized.

## Data backup and recovery
From tools/vpn run the control.backup CLI with a private owner-only database and backup directory. Example:
```sh
umask 077
python -m control.backup backup vpn-local.sqlite3 backup-20261208.sqlite3
python -m control.backup restore backup-20261208.sqlite3 recovered.sqlite3 --sha256 <recorded-backup-sha256>
```
SQLite's online backup API includes committed WAL data. The utility checks integrity and foreign keys, publishes without overwriting, and verifies the supplied backup digest before restoring to a new database. Restore invalidates all customer tokens. Never replace a running database or automatically reconnect a restored database to a gateway. Reconcile external payment/traffic records and reissue credentials before adopting recovered data. Backup contains PII, receipts, token digests and public keys; keep it encrypted at rest in an owner-controlled location, never commit/upload it. SHA256 verifies accidental corruption, not provenance; keep digest separately in trusted storage. No off-site backup is automatically configured.

## Local safety controls
Local admin remains loopback-only; no production authentication claim. Failed bearer checks are rate limited; request reads have a timeout, body framing is strict, concurrency is bounded. Disable a user to revoke their customer token permanently; re-enable does not revive it. No sensitive request payloads in logs. Stripe test credentials remain optional, no live keys. Offline readiness is not commercial approval.

## Release acceptance
1. Review changes and green exact-revision CI; keep independent VPN path filters.
2. Generate a private, checksummed release bundle; test unpack/start on a clean machine. Never bundle SQLite, credentials, fixtures, node_modules or chat backup.
3. Verify backup and recovery with synthetic records; check key revocation and auth/resource limits.
4. For production: approved hosting, HTTPS, separate admin authentication, monitoring, secure key storage, restore drill, privacy/deletion/incident response and provider eligibility.
5. No deploy while the owner pause remains in effect.

### Restore integrity boundary
Restore accepts only a standalone rollback-journal backup produced by the backup utility, with its independently recorded SHA-256. A private temporary snapshot is hashed during copying and SQLite reads only those verified bytes in immutable mode. Source/destination WAL, SHM and journal sidecars (including dangling symlinks) are rejected during restore. Live WAL databases remain supported as backup sources, not restore artifacts. Allow disk space for both the snapshot and restored database; keep source and destination in trusted owner-controlled directories.

## Local health check

`GET /api/health` on the loopback control plane requires the existing administrator bearer credential. HTTP 200 indicates a successful local database read; 503 indicates database unavailability. The response contains process uptime and local status only, with no paths, identifiers or credentials. Gateway/payment status is explicitly unknown and no external probes occur. Keep the probe on loopback, never publish it; monitor failures separately from actual gateway acceptance.

Sandbox reconciliation reads remote evidence before opening a local write transaction. A failed evidence check does not partially commit session/refund status. Reconcile again after a provider failure; do not infer settlement or grant entitlement. Release verifier rejects corrupt ZIPs and malformed manifests even if the archive digest matches; retain the independently trusted digest and use the matching release layout.

Customer and admin API requests and signed sandbox webhooks return a redacted 503 on local database unavailability. Retry only according to the operation's idempotency/reconciliation rules. Malformed or ambiguous framing, authentication and origin headers are rejected; global loopback authentication throttling remains in effect. No external monitoring enabled.

Backup and restore SQLite copy/check operations use a cooperative 60-second deadline and a 512 MiB logical page-count limit, including WAL changes. A busy or oversized database fails without publishing an incomplete destination. The deadline is not a hard OS execution timeout; local disk I/O and initial snapshot copying may take additional time.
