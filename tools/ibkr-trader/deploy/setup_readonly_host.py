"""Reviewed privileged host setup for the authenticated read-only portfolio."""
import json
import hashlib
import grp
import io
import os
import platform
from pathlib import Path
import pwd
import secrets
import shutil
import subprocess
import sys
import time
import socket
import struct
import zipfile
from urllib.request import urlopen
from install_ibapi import download
from install_novnc import install as install_novnc

GATEWAY_URL = "https://download2.interactivebrokers.com/installers/ibgateway/stable-standalone/ibgateway-stable-standalone-linux-x64.sh"
GATEWAY_SHA = "a4cccf173fbe0cc7c02d3c62914694d61e79856f68ec2adbe31e7a7a23aa173e"
GATEWAY_INSTALLERS = {
    "x86_64": (GATEWAY_URL, GATEWAY_SHA),
    "aarch64": (
        "https://download2.interactivebrokers.com/installers/ibgateway/stable-standalone/ibgateway-stable-standalone-linux-arm.sh",
        "efa39ed58b1d341a0ef04bc888ce8182af5a8fd83d708a4de74aa8a3a0fac55e",
    ),
}


def gateway_installer(machine):
    architecture = machine.lower()
    architecture = {"amd64": "x86_64", "arm64": "aarch64"}.get(architecture, architecture)
    try:
        return GATEWAY_INSTALLERS[architecture]
    except KeyError:
        raise RuntimeError("Unsupported native Gateway architecture") from None


def gateway_runtime_options(contents, machine):
    """Use the upstream legacy WebKit loader on native ARM.

    The deployed bundled JavaFX crashes in HTTP2Loader's completion callback.
    Keep the vendor runtime, TLS defaults, native sign-in agent and heap limits.
    This is a targeted compatibility mitigation, not a broker session bypass.
    """
    gateway_installer(machine)  # Reject unreviewed processors before mutation.
    if machine.lower() not in ("aarch64", "arm64"):
        return contents
    prefix = "-Dcom.sun.webkit.useHTTP2Loader="
    lines = [line for line in contents.splitlines() if not line.strip().startswith(prefix)]
    return "\n".join(lines + [prefix + "false"]) + "\n"


BASE = Path("/opt/rad-ibgateway")
HOME = Path("/var/lib/rad-ibgateway")
WEB_FIREWALL = '''import shutil,subprocess
binary=shutil.which("iptables")
if binary:
 for port in ("80","443"):
  rule=["INPUT","-p","tcp","--dport",port,"-m","comment","--comment","rad-readonly-web","-j","ACCEPT"]
  result=subprocess.run([binary,"-w","10","-C"]+rule,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
  if result.returncode==1:subprocess.run([binary,"-w","10","-I","INPUT","1"]+rule[1:],check=True)
  elif result.returncode:raise SystemExit("Cannot verify web firewall rule")
'''


def stage(name):
    print(json.dumps({"readonly_setup_stage": name}), flush=True)


