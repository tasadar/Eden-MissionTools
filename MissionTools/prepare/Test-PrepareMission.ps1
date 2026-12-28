#requires -Version 7.3
# Synthetic pilot in SQLite memory only. Use installed content and the read-only local catalog.
$ErrorActionPreference='Stop'
$root=& "$PSScriptRoot/../Get-EdenRoot.ps1"
$dest="$root\Server\artifacts\prepare-mission\test"
$oldHome=$env:DOTNET_CLI_HOME
Push-Location $root
try {
    $null=New-Item $dest -ItemType Directory -Force
    $env:DOTNET_CLI_HOME=$dest
    & .\dotnet\dotnet.exe build "$PSScriptRoot\prepare.csproj" --artifacts-path "$dest\build" -o "$dest\app" -v:q *> "$dest\build.log"
    if($LASTEXITCODE){throw "See $dest\build.log"}
    $inputData=@{
        Run='fixture';AgentId=3011103;Agent='Hiekilen Iltaa';Title='Unknown Events'
        Candidates=@(4812);Standing=1.4;Eft=Get-Content .\MissionTools\examples\Venture.eft -Raw
    }
    $inputData | ConvertTo-Json -Compress | & .\dotnet\dotnet.exe "$dest\app\Eden.Protocol.Tests.dll" test *> "$dest\test.log"
    $rc=$LASTEXITCODE
    Get-Content "$dest\test.log" -Tail 6
    if($rc){throw "Failed. See $dest\test.log"}
} finally {
    $env:DOTNET_CLI_HOME=$oldHome
    Pop-Location
}
