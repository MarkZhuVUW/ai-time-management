"""Reconcile owner email cost alerts and verify existing OCI spending controls."""

import argparse
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import sys
import uuid

import oci


BUDGET_NAME = "oracle-zero-spend-alerts"
QUOTA_NAME = "oracle-free-only-compute-storage"
OWNER_MAILBOX_SHA256 = "81422c960cb36bd47edb242751c20fb7ca8d0924efdd98c6cc010ff4122fe63a"
TAGS = {"managed-by": "rad-trader-oracle", "project": "rad-trader",
        "purpose": "free-only-cost-guard"}


def amount(value):
    if value is None:
        raise ValueError("Cost amount is unavailable")
    try:
        result = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError("Cost amount is invalid") from error
    if not result.is_finite():
        raise ValueError("Cost amount is invalid")
    return result


def owned(item):
    return all((item.freeform_tags or {}).get(key) == value
               for key, value in TAGS.items())


def unique(items, name):
    found = [item for item in items if item.display_name == name
             and item.lifecycle_state != "DELETED"]
    if len(found) > 1:
        raise RuntimeError("Managed cost resource is ambiguous")
    return found[0] if found else None


def rule_matches(rule, kind, email):
    return (rule.lifecycle_state == "ACTIVE" and rule.type == kind
            and rule.threshold_type == "ABSOLUTE"
            and amount(rule.threshold) == Decimal("0.01")
            and (rule.recipients or "").strip().casefold() == email.casefold())


def ensure_alerts(config, email, repair, listing):
    client = oci.budget.BudgetClient(config, timeout=(10, 30),
                                   retry_strategy=oci.retry.NoneRetryStrategy())
    tenant = config["tenancy"]
    budget = unique(listing(client.list_budgets, compartment_id=tenant), BUDGET_NAME)
    changes = []
    token = str(uuid.uuid5(uuid.NAMESPACE_URL, tenant + BUDGET_NAME))
    if budget is None:
        if not repair:
            raise RuntimeError("Owner budget is missing")
        budget = client.create_budget(oci.budget.models.CreateBudgetDetails(
            compartment_id=tenant, target_type="COMPARTMENT", targets=[tenant],
            display_name=BUDGET_NAME, amount=1, reset_period="MONTHLY",
            processing_period_type="MONTH", freeform_tags=TAGS,
            description="Zero extra spending requested. Monitoring baseline only."),
            opc_retry_token=token).data
        changes.append("budget_created")
    response = client.get_budget(budget.id)
    budget = response.data
    if (not owned(budget) or budget.target_type != "COMPARTMENT"
            or budget.targets != [tenant] or budget.reset_period != "MONTHLY"
            or budget.lifecycle_state != "ACTIVE"):
        raise RuntimeError("Owner budget scope or ownership mismatch")
    if amount(budget.amount) != 1:
        if not repair or not response.headers.get("etag"):
            raise RuntimeError("Owner budget baseline mismatch")
        client.update_budget(budget.id, oci.budget.models.UpdateBudgetDetails(amount=1),
                             if_match=response.headers["etag"])
        changes.append("budget_baseline_repaired")
    rules = listing(client.list_alert_rules, budget_id=budget.id)
    for kind in ("ACTUAL", "FORECAST"):
        name = "zero-spend-" + kind.lower()
        rule = unique(rules, name)
        if rule is not None and not owned(rule):
            raise RuntimeError("Owner cost alert ownership mismatch")
        if rule is not None and rule_matches(rule, kind, email):
            continue
        if not repair:
            raise RuntimeError("Owner cost alert is missing or changed")
        fields = dict(display_name=name, type=kind, threshold=0.01,
                      threshold_type="ABSOLUTE", recipients=email, freeform_tags=TAGS,
                      message="Zero extra spending requested. Check Oracle Cost Analysis. "
                              "Budget alerts do not stop charges.")
        if rule is None:
            client.create_alert_rule(budget.id,
                oci.budget.models.CreateAlertRuleDetails(**fields),
                opc_retry_token=str(uuid.uuid5(uuid.NAMESPACE_URL, tenant + name)))
            changes.append(name + "_created")
        else:
            response = client.get_alert_rule(budget.id, rule.id)
            if not owned(response.data) or not response.headers.get("etag"):
                raise RuntimeError("Cost alert changed during reconciliation")
            client.update_alert_rule(budget.id, rule.id,
                oci.budget.models.UpdateAlertRuleDetails(**fields),
                if_match=response.headers["etag"])
            changes.append(name + "_repaired")
    budget = client.get_budget(budget.id).data
    rules = listing(client.list_alert_rules, budget_id=budget.id)
    for kind in ("ACTUAL", "FORECAST"):
        rule = unique(rules, "zero-spend-" + kind.lower())
        if rule is None or not owned(rule) or not rule_matches(rule, kind, email):
            raise RuntimeError("Cost alert readback failed")
    if amount(budget.amount) != 1:
        raise RuntimeError("Budget baseline readback failed")
    return budget, changes


