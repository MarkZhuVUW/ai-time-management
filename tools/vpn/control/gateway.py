"""Pure gateway reconciliation; never executes wg, SSH, network or server writes."""
import ipaddress
from .store import Invalid,key,integer
from .metering import counter_delta

def address(value):
    try: addr=ipaddress.IPv4Interface(value)
    except (ValueError,TypeError): raise Invalid("Invalid WireGuard peer address") from None
    if addr.network.prefixlen!=32 or addr.ip not in ipaddress.IPv4Network("10.66.0.0/24") or int(addr.ip)%256 not in range(2,255):
        raise Invalid("Peer address must be a host /32 in the dedicated pool")
    return str(addr)

def desired_peers(desired):
    if not isinstance(desired,dict) or desired.get("mode")!="desired_only" or desired.get("applied") is not False:
        raise Invalid("Expected unapplied desired state")
    peers=desired.get("peers")
    if not isinstance(peers,list): raise Invalid("Invalid peer list")
    result={}; addresses=set()
    for row in peers:
        if not isinstance(row,dict): raise Invalid("Invalid peer")
        pub=key(row.get("public_key"));ip=address(row.get("address"))
        if pub in result or ip in addresses: raise Invalid("Duplicate desired peer or address")
        result[pub]={"address":ip,"id":row.get("id"),"user_id":row.get("user_id")}
        addresses.add(ip)
    return result

def parse_allowed_ips(raw):
    """Input: wg show wg0 allowed-ips. Do not use dump (contains private keys)."""
    if not isinstance(raw,str) or len(raw)>65536: raise Invalid("Invalid observation")
    result={}
    for line in raw.splitlines():
        if not line.strip(): continue
        parts=line.split()
        if len(parts)<2: raise Invalid("Malformed allowed-ips row")
        pub=key(parts[0])
        if pub in result: raise Invalid("Duplicate observed peer")
        # Retain unexpected allowed IPs so operator can review a replacement.
        addresses=[]
        for item in parts[1:]:
            if item=="(none)" and len(parts)==2: continue
            try: addresses.append(str(ipaddress.ip_network(item.rstrip(","),strict=False)))
            except ValueError: raise Invalid("Malformed observed allowed IP") from None
        result[pub]=sorted(set(addresses))
    return result

def plan(desired,observed):
    want=desired_peers(desired);actual=parse_allowed_ips(observed)
    add=[];remove=[];replace=[];unchanged=[]
    for pub,row in sorted(want.items()):
        target=[row["address"]]
        if pub not in actual: add.append({"public_key":pub,"allowed_ips":target})
        elif actual[pub]!=target: replace.append({"public_key":pub,"before":actual[pub],"after":target})
        else: unchanged.append(pub)
    for pub,ips in sorted(actual.items()):
        if pub not in want: remove.append({"public_key":pub,"allowed_ips":ips})
    return {"mode":"preview_only","applied":False,"add":add,"remove":remove,"replace":replace,"unchanged":unchanged,
            "warning":"Review removals against independently authenticated observations; never automatically execute this plan."}

def parse_transfer(raw,epoch,time):
    """Input: wg show wg0 transfer. No private keys, endpoints or packet content."""
    if not isinstance(raw,str) or len(raw)>65536 or not isinstance(epoch,str) or not epoch or len(epoch)>100:
        raise Invalid("Invalid counter observation")
    time=integer(time,"timestamp",0,2**62)
    result={}
    for line in raw.splitlines():
        if not line.strip(): continue
        parts=line.split()
        if len(parts)!=3: raise Invalid("Malformed transfer row")
        pub=key(parts[0])
        if pub in result: raise Invalid("Duplicate transfer peer")
        if not all(v.isascii() and v.isdecimal() and len(v)<=19 for v in parts[1:]): raise Invalid("Malformed counter")
        result[pub]={"rx":integer(int(parts[1]),"rx",0,2**62),"tx":integer(int(parts[2]),"tx",0,2**62),"epoch":epoch,"time":time}
    return result

def reconcile_counters(previous,current,desired):
    want=desired_peers(desired);known=[];unknown=[]
    for pub in sorted(set(previous)|set(current)):
        if pub not in want: unknown.append({"public_key":pub,"reason":"Peer absent from desired inventory"});continue
        if pub not in previous or pub not in current: unknown.append({"public_key":pub,"reason":"Missing boundary sample"});continue
        delta=counter_delta(previous[pub],current[pub])
        if not delta["known"]: unknown.append({"public_key":pub,"reason":delta["reason"]});continue
        known.append({"public_key":pub,"device_id":want[pub]["id"],**delta})
    return {"mode":"preview_only","known":known,"unknown":unknown,"applied":False}
