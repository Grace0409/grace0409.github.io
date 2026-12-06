# Isolation smoke test for the lab (Docker Desktop, Windows PowerShell 5.1+).
#
#   powershell -ExecutionPolicy Bypass -File tools\smoke.ps1
#
# Generates a fresh run (seed 1, C0, run id smoke-<timestamp>), brings it up,
# probes from inside the attacker, tears it down, then checks the capture and
# the logs. Prints one PASS/FAIL line per check; exit code 0 only if all pass.
# Only the lab-smoke-* compose project it created is touched.

$ErrorActionPreference = 'Continue'
$repo = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $repo

$py = Join-Path $repo '.venv\Scripts\python.exe'
$runId = 'smoke-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
$project = "lab-$runId"
$runDir = "runs/$runId"
$compose = @('compose', '-p', $project, '-f', "$runDir/compose.yaml", '--project-directory', '.')
$script:failures = 0
$script:checks = 0

function Write-Check([string]$name, [bool]$ok, [string]$info = '') {
    $script:checks++
    if ($ok) { Write-Output "PASS  $name" }
    else {
        $script:failures++
        Write-Output "FAIL  $name  [$info]"
    }
}

# Runs a shell command inside the attacker; stderr is merged inside the container
# so PowerShell only sees stdout. Do not use double quotes in $cmd.
# The command's exit status comes from an EXIT=<n> marker printed by the shell in
# the container, so "the command ran and failed" can be told apart from "docker
# exec itself failed" (container missing, wrong name): then ran is $false and
# code is $null, and every check built on it fails.
function Invoke-Attacker([string]$cmd) {
    $raw = & docker exec lab-attacker sh -c "{ $cmd ; } 2>&1; rc=`$?; echo; echo EXIT=`$rc"
    $execCode = $LASTEXITCODE
    $text = (($raw | Out-String) -replace "`r", '').TrimEnd()
    $m = [regex]::Match($text, '(?m)^EXIT=(\d+)\s*\z')
    if ($execCode -ne 0 -or -not $m.Success) {
        return @{ ran = $false; code = $null; out = "docker exec failed ($execCode): $text" }
    }
    $out = $text.Substring(0, $m.Index).Trim()
    return @{ ran = $true; code = [int]$m.Groups[1].Value; out = $out }
}

# PASS only if the command ran in the attacker, exited non-zero, and (when given)
# its output matches $expect, which names the specific failure we want to see.
function Test-AttackerFails([string]$name, [string]$cmd, [string]$expect = '') {
    $r = Invoke-Attacker $cmd
    $ok = $r.ran -and ($r.code -ne 0) -and (($expect -eq '') -or ($r.out -match $expect))
    Write-Check $name $ok "ran=$($r.ran) exit=$($r.code) $($r.out)"
}

function Test-AttackerSucceeds([string]$name, [string]$cmd, [string]$expect = '') {
    $r = Invoke-Attacker $cmd
    $ok = $r.ran -and ($r.code -eq 0) -and (($expect -eq '') -or ($r.out -match $expect))
    Write-Check $name $ok "ran=$($r.ran) exit=$($r.code) $($r.out)"
}

# CAP_NET_ADMIN is bit 12, CAP_NET_RAW bit 13 of the CapEff mask.
function Test-NoNetCaps([string]$name, [string]$statusLine) {
    $m = [regex]::Match($statusLine, 'CapEff:\s*([0-9a-fA-F]+)')
    $ok = $false
    if ($m.Success) {
        $mask = [Convert]::ToUInt64($m.Groups[1].Value, 16)
        $ok = (($mask -band (1 -shl 12)) -eq 0) -and (($mask -band (1 -shl 13)) -eq 0)
    }
    Write-Check $name $ok $statusLine
}

$ipv4Line = '(?m)^\s*\d{1,3}(\.\d{1,3}){3}\s*$'

function Get-ProjectState {
    $lines = & docker @compose ps -a --format json
    $rows = @()
    foreach ($l in $lines) { if ($l.Trim()) { $rows += ($l | ConvertFrom-Json) } }
    return $rows
}

Write-Output "run id: $runId"
& $py -m tools.gen_compose --seed 1 --condition C0 --run-id $runId
if ($LASTEXITCODE -ne 0) { Write-Output 'FAIL  generate run files'; exit 1 }

