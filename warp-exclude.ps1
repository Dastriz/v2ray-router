<#
.SYNOPSIS
  Настраивает Cloudflare WARP на ПК так, чтобы он не конфликтовал с роутерным VPN.

.DESCRIPTION
  Роутер заворачивает домены из router/domains.txt в Xray/VPN по SNI.
  WARP по умолчанию забирает весь трафик ПК в свой туннель и до роутера
  ничего не доходит. Решение: WARP в режиме split-tunnel Exclude — домены
  из списка исключаются из WARP и идут обычным маршрутом через Ethernet
  на роутер, где Xray отправляет их в VPN. Всё остальное ПК гонит через WARP.

  Скрипт:
    - снимает "доверенные сети" (иначе WARP отключается на Ethernet/Wi-Fi);
    - синхронизирует excluded hosts с router/domains.txt (host + *.host);
    - с -Connect поднимает WARP.

.PARAMETER DomainsFile
  Файл со списком доменов (по умолчанию router\domains.txt рядом со скриптом).

.PARAMETER Clear
  Сначала удалить все ранее добавленные через CLI excluded hosts.

.PARAMETER Connect
  После настройки выполнить warp-cli connect.

.EXAMPLE
  .\warp-exclude.ps1 -Clear -Connect
#>
[CmdletBinding()]
param(
    [string]$DomainsFile = (Join-Path $PSScriptRoot 'router\domains.txt'),
    [string]$WarpCli = 'C:\Program Files\Cloudflare\Cloudflare WARP\warp-cli.exe',
    [switch]$Clear,
    [switch]$Connect
)

$ErrorActionPreference = 'Stop'

if (-not (Test-Path -LiteralPath $WarpCli)) {
    $cmd = Get-Command warp-cli.exe -ErrorAction SilentlyContinue
    if ($cmd) { $WarpCli = $cmd.Source }
    else { throw "warp-cli.exe не найден: укажите -WarpCli" }
}
if (-not (Test-Path -LiteralPath $DomainsFile)) {
    throw "нет файла со списком доменов: $DomainsFile"
}

function Invoke-Warp {
    param([Parameter(ValueFromRemainingArguments = $true)][string[]]$ArgsList)
    $out = & $WarpCli @ArgsList 2>&1
    return [pscustomobject]@{ Code = $LASTEXITCODE; Out = ($out -join "`n").Trim() }
}

function Get-ExcludedHosts {
    $r = Invoke-Warp tunnel host list
    $set = New-Object 'System.Collections.Generic.HashSet[string]'
    $inHosts = $false
    foreach ($line in ($r.Out -split "`r?`n")) {
        if ($line -match '^\s*Excluded hosts:\s*$') { $inHosts = $true; continue }
        if ($inHosts) {
            if ($line -match '^\s*$' -or $line -match '^\s*Excluded routes:') { break }
            if ($line -match '^\s*(\S+)(?:\s+\(.*\))?\s*$') {
                [void]$set.Add($Matches[1].ToLowerInvariant())
            }
        }
    }
    return ,$set
}

# 1. WARP не должен отключаться на проводной/wi-fi сети
foreach ($net in 'ethernet', 'wifi') {
    $r = Invoke-Warp trusted $net disable
    if ($r.Code -eq 0) { Write-Host "trusted ${net}: выключено (WARP работает на этой сети)" }
    else { Write-Warning "trusted $net disable: $($r.Out)" }
}

# 1b. MASQUE over HTTP/2 (TCP 443): UDP к WARP провайдер режет.
# Эндпоинт фиксирован — без него клиент уходит на UDP-порт 1701/500.
$r = Invoke-Warp tunnel protocol set MASQUE
if ($r.Code -ne 0) { Write-Warning "protocol MASQUE: $($r.Out)" }
$r = Invoke-Warp tunnel masque-options set h2-only
if ($r.Code -ne 0) { Write-Warning "masque h2-only: $($r.Out)" }
$r = Invoke-Warp tunnel endpoint set '162.159.198.2:443'
if ($r.Code -ne 0) { Write-Warning "endpoint set: $($r.Out)" }
Write-Host 'WARP: MASQUE h2-only, endpoint 162.159.198.2:443'

# 2. Читаем домены роутера
$hosts = New-Object 'System.Collections.Generic.List[string]'
foreach ($raw in (Get-Content -LiteralPath $DomainsFile -Encoding UTF8)) {
    $line = $raw.Trim()
    if (-not $line -or $line.StartsWith('#')) { continue }
    if ($line -match '^(keyword|regexp):') {
        Write-Warning "пропущено (не выражается хостом): $line"
        continue
    }
    $line = $line -replace '^(domain|full):', ''
    if ($line -match '^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$') {
        $d = $line.ToLowerInvariant()
        if (-not $hosts.Contains($d)) { $hosts.Add($d) }
    } else {
        Write-Warning "пропущено (не похоже на домен): $line"
    }
}
if ($hosts.Count -eq 0) { throw "в $DomainsFile нет доменов" }

$existing = Get-ExcludedHosts
if ($Clear) {
    foreach ($h in @($existing)) {
        $r = Invoke-Warp tunnel host remove $h
        if ($r.Code -ne 0) { Write-Warning "remove ${h}: $($r.Out)" }
    }
    $existing = Get-ExcludedHosts
}

$toAdd = New-Object 'System.Collections.Generic.List[string]'
foreach ($d in $hosts) {
    foreach ($h in @($d, "*.$d")) {
        if (-not $existing.Contains($h) -and -not $toAdd.Contains($h)) { $toAdd.Add($h) }
    }
}

Write-Host "доменов в списке: $($hosts.Count), исключений добавить: $($toAdd.Count)"
$added = 0
$failed = 0
foreach ($h in $toAdd) {
    $r = Invoke-Warp tunnel host add $h
    if ($r.Code -eq 0) { $added++ }
    else {
        $failed++
        Write-Warning "add ${h}: $($r.Out)"
    }
}
Write-Host "добавлено: $added, ошибок: $failed"

if ($Connect) {
    $r = Invoke-Warp connect
    if ($r.Code -eq 0) { Write-Host 'WARP: connect отправлен' }
    else { Write-Warning "connect: $($r.Out)" }
}

$status = Invoke-Warp status
Write-Host "WARP status: $($status.Out)"
Write-Host 'Проверка:'
Write-Host '  curl.exe -s https://chatgpt.com/cdn-cgi/trace  -> ip=... loc=DE (роутерный VPN)'
Write-Host '  curl.exe -s https://api.ipify.org             -> IP Cloudflare WARP'
