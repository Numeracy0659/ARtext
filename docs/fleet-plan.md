# Plan — offensive-tooling MCP fleet

Status: awaiting decisions in §6. Nothing offensive is exposed yet.

## 1. What exists (verified against GitHub, 2026-12-30)

| requested | verified repo | ★ | what it actually is | runs on |
|---|---|---|---|---|
| NetExec MCP | `mpgn/NetExec-mcp` | 127 | wrapper by the NetExec author; drives `nxc` | Linux ✔ |
| Silver C2 (Sliver) | `schwarztim/sec-sliver-c2-mcp`, `x746b/sliver-mcp`, `d4vydm/sliverc2_mcp` | 12 / 7 / 3 | gRPC **client** for a Sliver teamserver | Linux ✔ |
| Havoc | `schwarztim/sec-havoc-c2-mcp` | 5 | client for a Havoc teamserver API | Linux ✔ |
| Ghidra (GUI) | `LaurieWired/GhidraMCP` | 12 434 | Ghidra **plugin**, needs the GUI running | Linux, GUI |
| Ghidra (headless) | `clearbluejar/pyghidra-mcp` | 482 | CLI/headless via PyGhidra | Linux ✔ |
| PyGhidra | same as above | — | PyGhidra is the library, not a server | Linux ✔ |
| WinDbg | `svnscha/mcp-windbg` (1 700), `NadavLor/windbg-ext-mcp` (119), `gengstah/windbg-mcp` (96), `memoryforensics1/windbg-mcp` (50) | — | DbgEng / pybag; **Windows only** | Windows |
| Windows kernel | `memoryforensics1/windbg-mcp` (KDNET), `glslang/windbg-mcp` | — | needs a debuggee: kernel target or dump | Windows + target |
| AFL++ | `kevin-valerio/aflpp-mcp` | 6 | drives afl-fuzz | Linux ✔ (CPU-heavy) |
| Pwncat | `Vip3r-MC/pwncat-mcp` | 2 | shell handler; needs **inbound** reverse shells | Linux, blocked by ingress |
| AI/C2 | `grisuno/LazyOwn` (838 MCP tools), `jm33-m0/emp3r0r`, `0x7556/wolfshell`, `0xyg3n/claude-c2` | 315 / 2 315 / 292 / 9 | frameworks; the MCP is a control plane | Linux ✔ control plane |
| FreeBuf | **not found** — only `Praket7/freebuff-mcp` (unrelated desktop bridge) | 37 | — | — |
| mcp-security-hub | `D4T4HUN73R/mcp-security-hub` | 1 | a *collection*, not a server | n/a |
| Mcparacite | **not found** | — | — | — |
| Boaz | **not found** | — | — | — |
| SpectraC2 | `thevirtueye/Spectra-C2` | 1 | "educational" C2, **no MCP server** | — |
| Nimbo-C2 | `mertdas/Nimbo-C2` — **no MCP server found** | — | C2 framework | — |

## 2. The structural constraint worth understanding

A GitHub-hosted runner is **outbound only**. Nothing can connect *into* it except
through the cloudflared tunnel, and that tunnel forwards HTTPS to one local port,
on a hostname that changes at every hand-off (≤6 h).

Consequences, stated plainly:

- **A teamserver cannot live here.** Sliver, Havoc, Nimbo-C2 and SpectraC2 all
  need implants to reach them on a stable address and port. Implants pointing at
  a hostname that rotates every six hours lose their C2 within a day. So these
  frameworks must keep running where they run now (VPS, lab, dedicated host).
- **An MCP *client* for a teamserver can live here**, and that is what every one
  of those wrappers actually is: they speak gRPC/HTTP to a teamserver. Hosting
  them here is legitimate and useful — the runner reaches out, nothing comes in.
  It needs a reachable teamserver URL and its credentials.
- **Shell handlers are dead on arrival** for the same ingress reason: pwncat's
  whole job is accepting reverse shells.
- **Windows-only tooling needs a Windows runner.** `windows-latest` exists, but
  it means a second workflow (PowerShell, cloudflared.exe, no Caddy), and WinDbg
  with nothing to debug is a tool surface that answers every call with an error.
  Kernel debugging additionally needs a second machine for KDNET.

## 3. Feasibility tiers

