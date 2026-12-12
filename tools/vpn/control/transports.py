"""Offline candidate configuration templates; no installation or network access."""
import base64
import ipaddress
import re
import uuid
from .store import Invalid, string, integer

def xkey(value):
    if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}",value): raise Invalid("Invalid X25519 base64url key")
    try: raw=base64.urlsafe_b64decode(value+"=")
    except ValueError: raise Invalid("Invalid X25519 key") from None
    if len(raw)!=32 or not any(raw) or base64.urlsafe_b64encode(raw).decode().rstrip("=")!=value: raise Invalid("Invalid X25519 key")
    return value

def hostname(value):
    if not isinstance(value,str) or len(value)>253 or not re.fullmatch(r"(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?",value): raise Invalid("Invalid DNS hostname")
    return value.lower()

def client_id(value):
    try: return str(uuid.UUID(value))
    except (ValueError,AttributeError,TypeError): raise Invalid("Invalid VLESS UUID") from None

def reality_config(*,endpoint,port,server_name,target,private_key,public_key,short_id,clients):
    """Pass owner-controlled target and local Xray-generated keys; never log output."""
    if not isinstance(endpoint,str): raise Invalid("Invalid endpoint")
    try: endpoint=str(ipaddress.ip_address(endpoint))
    except ValueError: endpoint=hostname(endpoint)
    port=integer(port,"port",1,65535)
    server_name=hostname(server_name)
    target=hostname(target)
    private_key=xkey(private_key)
    public_key=xkey(public_key)
    if not isinstance(short_id,str) or not re.fullmatch(r"[0-9a-f]{16}",short_id): raise Invalid("A nonempty 8-byte hex short ID is required")
    if not isinstance(clients,list) or not 1<=len(clients)<=253: raise Invalid("Invalid client list")
    ids=[client_id(v) for v in clients]
    if len(set(ids))!=len(ids): raise Invalid("Duplicate client UUID")
    server={"log":{"loglevel":"warning"},"inbounds":[{"listen":"0.0.0.0","port":port,"protocol":"vless","settings":{"decryption":"none","clients":[{"id":v,"flow":"xtls-rprx-vision","email":v} for v in ids]},"streamSettings":{"network":"raw","security":"reality","realitySettings":{"show":False,"target":target+":443","serverNames":[server_name],"privateKey":private_key,"shortIds":[short_id]}}}],"outbounds":[{"tag":"direct","protocol":"freedom"},{"tag":"block","protocol":"blackhole"}],"routing":{"rules":[{"type":"field","ip":["0.0.0.0/8","10.0.0.0/8","100.64.0.0/10","127.0.0.0/8","169.254.0.0/16","172.16.0.0/12","192.168.0.0/16","224.0.0.0/4","::1/128","fc00::/7","fe80::/10"],"outboundTag":"block"}]}}
    profiles={}
    for id in ids:
        profiles[id]={"log":{"loglevel":"warning"},"inbounds":[{"listen":"127.0.0.1","port":10808,"protocol":"socks","settings":{"udp":False}}],"outbounds":[{"protocol":"vless","settings":{"vnext":[{"address":endpoint,"port":port,"users":[{"id":id,"encryption":"none","flow":"xtls-rprx-vision"}]}]},"streamSettings":{"network":"raw","security":"reality","realitySettings":{"serverName":server_name,"fingerprint":"chrome","password":public_key,"shortId":short_id}}}]}
    return {"mode":"candidate_only","applied":False,"server":server,"clients":profiles}
