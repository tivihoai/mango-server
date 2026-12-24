# Build guide

This guide covers running from source, running the tests, and building
the Windows `Setup.exe` installers. For installing the prebuilt
installers, see [`INSTALL.md`](INSTALL.md).

## Prerequisites

| What | Needed for |
|---|---|
| Python 3.12 | Running the server from source, running the tests. |
| Windows 10 or later, PowerShell 5.1 | Building the `Setup.exe` installers (Windows only). |
| .NET Framework 4.0+ (`csc.exe`) | Compiling the installer GUIs. Present on Windows 10 at `C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe`. |
| Internet access (first runtime fetch) | Downloading the pinned Python embeddable runtime and `agent-desktop` release. Hashes are verified before use. |

### Runtime bundle (reproducible, no private package)

The Windows installers embed a Python runtime so target machines need
nothing pre-installed. Build it from public, pinned components:

```powershell
powershell -ExecutionPolicy Bypass -File .	oolsetch_runtime.ps1
```

This downloads Python 3.12.7 embeddable amd64 from python.org and
`agent-desktop` v1.2.0 (Apache-2.0, Vercel Labs) from its GitHub
release, verifies the SHA-256 values in
`tools/external-components.json`, installs the pinned server/client
Python dependencies into the runtime, compiles
`client-2.0/client/overlay/MangoOverlay.cs`, and writes
`build/runtime/MangoRuntime-win64.zip` plus an SPDX JSON SBOM and
`SHA256SUMS.txt`. Pass that zip to either installer build with
`-RuntimeZip`. The legacy `-MangoMCPZip` parameter remains accepted
for old private builds, but is not required.

Boundary: the private MangoMCP engine/Admin application and private
Preconfigured installers are deliberately not in this repo and are not
needed to build Mango Server/Client. `agent-desktop` remains a
third-party binary, so source audit covers its pinned release,
license, URL and hash, not its internal Rust source; build it from
its upstream repo if you require that level of audit. See
`docs/EXTERNAL-COMPONENTS.md`.

## Run the server from source

```bash
python -m pip install -r requirements-server.txt
python server/run_server.py start --data-dir ./data --host 127.0.0.1 --port 8443
```

- First run needs an admin password: set the `MANGO_ADMIN_PASSWORD`
  environment variable (the server has **no** default password).
- Dashboard: `http://127.0.0.1:8443/dashboard`.
- Health: `http://127.0.0.1:8443/health`.
- The server is pure Python (Starlette / uvicorn / websockets / MCP).
  Windows and Linux/systemd are tested in production.

## Run the tests

```bash
python tests/run_tests.py            # all tests
python tests/run_tests.py -k auth    # only tests whose name contains "auth"
```

Do not hard-code a test count in documentation: it drifts. Run
`python tools/check_docs.py` for the current discovered counts and
`python tests/run_tests.py` for the root suite. CI also runs the
macOS and Linux client suites. The suite must pass with no failures
before a pull request is submitted; platform-specific tests may skip
where the host cannot exercise them.

## Build the Server installer

On Windows, in PowerShell, from the `server-setup/` folder:

```powershell
powershell -ExecutionPolicy Bypass -File .\build_server_setup.ps1 -Version "1.4.3"
```

- Produces `MangoServer-Setup-1.4.3.exe` (plus `MangoServer-1.4.3.zip`,
  the server package).
- The build verifies the version string is consistent everywhere,
  checks the installer scripts' encoding, compiles the C# GUI with
  `csc.exe`, embeds the MangoMCP Full package and the server package
  as resources, and prints the SHA-256 of the exe.
- The script also runs a `py_compile` check over the server code.

## Build the Client installer

On Windows, in PowerShell, from the `client-setup-2.0/` folder:

```powershell
powershell -ExecutionPolicy Bypass -File .\build_client_setup.ps1 -Version "2.3.3" -RuntimeZip "..\build\runtime\MangoRuntime-win64.zip"
```