**Tier 1 — host it, verify it, no credentials needed**
- NetExec MCP (Linux, pip)
- Ghidra headless via `pyghidra-mcp` (JDK 21 + Ghidra ~1.5 GB; own shard)
- AFL++ MCP (apt afl++ incl. QEMU mode; own shard, CPU-hungry)

**Tier 2 — hostable, needs something from you**
- Sliver / Havoc / LazyOwn control planes — need teamserver URL + creds
- WinDbg — needs the Windows workflow, plus a target or dump to be useful

**Tier 3 — I recommend against**
- pwncat MCP: cannot receive the shells it exists to handle
- SpectraC2, Nimbo-C2: no MCP server exists; writing one is a project, not a config
- Forcing the `GhidraMCP` GUI plugin to run headless: `pyghidra-mcp` is the
  supported path and does the same job better

**Tier 4 — not found:** Boaz, Mcparacite, FreeBuf (as an MCP server),
mcp-security-hub (a collection, not a server). Send links and I'll re-check.

## 4. Shard layout

| shard | members | why separate |
|---|---|---|
| `recon` | netexec, nmap | light, network-bound |
| `re` | pyghidra | 1.5 GB download + JVM heap |
| `fuzz` | aflpp | saturates 4 vCPU |
| `c2` | sliver, havoc, lazyown | low CPU, holds teamserver sessions |
| `win` | windbg | different OS, separate workflow |

Each shard keeps its own tunnel, lease and keepalive chain, as built.

## 5. Hardening gate (required before anything offensive is reachable)

The fleet today is one static key on a public endpoint. That is adequate for
`nmap` and `fs`. It is not adequate for a C2 control plane.

1. **Per-shard keys** — the Worker validates a key against the shard being
   called, so the `recon` key cannot drive the `c2` shard.
2. **IP allowlist** — the Worker checks `CF-Connecting-IP` against a list held in
   KV; anything else is refused before it reaches a tunnel.
3. **Call audit** — Caddy logs every request per member, shipped as a workflow
   artifact each run so there is a record of what was invoked.
4. **Private repo, or no self-hosted runner.** Self-hosted runners on a *public*
   repo let any contributor execute code on that host. If a Windows or VPS runner
   is ever added, the repo goes private first.
5. **Authorization** — these are offensive tools. The fleet keeps its own rule:
   a member is enabled for an engagement, and the endpoint is not a shared
   public service.

## 6. Decisions I need from you

1. Tier 3 confirmations: drop pwncat, SpectraC2, Nimbo-C2 wrapper, or want me to
   build something custom?
2. Links for **Boaz**, **Mcparacite**, **FreeBuf**, **mcp-security-hub** — or
   substitutes.
3. For the C2 tier: teamserver URL(s) and credentials, or defer that shard.
4. Windows shard: yes/no (adds a second workflow, needs a target to be useful).
5. Hardening: per-shard keys + IP allowlist now, or after the first batch?
   My recommendation: before the `c2` shard goes live, not necessarily before
   `recon`/`re`/`fuzz`.

## 7. Batch A install facts (from each project's own documentation)

| member | install | how it serves | needs |
|---|---|---|---|
| `netexec` | `uv tool install netexec-mcp` (stdio) | supergateway → streamableHttp on its port | `nxc` itself (`pipx install netexec`); env `NXC_SCOPE`, `NXC_MODE` |
| `pyghidra` | `pip install pyghidra-mcp` | `pyghidra-mcp --transport streamable-http` — its own HTTP server, no bridge | JDK 21, Ghidra under `GHIDRA_INSTALL_DIR` |
| `aflpp` | `npm install` in the repo (stdio) | supergateway → streamableHttp on its port | `afl++` (apt, incl. QEMU mode), clang/llvm |

`netexec-mcp` enforces `NXC_SCOPE` (target allowlist) and `NXC_MODE` (suggest-only
through full exploitation) *inside* the tool. I will pin `NXC_MODE` to the
narrowest mode that does the job, so scope is enforced twice: at the edge and in
the server.

`pyghidra-mcp` is the headless path for Ghidra: no GUI plugin, no X server.

## 8. Execution order

1. Batch A (no credentials): netexec, pyghidra, aflpp — install pinned, verify
   with a real call, then regenerate the endpoint sheet.
2. Hardening (§5) once Batch A is proven.
3. Batch B: C2 control planes, when teamserver access is in hand.
4. Batch C: Windows shard, if you want it.

Each batch ends with a fresh endpoint sheet, a link that expires, and a written
record of what failed and why.
