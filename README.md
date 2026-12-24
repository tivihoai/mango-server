# Mango Server

![Mango Server logo](assets/logo.png)

**One central server to see and control all your Windows machines — and a
standard MCP endpoint so any AI assistant can control them too.**

Mango Server is the hub. Windows machines run **Mango Client** and connect
*out* to the server over WebSocket, so the machines need **no inbound ports**.
An administrator approves each machine on a web dashboard, and from then on
the machine can be controlled from the dashboard or from any MCP-compatible
AI (Claude Desktop, Gemini CLI, ChatGPT, …) through the server's MCP
endpoint.

- **Server:** Mango Server `1.4.3` — pure Python (Starlette / uvicorn /
  websockets / MCP).
- **Client:** Mango Client `2.3.3` (Windows), `2.3.1` (Linux) and `2.3.0`
  (macOS) — Windows runs as SYSTEM at startup, 113 tools in the
  engine (full scope by default since Server 1.4.0), self-updates
  from the server.

> **Status:** this project is used in production on a small home setup
> (one server, a handful of Windows machines). The server runs on Windows
> or Linux with systemd (Debian/Ubuntu tested in production since
> 1.4.3); clients run on Windows, Linux and macOS.

## How it works

```
AI assistant (Claude / Gemini / ChatGPT) ── MCP (Bearer token) ──┐
Web browser ── dashboard (admin password) ───────────────────────┤
                                                                  ▼
                                              ┌─────────────────────────────────┐
                                              │  Mango Server (port 8443)       │
                                              │  • MCP endpoint  • Dashboard    │
                                              │  • WebSocket hub • Monitor      │
                                              │  • Packages      • Audit log    │
                                              └──────────────┬──────────────────┘
                                                             │ WebSocket (clients dial out)
                              ┌──────────────────────────────┼──────────────────────────────┐
                              ▼                              ▼                              ▼
                    ┌───────────────────┐         ┌───────────────────┐         ┌───────────────────┐
                    │ Mango Client      │         │ Mango Client      │         │ Mango Client      │
                    │ Windows machine 1 │         │ Windows machine 2 │         │ Windows machine 3 │
                    │ full scope default │         │ full scope default │         │ full scope default │
                    └───────────────────┘         └───────────────────┘         └───────────────────┘
```

See [`assets/architecture.svg`](assets/architecture.svg) for the full
diagram.

A machine never accepts inbound connections. It dials out to the server,
sends a heartbeat, and waits for calls. The server routes every call over
that same WebSocket. If the server goes down, the client keeps retrying;
when the server comes back, the machine reconnects by itself.

## Features

### Server

- **Standard MCP endpoint** — the server *is* an MCP server
  (Streamable HTTP, JSON-RPC 2.0, protocol `2025-06-18`). One connection
  gives an AI exactly 5 tools:
  `machine_list`, `machine_status`, `machine_call`, `machine_restart`,
  `machine_upgrade` (admin token group only).
  `machine_call` is the universal remote: it runs any of a machine's
  enabled tools and returns the result.
- **Web dashboard** — dark theme, live overview cards (total / online /
  offline / SSH / RDP / last scan), a machine table with real CPU, RAM,
  GPU and disk figures, search and filters, auto-refresh every 10 s, and
  a "Scan now" button. Tabs: Dashboard, Reports, Machine logs,
  Operation log, plus Agent token, OAuth (Gemini/Claude) and Config.
- **Background monitor** — pings every machine every 10 s and pulls full
  system stats (`system_info`) every 5 min. Machine names follow the real
  Windows computer name automatically.
- **Machine approval** — new machines start as *pending*. Nothing is
  controllable until an administrator approves it on the dashboard.
  Approval assigns the machine's tool scope: **Full** (all 113 tools)
  by default since 1.4.0, or **Restricted** (the narrowed 70-tool
  scope) if the admin picks it at approval time.
