$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
docker compose stop
if ($LASTEXITCODE -ne 0) { throw 'Не удалось остановить приложение.' }
Write-Output 'Контейнеры приложения остановлены. Данные PostgreSQL сохранены.'
