# Changelog

All notable changes to Mango Server and Mango Client are documented here.
Versions follow the pair `Server x.y.z + Client a.b.c`.

## Client 2.2.0 / Server 1.2.1 — 2026-11-30

This release upgrades the client from 2.1.9 to 2.2.0. The server is
unchanged at 1.2.1.

### Client 2.2.0 — what changed

- **Automatic reconnect after an authentication failure.** If the
  client cannot authenticate with the server at startup, it no longer
  exits. It retries with backoff, so the machine reconnects by itself
  when the server is back (`client-2.0/client/mangoclient/agent.py`).
  Previously a failed login stopped the client and the machine stayed
  offline until someone restarted it.
- **Version bump to 2.2.0** across the client: engine version
  (`mangoclient/__init__.py`, `mangoengine/server_tools.py`), the
  installer (`client-setup-2.0/MangoClientSetup.cs`,
  `client-setup-2.0/build_client_setup.ps1`), the tests
  (`tests/test_client20.py`, `tests/test_client21.py`), the README
  files, the architecture diagram (`assets/architecture.svg`) and the
  release notes (`FILES-TO-UPLOAD.md`).
- **No behaviour change** in the server, the dashboard, the MCP
  endpoint, or the tool set (101 tools). The public package still
  ships the server 1.2.1 byte-identical to the previous release.

### Server 1.2.1 — unchanged

- Server 1.2.1 is the same code as in the previous public release.
  No server file changed in this release.

### Notes for operators upgrading from Client 2.1.9

- Install `MangoClient-Setup-2.2.0.exe` (or rebuild it with
  `client-setup-2.0/build_client_setup.ps1` as described in
  `BUILD.md`). The existing `server-client.json` keeps working; no
  configuration change is needed.
- Machines that lost connection because of a server outage now
  reconnect on their own once the server is reachable again.

## Client 2.1.9 / Server 1.2.1 — previous public release

- Mango Server 1.2.1 + Mango Client 2.1.9, published to GitHub as the
  first public release of this repository.
