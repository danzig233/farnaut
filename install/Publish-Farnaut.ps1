param(
    [ValidateSet("win-x64", "win-arm64")]
    [string]$Runtime = "win-x64"
)
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot
$dest = Join-Path $root "dist\$Runtime"
dotnet publish (Join-Path $root "src\Farnaut.csproj") -c Release -r $Runtime --self-contained true -p:PublishSingleFile=true -o $dest
if ($LASTEXITCODE -ne 0) { throw "dotnet publish failed" }
$exe = Join-Path $dest "Farnaut.exe"
$zip = Join-Path $root "dist\farnaut-$Runtime.zip"
Compress-Archive -LiteralPath $exe -DestinationPath $zip -Force
$hash = [System.Security.Cryptography.SHA256]::Create()
$file = [System.IO.File]::OpenRead($zip)
try {
    $checksum = [BitConverter]::ToString($hash.ComputeHash($file)).Replace("-", "").ToLowerInvariant()
    "$checksum  farnaut-$Runtime.zip" | Set-Content -Encoding ASCII "$zip.sha256"
    Write-Host "$zip  SHA256 $checksum"
} finally {
    $file.Dispose()
    $hash.Dispose()
}
