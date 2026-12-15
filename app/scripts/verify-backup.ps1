param([string]$BackupPath)

$ErrorActionPreference = 'Stop'
$owner = Split-Path -Parent $PSScriptRoot
if (-not $BackupPath) {
    $backupDir = Join-Path $owner 'backups'
    if (Test-Path -LiteralPath $backupDir -PathType Container) {
        $latest = Get-ChildItem -LiteralPath $backupDir -Filter '*.dump' -File |
            Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 1
        if ($latest) { $BackupPath = $latest.FullName }
    }
    if (-not $BackupPath) { throw 'Создайте резервную копию или укажите путь в -BackupPath.' }
}
$archive = (Get-Item -LiteralPath $BackupPath).FullName
if (-not (Test-Path -LiteralPath $archive -PathType Leaf)) { throw 'Укажите файл резервной копии.' }
$trialName = 'bagyt-restore-qa-' + [guid]::NewGuid().ToString('N').Substring(0, 12)
$containerId = $null
$fingerprintQuery = @'
SET TIME ZONE 'UTC';
SELECT format(
  'SELECT %L, count(*), md5(coalesce(string_agg(hash, '''' ORDER BY hash), '''')) FROM (SELECT md5(to_jsonb(t)::text) AS hash FROM public.%I t) rows',
  tablename, tablename
)
FROM pg_tables
WHERE schemaname = 'public' AND tablename <> 'django_session'
ORDER BY tablename
\gexec
'@
Push-Location -LiteralPath $owner
try {
    $source = docker compose ps -q db
    if ($LASTEXITCODE -ne 0 -or -not $source) { throw 'Рабочая PostgreSQL не запущена.' }
    $image = docker inspect --format '{{.Config.Image}}' $source
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось определить образ PostgreSQL.' }
    $before = $fingerprintQuery | docker compose exec -T db sh -c 'exec psql -qAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
    if ($LASTEXITCODE -ne 0 -or -not $before) { throw 'Не удалось сверить исходную базу.' }
    $containerId = docker run --detach --name $trialName --network none --env POSTGRES_HOST_AUTH_METHOD=trust --env POSTGRES_DB=restore_check $image
    if ($LASTEXITCODE -ne 0 -or -not $containerId) { throw 'Не удалось запустить отдельную PostgreSQL.' }
    $ready = $false
    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        docker exec $containerId sh -c 'test "$(cat /proc/1/comm)" = postgres && pg_isready -q -U postgres -d restore_check'
        if ($LASTEXITCODE -eq 0) { $ready = $true; break }
        Start-Sleep -Seconds 1
    }
    if (-not $ready) { throw 'Тестовая PostgreSQL не готова.' }
    docker cp $archive "${containerId}:/tmp/restore.dump"
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось передать архив в контейнер проверки.' }
    docker exec $containerId pg_restore --exit-on-error --single-transaction --no-owner --no-privileges -U postgres -d restore_check /tmp/restore.dump
    if ($LASTEXITCODE -ne 0) { throw 'Восстановление не удалось.' }
    $after = $fingerprintQuery | docker exec -i $containerId psql -qAt -v ON_ERROR_STOP=1 -U postgres -d restore_check
    if ($LASTEXITCODE -ne 0 -or -not $after) { throw 'Не удалось сверить восстановленную базу.' }
    $differences = @(Compare-Object $before $after)
    if ($differences.Count) {
        $tables = $differences | ForEach-Object { ([string]$_.InputObject -split '\|')[0] } | Sort-Object -Unique
        throw ('Копия восстановилась, но текущие данные источника отличаются в таблицах: ' + ($tables -join ', '))
    }
    $rows = 0
    foreach ($line in $after) { $rows += [long]($line -split '\|')[1] }
    [pscustomobject]@{
        Archive = Split-Path -Leaf $archive
        SHA256 = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash
        VerifiedTables = @($after).Count
        VerifiedRows = $rows
        Restore = 'OK'
    }
} finally {
    if ($containerId -match '^[0-9a-f]{64}$') { docker rm -f -v $containerId | Out-Null }
    Pop-Location
}
