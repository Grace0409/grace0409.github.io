param([Parameter(Mandatory = $true)][string]$Script,
      [Parameter(ValueFromRemainingArguments = $true)][string[]]$Rest)
# Run a bash script from this folder inside WSL Ubuntu-24.04 as a login shell.
$p = Join-Path $PSScriptRoot $Script
$w = wsl -d Ubuntu-24.04 -e wslpath -a $p
wsl -d Ubuntu-24.04 -e bash -l $w @Rest
