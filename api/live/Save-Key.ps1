$ErrorActionPreference = "Stop"
$Host.UI.RawUI.WindowTitle = "Farnaut " + [char]0xb7 + " OpenAI"
Set-Location (Join-Path $PSScriptRoot '..\..')
$python = (Get-Command python.exe).Source
$deps = Join-Path (Get-Location) 'src\obj\probe-deps'
if (Test-Path $deps) { $env:PYTHONPATH = $deps }
Write-Host 'FARNAUT  /  OPENAI' -ForegroundColor Cyan
Write-Host 'Paste a NEW OpenAI project key at the hidden prompt below, then press Enter.'
Write-Host 'Windows Credential Manager > Windows Credentials > Farnaut.Live'
Write-Host 'Press Ctrl+C to cancel. Never paste a key into a chat.'
& $python -X utf8 -B api/live/probe.py --save-key
if ($LASTEXITCODE -eq 0) { Write-Host 'Saved. This window will close.' -ForegroundColor Green; Start-Sleep 3 }
else { Read-Host 'Not saved. Press Enter to close' }