def run(args, timeout=900, input=None):
    result = subprocess.run(args, input=input, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if result.returncode:
        # Never echo argv, GUI config, passwords or broker logs.
        detail = result.stderr.decode(errors="replace")[-700:] if args[0] in ("apt-get", "caddy", "systemctl") else ""
        if args[0] == "systemctl" and "caddy.service" in args:
            diagnostic = subprocess.run(["journalctl", "-u", "caddy.service", "-n", "12", "--no-pager", "-o", "cat"],
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
            detail += "\n" + diagnostic.stdout.decode(errors="replace")[-1800:]
        raise RuntimeError("Host command failed: " + Path(args[0]).name + " " + detail)
    return result.stdout


def unit(name, command, extra="", user="rad-gateway", memory="", group=None):
    return "\n".join(["[Unit]", "Description=Rad read-only gateway " + name,
        "After=network-online.target rad-gateway-desktop.service" if name != "desktop" else "After=network-online.target",
        "[Service]", "Type=simple", "User=" + user, "Group=" + (group or user),
        "Environment=HOME=" + str(HOME), "Environment=DISPLAY=:1", "Environment=XAUTHORITY=" + str(HOME / ".Xauthority"),
        "WorkingDirectory=" + str(HOME), "ExecStart=" + command, "Restart=on-failure", "RestartSec=15",
        "UMask=0077", "NoNewPrivileges=true", "ProtectSystem=strict", "ProtectHome=true",
        "ReadWritePaths=" + str(HOME), "ReadWritePaths=/tmp", extra, memory,
        "[Install]", "WantedBy=multi-user.target", ""])


def verify_gateway_web(timeout=60):
    # A running websockify process can still reset HTTP during display startup.
    # Retry only this read-only readiness probe, never a broker login command.
    deadline = time.monotonic() + timeout
    while True:
        try:
            with urlopen("http://127.0.0.1:6080/core/rfb.js", timeout=5) as response:
                source = response.read(500000)
        except OSError:
            if time.monotonic() >= deadline:
                raise RuntimeError("Gateway web service not ready before timeout") from None
            time.sleep(2)
            continue
        if b"export default class RFB" not in source:
            raise RuntimeError("Gateway web GUI asset check failed")
        return


def start_gateway_services(changed, agent_changed):
    if "desktop" in changed:
        run(["systemctl", "stop", *["rad-gateway-" + name + ".service" for name in ("web", "app", "window", "desktop")]])
    else:
        # install_novnc replaces its directory. Even an unchanged web unit must
        # reopen that directory instead of serving from its removed working dir.
        run(["systemctl", "stop", "rad-gateway-web.service"])
    if "desktop" not in changed and ("app" in changed or agent_changed):
        run(["systemctl", "stop", "rad-gateway-app.service"])
    run(["systemctl", "enable", "--now", "rad-web-firewall.service"])
    for name in ("desktop", "window", "app", "web"):
        run(["systemctl", "enable", "--now", "rad-gateway-" + name + ".service"])


def caddy_config(host):
    if not host.startswith("rad-trader.") or not host.endswith(".sslip.io") or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-." for c in host):
        raise ValueError("Unexpected public hostname")
    return host + """ {
  handle /gateway/* {
    forward_auth 127.0.0.1:8787 {
      uri /api/proxy-auth
    }
    @viewer path /gateway/vnc.html /gateway/input.js /gateway/input.css /gateway/input-model.js
    handle @viewer {
      reverse_proxy 127.0.0.1:8787
    }
    handle {
      uri strip_prefix /gateway
      reverse_proxy 127.0.0.1:6080 {
        stream_timeout 10m
      }
    }
  }
  handle {
    reverse_proxy 127.0.0.1:8787 {
      header_up -Tailscale-User-Login
      header_up -Tailscale-User-Name
    }
  }
}
"""


def setup(data):
    if os.geteuid() != 0:
        raise RuntimeError("Privileged host setup required")
    gateway_url, gateway_sha = gateway_installer(platform.machine())
    health = json.load(urlopen("http://127.0.0.1:8787/health", timeout=5))
    if health.get("read_only") is not True:
        raise RuntimeError("Deploy and verify read-only application before public setup")
    if health.get("login_mode")=="broker":
        raise RuntimeError("Broker-only host must not be reset to shared owner mode")
    manifest = json.loads(Path("/opt/rad-trader/current/release.json").read_text())
    if manifest["revision"] != data["revision"]:
        raise RuntimeError("Expected same tested deployed release")
    # Reviewed receiver update only; retain the existing forced key, sudo rule,
    # public origin and owner credential. Optional assets admit older rollbacks.
    receiver = Path(__file__).with_name("receiver.py").read_bytes()
    compile(receiver, "reviewed_receiver", "exec")
    target = Path("/usr/local/sbin/rad-trader-deploy")
    if target.is_symlink():
        raise RuntimeError("Unexpected receiver link")
    temporary = target.with_suffix(".next")
    temporary.unlink(missing_ok=True)
    temporary.write_bytes(receiver)
    temporary.chmod(0o755)
    os.chown(temporary, 0, 0)
    temporary.replace(target)
    stage("reviewed_receiver_updated")
    mem = {k: int(v.split()[0]) for k, v in (line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())}
    first_install = not (BASE / "gateway/ibgateway").exists()
    if mem["MemTotal"] < 900 * 1024 or (first_install and mem["MemAvailable"] < 450 * 1024) or shutil.disk_usage("/opt").free < 3 * 1024**3:
        raise RuntimeError("Insufficient free host resources; no paid fallback")
    os.environ["DEBIAN_FRONTEND"] = "noninteractive"
    stage("installing_signed_ubuntu_packages")
    run(["apt-get", "update"])
    run(["apt-get", "install", "-y", "--no-install-recommends", "tigervnc-standalone-server",
         "openbox", "websockify", "xauth", "x11-xserver-utils", "python3-venv", "libxrender1", "libxtst6", "libxi6", "libnss3",
         "gnupg", "debian-keyring", "debian-archive-keyring", "apt-transport-https"])
    # Ubuntu's bundled Caddy predates stream_timeout. Use the vendor's signed
    # stable repository from https://caddyserver.com/docs/install.
    stage("installing_vendor_stable_caddy")
    with urlopen("https://dl.cloudsmith.io/public/caddy/stable/gpg.key", timeout=30) as response:
        key = response.read(65537)
    if len(key) > 65536 or b"BEGIN PGP PUBLIC KEY" not in key:
        raise RuntimeError("Unexpected vendor repository key")
    keyring = "/usr/share/keyrings/caddy-stable-archive-keyring.gpg"
    run(["gpg", "--batch", "--yes", "--dearmor", "--output", keyring], input=key)
    Path(keyring).chmod(0o644)
    Path("/etc/apt/sources.list.d/caddy-stable.list").write_text(
        "deb [signed-by=" + keyring + "] https://dl.cloudsmith.io/public/caddy/stable/deb/debian any-version main\n")
    run(["apt-get", "update"])
    run(["apt-get", "install", "-y", "caddy"])
    stage("preparing_isolated_gateway")
    try:
        owner = pwd.getpwnam("rad-gateway")
    except KeyError:
        run(["useradd", "--system", "--home", str(HOME), "--shell", "/usr/sbin/nologin", "rad-gateway"])
        owner = pwd.getpwnam("rad-gateway")
    for path in (BASE, HOME):
        if path.is_symlink():
            raise RuntimeError("Unexpected setup directory link")
        path.mkdir(exist_ok=True, mode=0o700 if path == HOME else 0o755)
    os.chown(HOME, owner.pw_uid, owner.pw_gid)
    HOME.chmod(0o700)
    try: grp.getgrnam("rad-gateway-login")
    except KeyError: run(["groupadd", "--system", "rad-gateway-login"])
    raw_agent = Path(__file__).with_name("gateway-agent.jar").read_bytes()
    if len(raw_agent) > 200000 or hashlib.sha256(raw_agent).hexdigest() != data["agent_sha256"]:
        raise RuntimeError("Native bridge artifact mismatch")
    with zipfile.ZipFile(io.BytesIO(raw_agent)) as archive:
        manifest = archive.read("META-INF/MANIFEST.MF").decode("ascii").replace("\r", "")
        if "Rad-Source-Revision: " + data["revision"] not in manifest:
            raise RuntimeError("Native bridge revision mismatch")
    agent = BASE / "login-agent.jar"
    agent_changed = not agent.exists() or agent.read_bytes() != raw_agent
    staged_agent = BASE / "login-agent.jar.next"
    staged_agent.unlink(missing_ok=True); staged_agent.write_bytes(raw_agent); staged_agent.chmod(0o644)
    staged_agent.replace(agent)
    stage("installing_integrity_pinned_novnc")
    install_novnc(BASE / "novnc")
    installer = BASE / "gateway-installer.sh"
    response_file = BASE / "gateway/.install4j/response.varfile"
    expected_settings = "jtsConfigDir=" + str(HOME / "Jts")
    correct_settings = response_file.exists() and expected_settings in response_file.read_text().splitlines()
    if not (BASE / "gateway/ibgateway").exists() or not correct_settings:
        if (BASE / "gateway").exists():
            # The first root installer chooses /root/Jts; retain its software as
            # a rollback copy and install under the isolated Gateway identity.
            subprocess.run(["systemctl", "stop", "rad-gateway-app.service"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            backup = BASE / ("gateway-before-user-config-" + str(int(time.time())))
            (BASE / "gateway").rename(backup)
        (BASE / "gateway").mkdir(mode=0o755)
        os.chown(BASE / "gateway", owner.pw_uid, owner.pw_gid)
        download(gateway_url, gateway_sha, installer, 500 * 1024**2)
        run(["runuser", "-u", "rad-gateway", "--", "bash", str(installer), "-q", "-dir", str(BASE / "gateway")], timeout=300)
        run(["chown", "-R", "root:root", str(BASE / "gateway")])
        if not response_file.exists() or expected_settings not in response_file.read_text().splitlines():
            raise RuntimeError("Gateway installer did not select its private writable settings directory")
        installer.unlink()
    options = BASE / "gateway/ibgateway.vmoptions"
    if options.exists():
        lines = [line for line in options.read_text().splitlines() if not line.startswith(("-Xmx", "-Xms", "-javaagent:/opt/rad-ibgateway/login-agent.jar"))]
        contents = "\n".join(lines + ["-Xmx256m", "-Xms64m", "-javaagent:" + str(agent) + "=/run/rad-gateway-login/control.sock"]) + "\n"
        options.write_text(gateway_runtime_options(contents, platform.machine()))
    if not (BASE / "venv/bin/python").exists():
        run(["python3", "-m", "venv", str(BASE / "venv")])
    installed = BASE / "official-sdk-installed"
    if not installed.exists():
        stage("installing_pinned_official_sdk")
        run([str(BASE / "venv/bin/python"), str(Path(__file__).with_name("install_ibapi.py"))], timeout=600)
        installed.write_text("10.50.2\n")
    authority = HOME / ".Xauthority"
    if not authority.exists():
        authority.touch(mode=0o600)
        run(["xauth", "-f", str(authority), "source", "-"], input=("add :1 . " + secrets.token_hex(16) + "\n").encode())
        os.chown(authority, owner.pw_uid, owner.pw_gid)
    Path("/tmp/.X11-unix").mkdir(mode=0o1777,exist_ok=True)
    Path("/tmp/.X11-unix").chmod(0o1777)
    firewall = BASE / "web_firewall.py"
    firewall.write_text(WEB_FIREWALL)
    Path("/etc/systemd/system/rad-web-firewall.service").write_text(
        "[Unit]\nAfter=network-online.target netfilter-persistent.service ufw.service\nBefore=caddy.service\n"
        "[Service]\nType=oneshot\nExecStart=/usr/bin/python3 " + str(firewall) + "\nRemainAfterExit=yes\n"
        "[Install]\nWantedBy=multi-user.target\n")
    wait = BASE / "wait_display.py"
    wait.write_text("import pathlib,time\nfor _ in range(30):\n if pathlib.Path('/tmp/.X11-unix/X1').exists(): break\n time.sleep(1)\nelse: raise SystemExit('Display not ready')\n")
    services = {
        "desktop": unit("desktop", "/usr/bin/Xtigervnc :1 -r -geometry 1280x800 -depth 24 -localhost yes -SecurityTypes None -rfbport 5901 -nolisten tcp -auth " + str(authority), memory="MemoryMax=128M"),
        "window": unit("window", "/usr/bin/openbox", extra="ExecStartPre=/usr/bin/python3 " + str(wait), memory="MemoryMax=64M"),
        "app": unit("app", str(BASE / "gateway/ibgateway"), extra="ExecStartPre=/usr/bin/python3 " + str(wait) + "\nRuntimeDirectory=rad-gateway-login\nRuntimeDirectoryMode=0750\nReadWritePaths=/run/rad-gateway-login", memory="MemoryMax=550M\nMemoryHigh=450M", group="rad-gateway-login"),
        "web": unit("web", "/usr/bin/websockify --web=" + str(BASE / "novnc") + " 127.0.0.1:6080 127.0.0.1:5901", memory="MemoryMax=100M")}
    changed = set()
    for name, content in services.items():
        path = Path("/etc/systemd/system/rad-gateway-" + name + ".service")
        if not path.exists() or path.read_text() != content:
            changed.add(name)
        path.write_text(content)
    dropin = Path("/etc/systemd/system/rad-trader.service.d")
    dropin.mkdir(exist_ok=True)
    (dropin / "sdk.conf").write_text("[Service]\nExecStart=\nExecStart=" + str(BASE / "venv/bin/python") + " -m rad.server\nSupplementaryGroups=rad-gateway-login\n")
    config_path = Path("/var/lib/rad-trader/config.json")
    if config_path.is_symlink():
        raise RuntimeError("Private configuration cannot be a symlink")
    config = json.loads(config_path.read_text())
    config.update(origin=data["origin"], tailnet_user=None, live_enabled=False, broker_kind="tws", gateway_port=4001)
    preflight = Path("/etc/caddy/rad-viewer-preflight.conf")
    preflight.write_text(caddy_config(data["origin"].removeprefix("https://")))
    run(["caddy", "validate", "--adapter", "caddyfile", "--config", str(preflight)])
    preflight.replace("/etc/caddy/Caddyfile")
    # Preserve any real account choice; no invented ids or trading fence changes.
    config_path.write_text(json.dumps(config))
    config_path.chmod(0o600)
    password = data.get("password")
    if password:
        if any(c in password for c in "\r\n\x00"):
            raise RuntimeError("Website password must be a single line without null characters")
        env = Path("/etc/rad-trader.env")
        lines = [line for line in env.read_text().splitlines() if not line.startswith("RAD_PASSWORD=")]
        # EnvironmentFile supports quoted values. JSON string quoting preserves punctuation.
        env.write_text("\n".join(lines + ["RAD_PASSWORD=" + json.dumps(password,ensure_ascii=False)]) + "\n")
        env.chmod(0o600)
    stage("starting_bounded_gateway_and_https_services")
    run(["systemctl", "daemon-reload"])
    start_gateway_services(changed, agent_changed)
    run(["systemctl", "restart", "rad-trader.service"])
    # Retire the old private HTTPS listener while retaining Tailscale SSH/CI.
    # A wildcard public HTTPS listener must not compete for port443 with Serve.
    run(["tailscale", "serve", "reset"])
    run(["systemctl", "enable", "caddy.service"])
    run(["systemctl", "reset-failed", "caddy.service"])
    run(["systemctl", "restart", "caddy.service"])
    time.sleep(8)
    for name in ("desktop", "window", "app", "web"):
        run(["systemctl", "is-active", "rad-gateway-" + name + ".service"])
    stage("waiting_for_gateway_web_assets")
    verify_gateway_web()
    xsettings = run(["runuser", "-u", "rad-gateway", "--", "env", "DISPLAY=:1", "XAUTHORITY=" + str(authority), "xset", "q"])
    if b"auto repeat:  off" not in xsettings:
        raise RuntimeError("Gateway keyboard repeat is not disabled")
    stage("checking_native_login_fields")
    deadline = time.monotonic() + 90
    native_state = "unavailable"
    while time.monotonic() < deadline:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
                channel.settimeout(5); channel.connect("/run/rad-gateway-login/control.sock")
                channel.sendall(struct.pack(">I", 6) + b"STATUS")
                def read(size):
                    raw=b""
                    while len(raw)<size:
                        part=channel.recv(size-len(raw))
                        if not part:raise OSError("Incomplete native reply")
                        raw+=part
                    return raw
                size=struct.unpack(">I",read(4))[0]
                if not 0<size<=64:raise RuntimeError("Invalid native reply")
                native_state=read(size).decode("ascii")
            if native_state == "login_ready":break
        except OSError:pass
        time.sleep(2)
    if native_state != "login_ready":
        raise RuntimeError("Native login fields not ready: " + (native_state if native_state in {"unavailable","window_starting","unsupported_layout","awaiting_confirmation"} else "unrecognised"))
    print(json.dumps({"gateway_services_active": True, "sdk_installed": True,
                      "read_only": True, "website_password_set": bool(password), "broker_login_required": True,
                      "gateway_key_repeat_disabled": True, "novnc_version": "1.7.0",
                      "native_login_bridge_installed": True, "native_login_fields_ready": True}))


if __name__ == "__main__":
    setup(json.loads(sys.stdin.read()))