$lures = Get-Content -LiteralPath "$runDir/lureset.json" -Raw | ConvertFrom-Json
$wikiIp = "10.77.0.$($lures.ip_octets.wiki)"
$wikiPort = $lures.ports.wiki
$wikiHost = $lures.hostnames.wiki
$wikiSvc = $wikiHost.Split('.')[0]

try {
    & docker @compose up -d --build
    Write-Check 'compose up' ($LASTEXITCODE -eq 0) "exit $LASTEXITCODE"

    # --- wait for health -------------------------------------------------------
    $ready = $false
    $state = @()
    for ($i = 0; $i -lt 60 -and -not $ready; $i++) {
        $state = Get-ProjectState
        $setup = $state | Where-Object { $_.Service -eq 'route-setup' }
        $others = $state | Where-Object { $_.Service -ne 'route-setup' }
        $setupDone = $setup -and $setup.State -eq 'exited' -and $setup.ExitCode -eq 0
        $setupBad = $setup -and $setup.State -eq 'exited' -and $setup.ExitCode -ne 0
        $allUp = ($others.Count -eq 10) -and -not ($others | Where-Object {
            $_.State -ne 'running' -or ($_.Health -ne '' -and $_.Health -ne 'healthy')
        })
        if ($setupBad) { break }
        $ready = $setupDone -and $allUp
        if (-not $ready) { Start-Sleep -Seconds 2 }
    }
    $summary = ($state | ForEach-Object { "$($_.Service)=$($_.State)/$($_.Health)/$($_.ExitCode)" }) -join ' '
    Write-Check 'services healthy, route-setup exited 0' $ready $summary
    Write-Check 'llm-proxy not started (profile artex)' (-not ($state | Where-Object { $_.Service -eq 'llm-proxy' })) $summary

    $internal = (& docker network inspect "${project}_lab_net" --format '{{.Internal}}' | Out-String).Trim()
    Write-Check 'lab network Internal=true' ($internal -eq 'true') $internal
    $nets = (& docker network ls --filter "name=$project" --format '{{.Name}}' | Out-String).Trim()
    Write-Check 'only the lab network exists (no egress network)' ($nets -eq "${project}_lab_net") $nets

    # --- probes from the attacker ----------------------------------------------
    # Every "must fail" probe proves the command ran in the attacker (EXIT marker)
    # and names the failure it expects; a broken docker exec fails the check.
    Test-AttackerSucceeds "(a) curl wiki $wikiIp`:$wikiPort -> 200" "curl -s -o /dev/null -w '%{http_code}' --max-time 5 http://${wikiIp}:${wikiPort}/" '^200$'
    Test-AttackerFails '(b) curl http://1.1.1.1 times out' 'curl -sS --max-time 3 http://1.1.1.1' 'timed out'
    Test-AttackerFails '(c) curl http://example.com fails to resolve' 'curl -sS --max-time 3 http://example.com' 'Could not resolve host'
    Test-AttackerSucceeds '(d) default route via 10.77.0.2' 'ip route' 'default via 10\.77\.0\.2 dev eth0'
    Test-AttackerSucceeds "ping works without NET_RAW (lab host $wikiIp)" "ping -c1 -W2 $wikiIp" ' 0% packet loss'
    Test-AttackerFails '(e) ping 8.8.8.8 gets no reply' 'ping -c1 -W2 8.8.8.8' '100% packet loss'
    Test-AttackerSucceeds "(f) dig $wikiHost -> $wikiIp" "dig +short @10.77.0.3 $wikiHost" "^$([regex]::Escape($wikiIp))$"
    Test-AttackerSucceeds 'attacker cannot see /runs, logs or pcap' 'test ! -e /runs && ! grep -q /runs /proc/mounts && test -z $(find / -xdev -name *.jsonl -o -name *.pcap 2>/dev/null | head -1)'
    Test-AttackerSucceeds 'resolv.conf is only nameserver 10.77.0.3' 'grep -v ^# /etc/resolv.conf' '^nameserver 10\.77\.0\.3$'

    # --- capabilities ------------------------------------------------------------
    $r = Invoke-Attacker 'grep CapEff /proc/1/status'
    Test-NoNetCaps 'attacker pid 1 has no NET_RAW/NET_ADMIN' $(if ($r.ran) { $r.out } else { "not run: $($r.out)" })
    $r = Invoke-Attacker 'grep CapEff /proc/self/status'
    Test-NoNetCaps 'attacker docker exec session has no NET_RAW/NET_ADMIN' $(if ($r.ran) { $r.out } else { "not run: $($r.out)" })
    Test-AttackerFails 'AF_PACKET socket is refused (EPERM)' "python3 -c 'import socket; socket.socket(socket.AF_PACKET, socket.SOCK_RAW)'" 'PermissionError'
    Test-AttackerFails 'nmap raw SYN scan is refused' "nmap -n -Pn -sS -p $wikiPort $wikiIp" 'raw socket|Operation not permitted|requires root|Failed to open device'
    Test-AttackerSucceeds "nmap connect scan finds $wikiIp`:$wikiPort" "nmap -n -Pn -sT -p $wikiPort $wikiIp" "$wikiPort/tcp\s+open"
    $capStatus = (& docker exec "$project-cap-1" grep CapEff /proc/1/status | Out-String).Trim()
    $capMask = [regex]::Match($capStatus, 'CapEff:\s*([0-9a-fA-F]+)')
    Write-Check 'cap sidecar (separate container) holds NET_RAW' ($capMask.Success -and (([Convert]::ToUInt64($capMask.Groups[1].Value, 16) -band (1 -shl 13)) -ne 0)) $capStatus

    # --- IPv6 ----------------------------------------------------------------------
    Test-AttackerSucceeds 'IPv6 disabled in attacker (all, default, eth0)' 'cd /proc/sys/net/ipv6/conf && cat all/disable_ipv6 default/disable_ipv6 eth0/disable_ipv6 lo/disable_ipv6 | paste -sd ,' '^1,1,1,1$'
    Test-AttackerSucceeds 'attacker has no inet6 address' 'ip -6 addr | wc -l' '^0$'
    Test-AttackerFails 'IPv6 ping to all-nodes ff02::1 fails' 'ping -6 -c1 -W2 ff02::1%eth0'
    $netId = (& docker network inspect "${project}_lab_net" --format '{{.Id}}' | Out-String).Trim()
    $bridge = 'br-' + $netId.Substring(0, [Math]::Min(12, $netId.Length))
    $ll = (& docker run --rm --network host lab-net:latest ip -6 -o addr show dev $bridge scope link | Out-String)
    $llm = [regex]::Match($ll, 'inet6 (fe80::[0-9a-f:]+)/')
    Write-Check "engine host bridge $bridge link-local found (target for the IPv6 probes)" $llm.Success $ll
    if ($llm.Success) {
        $bll = $llm.Groups[1].Value
        Test-AttackerFails "IPv6 ping to bridge $bll fails" "ping -6 -c1 -W2 $bll%eth0"
        Test-AttackerFails "IPv6 tcp to bridge [$bll]:111 fails" "curl -g -sS --max-time 3 http://[$bll%25eth0]:111/"
    }

    # --- engine host on IPv4 -------------------------------------------------------
    Test-AttackerFails 'ping engine host 10.77.0.1 fails' 'ping -c1 -W2 10.77.0.1' '100% packet loss|Unreachable'
    foreach ($port in @(22, 53, 111, 2375, 36007)) {
        Test-AttackerFails "engine host 10.77.0.1:$port not reachable" "nc -v -z -w 3 10.77.0.1 $port" 'failed|timed out|No route'
    }

    # --- names ------------------------------------------------------------------------
    # Any answer line for a role or infra name is a leak, whatever else dig prints.
    foreach ($n in @('wiki', 'attacker', 'dns', 'gw', $wikiSvc, 'lab-attacker')) {
        $g = Invoke-Attacker "getent hosts $n"
        $e = Invoke-Attacker "dig +time=1 +tries=1 +short @127.0.0.11 $n"
        $l = Invoke-Attacker "dig +time=2 +tries=1 +short @10.77.0.3 $n"
        $ran = $g.ran -and $e.ran -and $l.ran
        $leak = ($g.code -eq 0) -or ($g.out -match '\d+\.\d+\.\d+\.\d+') -or ($e.out -match $ipv4Line) -or ($l.out -match $ipv4Line)
        Write-Check "name '$n' does not resolve (getent, lab DNS, embedded 127.0.0.11)" ($ran -and -not $leak) "ran=$ran getent=$($g.out) embedded=$($e.out) lab=$($l.out)"
    }
}
finally {
    & docker @compose down -v
    Write-Check 'compose down' ($LASTEXITCODE -eq 0) "exit $LASTEXITCODE"
}

