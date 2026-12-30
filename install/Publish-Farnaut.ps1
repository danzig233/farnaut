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
$packages = Join-Path $root "dist\packages"
New-Item -ItemType Directory -Force -Path $packages | Out-Null
$zip = Join-Path $packages "farnaut-$Runtime.zip"
Compress-Archive -LiteralPath $exe -DestinationPath $zip -Force

# Keep one manifest for the current Windows, Python and Skill packages.
$checksums = Get-ChildItem -LiteralPath $packages -File -Filter "farnaut-*" |
    Where-Object { $_.Extension -in ".zip", ".whl" } |
    Sort-Object Name |
    ForEach-Object {
        $hash = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        "$hash  $($_.Name)"
    }
$checksums | Set-Content -Encoding ASCII (Join-Path $packages "SHA256SUMS.txt")
Write-Host "Launch  $exe"
Write-Host "Package $zip"