def summarize_cost(rows):
    totals = defaultdict(Decimal)
    positive = []
    for row in rows:
        value = amount(row.computed_amount)
        if not row.currency:
            raise ValueError("Billing currency is unavailable")
        totals[row.currency] += value
        if value > 0:
            positive.append({"service": row.service, "region": row.region,
                             "amount": str(value), "currency": row.currency})
    return {"rows": len(rows), "data_available": bool(rows),
            "totals": {currency: str(value) for currency, value in sorted(totals.items())},
            "positive_cost_rows": positive}


def audit_cost(config):
    end = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    start = end.replace(day=1, hour=0)
    today = end.replace(hour=0)
    rows = []
    client = oci.usage_api.UsageapiClient(config, timeout=(10, 30),
                                       retry_strategy=oci.retry.NoneRetryStrategy())
    # OCI permits up to 36 hours per hourly query. Completed days use daily data.
    for window_start, window_end, granularity in (
        (start, today, "DAILY"), (today, end, "HOURLY"),
    ):
        if window_start == window_end:
            continue
        query = oci.usage_api.models.RequestSummarizedUsagesDetails(
            tenant_id=config["tenancy"], time_usage_started=window_start,
            time_usage_ended=window_end, granularity=granularity, query_type="COST",
            group_by=["service", "region"], is_aggregate_by_time=False)
        page, seen = None, set()
        while True:
            response = client.request_summarized_usages(query, **({"page": page} if page else {}))
            rows.extend(response.data.items or [])
            page = response.headers.get("opc-next-page")
            if not page:
                break
            if page in seen or len(rows) > 100000:
                raise RuntimeError("Usage pagination did not complete safely")
            seen.add(page)
    result = summarize_cost(rows)
    result.update(period_start_utc=start.isoformat(), period_end_exclusive_utc=end.isoformat(),
                  latest_returned_interval_end_utc=max(
                      (row.time_usage_ended.isoformat() for row in rows if row.time_usage_ended),
                      default=None), billing_data_can_lag=True)
    return result


