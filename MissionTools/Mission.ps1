[CmdletBinding()]
param(
 [Parameter(Mandatory,Position=0)][ValidateSet('Context','Compare','New','Status','Checkpoint','Test','Plan','Backup','Install','Report','Knowledge','Replay','Archive')][string]$Action,
 [ValidatePattern('^[a-zA-Z0-9_-]+$')][string]$Run,
 [ValidatePattern('^[a-zA-Z0-9_-]+$')][string]$Task,
 [string]$Trx,[string]$Topic,[string]$Filter,[string]$Note,
 [ValidateSet('fast','before','after','baseline','patched','related')][string]$Phase,
 [switch]$WorldSnapshot,
 [string[]]$Files,[string]$Commit,
 [ValidateSet('verified','not-applicable','unsafe-skipped')][string]$Reset
)
$ErrorActionPreference='Stop'
$python=(Get-ChildItem "$HOME\.cache\codex-runtimes\*\dependencies\python\python.exe"|Select-Object -First 1).FullName
$options=@('-B',"$PSScriptRoot/mission.py",$Action.ToLowerInvariant())
foreach($key in 'Run','Task','Trx','Topic','Filter','Note','Phase','Commit','Reset'){
 if($PSBoundParameters[$key]){$options+=@("--$($key.ToLowerInvariant())",$PSBoundParameters[$key])}
}
foreach($file in $Files){$options+=@('--file',$file)}
if($WorldSnapshot){$options+='--world-snapshot'}
$env:PYTHONUTF8='1'
& $python @options
if($LASTEXITCODE){throw "Mission $Action failed ($LASTEXITCODE)"}
