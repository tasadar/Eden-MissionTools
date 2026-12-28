[CmdletBinding()]
param(
    [Parameter(Position=0)]
    [ValidateSet('List','Update','Next','Sync','Link','Group')][string]$Action = 'List',
    [ValidateRange(1,2147483647)][int]$Id,
    [ValidateRange(1,2147483647)][int]$Number,
    [string]$Branch,
    [ValidateRange(1,2147483647)][int]$Into
)
$ErrorActionPreference = 'Stop'
$python = (Get-ChildItem "$HOME\.cache\codex-runtimes\*\dependencies\python\python.exe" |
    Select-Object -First 1).FullName
if (!$python) { throw 'Codex Python runtime not found' }
$cli = @('-B','-X','utf8',"$PSScriptRoot/contribution.py",$Action.ToLowerInvariant())
foreach ($key in 'Id','Number','Branch','Into') {
    if ($PSBoundParameters.ContainsKey($key)) { $cli += @("--$($key.ToLowerInvariant())", $PSBoundParameters[$key]) }
}
& $python @cli
if ($LASTEXITCODE) { throw "Contribution $Action failed ($LASTEXITCODE)" }
