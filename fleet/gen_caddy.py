#!/usr/bin/env python3
"""Generate a Caddyfile that maps /<name>/* to each enabled server's port.

flush_interval -1 disables buffering so text/event-stream (MCP) passes through
without being held until the response completes.
"""
import argparse

import yaml


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default="fleet/servers.yaml")
    ap.add_argument("--only", default="")
    ap.add_argument("--out", default="/tmp/fleet/Caddyfile")
    ap.add_argument("--listen", default=":8080")
    args = ap.parse_args()

    manifest = yaml.safe_load(open(args.manifest))
    base = int(manifest.get("port_base", 8100))
    only = [s.strip() for s in args.only.split(",") if s.strip()]

    lines = ["{", "\tauto_https off", "\tadmin off", "}", "", f"{args.listen} {{",
             "\thandle /health {", '\t\trespond "ok" 200', "\t}"]
    for idx, spec in enumerate([s for s in manifest.get("servers", []) if s.get("enabled", True)]):
        if only and spec["name"] not in only:
            continue
        port = base + idx
        lines += [
            f"\thandle_path /{spec['name']}/* {{",
            f"\t\treverse_proxy 127.0.0.1:{port} {{",
            "\t\t\tflush_interval -1",
            "\t\t}",
            "\t}",
        ]
    lines.append("}")

    open(args.out, "w").write("\n".join(lines) + "\n")
    print(f"wrote {args.out} ({len(lines)} lines)")


if __name__ == "__main__":
    main()
