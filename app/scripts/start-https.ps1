$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $projectRoot
try {
    & (Join-Path $PSScriptRoot 'setup.ps1')
    if (-not (Test-Path -LiteralPath '.env' -PathType Leaf)) { throw 'Не удалось подготовить .env.' }
    $certificatePath = Join-Path $projectRoot '.tls'
    New-Item -ItemType Directory -Path $certificatePath -Force | Out-Null
    $certificateMount = $certificatePath.Replace('\', '/')
    docker compose build web
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось собрать контейнер Django.' }
    docker compose run --rm --no-deps --user 0 --volume "${certificateMount}:/tls" --entrypoint python web manage.py local_tls /tls
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось подготовить сертификат localhost.' }
    docker compose -f compose.yml -f compose.https.yml up -d --build --wait --wait-timeout 180
    if ($LASTEXITCODE -ne 0) { throw 'HTTPS-конфигурация не запустилась.' }
    Write-Output 'HTTPS запущен. Сертификат проверки находится в app/.tls/local-ca.pem.'
} finally {
    Pop-Location
}
