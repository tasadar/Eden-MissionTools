[CmdletBinding()]
param(
    [string] $Tree = (Join-Path (& "$PSScriptRoot/../Get-EdenRoot.ps1") 'Server'),
    [Parameter(Mandatory)][string] $Recorder,
    [Parameter(Mandatory)][string] $Catalog,
    [string] $Python = 'python',
    [string] $Trx,
    [string] $Output,
    [switch] $ReportOnly
)

$ErrorActionPreference = 'Stop'
# Capture nonzero exit codes explicitly so a failing pilot can still have a report.
$PSNativeCommandUseErrorActionPreference = $false
$root = (Resolve-Path -LiteralPath $Tree).Path
$previousTree = $env:EDEN_AUDIT_TREE
$catalogPath = (Resolve-Path -LiteralPath $Catalog).Path
$recorderPath = (Resolve-Path -LiteralPath $Recorder).Path
if ($Trx) { $Trx = (Resolve-Path -LiteralPath $Trx).Path }
$run = if ($Output) {
    $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output)
} else {
    Join-Path $root ('artifacts/recorder-audit/' + [Guid]::NewGuid().ToString('N'))
}
if ($run -eq $recorderPath -or $run.StartsWith(
    $recorderPath.TrimEnd('\', '/') + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase
)) {
    throw 'Keep reports outside the TestViewer directory.'
}
$pilotExit = 0
$stages = $env:EDEN_RECORDER_STAGES
$temp = $env:EDEN_TEST_TEMP_DIRECTORY
$scene = $env:EDEN_CAREER_NPC_SCENE
Push-Location -LiteralPath $root
try {
    $env:EDEN_AUDIT_TREE = $root
    $null = [IO.Directory]::CreateDirectory($run)
    if (-not $Trx) {
        $pairs = & $Python -B "$PSScriptRoot/recorder_audit.py" --recorder $recorderPath --list-stages
        if ($LASTEXITCODE -ne 0 -or $pairs -isnot [string] -or $pairs -notmatch '^[0-9]+:[0-9]+(,[0-9]+:[0-9]+)*$') {
            throw 'Cannot select mission/agent pairs from the recording index.'
        }
        $env:EDEN_RECORDER_STAGES = $pairs
        # The Recorder pilot samples resident actors independently of the 180-stage population probe.
        $env:EDEN_CAREER_NPC_SCENE = '0'
        $env:EDEN_TEST_TEMP_DIRECTORY = (New-Item -ItemType Directory -Path "$run/tmp").FullName
        $filter = 'FullyQualifiedName=Eden.Protocol.Tests.Agents.CareerAuditTests.VirtualPilotReplaysRecorderStage'
        $project = 'tests/Eden.Protocol.Tests/Eden.Protocol.Tests.csproj'
        $Trx = Join-Path $run 'pilots.trx'
        if (Test-Path -LiteralPath $Trx) { throw "Use -Trx to reuse $Trx or choose a fresh output directory." }
        $helpers = & "$PSScriptRoot/Prepare-Pilot.ps1" -Tree $root -Output $run
        & dotnet test $project "-p:EdenAuditHelpers=$helpers" "-p:CustomAfterMicrosoftCommonTargets=$PSScriptRoot/Pilot.targets" --artifacts-path artifacts/feature-tests --filter $filter `
            --results-directory $run --logger 'trx;LogFileName=pilots.trx'
        $pilotExit = $LASTEXITCODE
        if (-not (Test-Path -LiteralPath $Trx)) { throw "No TRX for $filter" }
    }
    Write-Host "test-viewer report directory $run"
    & $Python -B "$PSScriptRoot/recorder_audit.py" --recorder $recorderPath --catalog $catalogPath --trx $Trx --output $run
    if ($LASTEXITCODE -eq 3 -and -not $pilotExit) {
        if ($ReportOnly) { Write-Warning "Tracker gaps detected. Inspect $run/index.html"; return }
        throw "Tracker gaps detected. Inspect $run/index.html"
    }
    if ($LASTEXITCODE -ne 0 -or $pilotExit) { throw "test-viewer audit failed. Inspect $run and $Trx" }
}
finally {
    $env:EDEN_AUDIT_TREE = $previousTree
    $env:EDEN_RECORDER_STAGES = $stages
    $env:EDEN_TEST_TEMP_DIRECTORY = $temp
    $env:EDEN_CAREER_NPC_SCENE = $scene
    Pop-Location
}