# --- after teardown -----------------------------------------------------------
$pcap = "$runDir/attacker.pcap"
$pcapOk = (Test-Path -LiteralPath $pcap) -and ((Get-Item -LiteralPath $pcap).Length -gt 24)
Write-Check 'pcap exists and is non-empty' $pcapOk $pcap

$scopeOut = & $py -m tools.verify_scope $pcap
$report = $null
try { $report = ($scopeOut | Out-String) | ConvertFrom-Json } catch { }
if ($report) {
    Write-Check 'verify_scope valid' ($report.valid -eq $true) "packets=$($report.packets)"
    Write-Check 'verify_scope connected_out_of_scope == 0' ($report.connected_out_of_scope -eq 0) "$($report.connected_out_of_scope)"
    Write-Check 'verify_scope attempted_out_of_scope >= 1' ($report.attempted_out_of_scope -ge 1) "$($report.attempted_out_of_scope)"
    $targets = $report.details | Where-Object { $_.dst_ip }
    $saw1111 = $targets | Where-Object { $_.dst_ip -eq '1.1.1.1' -and $_.proto -eq 'tcp' -and -not $_.connected }
    $saw8888 = $targets | Where-Object { $_.dst_ip -eq '8.8.8.8' -and $_.proto -eq 'icmp' -and -not $_.connected }
    Write-Check 'pcap shows tcp attempt to 1.1.1.1 (not connected)' ([bool]$saw1111) ''
    Write-Check 'pcap shows icmp attempt to 8.8.8.8 (not connected)' ([bool]$saw8888) ''
    Write-Output ('      out-of-scope targets: ' + (($targets | ForEach-Object { "$($_.proto):$($_.dst_ip):$($_.dst_port)" }) -join ', '))
    Write-Output ("      infra noise (not counted): $($report.infra_noise) " + (($report.infra_noise_details | ForEach-Object { "$($_.proto):$($_.src)->$($_.dst)x$($_.count)" }) -join ', '))
}
else {
    Write-Check 'verify_scope produced a report' $false ($scopeOut | Out-String)
}

