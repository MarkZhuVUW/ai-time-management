# Privacy and publication

Keep credentials, raw chats, account statements, personal settings, progress logs, reports, databases, screenshots and deployment inventories outside Git. Use Actions secrets or machine-local configuration. Calculator defaults are empty and all committed examples are synthetic.

Run `node .github/scripts/publication-audit.mjs` and relevant project suites before publishing. The privacy job uses pinned Gitleaks and checks publication boundaries. Findings report locations and categories without matched values.

Deleting files or squashing does not clear private history. Branches, tags, pull request references, cached commits, workflow logs, artifacts, releases, packages and Pages deployments require separate review. Populate an independent repository only from the reviewed snapshot. Never fork or mirror the private Git object database into a public edition.

A public copy must have no deployment credentials, no external write collaborators and pull requests disabled. Operational jobs require a private repository. Keep push protection and secret scanning enabled where available. Public code can still be downloaded and forked.

Revoke or rotate exposed credentials at their issuer. Source deletion is not revocation. Never include secret values, derived secret fingerprints or private data in an issue, pull request or support request.
