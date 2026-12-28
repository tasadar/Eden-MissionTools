[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Artifacts,
    [Parameter(Mandatory)][long]$Pilot,
    [Parameter(Mandatory)][long]$Agent,
    [Parameter(Mandatory)][int]$Mission
)
$ErrorActionPreference='Stop'
$eden=& "$PSScriptRoot/Get-EdenRoot.ps1"
$Artifacts=(Resolve-Path -LiteralPath $Artifacts).Path
if($Artifacts -notlike "$eden\Worktrees\Server\*\artifacts*" -and $Artifacts -notlike "$eden\Server\artifacts\*"){throw 'Use task artifacts'}
$dest=Join-Path $Artifacts ("probe-"+[guid]::NewGuid().ToString('N'))
$env:DOTNET_ROOT="$eden\dotnet"
$dotnet="$eden\dotnet\dotnet.exe"
& $dotnet build "$PSScriptRoot/probe/probe.csproj" --artifacts-path "$dest/build" -o "$dest/app" -v:q
if($LASTEXITCODE){throw 'Probe build failed'}
Copy-Item "$eden/EpochServer/runtimes/win-x64/native/e_sqlite3.dll" "$dest/app"
Copy-Item "$eden/EpochServer/content" "$dest/app" -Recurse
Copy-Item "$Artifacts/world.sqlite","$Artifacts/world.sqlite.mods.sqlite","$eden/Data/catalog.sqlite" "$dest/app"
& $dotnet "$dest/app/Eden.Protocol.Tests.dll" $Pilot $Agent $Mission
if($LASTEXITCODE){throw 'Mission request or acceptance failed'}
