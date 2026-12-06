$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot
$backupDirectory = Join-Path $projectRoot 'backups'
New-Item -ItemType Directory -Path $backupDirectory -Force | Out-Null
$fileName = 'ortCourses-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.dump'
$containerPath = '/tmp/' + $fileName
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc -f "$1"' sh $containerPath
if ($LASTEXITCODE -ne 0) { throw 'Не удалось создать backup. Проверьте контейнер PostgreSQL.' }
docker compose cp ('db:' + $containerPath) (Join-Path $backupDirectory $fileName)
if ($LASTEXITCODE -ne 0) { throw 'Не удалось скопировать backup из контейнера.' }
docker compose exec -T db rm -- $containerPath
Write-Output ('Backup сохранён: ' + (Join-Path $backupDirectory $fileName))