- **Free setup, server-side approval (since 1.3.2)** — install the
  client and it registers itself with no code. The machine appears as
  *pending* (name, IP, registration time, duplicate-name warning) and
  nothing is controllable until an administrator approves it on the
  dashboard — approval is the gate. At most 20 machines can wait for
  approval at once, enrollment is rate-limited per IP, and every
  enrollment is audited. Anyone who knows the server URL can create a
  pending entry, so check name/IP before approving. Old clients that
  still send a one-time enrollment code keep working.
- **Agent tokens** — create one token per AI / integration. Each token
  has its own machine list (`["*"]` or specific machines) and its own
  tool groups (`read`, `control`, `files`, `admin`). A token is shown
  **once** at creation; the server stores only its hash. Revoke a token
  any time to cut that AI off without touching the others.
- **OAuth 2.0 for MCP clients (since 1.3.0)** — Gemini refuses a static
  bearer token and requires OAuth, so the server is now also an OAuth
  2.0 authorization server (authorization code + PKCE S256, RFC 7591
  dynamic client registration, RFC 8414 + RFC 9728 metadata). Create an
  OAuth client on the dashboard (tab **OAuth (Gemini/Claude)**): the client ID
  + secret (shown once, stored as scrypt hash) go into Gemini's "add
  MCP server" form, together with MCP Server URL
  `https://your-server.example.com/mcp`, Authorization URL
  `.../oauth/authorize` and Token URL `.../oauth/token`. Each OAuth
  client is bound to machines + tool groups exactly like an agent
  token; access tokens live 1 hour, refresh tokens rotate on use, and
  the MCP endpoint accepts both bearer agent tokens and OAuth access
  tokens (401 replies carry a `WWW-Authenticate` header pointing at the
  protected-resource metadata, so standard MCP clients discover the
  authorization server themselves). Gemini can also register itself as
  a dynamic public client — then the admin picks machines + tool groups
  on the consent page.
- **Remote upgrade & restart** — upload a client package (`.zip`) on the
  dashboard, set it as the target version for a machine, and the client
  downloads it, verifies the SHA-256 **and the Ed25519 signature**
  (the server signs every uploaded package; the client pins the
  server's public key on first contact), installs it and restarts
  itself. Since 1.4.1 a pending target can be cancelled
  (`{"cancel": true}` on the dashboard, `cancel=true` on MCP
  `machine_upgrade`, recorded as `cancelled`). Since 1.4.2 a platform
  guard picks the newest package **for the machine's own platform**
  when no target is given and rejects wrong-platform packages
  (`PLATFORM_MISMATCH`); machines running the integrated engine
  0.15.x stack cannot take a client zip package at all
  (`INTEGRATED_STACK`, cancel still allowed). Linux Client 2.3.1 runs
  its updater via `systemd-run --user` so systemd cannot kill it with
  the service cgroup. `machine_restart` reboots a machine remotely.
  Neither asks the machine's user for confirmation — the server is
  the authority.
- **Per-machine tool scope** — each machine has its own allowed-tool
  list. A call is allowed only if *both* the agent token's groups *and*
  the machine's own scope allow it. Since 1.4.0 approval assigns the
  **Full** scope by default (all 113 tools, including PowerShell,
  `run_command`, registry, user management and file writes); the admin
  can pick **Restricted** (70 tools: read-only plus basic mouse /
  keyboard / window control) at approval time, or set a custom scope
  on the dashboard afterwards. Pending machines cannot run any tool.
- **Audit log** — every call is logged with metadata only (who, which
  machine, which tool, when). File contents, passwords and secrets are
  never logged.

### Client (Windows)

- **Runs as SYSTEM at Windows startup** — a Scheduled Task starts it
  before anyone logs in. Command, PowerShell, file and admin tools work
  with no one logged in.
- **113 reported tools on Windows** — 100 base engine tools plus 13
  Assist tools: command / PowerShell, files, system info, processes,
  registry, users, screenshots, and full screen / mouse / keyboard /
  desktop control through a GUI agent that runs in the logged-in
  user's session (or, if nobody is logged in, through the account
  saved at install time). Full scope enables all 113; Restricted
  enables 70. `config_set_user_password` is an additional local
  configuration function and is not part of the server scope, which is
  why older notes mentioning 101 engine functions are not the reported
  Windows tool count.
