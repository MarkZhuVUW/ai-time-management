"""Read-only classic IAM checks. Domain roles are a separate verification."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/ibkr-trader/deploy"))
import oci
from oracle import configuration, listing


def main():
    config=configuration()
    identity=oci.identity.IdentityClient(config,timeout=(10,20))
    root=config["tenancy"]
    home=[r.region_name for r in listing(identity.list_region_subscriptions,root) if r.is_home_region]
    if len(home)!=1:
        return 95
    identity=oci.identity.IdentityClient(dict(config,region=home[0]),timeout=(10,20))
    active=[u for u in listing(identity.list_users,root) if u.lifecycle_state=="ACTIVE"]
    if {u.id for u in active}!={config["user"]}:
        return 91
    compartments=[root]+[c.id for c in listing(identity.list_compartments,root,
        compartment_id_in_subtree=True,access_level="ANY") if c.lifecycle_state=="ACTIVE"]
    for compartment in compartments:
        for policy in listing(identity.list_policies,compartment):
            if policy.lifecycle_state=="ACTIVE" and any(
                s.lstrip().lower().startswith(("admit ","endorse ")) for s in (policy.statements or [])):
                return 92
    if any(g.lifecycle_state=="ACTIVE" for g in listing(identity.list_dynamic_groups,root)):
        return 93
    return 0


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit(95) from None
