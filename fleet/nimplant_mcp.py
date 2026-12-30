#!/usr/bin/env python3
"""MCP front-end for a NimPlant server.

NimPlant ships a REST API (server/api/server.py) but no MCP. This exposes the
operator surface - implants, commands, console, exit - and nothing else. The
upstream server has no authentication, so it must stay on loopback and this
process is the only way in.
"""
import argparse
import json
import urllib.error
import urllib.request

try:  # mcp >= 2 renamed FastMCP to MCPServer
    from mcp.server.mcpserver import MCPServer
    from mcp.server.transport_security import TransportSecuritySettings
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer

    TransportSecuritySettings = None


def build(upstream: str) -> MCPServer:
    base = upstream.rstrip("/")

    def call(path: str, method: str = "GET", body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            base + path, data=data, method=method,
            headers={"content-type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read().decode()
        except urllib.error.HTTPError as e:
            return {"ok": False, "status": e.code, "error": e.read().decode()[:400]}
        except urllib.error.URLError as e:
            return {"ok": False, "error": f"upstream unreachable: {e.reason}"}
        return json.loads(raw) if raw.strip() else {"ok": True}

    mcp = MCPServer("nimplant")

    @mcp.tool()
    def np_server_info() -> dict:
        """Server configuration and status."""
        return call("/api/server")

    @mcp.tool()
    def np_list_implants() -> dict:
        """Every NimPlant that has registered, with GUID and metadata."""
        return call("/api/nimplants")

    @mcp.tool()
    def np_get_implant(guid: str) -> dict:
        """Details for one implant."""
        return call(f"/api/nimplants/{guid}")

    @mcp.tool()
    def np_list_commands() -> dict:
        """Commands the server accepts from an operator."""
        return call("/api/commands")

    @mcp.tool()
    def np_run_command(guid: str, command: str) -> dict:
        """Queue a command for an implant. Output arrives on the console."""
        return call(f"/api/nimplants/{guid}/command", "POST", {"command": command})

    @mcp.tool()
    def np_get_console(guid: str, lines: int = 100) -> dict:
        """Recent console output for an implant."""
        return call(f"/api/nimplants/{guid}/console/{int(lines)}")

    @mcp.tool()
    def np_exit_implant(guid: str) -> dict:
        """Tell an implant to exit."""
        return call(f"/api/nimplants/{guid}/exit", "POST", {})

    return mcp


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--upstream", default="http://127.0.0.1:31337")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8200)
    # The SDK rejects requests whose Host is not allowlisted (421). The Worker
    # hostname is stable, so it is named explicitly and rebinding protection
    # stays on rather than being disabled.
    ap.add_argument("--allowed-host", action="append", default=None,
                    help="Host header value to accept (repeatable)")
    args = ap.parse_args()
    hosts = args.allowed_host or [
        "mmcp.second-brain-minop1098.workers.dev",
        "127.0.0.1:*",
        "localhost:*",
    ]
    security = None
    if TransportSecuritySettings is not None:
        security = TransportSecuritySettings(allowed_hosts=hosts)
    build(args.upstream).run(
        transport="streamable-http", host=args.host, port=args.port,
        **({"transport_security": security} if security else {}),
    )


if __name__ == "__main__":
    main()
