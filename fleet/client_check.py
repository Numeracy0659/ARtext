#!/usr/bin/env python3
"""Verify an MCP endpoint the way a real client does, using the official SDK.

Hand-rolled JSON-RPC proves a server answers; it does not prove a client can
connect. This drives the same sequence a client does -- initialize, session id,
tools/list, two calls, progress notifications -- so the handshake, session
plumbing and streaming are all exercised through whatever edge sits in front.

    pip install mcp
    fleet/client_check.py --url https://<worker>/f/core/mcp --header "X-Proxy-Key: $MMCP_PROXY_KEY"
    fleet/client_check.py --url http://127.0.0.1:8100/mcp

Exits non-zero on the first failure, so it can gate a workflow step.
"""
from __future__ import annotations

import argparse
import json
import sys
import time

import anyio
from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client


def _leaves(err):
    """ExceptionGroups hide the useful error one or two levels down."""
    inner = getattr(err, "exceptions", None)
    if not inner:
        return [err]
    out = []
    for sub in inner:
        out.extend(_leaves(sub))
    return out


async def run(url: str, headers: dict, steps: int, delay: float,
              tool: str | None, args: dict | None) -> int:
    stamps: list[float] = []
    start = [0.0]

    async def progress(p, total, message):
        stamps.append(round(time.time() - start[0], 2))

    async with create_mcp_http_client(headers=headers, timeout=60.0) as client:
        async with streamable_http_client(url, http_client=client) as (read, write):
            async with ClientSession(read, write) as session:
                init = await session.initialize()
                print(f"initialize : {init.protocol_version} | {init.server_info.name}")

                tools = await session.list_tools()
                names = [t.name for t in tools.tools]
                print(f"tools/list : {names}")
                if not names:
                    print("FAIL: no tools advertised", file=sys.stderr)
                    return 1

                if tool:
                    print(f"tools/call : {tool} {json.dumps(args or {})}")
                    out = await session.call_tool(tool, args or {})
                    text = " ".join(getattr(c, "text", "") for c in out.content)[:600]
                    print(f"result     : {text}")
                    if getattr(out, "is_error", False) or getattr(out, "isError", False):
                        print("FAIL: tool returned isError", file=sys.stderr)
                        return 1
                    print("OK: third-party server answered a real call")
                    return 0

                if "echo" not in names:
                    print("OK: handshake and tools/list verified (no call requested)")
                    return 0

                echo = await session.call_tool("echo", {"text": "hello"})
                print(f"tools/call : echo -> {echo.content[0].text}")

                start[0] = time.time()
                result = await session.call_tool(
                    "progress", {"steps": steps, "delay": delay}, progress_callback=progress)
                print(f"tools/call : progress -> {result.content[0].text}")
                print(f"progress   : {len(stamps)} notifications at {stamps}")
                if len(stamps) < 2 or stamps[-1] - stamps[0] < 0.5:
                    print("FAIL: progress did not stream; the edge buffered the response", file=sys.stderr)
                    return 1
                print(f"OK: spread {round(stamps[-1] - stamps[0], 2)}s end to end")
                return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True)
    ap.add_argument("--header", action="append", default=[],
                    help='repeatable, e.g. --header "X-Proxy-Key: abc"')
    ap.add_argument("--tool", default=None, help="call this tool instead of the fleet self-test")
    ap.add_argument("--args", default="{}", help="JSON arguments for --tool")
    ap.add_argument("--steps", type=int, default=5)
    ap.add_argument("--delay", type=float, default=0.4)
    a = ap.parse_args()

    headers = {}
    for h in a.header:
        if ":" not in h:
            sys.exit(f"bad --header {h!r}, want 'Name: value'")
        k, v = h.split(":", 1)
        headers[k.strip()] = v.strip()

    try:
        return anyio.run(run, a.url, headers, a.steps, a.delay, a.tool, json.loads(a.args))
    except BaseException as e:  # anyio wraps failures in an ExceptionGroup
        for leaf in _leaves(e):
            print(f"FAIL: {type(leaf).__name__}: {str(leaf)[:400]}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
