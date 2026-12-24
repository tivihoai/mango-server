param([string]$OutDir = "")
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $OutDir) { $OutDir = Join-Path $root "build\runtime" }
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$manifest = Get-Content (Join-Path $PSScriptRoot "external-components.json") -Raw | ConvertFrom-Json
function Fetch-Verified($Item, $Name) {
    $dest = Join-Path $OutDir $Name
    Invoke-WebRequest -Uri $Item.url -OutFile $dest
    $hash = (Get-FileHash $dest -Algorithm SHA256).Hash.ToLower()
    if ($hash -ne $Item.sha256) { throw "SHA256 mismatch for ${Name}: $hash" }
    return $dest
}
$pythonZip = Fetch-Verified $manifest.python "python-embed.zip"
$agentTar = Fetch-Verified $manifest.agent_desktop "agent-desktop.tar.gz"
$stage = Join-Path $OutDir "stage"
Remove-Item -Recurse -Force $stage -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path "$stage\python", "$stage\bin", "$stage\app" | Out-Null
Expand-Archive $pythonZip -DestinationPath "$stage\python" -Force
# Enable site-packages in embeddable Python, then install pinned deps.
$pth = Get-ChildItem "$stage\python\python*._pth" | Select-Object -First 1
(Get-Content $pth.FullName) -replace '^#import site$', 'import site' | Set-Content $pth.FullName -Encoding ASCII
$sitePackages = Join-Path $stage "python\Lib\site-packages"
New-Item -ItemType Directory -Force -Path $sitePackages | Out-Null
python -m pip install --disable-pip-version-check --no-cache-dir --target $sitePackages -r (Join-Path $root "requirements-lock.txt")
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
tar -xzf $agentTar -C "$stage\bin"
$agent = Get-ChildItem "$stage\bin" -Recurse -Filter "agent-desktop.exe" | Select-Object -First 1
if (-not $agent) { throw "agent-desktop.exe not found in pinned archive" }
if ($agent.FullName -ne "$stage\bin\agent-desktop.exe") { Copy-Item $agent.FullName "$stage\bin\agent-desktop.exe" -Force }
$csc = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
& $csc /nologo /target:winexe /reference:System.Windows.Forms.dll /reference:System.Drawing.dll /reference:System.Web.Extensions.dll /out:"$stage\app\MangoOverlay.exe" (Join-Path $root "client-2.0\client\overlay\MangoOverlay.cs")
if ($LASTEXITCODE -ne 0) { throw "MangoOverlay build failed" }
$zip = Join-Path $OutDir "MangoRuntime-win64.zip"
Remove-Item $zip -Force -ErrorAction SilentlyContinue
tar -a -cf $zip -C $stage .
$sbom = [ordered]@{ spdxVersion = "SPDX-2.3"; dataLicense = "CC0-1.0"; SPDXID = "SPDXRef-DOCUMENT"; name = "MangoRuntime-win64"; documentNamespace = "https://example.com/spdx/mangoruntime"; creationInfo = [ordered]@{ created = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ"); creators = @("Tool: fetch_runtime.ps1") }; packages = @(
    [ordered]@{ name = "Python"; versionInfo = $manifest.python.version; downloadLocation = $manifest.python.url; licenseConcluded = $manifest.python.license; checksums = @([ordered]@{ algorithm = "SHA256"; checksumValue = $manifest.python.sha256 }) },
    [ordered]@{ name = "agent-desktop"; versionInfo = $manifest.agent_desktop.version; downloadLocation = $manifest.agent_desktop.url; licenseConcluded = $manifest.agent_desktop.license; checksums = @([ordered]@{ algorithm = "SHA256"; checksumValue = $manifest.agent_desktop.sha256 }) },
    [ordered]@{ name = "MangoOverlay"; versionInfo = "source"; downloadLocation = "NOASSERTION"; licenseConcluded = "MIT" }
) }
$sbom | ConvertTo-Json -Depth 8 | Set-Content (Join-Path $OutDir "sbom.spdx.json") -Encoding UTF8
Get-FileHash $zip, $pythonZip, $agentTar -Algorithm SHA256 | ForEach-Object { "$($_.Hash.ToLower())  $(Split-Path $_.Path -Leaf)" } | Set-Content (Join-Path $OutDir "SHA256SUMS.txt") -Encoding ASCII
Write-Host "Runtime bundle: $zip"
