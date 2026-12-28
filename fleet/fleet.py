#!/usr/bin/env python3
"""Start enabled MCP servers from the manifest, wait for their ports, then supervise."""
import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time

import yaml


def wait_port(proc, port, timeout):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return True
        except OSError:
            time.sleep(0.5)
    return False


def kill_all(procs):
    for _, proc in procs:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except OSError:
            pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default="fleet/servers.yaml")
    ap.add_argument("--only", default="", help="comma-separated subset of names")
    ap.add_argument("--log", default="/tmp/fleet")
    ap.add_argument("--timeout", type=int, default=40)
    args = ap.parse_args()

    os.makedirs(args.log, exist_ok=True)
    manifest = yaml.safe_load(open(args.manifest))
    base = int(manifest.get("port_base", 8100))
    only = [s.strip() for s in args.only.split(",") if s.strip()]

    procs, state, failures = [], {}, []
    for idx, spec in enumerate([s for s in manifest.get("servers", []) if s.get("enabled", True)]):
        name = spec["name"]
        if only and name not in only:
            continue
        port = base + idx
        cmd = spec["cmd"].replace("{port}", str(port))
        logf = open(os.path.join(args.log, name + ".log"), "wb")
        proc = subprocess.Popen(cmd, shell=True, stdout=logf, stderr=subprocess.STDOUT,
                                start_new_session=True)
        procs.append((name, proc))
        state[name] = {"port": port, "pid": proc.pid, "cmd": cmd, "log": logf.name}
        print(f"start  {name:<12} :{port}  pid {proc.pid}", flush=True)

    for name, proc in procs:
        port = state[name]["port"]
        ok = wait_port(proc, port, args.timeout)
        print(f"health {name:<12} :{port}  {'up' if ok else 'FAILED'}", flush=True)
        if not ok:
            failures.append(name)

    json.dump(state, open(os.path.join(args.log, "ports.json"), "w"), indent=2)
    open(os.path.join(args.log, "failed" if failures else "ready"), "w").close()

    if failures:
        for name in failures:
            print(f"--- {name} log tail ---", flush=True)
            print(open(state[name]["log"]).read()[-2000:], flush=True)
        kill_all(procs)
        sys.exit(1)

    def shutdown(*_):
        kill_all(procs)
        sys.exit(0)

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    while True:
        time.sleep(5)
        for name, proc in procs:
            if proc.poll() is not None:
                print(f"watchdog: {name} exited with {proc.returncode}", flush=True)
                kill_all(procs)
                sys.exit(1)


if __name__ == "__main__":
    main()
