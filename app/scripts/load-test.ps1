$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$tempRoot = (Resolve-Path -LiteralPath $env:TEMP).Path
$name = 'bagyt-load-qa-' + [guid]::NewGuid().ToString('N').Substring(0, 10)
$scratch = Join-Path $tempRoot $name
$certs = Join-Path $scratch 'tls'
$testEnv = Join-Path $scratch 'load.env'
$fixture = Join-Path $scratch 'fixture.json'
$reportDir = Join-Path $projectRoot 'test-results'
$report = Join-Path $reportDir ('load-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.json')
$started = $false
Push-Location -LiteralPath $projectRoot
try {
    New-Item -ItemType Directory -Path $certs, $reportDir -Force | Out-Null
    $certMount = $certs.Replace('\', '/')
    $databasePassword = [guid]::NewGuid().ToString('N')
    $djangoSecret = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
    $adminPassword = [guid]::NewGuid().ToString('N')
    $settings = [ordered]@{
        POSTGRES_DB = 'bagyt_load_fixture'
        POSTGRES_USER = 'bagyt_load'
        POSTGRES_PASSWORD = $databasePassword
        DJANGO_SECRET_KEY = $djangoSecret
        ADMIN_EMAIL = 'admin@load.invalid'
        ADMIN_PASSWORD = $adminPassword
        APP_PORT = '18090'
        DB_PORT = '15448'
        HTTP_BIND = '127.0.0.1'
        HTTPS_BIND = '127.0.0.1'
        HTTPS_PORT = '18443'
        BAGYT_HTTPS_ORIGIN = 'https://localhost:18443'
        BAGYT_TLS_DIR = $certMount
        BAGYT_HTTPS_HOSTS = 'localhost,127.0.0.1,web'
        BAGYT_HTTPS_GOOGLE_REDIRECT_URI = ''
        BAGYT_HSTS = ''
        EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'
        STRIPE_MODE = 'test'
        STRIPE_SECRET_KEY = ''
        STRIPE_WEBHOOK_SECRET = ''
        STRIPE_ALLOW_LIVE = '0'
        GOOGLE_CLIENT_ID = ''
        GOOGLE_CLIENT_SECRET = ''
        WEB_WORKERS = '8'
        WEB_THREADS = '2'
    }
    $savedEnvironment = @{}
    $lines = foreach ($key in $settings.Keys) {
        $savedEnvironment[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
        if (Test-Path "Env:$key") { Remove-Item -LiteralPath "Env:$key" }
        "$key=$($settings[$key])"
    }
    [IO.File]::WriteAllLines($testEnv, $lines, [Text.UTF8Encoding]::new($false))
    $compose = @('--env-file', $testEnv, '-p', $name, '-f', 'compose.yml', '-f', 'compose.https.yml')
    $started = $true
    docker compose @compose build web site
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось собрать тестовые контейнеры.' }
    docker compose @compose run --rm --no-deps --user 0 --entrypoint python --volume "${certMount}:/tls" web manage.py local_tls /tls
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось создать сертификат тестового стенда.' }
    docker compose @compose up -d --wait --wait-timeout 90
    if ($LASTEXITCODE -ne 0) {
        docker compose @compose logs --tail 40 web site
        throw 'Тестовый стенд не запустился.'
    }
    $redirect = & curl.exe --silent --show-error --output NUL --write-out '%{http_code} %{redirect_url}' 'http://localhost:18090/api/v1/health/'
    if ($LASTEXITCODE -ne 0 -or $redirect -ne '308 https://localhost:18443/api/v1/health/') { throw 'HTTP не перенаправляется на тестовый HTTPS.' }
    $manifest = docker compose @compose exec -T -e BAGYT_LOAD_TEST=1 web python manage.py seed_load_test
    if ($LASTEXITCODE -ne 0 -or -not $manifest) { throw 'Не удалось создать тестовые данные.' }
    [IO.File]::WriteAllLines($fixture, [string[]]$manifest, [Text.UTF8Encoding]::new($false))
    node scripts/load-test.mjs 18443 $fixture (Join-Path $certs 'local-ca.pem') $report
    $loadStatus = $LASTEXITCODE
    $counts = @(docker compose @compose exec -T db psql -qAt -U bagyt_load -d bagyt_load_fixture -c 'SELECT count(*) FROM users; SELECT count(*) FROM applications WHERE status = ''pending'';')
    if ($LASTEXITCODE -ne 0 -or $counts.Count -ne 2) { throw 'Не удалось сверить итоговые записи.' }
    Write-Output "PostgreSQL: $($counts[0]) аккаунтов, $($counts[1]) новых заявок."
    Write-Output "Отчёт: $report"
    if ($loadStatus -ne 0) { throw 'Часть критериев нагрузки не выполнена.' }
    if ($counts[0] -ne '100000' -or $counts[1] -ne '500') { throw 'Итоговые записи не совпали с результатом сценария.' }
} catch {
    if ($started) {
        docker compose @compose ps -a
        docker compose @compose logs --tail 15 db web site
    }
    throw
} finally {
    if ($started) {
        $volumes = @(docker volume ls -q --filter "label=com.docker.compose.project=$name")
        if (($volumes | Where-Object { $_ -ne "${name}_ort_data" }).Count -eq 0) {
            docker compose @compose down --volumes --rmi local
        }
    }
    if ($savedEnvironment) {
        foreach ($key in $savedEnvironment.Keys) {
            if ($null -ne $savedEnvironment[$key]) {
                [Environment]::SetEnvironmentVariable($key, $savedEnvironment[$key], 'Process')
            }
        }
    }
    Pop-Location
    if (Test-Path -LiteralPath $scratch) {
        $resolved = (Resolve-Path -LiteralPath $scratch).Path
        if ((Split-Path -Parent $resolved) -eq $tempRoot -and (Split-Path -Leaf $resolved) -eq $name) {
            Remove-Item -LiteralPath $resolved -Recurse -Force
        }
    }
}