- **Self-update** — from version 2.1.1 on, the client updates itself from
  the server and restarts automatically. No prompt on the machine.
- **Remote password update** — the account saved at install time can
  have its password changed remotely (`config_set_user_password`), so a
  password change does not strand the machine.
- **Auto-logon (optional)** — the installer can enable Windows
  auto-logon for the saved account, so the GUI agent is available right
  after a reboot.

## Quick start

You need one machine for the server (Windows, always on) and one or more
Windows machines as clients. Full steps: [`INSTALL.md`](INSTALL.md).

1. **Install Mango Server** — run `MangoServer-Setup-1.4.3.exe` on the
   server machine (double-click, approve the admin prompt). Enter the
   port (default `8443`), the data directory, and an admin password.
   **Save the admin password and the agent token shown at the end** —
   both are shown only once. The server starts automatically at every
   boot (Scheduled Task, SYSTEM).
2. **Make the server reachable** — for machines and AI outside your LAN,
   put it behind a tunnel or reverse proxy that gives it a public HTTPS
   hostname (for example Cloudflare Tunnel pointing at
   `http://127.0.0.1:8443`). Do not expose the bare port to the internet
   without authentication in front of it.
3. **Install Mango Client on each Windows machine** — run
   `MangoClient-Setup-2.3.3.exe`. It prompts for the server host and
   port; an empty or example host stops the install with a clear
   error. The historical `-CustomHost` asset is the same public
   self-enter-host installer kept only as a compatibility alias. Enter the Windows account
   and password the client should use for screen/keyboard work, then
   click Install.
4. **Approve the machine** — it appears on the dashboard as *pending*.
   Click Approve. From then on it is controllable.
5. **Control it** — from the dashboard, or connect an AI assistant to
   the MCP endpoint (see [`docs/CONNECT-AGENTS.md`](docs/CONNECT-AGENTS.md)):

   ```json
   {
     "mcpServers": {
       "mango-server": {
         "url": "https://your-server.example.com/mcp",
         "headers": { "Authorization": "Bearer <agent-token>" }
       }
     }
   }
   ```

   The AI will see the 5 `machine_*` tools. Call `machine_list` to see
   your machines and their tools.

## Repository structure

```
mango-server/
├── README.md                  This file
├── INSTALL.md                 Install guide (server + client)
├── BUILD.md                   Build the installers and run from source
├── CONTRIBUTING.md            How to contribute
├── LICENSE                    MIT (proposed — see below)
├── .gitignore
├── requirements-server.txt    Python dependencies of the server
├── server/                    Mango Server 1.4.3 (pure Python)
│   ├── mangoserver/           app, auth, dashboard, hub, MCP endpoint,
│   │   ├── static/            logo, favicon, icons
│   │   └── ...                monitor, packages, registry, security
│   ├── run_server.py          Start the server
│   ├── init_server.py         Manual first-time setup helper
│   └── start_server.bat       Windows start script
├── client-2.0/
│   └── client/                Mango Client 2.3.3 (Windows) (Python)
│       ├── mangoclient/       config, agent link, updater
│       ├── mangoengine/       Windows engine tools (core, desktop, lock, ...)
│       ├── gui_agent.py       GUI agent (user session)
│       └── run_client.py      Client entry point
├── server-setup/              Mango Server installer (C# GUI + PowerShell)
├── client-setup-2.0/          Mango Client installer (C# GUI + PowerShell)
│   ├── MangoClientSetup.cs    Standard + CustomHost variants
│   └── INVESTIGATION-215-217.md  Post-mortem: the 2.1.5–2.1.7 install bug
├── tests/                     Unit + integration tests
├── docs/                      Technical docs (see below)
└── assets/                    Logo and architecture diagram for this README
```

### Docs

- [`docs/CONNECT-AGENTS.md`](docs/CONNECT-AGENTS.md) — how an AI
  connects to the MCP endpoint (protocol, auth, the 5 tools, errors).
