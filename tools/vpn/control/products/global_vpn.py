"""Global VPN: overseas exit product. Local planning only; no network operations."""
PRODUCT={
    "id":"global_vpn","name":"Global VPN","name_zh":"全球 VPN",
    "direction":"CN_to_overseas","priority":"active_development",
    "exit_region":"overseas","planned_provider":"Oracle OCI Sydney",
    "local_available":True,"production_available":False,
    "protocols":["wireguard","xray-reality"],
}
def capacity_preview(nodes,peer_count):
    """Aggregate planned capacity, never assign peers or infer connectivity."""
    eligible=[n for n in nodes if n.get("product_id")==PRODUCT["id"] and n.get("enabled")==1]
    total=sum(n["capacity"] for n in eligible)
    return {"product_id":PRODUCT["id"],"registered_enabled_nodes":len(eligible),
        "planned_capacity":total,"eligible_local_peers":peer_count,
        "capacity_shortfall":max(0,peer_count-total),
        "remaining_planned_capacity":max(0,total-peer_count),
        "nodes_live_verified":0,"assigned":False,"applied":False}
