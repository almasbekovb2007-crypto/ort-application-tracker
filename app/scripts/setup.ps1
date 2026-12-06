$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$envPath = Join-Path $projectRoot '.env'
if (Test-Path -LiteralPath $envPath) { Write-Output '.env уже существует. Пароли не изменены.'; exit 0 }
function New-LocalSecret {
    $bytes = [byte[]]::new(32)
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    return [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+','x').Replace('/','Y')
}
$content = @(
    'POSTGRES_DB=ortCourses', 'POSTGRES_USER=ort_user',
    ('POSTGRES_PASSWORD=' + (New-LocalSecret)),
    ('DJANGO_SECRET_KEY=' + (New-LocalSecret)),
    'APP_PORT=8088', 'DB_PORT=5445', 'SEED_EXAMPLES=1',
    'ADMIN_EMAIL=admin@bagyt.local', ('ADMIN_PASSWORD=' + (New-LocalSecret)),
    ('STUDENT_PASSWORD=' + (New-LocalSecret)), ('CENTER_PASSWORD=' + (New-LocalSecret))
)
[IO.File]::WriteAllLines($envPath, $content, [Text.UTF8Encoding]::new($false))
Write-Output 'Создан .env с индивидуальными паролями. Данные для входа находятся в этом файле.'
