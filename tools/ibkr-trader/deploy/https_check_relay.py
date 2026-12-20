#!/usr/bin/python3
"""Forced-command TCP relay to the single loopback Rad Trader CI vhost.

No shell command, SSH port forwarding, target override or broker access.
The TLS handshake remains end to end between the browser and Caddy.
"""
import os
import socket
import sys
import threading

DESTINATION = ("127.0.0.1", 17443)
COMMAND = "rad-https-check"


def relay(connect=socket.create_connection, source=None, sink=None, command=None):
    if command != COMMAND:
        raise PermissionError("Only the Rad Trader HTTPS check is allowed")
    source = source if source is not None else sys.stdin.buffer
    sink = sink if sink is not None else sys.stdout.buffer
    with connect(DESTINATION, timeout=10) as upstream:
        upstream.settimeout(120)

        def upload():
            try:
                while chunk := source.read1(65536):
                    upstream.sendall(chunk)
            except (OSError, ValueError):
                pass
            finally:
                try:
                    upstream.shutdown(socket.SHUT_WR)
                except OSError:
                    pass

        threading.Thread(target=upload, daemon=True).start()
        try:
            while chunk := upstream.recv(65536):
                sink.write(chunk)
                sink.flush()
        except (OSError, ValueError):
            pass


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit(1)
    relay(command=os.environ.get("SSH_ORIGINAL_COMMAND"))
