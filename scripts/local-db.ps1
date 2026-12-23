param(
    [ValidateSet('start', 'stop')]
    [string] $Action = 'start',
    [string] $Bin = 'C:\Program Files\PostgreSQL\18\bin'
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$local = Join-Path $root '.local'
$data = Join-Path $local 'postgres'
$log = Join-Path $local 'postgres.log'
$envFile = Join-Path $root '.env'
$port = 55432

function Invoke-Postgres([string] $Program, [string[]] $Arguments) {
    & (Join-Path $Bin "$Program.exe") @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program failed with exit code $LASTEXITCODE." }
}

if ($Action -eq 'stop') {
    if (Test-Path -LiteralPath (Join-Path $data 'postmaster.pid')) {
        Invoke-Postgres 'pg_ctl' @('-D', $data, '-m', 'fast', '-w', 'stop')
    }
    return
}

function New-LocalSecret {
    return [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(24)).ToLowerInvariant()
}

New-Item -ItemType Directory -Path $local -Force | Out-Null
if (!(Test-Path -LiteralPath $envFile)) {
    if (Test-Path -LiteralPath (Join-Path $data 'PG_VERSION')) {
        throw 'The local database already exists. Restore its .env file before starting it.'
    }
    $password = New-LocalSecret
    @(
        ('SHOPITNEAR_DATABASE_URL=postgresql+psycopg://shopitnear:{0}@127.0.0.1:{1}/shopitnear' -f $password,$port)
        "SHOPITNEAR_SESSION_SECRET=$(New-LocalSecret)"
        "SHOPITNEAR_DEMO_INVITE=$(New-LocalSecret)"
        "SHOPITNEAR_DEMO_PASSWORD=$(New-LocalSecret)"
        'SHOPITNEAR_LOCAL_DEMO=true'
    ) | Set-Content -LiteralPath $envFile -Encoding utf8
}

$connection = Get-Content -LiteralPath $envFile |
    Where-Object { $_ -match '^SHOPITNEAR_DATABASE_URL=' } |
    Select-Object -First 1
if ($connection -notmatch '^SHOPITNEAR_DATABASE_URL=postgresql\+psycopg://shopitnear:([0-9a-f]{48})@127\.0\.0\.1:55432/shopitnear$') {
    throw 'The local database helper expects the .env created by this script.'
}
$password = $Matches[1]
if (!(Test-Path -LiteralPath (Join-Path $data 'PG_VERSION'))) {
    $passwordFile = Join-Path $local 'init-password.txt'
    Set-Content -LiteralPath $passwordFile -Value $password -Encoding ascii
    try {
        Invoke-Postgres 'initdb' @('-D', $data, '-U', 'shopitnear', '-A', 'scram-sha-256', '--encoding=UTF8', '--no-locale', "--pwfile=$passwordFile")
    } finally {
        Remove-Item -LiteralPath $passwordFile
    }
}

# An interrupted local session can leave a PID file behind after PostgreSQL exits.
& (Join-Path $Bin 'pg_ctl.exe') status -D $data *> $null
if ($LASTEXITCODE -ne 0) {
    $arguments = '-D "{0}" -l "{1}" -o "-h 127.0.0.1 -p {2}" -w start' -f $data,$log,$port
    $process = Start-Process -FilePath (Join-Path $Bin 'pg_ctl.exe') -ArgumentList $arguments -WindowStyle Hidden -PassThru
    if (!$process.WaitForExit(30000) -or $process.ExitCode -ne 0) {
        throw "PostgreSQL could not start. See $log."
    }
}

$previousPassword = $env:PGPASSWORD
try {
    $env:PGPASSWORD = $password
    $target = @('-h', '127.0.0.1', '-p', "$port", '-U', 'shopitnear', '-w')
    $exists = Invoke-Postgres 'psql' ($target + @('-d', 'postgres', '-tAc', "SELECT 1 FROM pg_database WHERE datname = 'shopitnear'"))
    if ($exists -ne '1') {
        Invoke-Postgres 'createdb' ($target + @('shopitnear'))
    }
    Write-Output "ShopitNear PostgreSQL is ready on 127.0.0.1:$port."
} finally {
    $env:PGPASSWORD = $previousPassword
}
