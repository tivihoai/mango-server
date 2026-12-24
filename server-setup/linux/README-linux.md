# Mango Server on Linux

Linux equivalent of the Windows `MangoServer-Setup.exe` install
(`server-setup/install_server.ps1`). Same server code, same data
format — a `data/` directory (registry, auth, OAuth, packages,
installers, signing key, audit) and snapshots move between Windows
and Linux unchanged. Only the OS glue differs:

| Windows | Linux |
|---|---|
| Scheduled Task `MangoServer` (SYSTEM, at startup) | systemd unit `mangoserver.service` (user `mangoserver`, at boot) |
| `C:\MangoMCPServer\{server,data,snapshots}` | `/opt/mangoserver/{server,data,snapshots}` |
| Bundled Python in the installer | venv at `/opt/mangoserver/venv` |
| `start_server.bat` / `stop_server.ps1` / `restart_server.ps1` | `start_server.sh` / `stop_server.sh` / `restart_server.sh` |
| ACL SYSTEM+Administrators on root | root `0750`, `data/`+`snapshots/` `0700`, data files `0600` |
| Dashboard Restart runs the `.ps1` | Dashboard Restart runs `systemctl restart` (unit in `MANGO_SERVER_SYSTEMD_UNIT`) |
| Snapshot restore worker kills the PID | Worker `systemctl stop/start` the unit |

## Install (Debian 12/13, Ubuntu, systemd)

From a repo checkout or the `MangoServer-<version>-linux.tar.gz`
package (`build_server_linux.sh` builds it):

```sh
tar -xzf MangoServer-1.4.3-linux.tar.gz
cd MangoServer-1.4.3-linux
sudo ./server-setup/linux/install_server.sh
```

Options: `--root /opt/mangoserver` (default), `--host 127.0.0.1`,
`--port 8443`, `--source <repo>`, `--no-apt` (skip apt; you provide
`python3`, `python3-venv`, `iputils-ping`).

Environment:

- `MANGO_ADMIN_PASSWORD` — if set, it replaces the admin password
  (same as the Windows installer `--force` path; enrolled machines
  and agent tokens are kept). If unset and no password exists yet,
  one is generated and shown once. If unset and a password already
  exists, it is kept.
- `MANGO_PUBLIC_BASE_URL` — public HTTPS base URL for OAuth
  discovery on a fresh install (e.g. `https://mango.example.com`).
  Stored in `data/oauth.json` on first run; later changes go through
  the dashboard OAuth settings.

The installer prints the generated admin password and the first
full-access Agent token **once** — save them. Re-running the installer
upgrades the code and keeps `data/` and `snapshots/`.

Verify: `curl http://127.0.0.1:8443/health`,
`systemctl status mangoserver`, dashboard at
`http://127.0.0.1:8443/dashboard`. Logs: `/opt/mangoserver/server.log`
(also the dashboard Server tab) and `journalctl -u mangoserver`.

Reachability: same as Windows — put a Cloudflare Tunnel or HTTPS
reverse proxy in front of `http://127.0.0.1:8443`; do not expose the
bare port to the internet.

## Why the polkit rule

The dashboard **Restart Server** button and **snapshot restore** run
inside the server process (user `mangoserver`) and must stop/start
their own systemd unit. Killing the PID directly would fight
systemd's `Restart=on-failure` (it would relaunch the server in the
middle of a restore). The installer writes
`/etc/polkit-1/rules.d/49-mangoserver.rules` allowing user
`mangoserver` to manage only `mangoserver.service`. The unit also
sets `KillMode=process` so the restore worker (a child of the server)
survives `systemctl stop`.

If polkit is not installed, Restart/restore from the dashboard will
fail with a permission error in `restart.log` /
`snapshot-restore.log`; install polkit or grant an equivalent narrow
sudo rule and set `MANGO_SERVER_SYSTEMD_UNIT` accordingly (the code
calls plain `systemctl`, so polkit is the supported path).

Running without systemd also works (e.g. a container): unset
`MANGO_SERVER_SYSTEMD_UNIT`; Restart then stops the
`run_server.py` process matching the data dir and relaunches via
`start_server.sh`, and snapshot restore uses the same PID matching.

## Uninstall

```sh
sudo ./server-setup/linux/uninstall_server.sh          # keeps /opt/mangoserver data
sudo ./server-setup/linux/uninstall_server.sh --purge  # deletes everything
```

## Migrating Windows → Linux (or back)

1. On the old host, create a snapshot (dashboard) or stop the server
   and copy the whole `data/` directory plus `snapshots/`.
2. Install on Linux (above), stop the unit, replace
   `/opt/mangoserver/data` with the copied `data/`, fix ownership
   (`chown -R mangoserver:mangoserver /opt/mangoserver`,
   `chmod 700 data snapshots`), start the unit.
3. Clients, agent tokens, OAuth clients and the package signing key
   keep working — nothing is DPAPI-encrypted on the server side
   (DPAPI only protects the machine secret on Windows *clients*;
   Linux/macOS clients use their own secret stores). Root scripts
   (`.bat`/`.ps1` vs `.sh`/`.service`) are per-OS and are regenerated
   by the installer/dashboard; a snapshot taken on the other OS
   restores data+code and logs a platform warning.
4. Point the tunnel/DNS at the new host only after `/health` and a
   dashboard login check out; keep the old host as fallback until
   clients reconnect.