- [`docs/DASHBOARD-1.2.md`](docs/DASHBOARD-1.2.md) — the 1.2 dashboard
  and background monitor.
- [`docs/DESIGN-CLIENT-2.0.md`](docs/DESIGN-CLIENT-2.0.md) — the client
  2.x design (SYSTEM service + GUI agent + auto-update).
- [`docs/MERGE-MAP-2.0.md`](docs/MERGE-MAP-2.0.md) — how the old
  MangoMCP engine was merged into the client.
- [`docs/DEPLOY-1.1.md`](docs/DEPLOY-1.1.md) — historical 1.1 deployment
  notes (refers to the 1.x client installer, which is not in this repo;
  current deployment is in `INSTALL.md`).

> The existing technical docs in `docs/` and the installer READMEs are
> in Vietnamese (as originally written). The guides in this repo root
> (`README.md`, `INSTALL.md`, `BUILD.md`, `CONTRIBUTING.md`) are in
> English. Translating `docs/` to English is a welcome contribution.

## Build from source

See [`BUILD.md`](BUILD.md). In short: the server runs from source with
Python 3.12 (`pip install -r requirements-server.txt`, then
`python server/run_server.py start`), and the tests run with
`python tests/run_tests.py`. The Windows `Setup.exe`
installers are built on Windows with PowerShell + `csc.exe` (.NET
Framework). `tools/fetch_runtime.ps1` downloads the pinned Python
embeddable runtime and Apache-2.0 `agent-desktop` release, verifies
SHA-256, and builds `MangoOverlay.exe` from source in this repo. The
private MangoMCP engine/Admin package is not required and is not part
of this repo; see `BUILD.md` and `docs/EXTERNAL-COMPONENTS.md`.

Prebuilt installers are **not** committed to this repo. They are
published as **GitHub Release assets** (`MangoServer-Setup-1.4.3.exe`,
`MangoServer-1.4.3.zip`, `MangoClient-Setup-2.3.3.exe`,
`MangoClient-2.3.3.zip`,
`MangoClient-2.3.0-macOS.zip`, `MangoClient-2.3.1-linux.zip`,
`MangoServer-1.4.3-linux.tar.gz`).

## Security

- **Agent tokens are Bearer credentials.** Treat them like passwords:
  one token per integration, least privilege (only the tool groups that
  integration needs), revoke when done. The server stores only hashes.
- **Never hard-code secrets.** The server has no default admin password
  (`init_server.py` requires the `MANGO_ADMIN_PASSWORD` environment
  variable); the installer generates a random one if you leave the field
  empty. Windows account passwords live only on the machine that uses
  them, never on the server.
- **Failed logins are rate-limited** (too many failed MCP auth attempts
  from one IP returns `429` for 5 minutes; too many failed dashboard
  logins locks that IP for 15 minutes). The admin password needs at
  least 12 characters and is stored as scrypt with a random salt
  (old SHA-256 hashes still log in once, then auto-upgrade).
- **Machine secrets are DPAPI-encrypted on the machine** (Windows) and
  rotate automatically every 90 days, or immediately when an admin
  clicks rotate on the dashboard. The client refuses to talk to a
  public server without TLS.
- **Upgrade packages are Ed25519-signed** by the server and verified by
  the client before they are applied; setting or cancelling an upgrade
  target needs the dashboard admin or an admin-group agent token,
  and the 1.4.2 platform guard rejects wrong-platform packages and
  client-zip upgrades for integrated-stack (engine 0.15.x) machines.
- **Dashboard sessions use CSRF tokens** and security headers
  (CSP, X-Frame-Options, HSTS).
- **Audit is metadata only.** No file contents, no passwords, no
  secrets in the audit log.
- If you find a security problem, please report it privately first
  (see [`CONTRIBUTING.md`](CONTRIBUTING.md)).

## Contributing

See [`CONTRIBUTING.md`](CONTRIBUTING.md). Bug reports, fixes and
translations are welcome. Please run the test suite before submitting a
pull request.

## License

MIT — see [`LICENSE`](LICENSE). (This is the proposed license; the
maintainer may change it before the first public release.)
