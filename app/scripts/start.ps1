$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
& (Join-Path $PSScriptRoot 'setup.ps1')
docker compose up -d --build --wait --wait-timeout 180
if ($LASTEXITCODE -ne 0) { throw 'Приложение не запущено. Проверьте Docker Desktop и docker compose logs.' }
Write-Output 'Багыт запущен: http://localhost:8088'
Write-Output 'Данные для входа: .env. Инструкция: README.md.'
