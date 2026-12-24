# External components and audit boundary

Mango Server and Mango Client source in this repository is MIT licensed.
The Windows installer embeds three runtime pieces:

| Component | Source | License | How it enters the build |
|---|---|---|---|
| Python 3.12.7 embeddable amd64 | python.org | PSF-2.0 | Pinned URL + SHA-256 in `tools/external-components.json` |
| `agent-desktop` 1.2.0 | `vercel-labs/agent-desktop` | Apache-2.0 | Pinned GitHub Release archive + SHA-256; upstream source is public |
| `MangoOverlay.exe` | `client-2.0/client/overlay/MangoOverlay.cs` in this repo | MIT | Compiled with `csc.exe` during the build |

`tools/fetch_runtime.ps1` verifies both downloaded archives before use,
installs the exact Python packages in `requirements-lock.txt`, compiles
the overlay, and emits `MangoRuntime-win64.zip`, `SHA256SUMS.txt`, and an
SPDX 2.3 JSON SBOM under `build/runtime/`.

Not included and not required: the private MangoMCP engine/Admin
application, private Preconfigured installers, operator hostnames, and
credentials. Those are separate products/deployments. Their absence does
not prevent building or auditing Mango Server/Client from this repo.

Audit limit, stated plainly: `agent-desktop` is consumed as a pinned
upstream binary. Its provenance, version, license and hash are auditable
here; auditing its Rust internals requires its upstream source or a
source build. Python dependencies are likewise pinned by version in
`requirements-lock.txt`; use `pip download --require-hashes` in a release
environment if hash-pinned wheels are required by your policy.
