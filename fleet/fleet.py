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

    servers = manifest.get("servers", [])
    selected = [s for s in servers if s.get("enabled", True)]
    have = {s["name"] for s in selected}
    # A member that is off by default still starts when named in --only, so a
    # heavy toolchain can live in the manifest without joining every shard.
    selected += [s for s in servers if s["name"] in only and s["name"] not in have]

    procs, state, failures = [], {}, []
    for idx, spec in enumerate(selected):
        name = spec["name"]
        if only and name not in only:
            continue
        port = base + idx
        env = dict(os.environ)
        env.update({k: str(v) for k, v in (spec.get("env") or {}).items()})
        if spec.get("setup"):
            print(f"setup  {name:<12} installing", flush=True)
            slog = os.path.join(args.log, name + "-setup.log")
            with open(slog, "wb") as sf:
                rc = subprocess.call(spec["setup"], shell=True, stdout=sf,
                                     stderr=subprocess.STDOUT, env=env)
            if rc != 0:
                print(f"setup  {name:<12} FAILED rc={rc}", flush=True)
                print(open(slog, errors="ignore").read()[-3000:], flush=True)
                open(os.path.join(args.log, "failed"), "w").close()
                sys.exit(1)
            print(f"setup  {name:<12} done", flush=True)
        cmd = spec["cmd"].replace("{port}", str(port))
        logf = open(os.path.join(args.log, name + ".log"), "wb")
        proc = subprocess.Popen(cmd, shell=True, stdout=logf, stderr=subprocess.STDOUT,
                                start_new_session=True, env=env)
        procs.append((name, proc))
        state[name] = {"port": port, "pid": proc.pid, "cmd": cmd, "log": logf.name,
                       "timeout": int(spec.get("timeout", args.timeout))}
        print(f"start  {name:<12} :{port}  pid {proc.pid}", flush=True)

    for name, proc in procs:
        port = state[name]["port"]
        ok = wait_port(proc, port, state[name].get("timeout", args.timeout))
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
