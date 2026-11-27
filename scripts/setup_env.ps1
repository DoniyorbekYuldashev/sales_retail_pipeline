# Fill in the project .env without ever showing a password on screen, then test every connection.
#
#   powershell -ExecutionPolicy Bypass -File scripts\setup_env.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\setup_env.ps1 -SourceEnv "C:\path\to\other\.env"
#
# 1. creates .env from .env.example if it does not exist;
# 2. copies the source credentials (DB_* lines) from -SourceEnv (default: Downloads\.env), if that file exists;
# 3. asks for the sales_dw_user password (hidden typing) and writes it as DW_PASSWORD;
# 4. runs `python -m pipeline.check`, which prints OK / FAILED per database (never a password).

param([string]$SourceEnv = "$HOME\Downloads\.env")

$root = Split-Path -Parent $PSScriptRoot
$envFile = Join-Path $root ".env"
if (-not (Test-Path $envFile)) {
    Copy-Item (Join-Path $root ".env.example") $envFile
    Write-Host "created .env from .env.example"
}

$lines = [System.Collections.Generic.List[string]](Get-Content $envFile)

function Set-Key([string]$key, [string]$value) {
    $i = $lines.FindIndex([Predicate[string]] { param($l) $l -like "$key=*" })
    if ($i -ge 0) { $lines[$i] = "$key=$value" } else { $lines.Add("$key=$value") }
}

if (Test-Path $SourceEnv) {
    foreach ($l in Get-Content $SourceEnv) {
        if ($l -match '^\s*(DB_[A-Z]+)\s*=(.*)$') { Set-Key $Matches[1] $Matches[2].Trim() }
    }
    Write-Host "source credentials (DB_*) copied from $SourceEnv"
} else {
    Write-Host "no $SourceEnv : keeping the DB_* lines already in .env"
}

$secure = Read-Host "Password of sales_dw_user (typing is hidden)" -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try { $plain = [Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr) }
finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
if ($plain) { Set-Key "DW_PASSWORD" $plain; Write-Host "DW_PASSWORD written" }

[System.IO.File]::WriteAllLines($envFile, [string[]]$lines, (New-Object System.Text.UTF8Encoding($false)))
Remove-Variable plain

Write-Host "`nchecking connections..."
Set-Location $root
& (Join-Path $root ".venv\Scripts\python.exe") -m pipeline.check