- Produces the single public `MangoClient-Setup-2.3.3.exe`, plus the client package
  `MangoClient-2.3.3.zip` (upload this zip to the server's package
  store on the dashboard to enable remote upgrades).
- Build guards (the build **fails loudly** instead of shipping a bad
  exe):
  - `Test-PsScriptEncoding` — installer scripts must be UTF-8 **with
    BOM** and clean CRLF (no `\r\r\n`, no lone LF), and parse with
    0 errors.
  - `Assert-VersionMatch` — the version must match in
    `mangoclient/__init__.py`, `mangoengine/server_tools.py`,
    `MangoClientSetup.cs` and `install_client.ps1`.
  - Byte-exact checks — the script inside the zip must equal the
    source file, and the `MangoClient.zip` resource inside the exe
    must equal the zip just built.
  - **CustomHost guard** — the CustomHost exe must not contain the
    public default-host placeholder (`your-server.example.com`). If it
    does, the build stops.

### Setting your own default server host (standard variant)

The standard installer is pre-configured for one server. In this
public source the default host is the placeholder
`your-server.example.com`. **Before building the standard variant for
your own use, set your real server host** in
`client-setup-2.0/MangoClientSetup.cs`:

- the info label (standard branch, `#else`): the `Server: https://…`
  text, and
- the install arguments (standard branch, `#else`): the
  `-ServerHost "…"` argument.

If you configure your own host, also add it to the CustomHost guard
list in `client-setup-2.0/build_client_setup.ps1` (§2c) so the guard
keeps checking the CustomHost exe for it. The CustomHost variant
itself needs no default host — its host field starts empty and the
installer refuses to continue until a host is entered.

> The prebuilt release installers were built from the operator's
> private tree. The public source in this repo is identical except
> for the default-host placeholder above. That is the only intended
> difference.

## Version-bump checklist

When releasing a new version, update the version string in **all** of
these places (the build guards check most of them and fail if they
disagree):

- Server: `server/mangoserver/__init__.py` (`VERSION`),
  `server-setup/MangoServerSetup.cs`, `server-setup/app.manifest`,
  `server-setup/build_server_setup.ps1`,
  `server-setup/install_server.ps1`,
  `server-setup/uninstall_server.ps1`.
- Client: `client-2.0/client/mangoclient/__init__.py` (`VERSION`),
  `client-2.0/client/mangoengine/server_tools.py`,
  `client-setup-2.0/MangoClientSetup.cs`,
  `client-setup-2.0/install_client.ps1`,
  `client-setup-2.0/build_client_setup.ps1`.

## Installer script rules (read before editing `.ps1` files)

PowerShell 5.1 is picky about these files, and a mistake here fails
silently at install time (no log is written). The rules are enforced
by the build guards, but they are worth knowing:

- **Save every `.ps1` as UTF-8 with BOM and CRLF line endings.**
  UTF-8 without BOM + LF breaks PowerShell 5.1 on non-ASCII text.
  Verify with
  `[System.Management.Automation.Language.Parser]::ParseFile()` — it
  must report 0 errors.
- **Never declare `param([string]$Host …)`.** `$Host` is a read-only
  automatic variable; the script dies at parameter binding, before
  any logging. (This exact bug once shipped a silent exit-1 installer.)
- **Robocopy exits `1` on a successful copy.** A script that ends
  after a robocopy must finish with an explicit `exit 0`.
- **With `$ErrorActionPreference = "Stop"`, any stderr from a native
  command is a terminating error**, even with `2>$null`. Guard native
  calls or set the preference to `Continue` around them and check
  `$LASTEXITCODE`.
- **`Copy-Item` of a file onto itself fails.** When installing over an
  existing install, compare source and destination absolute paths
  first and skip the copy when they are the same.
- **Never use `$var:` inside a double-quoted string** (`"$path:"` is
  parsed as a drive reference). Write `${var}:` instead.
