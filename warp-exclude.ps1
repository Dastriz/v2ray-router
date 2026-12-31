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
    - переводит клиент в режим Warp (WarpProxy туннель не поднимает);
    - снимает "доверенные сети" (иначе WARP отключается на Ethernet/Wi-Fi);
    - синхронизирует excluded hosts с router/domains.txt (host + *.host);
    - с -Connect поднимает WARP и ждёт статус Connected.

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
    [string]$DomainsFile = '',
    [string]$WarpCli = 'C:\Program Files\Cloudflare\Cloudflare WARP\warp-cli.exe',
    [switch]$Clear,
    [switch]$Connect
)

$ErrorActionPreference = 'Stop'

# Windows PowerShell 5.1 при -File не заполняет $PSScriptRoot в значениях по
# умолчанию param(), поэтому путь к domains.txt определяем здесь.
if (-not $DomainsFile) {
    $base = $PSScriptRoot
    if (-not $base) { $base = Split-Path -Parent $MyInvocation.MyCommand.Path }
    if (-not $base) { $base = (Get-Location).Path }
    $DomainsFile = Join-Path $base 'router\domains.txt'
}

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
    # Windows PowerShell 5.1: при Stop любой stderr от native-команды
    # становится terminating error, поэтому здесь глушим и читаем код выхода.
    $eap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $out = & $WarpCli @ArgsList 2>&1
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $eap
    }
    $text = ($out | ForEach-Object {
        if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.Exception.Message } else { [string]$_ }
    }) -join "`n"
    return [pscustomobject]@{ Code = $code; Out = $text.Trim() }
}

function Get-ExcludedHosts {
    $r = Invoke-Warp tunnel host list
    if ($r.Code -ne 0) { throw "tunnel host list: $($r.Out)" }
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

# 1. Обычный туннельный режим. В WarpProxy (mode proxy) туннель и DNS не
# поднимаются: в логе dns_mode=No DNS tunnel_mode=No Tunnel forward_proxy=enabled,
# а connect бесконечно падает с AllChecksTimedOut.
$r = Invoke-Warp mode warp
if ($r.Code -ne 0) { throw "mode warp: $($r.Out)" }

# 1a. WARP не должен отключаться на проводной/wi-fi сети
foreach ($net in 'ethernet', 'wifi') {
    $r = Invoke-Warp trusted $net disable
    if ($r.Code -ne 0) { throw "trusted $net disable: $($r.Out)" }
    Write-Host "trusted ${net}: выключено (WARP работает на этой сети)"
}

# 1b. MASQUE over HTTP/2 (TCP 443): UDP к WARP провайдер режет.
# Эндпоинт фиксирован — без него клиент уходит на UDP-порт 1701/500.
$r = Invoke-Warp tunnel protocol set MASQUE
if ($r.Code -ne 0) { throw "protocol MASQUE: $($r.Out)" }
$r = Invoke-Warp tunnel masque-options set h2-only
if ($r.Code -ne 0) { throw "masque h2-only: $($r.Out)" }
$r = Invoke-Warp tunnel endpoint set '162.159.198.2:443'
if ($r.Code -ne 0) { throw "endpoint set: $($r.Out)" }
Write-Host 'WARP: MASQUE h2-only, endpoint 162.159.198.2:443'

# 2. Читаем домены роутера: domain -> host + *.host, full -> только host.
$hosts = New-Object 'System.Collections.Generic.List[string]'
$fullHosts = New-Object 'System.Collections.Generic.List[string]'
foreach ($raw in (Get-Content -LiteralPath $DomainsFile -Encoding UTF8)) {
    $line = $raw.Trim()
    if (-not $line -or $line.StartsWith('#')) { continue }
    if ($line -match '^(keyword|regexp):') {
        # fail-closed: такие правила нельзя выразить в WARP Exclude — иначе
        # домен уйдёт в туннель WARP мимо роутера
        throw "не поддерживается в WARP Exclude: ${line} (уберите или добавьте точный домен)"
    }
    $isFull = $line -match '^full:'
    $line = ($line -replace '^(domain|full):', '').ToLowerInvariant()
    if ($line -match '^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$') {
        if ($isFull) {
            if (-not $fullHosts.Contains($line)) { $fullHosts.Add($line) }
        } else {
            if (-not $hosts.Contains($line)) { $hosts.Add($line) }
        }
    } else {
        throw "не похоже на домен в ${DomainsFile}: ${line}"
    }
}
if ($hosts.Count -eq 0 -and $fullHosts.Count -eq 0) { throw "в $DomainsFile нет доменов" }

$existing = Get-ExcludedHosts
if ($Clear) {
    foreach ($h in @($existing)) {
        $r = Invoke-Warp tunnel host remove $h
        if ($r.Code -ne 0) { throw "remove ${h}: $($r.Out)" }
    }
    $existing = Get-ExcludedHosts
}

$toAdd = New-Object 'System.Collections.Generic.List[string]'
foreach ($d in $hosts) {
    foreach ($h in @($d, "*.$d")) {
        if (-not $existing.Contains($h) -and -not $toAdd.Contains($h)) { $toAdd.Add($h) }
    }
}
foreach ($d in $fullHosts) {
    if (-not $existing.Contains($d) -and -not $toAdd.Contains($d)) { $toAdd.Add($d) }
}

Write-Host "доменов в списке: $($hosts.Count + $fullHosts.Count), исключений добавить: $($toAdd.Count)"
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
if ($failed -gt 0) { throw "не добавлено исключений: $failed" }

if ($Connect) {
    $r = Invoke-Warp connect
    if ($r.Code -eq 0) {
        # connect асинхронный, а после смены настроек бывает несколько попыток
        # подряд (TLS-алерт/обрыв на ребре) — ждём, пока демон реально поднимет туннель.
        $deadline = (Get-Date).AddSeconds(45)
        do {
            Start-Sleep -Milliseconds 500
            $st = Invoke-Warp status
        } while ((Get-Date) -lt $deadline -and $st.Out -notmatch 'Status update: Connected')
        if ($st.Out -match 'Status update: Connected') { Write-Host 'WARP: connected' }
        else {
            # вторая попытка, если первая застряла в Unable
            $r2 = Invoke-Warp connect
            if ($r2.Code -ne 0) { throw "connect (повтор): $($r2.Out)" }
            $deadline = (Get-Date).AddSeconds(20)
            do {
                Start-Sleep -Milliseconds 500
                $st = Invoke-Warp status
            } while ((Get-Date) -lt $deadline -and $st.Out -notmatch 'Status update: Connected')
            if ($st.Out -match 'Status update: Connected') { Write-Host 'WARP: connected' }
            else { throw "connect: статус не Connected: $($st.Out)" }
        }
    }
    else { throw "connect: $($r.Out)" }
}

$status = Invoke-Warp status
Write-Host "WARP status: $($status.Out)"
Write-Host 'Проверка:'
Write-Host '  curl.exe -s https://chatgpt.com/cdn-cgi/trace  -> ip=... loc=DE (роутерный VPN)'
Write-Host '  curl.exe -s https://api.ipify.org             -> IP Cloudflare WARP'
