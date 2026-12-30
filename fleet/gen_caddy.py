#!/usr/bin/env python3
"""Generate a Caddyfile that maps /<name>/* to each enabled server's port.

flush_interval -1 disables buffering so text/event-stream (MCP) passes through
without being held until the response completes.
"""
import argparse
import os

import yaml


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default="fleet/servers.yaml")
    ap.add_argument("--only", default="")
    ap.add_argument("--out", default="/tmp/fleet/Caddyfile")
    ap.add_argument("--listen", default=":18080")
    args = ap.parse_args()

    manifest = yaml.safe_load(open(args.manifest))
    base = int(manifest.get("port_base", 8100))
    only = [s.strip() for s in args.only.split(",") if s.strip()]

    token = os.environ.get("FLEET_TOKEN", "")
    lines = ["{", "\tauto_https off", "\tadmin off", "}", "", f"{args.listen} {{"]
    if token:
        # The tunnel hostname is public and appears in the job log, so the
        # worker is the only intended way in: it sets this header, and nothing
        # else can. Without a token the generator stays open, which is only
        # safe for a local run.
        lines += [f"\t@fleet header X-Fleet-Auth {token}",
                  "\thandle @fleet {"]
    lines += ["\t\thandle /health {", '\t\t\trespond "ok" 200', "\t\t}"]
    servers = manifest.get("servers", [])
    selected = [s for s in servers if s.get("enabled", True)]
    have = {s["name"] for s in selected}
    selected += [s for s in servers if s["name"] in only and s["name"] not in have]
    for idx, spec in enumerate(selected):
        if only and spec["name"] not in only:
            continue
        port = base + idx
        lines += [
            f"\t\thandle_path /{spec['name']}/* {{",
            f"\t\t\treverse_proxy 127.0.0.1:{port} {{",
            "\t\t\t\tflush_interval -1",
            # The tunnel hostname changes every run and would otherwise reach the
            # member as Host, which the MCP SDK rejects as a rebinding attempt.
            f"\t\t\t\theader_up Host 127.0.0.1:{port}",
            "\t\t\t}",
            "\t\t}",
        ]
    if token:
        lines += ["\t}", '\trespond "forbidden" 403']
    lines.append("}")

    open(args.out, "w").write("\n".join(lines) + "\n")
    print(f"wrote {args.out} ({len(lines)} lines)")


if __name__ == "__main__":
    main()