def verify_quotas(config, ads, listing):
    quotas = oci.limits.QuotasClient(config, timeout=(10, 30),
                                    retry_strategy=oci.retry.NoneRetryStrategy())
    found = [quota for quota in listing(quotas.list_quotas, compartment_id=config["tenancy"])
             if quota.name == QUOTA_NAME and quota.lifecycle_state == "ACTIVE"]
    if len(found) != 1:
        raise RuntimeError("Expected one active free-resource quota")
    quota = quotas.get_quota(found[0].id).data
    home = " where request.region = '" + config["region"] + "'"
    domain = " where request.ad = '" + ads[0].name + "'"
    expected = [
        "zero compute-core quotas in tenancy", "zero compute-memory quotas in tenancy",
        "zero compute quotas in tenancy", "zero block-storage quotas in tenancy",
        "set compute-core quota standard-e2-micro-core-count to 2 in tenancy" + domain,
        "set compute quota vm-standard-e2-1-micro-count to 2 in tenancy" + domain,
        "set compute-core quota standard-a1-core-count to 2 in tenancy" + domain,
        "set compute-memory quota standard-a1-memory-count to 12 in tenancy" + domain,
        "set compute-core quota standard-a1-core-regional-count to 2 in tenancy" + home,
        "set compute-memory quota standard-a1-memory-regional-count to 12 in tenancy" + home,
        "set block-storage quota total-storage-gb to 200 in tenancy" + domain,
        "set block-storage quota backup-count to 5 in tenancy" + home,
    ]
    if not owned(quota) or quota.statements != expected:
        raise RuntimeError("Free-resource admission policy changed")
    client = oci.limits.LimitsClient(config, timeout=(10, 30),
                                    retry_strategy=oci.retry.NoneRetryStrategy())
    result = []
    for service, name, maximum, regional in (
        ("compute", "standard-a1-core-count", 2, False),
        ("compute", "standard-a1-memory-count", 12, False),
        ("compute", "standard-e2-micro-core-count", 2, False),
        ("compute", "standard-a1-core-regional-count", 2, True),
        ("compute", "standard-a1-memory-regional-count", 12, True),
        ("block-storage", "total-storage-gb", 200, False),
        ("block-storage", "backup-count", 5, True),
    ):
        value = client.get_resource_availability(service_name=service, limit_name=name,
            compartment_id=config["tenancy"],
            **({} if regional else {"availability_domain": ads[0].name})).data
        cap = amount(value.effective_quota_value)
        if not 0 <= cap <= maximum or amount(value.used) > maximum:
            raise RuntimeError("Effective free-resource quota exceeds intended cap")
        result.append({"quota": name, "effective_cap": str(cap), "used": value.used})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repair-alerts", action="store_true")
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/ibkr-trader/deploy"))
    from oracle import configuration, inventory, listing

    config = configuration()
    identity = oci.identity.IdentityClient(config, timeout=(10, 30),
                                          retry_strategy=oci.retry.NoneRetryStrategy())
    user = identity.get_user(config["user"]).data
    email = (user.email or "").strip()
    if (user.lifecycle_state != "ACTIVE"
            or hashlib.sha256(email.casefold().encode()).hexdigest() != OWNER_MAILBOX_SHA256):
        raise RuntimeError("Signed owner email does not match the monitored Outlook mailbox")
    print("::add-mask::" + email)
    regions = listing(identity.list_region_subscriptions, config["tenancy"])
    home = [region.region_name for region in regions if region.is_home_region]
    if len(home) != 1:
        raise RuntimeError("Authenticated home region is ambiguous")
    config = dict(config, region=home[0])
    budget, changes = ensure_alerts(config, email, args.repair_alerts, listing)
    alert_report = {"budget_name": BUDGET_NAME, "scope": "root_and_children",
                    "lifecycle_state": budget.lifecycle_state, "monthly_baseline": str(budget.amount),
                    "actual_threshold": "0.01", "forecast_threshold": "0.01",
                    "threshold_currency": "account_billing_currency", "owner_mailbox_verified": True,
                    "actual_spend": None if budget.actual_spend is None else str(amount(budget.actual_spend)),
                    "forecasted_spend": None if budget.forecasted_spend is None else str(amount(budget.forecasted_spend)),
                    "last_evaluated_utc": (budget.time_spend_computed.isoformat()
                                           if budget.time_spend_computed else None),
                    "changes": changes}
    print(json.dumps({"native_alerts": alert_report}), flush=True)
    cost = audit_cost(config)
    print(json.dumps({"month_to_date_cost": cost}), flush=True)
    config, compartments, ads, instances, report = inventory(config)
    if len(regions) != 1 or len(ads) != 1:
        raise RuntimeError("Resource admission policy requires a single home region and AD")
    caps = verify_quotas(config, ads, listing)
    print(json.dumps({"effective_quotas": caps}), flush=True)
    print(json.dumps({"cost_guard_verification": "passed",
                      "spending_status": "unavailable" if not cost["data_available"] else
                                         "positive_cost_detected" if cost["positive_cost_rows"] else
                                         "no_positive_cost_in_returned_data"}), flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as stream:
            stream.write("## Oracle cost guard verification\n\n")
            stream.write("```json\n" + json.dumps({"native_alerts": alert_report,
                "month_to_date_cost": cost, "effective_quotas": caps}, indent=2) + "\n```\n")
    if not cost["data_available"]:
        raise RuntimeError("Current-month usage data is unavailable")
    positive_budget = any(value is not None and amount(value) > 0
                          for value in (budget.actual_spend, budget.forecasted_spend))
    if cost["positive_cost_rows"] or positive_budget:
        raise RuntimeError("Positive cost or forecast requires owner review")


if __name__ == "__main__":
    try:
        main()
    except oci.exceptions.ServiceError as error:
        print(json.dumps({"cost_guard_error": "provider_rejected",
                          "status": error.status, "code": error.code}), flush=True)
        raise SystemExit(1)
    except (ValueError, RuntimeError) as error:
        print(json.dumps({"cost_guard_error": str(error)}), flush=True)
        raise SystemExit(1)

