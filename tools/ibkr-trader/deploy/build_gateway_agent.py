"""Compile and exercise the attended Swing bridge without broker credentials."""
import argparse
from pathlib import Path
import re
import subprocess


def build(output, revision):
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Expected tested revision")
    root = Path(__file__).parent / "gateway-login"
    output = Path(output); output.mkdir(parents=True, exist_ok=True)
    classes, tests = output / "classes", output / "tests"
    classes.mkdir(exist_ok=True); tests.mkdir(exist_ok=True)
    subprocess.run(["javac", "--release", "17", "-proc:none", "-g:none", "-d", str(classes),
                    str(root / "src/rad/gateway/LoginAgent.java")], check=True, timeout=60)
    subprocess.run(["javac", "--release", "17", "-proc:none", "-cp", str(classes), "-d", str(tests),
                    str(root / "tests/rad/gateway/LoginAgentTest.java")], check=True, timeout=60)
    subprocess.run(["xvfb-run", "-a", "java", "-ea", "-cp", str(classes)+":"+str(tests),
                    "rad.gateway.LoginAgentTest"], check=True, timeout=60)
    manifest = output / "MANIFEST.MF"
    manifest.write_text("Manifest-Version: 1.0\nPremain-Class: rad.gateway.LoginAgent\nRad-Source-Revision: " + revision + "\n\n")
    subprocess.run(["jar", "--create", "--file", str(output / "gateway-agent.jar"), "--manifest", str(manifest),
                    "-C", str(classes), "."], check=True, timeout=60)


if __name__ == "__main__":
    parser=argparse.ArgumentParser();parser.add_argument("output");parser.add_argument("revision")
    args=parser.parse_args();build(args.output,args.revision)
