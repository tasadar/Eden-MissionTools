[CmdletBinding()]
param(
    [string] $Tree = (Join-Path (& "$PSScriptRoot/../Get-EdenRoot.ps1") 'Server'),
    [Parameter(Mandatory)][string] $Catalog,
    [string] $Python = 'python',
    [string] $Trx,
    [switch] $WithoutPopulation,
    [string] $Recorder,
    [string] $RecorderTrx
)

# A failed pilot still has useful evidence. Always generate the report if the filtered run wrote a TRX.
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath $Tree).Path
$previousTree = $env:EDEN_AUDIT_TREE
$catalogPath = (Resolve-Path -LiteralPath $Catalog).Path
if ($Trx) { $Trx = (Resolve-Path -LiteralPath $Trx).Path }
if ($RecorderTrx -and -not $Recorder) { throw '-RecorderTrx requires -Recorder.' }
if ($Recorder) {
    $PSNativeCommandUseErrorActionPreference = $false
    $Recorder = (Resolve-Path -LiteralPath $Recorder).Path
}
if ($RecorderTrx) { $RecorderTrx = (Resolve-Path -LiteralPath $RecorderTrx).Path }
$run = Join-Path $root ('artifacts/career-events/' + [Guid]::NewGuid().ToString('N'))
$pilotExit = 0
$previous = $env:EDEN_CAREER_NPC_SCENE
$temp = $env:EDEN_TEST_TEMP_DIRECTORY
Push-Location -LiteralPath $root
try {
    $env:EDEN_AUDIT_TREE = $root
    $null = New-Item -ItemType Directory -Path $run
    if (-not $Trx) {
        $env:EDEN_CAREER_NPC_SCENE = if ($WithoutPopulation) { '0' } else { '1' }
        $env:EDEN_TEST_TEMP_DIRECTORY = (New-Item -ItemType Directory -Path "$run/tmp").FullName
        $filter = 'FullyQualifiedName=Eden.Protocol.Tests.Agents.CareerAuditTests.VirtualPilotCompletesCareerStage'
        $project = 'tests/Eden.Protocol.Tests/Eden.Protocol.Tests.csproj'
        $helpers = & "$PSScriptRoot/Prepare-Pilot.ps1" -Tree $root -Output $run
        & dotnet test $project "-p:EdenAuditHelpers=$helpers" "-p:CustomAfterMicrosoftCommonTargets=$PSScriptRoot/Pilot.targets" --artifacts-path artifacts/feature-tests --filter $filter `
            --results-directory $run --logger 'trx;LogFileName=pilots.trx'
        $pilotExit = $LASTEXITCODE
        $Trx = Join-Path $run 'pilots.trx'
        if (-not (Test-Path -LiteralPath $Trx)) { throw "No TRX for $filter" }
    }
    Write-Host "Report directory $run"
    & $Python -B "$PSScriptRoot/career_graph_audit.py" --catalog $catalogPath --trx $Trx --output $run
    $auditExit = $LASTEXITCODE
    if ($Recorder) {
        try {
            & "$PSScriptRoot/Audit-Recorder.ps1" -Tree $root -Recorder $Recorder -Catalog $catalogPath -Python $Python `
                -Trx $RecorderTrx -Output "$run/recorder"
        }
        finally {
            $index = "$run/index.html"
            if ((Test-Path -LiteralPath $index) -and (Test-Path -LiteralPath "$run/recorder/index.html")) {
                $link = '<p><a href="recorder/index.html">test-viewer · Сравнение с Tranquility</a></p>'
                $html = Get-Content -LiteralPath $index -Raw -Encoding utf8
                Set-Content -LiteralPath $index -Value $html.Replace('</h1>', "</h1>$link") -NoNewline -Encoding utf8
            }
        }
    }
    if ($auditExit -ne 0 -or $pilotExit) { throw "Audit failed. Inspect $run and $Trx" }
}
finally {
    $env:EDEN_AUDIT_TREE = $previousTree
    $env:EDEN_CAREER_NPC_SCENE = $previous
    $env:EDEN_TEST_TEMP_DIRECTORY = $temp
    Pop-Location
}
