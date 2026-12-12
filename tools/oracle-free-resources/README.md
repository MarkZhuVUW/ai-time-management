# Oracle Always Free shared resources

Owner requested the additional Always Free offerings on 2026-12-07. This project
inventories the existing tenancy and creates bounded, tagged free resources using
the already registered API key. It does not change the Rad Trader runtime, add a
database to that app, upgrade the Oracle account or consume promotional credit
as a substitute for a free offering.

Run `.github/workflows/oracle-free-resources.yml` on master. Manual runs default
to `inventory`; `apply` is idempotent. Private API configuration and generated DB
passwords remain encrypted repository Secrets. No connection string, OCID,
password or full service response is published in status reports.

Verified 2026-12-07: [reconciliation run 47731094141](https://github.com/MarkZhuVUW/ai-time-management/actions/runs/47731094141)
succeeded. Both free Autonomous databases are AVAILABLE; MySQL.Free and the
existing one-node HeatWave.Free cluster are ACTIVE. The bucket, software Vault
key, private load balancers, free APM and baseline OS backup were also verified.
Exact states, limitations and recovery notes are in [PROGRESS.md](PROGRESS.md).

The applied portfolio is limited to two explicitly free Autonomous databases,
one `MySQL.Free` DB system and its optional one-node `HeatWave.Free` cluster, an
empty private Standard object bucket, a shared/default vault with a software
key, one private 10/10 Mbps flexible load balancer, one private network load
balancer, a free APM domain and one baseline boot-volume backup. Existing
resources in all accessible compartments count toward tenancy-wide caps.
Unavailable free capacity/permissions are recorded without a paid fallback.
NoSQL Always Free is currently documented as Phoenix-only, so it is not created
in this Sydney home region.

Free allowances such as unused block storage, certificates, Resource Manager,
monitoring, notifications and egress already belong to the account and require
no separate application. We do not generate dummy certificate authorities,
secrets, traffic or messages merely to fill a quota. Unused storage is retained
for future compute boot disks. No notification email is sent by provisioning.

Autonomous Free databases expose Oracle-managed endpoints (private endpoints
are unavailable in the free tier); this setup requires mTLS authentication.
The live API also rejected network ACL configuration for this
free Autonomous service, so no ACL/private-endpoint protection is claimed.
MySQL and both load balancers use a private subnet with
no public ingress. Free services can be stopped/reclaimed after inactivity;
creating them does not guarantee permanent physical capacity or preserve data
indefinitely. Actual outcomes and resume steps belong in PROGRESS.md.

Official sources checked 2026-12-07:

- https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm
- https://docs.oracle.com/en-us/iaas/autonomous-database-serverless/doc/autonomous-always-free.html
- https://docs.oracle.com/en-us/iaas/mysql-database/doc/creating-always-free-db-system.html
- https://docs.oracle.com/en/cloud/paas/nosql-cloud/dtddt/features-of-oracle-nosql-database-cloud-service.html

Validation: `PYTHONPATH=/path/to/oci-sdk python -m unittest discover -s tools/oracle-free-resources/tests -v`.

