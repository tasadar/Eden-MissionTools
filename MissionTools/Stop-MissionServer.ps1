[CmdletBinding()]
param([ValidatePattern('^[a-zA-Z0-9_-]+$')][string]$Task, [switch]$WorldSnapshot)
$ErrorActionPreference='Stop'
if($WorldSnapshot -and !$Task){throw 'Use -Task with -WorldSnapshot'}
$eden=& "$PSScriptRoot/Get-EdenRoot.ps1"
$server=Get-Process Eden.Server -ErrorAction SilentlyContinue
if($server){
    if(@($server).Count -ne 1 -or $server.Path -ne "$eden\EpochServer\Eden.Server.exe"){throw 'Unexpected server'}
    & "$env:USERPROFILE\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe" "$PSScriptRoot/stop_console.py" $server.Id
    if($LASTEXITCODE -or !$server.WaitForExit(120000)){throw 'Check console and save status'}
}
if(Get-Process Eden.Server -ErrorAction SilentlyContinue){throw 'Server still running'}
if(!$Task){return}
$backup=New-Item -ItemType Directory -Path "$eden\Backup-Start\$Task-$(Get-Date -Format yyyyMMdd-HHmmss)"
if(!$WorldSnapshot){return $backup.FullName}
foreach($name in 'world.sqlite','world.sqlite.mods.sqlite'){
    $source="$eden\Data\$name"
    Copy-Item -LiteralPath $source -Destination $backup.FullName
    if((Get-FileHash $source).Hash -ne (Get-FileHash "$($backup.FullName)\$name").Hash){throw "Mismatch $name"}
}
$backup.FullName
