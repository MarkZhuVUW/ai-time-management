# Privacy and publication

Keep credentials, raw chats, account statements, personal settings, progress logs, reports, databases, screenshots and deployment inventories outside Git. Use Actions secrets or machine-local configuration. Calculator defaults are empty and all committed examples are synthetic.

Run `node .github/scripts/publication-audit.mjs` and relevant project suites before publishing. The privacy job uses pinned Gitleaks and checks publication boundaries. Findings report locations and categories without matched values.

Deleting files or squashing does not clear private history. Branches, tags, pull request references, cached commits, workflow logs, artifacts, releases, packages and Pages deployments require separate review. Populate an independent repository only from the reviewed snapshot. Never fork or mirror the private Git object database into a public edition.

The canonical public repository has no external write collaborators, no public deployment credentials in Git, and pull requests disabled. Only owner-maintained master may use protected, per-service Environment Secrets. Production jobs check the stable repository ID and exact tested revision; privileged cloud administration is separately owner-reviewed. No broad repository PAT is stored in public-repository secrets. Production output, account data, inventories and diagnostics must not enter Actions logs, summaries or artifacts. Keep push protection, secret scanning and 30-day repository log/artifact retention enabled. Public code and logs can still be downloaded; expiration is not a disclosure control.

Routine Rad releases use the existing forced-command deploy identity; high-privilege host maintenance, VPN and Ferry operator changes require explicit owner dispatch. Environment secrets remain scoped to master-only deployment branches; Actions do not require a separate manual reviewer. Run cloud provisioning only via owner-operated private tooling, never through a broad PAT in public CI. The explicitly published portfolio content is restored from protected build configuration and is not part of public Git history.

Revoke or rotate exposed credentials at their issuer. Source deletion is not revocation. Never include secret values, derived secret fingerprints or private data in an issue, pull request or support request.
