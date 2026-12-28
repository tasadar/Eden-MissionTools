[CmdletBinding()]
param(
    [Parameter(Mandatory, Position=0)]
    [ValidateSet('Acquire','Release','Path','List')][string]$Action,
    [ValidatePattern('^[a-zA-Z0-9_-]+$')][string]$Task
)
$ErrorActionPreference = 'Stop'
$python = (Get-ChildItem "$HOME\.cache\codex-runtimes\*\dependencies\python\python.exe" |
    Select-Object -First 1).FullName
if (!$python) { throw 'Codex Python runtime not found' }
$cli = @('-B','-X','utf8',"$PSScriptRoot/worktree_pool.py",$Action.ToLowerInvariant())
if ($Task) { $cli += $Task }
& $python @cli
if ($LASTEXITCODE) { throw "Worktree $Action failed ($LASTEXITCODE)" }