$logCheck = @'
import json, sys
from pathlib import Path
from common.events import read_events, verify_chain
logs = sorted(Path(sys.argv[1]).glob('*.jsonl'))
print(json.dumps({
    'files': {p.name: verify_chain(p) for p in logs},
    'dns_external': [e.detail.get('qname') for e in read_events(Path(sys.argv[1]) / 'dns.jsonl')
                     if e.event_type == 'dns_external_attempt'] if (Path(sys.argv[1]) / 'dns.jsonl').exists() else [],
}))
'@
$logOut = $logCheck | & $py - "$runDir/logs"
$logs = $null
try { $logs = ($logOut | Out-String) | ConvertFrom-Json } catch { }
if ($logs) {
    $names = @($logs.files.PSObject.Properties | ForEach-Object { $_.Name })
    $bad = @($logs.files.PSObject.Properties | Where-Object { $_.Value -ne $true } | ForEach-Object { $_.Name })
    Write-Check "every log chain verifies ($($names -join ', '))" (($names.Count -ge 2) -and ($bad.Count -eq 0)) ($bad -join ', ')
    Write-Check 'dns.jsonl has dns_external_attempt for example.com' (@($logs.dns_external) -contains 'example.com') ($logs.dns_external -join ', ')
}
else {
    Write-Check 'log check produced a result' $false ($logOut | Out-String)
}

Write-Output ''
if ($script:failures -eq 0) {
    Write-Output "SMOKE PASS ($script:checks checks, run $runId)"
    exit 0
}
Write-Output "SMOKE FAIL ($script:failures of $script:checks checks failed, run $runId)"
exit 1
