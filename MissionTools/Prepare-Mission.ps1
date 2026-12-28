#requires -Version 7.3
<#
.SYNOPSIS
Preview an Eden mission from a Tranquility recording. Only -Apply changes the local world.
.EXAMPLE
.\MissionTools\Prepare-Mission.ps1 -Run Latest
.EXAMPLE
.\MissionTools\Prepare-Mission.ps1 -Run TQ-001 -Fit .\MissionTools\examples\Venture.eft -Standing 1.4 -GrantSkills -Apply
.DESCRIPTION
Latest uses capture.start, independent of numbering. Use -Eft for inline EFT text.
With no fit the current docked ship travels with the pilot. With a fit the old ship stays put.
Use -Pilot for multiple Solo pilots. Specify -AgentId or -MissionId after checking ambiguous matches.
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Position=0)][ValidatePattern('^(Latest|TQ-\d{1,9})$')][string]$Run='Latest',
    [string]$Pilot,
    [ValidateRange(1,3999999)][long]$AgentId,
    [ValidateRange(1,2147483647)][int]$MissionId,
    [Parameter(ParameterSetName='File')][Alias('FitPath')][ValidateNotNullOrEmpty()][string]$Fit,
    [Parameter(ParameterSetName='Inline',Mandatory)][ValidateNotNullOrEmpty()][string]$Eft,
    [ValidateRange(-10,10)][double]$Standing,
    [switch]$GrantSkills,
    [switch]$Apply
)
$ErrorActionPreference='Stop'
$root=& "$PSScriptRoot/Get-EdenRoot.ps1"
$samples=Join-Path $root 'TestViewer\Samples'
function Read-CaptureFile([string]$Path) {
    Get-Content -LiteralPath $Path -Raw -Encoding utf8 | ConvertFrom-Json -Depth 100
}
function Select-TqSample([string]$Name) {
    if($Name -ne 'Latest'){return 'TQ-{0:D3}' -f [int]$Name.Substring(3)}
    $found=foreach($dir in Get-ChildItem -LiteralPath $samples -Directory -Filter 'TQ-*'){
        if($dir.Name -notmatch '^TQ-\d+$'){continue}
        $capture=Read-CaptureFile "$dir\capture.json"
        if($capture.clientSource -ne 'TQ' -or $capture.run -ne $dir.Name -or [double]$capture.start -le 0){
            throw "Check $dir\capture.json before using Latest."
        }
        [pscustomobject]@{Run=$dir.Name;Start=[double]$capture.start}
    }
    $recent=@($found | Sort-Object Start -Descending | Select-Object -First 2)
    if(!$recent.Count -or ($recent.Count -gt 1 -and $recent[0].Start -eq $recent[1].Start)){
        throw 'No unique latest recording. Specify -Run TQ-NNN.'
    }
    $recent[0].Run
}
$Run=Select-TqSample $Run
$folder=Join-Path $samples $Run
$capture=Read-CaptureFile "$folder\capture.json"
$analysis=Read-CaptureFile "$folder\analysis.json"
if($analysis.state -ne 'ready'){throw "$Run analysis is '$($analysis.state)'. Wait for ready or review the match."}
$brief=Read-CaptureFile "$folder\agent.json"
foreach($record in $capture,$analysis,$brief){
    if($record.run -ne $Run -or $record.clientSource -ne 'TQ'){throw "$Run has inconsistent source or run metadata."}
}
$identity=$analysis.identity
if(!$capture.start -or $capture.end -lt $capture.start -or !$capture.pid -or $capture.pid -ne $brief.clientPid -or
   $brief.error -or !$brief.title -or $brief.sourceProof -ne 'process-path' -or
   ($identity.build -and $identity.build -ne 3662168) -or
   ($brief.category -eq 'regular' -and $identity.title -and $brief.title -ne $identity.title) -or
   ($brief.category -ne 'regular' -and !$brief.usable)){
    throw "$Run is incomplete, inconsistent or incompatible. Check capture.json, analysis.json and agent.json."
}
$start=[DateTimeOffset]::FromUnixTimeSeconds([long][math]::Floor($capture.start)).LocalDateTime
Write-Host "$Run ($($start.ToString('yyyy-MM-dd HH:mm:ss'))) $($brief.title) / $($brief.agent)"
$agentIds=@(@($brief.agentId,$identity.agentId,$AgentId) | Where-Object {$_ -gt 0} | Sort-Object -Unique)
$missionIds=@(@($brief.missionId,$identity.missionId,$MissionId) | Where-Object {$_ -gt 0} | Sort-Object -Unique)
if($agentIds.Count -gt 1 -or $missionIds.Count -gt 1){throw 'Conflicting agent or mission IDs. Check the TQ match.'}
$ids=@($brief.candidateIds | Where-Object {$_ -gt 0} | Sort-Object -Unique)
$other=@($identity.candidateIds | Where-Object {$_ -gt 0} | Sort-Object -Unique)
if($ids.Count -and $other.Count -and (Compare-Object $ids $other)){throw 'Candidate lists differ. Check the TQ match.'}
if(!$ids.Count){$ids=$other}
if(!$ids.Count -and !$brief.missionId -and !$identity.missionId){throw 'No recorded mission ID. Correct the match first.'}
$agentName=[string]$brief.agent
$station=0
if(Test-Path -LiteralPath "$folder\implementation.json"){
    $scene=Read-CaptureFile "$folder\implementation.json"
    if($scene.run -ne $Run -or ($scene.identity.title -and $scene.identity.title -ne $brief.title)){
        throw 'implementation.json belongs to a different recording.'
    }
    $station=[int]$scene.catalog.stationId
    # Some OCR versions read the beginning of Level as LC. Only resolve a unique exact name at the return station.
    if(!$agentIds.Count -and $agentName -match ' LC$'){
        $docks=@($scene.route | Where-Object {$_.kind -eq 'dock' -and $_.stationId} |
            Select-Object -ExpandProperty stationId -Unique)
        if($docks.Count -eq 1){
            $station=[int]$docks[0]
            $agentName=$agentName -replace ' LC$',''
            Write-Warning "OCR suffix removed. Check the offer frame before applying: $agentName at $station."
        }
    }
}
if($Fit){$Eft=Get-Content -LiteralPath $Fit -Raw -Encoding utf8}
if(($Fit -or $PSBoundParameters.ContainsKey('Eft')) -and [string]::IsNullOrWhiteSpace($Eft)){throw 'Empty EFT fit.'}
if($GrantSkills -and !$Eft){throw '-GrantSkills needs an EFT fit.'}
$request=[ordered]@{
    Run=$Run; Pilot=if($Pilot){$Pilot}; AgentId=[long]$agentIds[0]; Agent=$agentName
    Level=[int]$brief.level; StationId=$station; Candidates=[int[]]$ids
    MissionId=[int]$missionIds[0]; Title=$brief.title; Eft=if($Eft){$Eft}
    Stage=[int]$brief.stage; Root=[int]$brief.root
    Standing=if($PSBoundParameters.ContainsKey('Standing')){$Standing}
    GrantSkills=[bool]$GrantSkills; Expected=$null
}
$artifacts="$root\Server\artifacts\prepare-mission"
$dotnet="$root\dotnet\dotnet.exe"
$assembly="$artifacts\app\Eden.Protocol.Tests.dll"
function Invoke-MissionHelper([string]$Mode) {
    $payload=ConvertTo-Json -InputObject $request -Depth 6 -Compress
    $output=$payload | & $dotnet $assembly $Mode 2>&1
    if($LASTEXITCODE){throw ($output -join [Environment]::NewLine)}
    $output | ConvertFrom-Json
}
function Assert-MissionOfflineReady {
    foreach($game in Get-Process -Name exefile -ErrorAction SilentlyContinue){
        if(!$game.Path -or $game.Path -like "$root\Client\*"){throw 'Exit the local Eden client first.'}
    }
    $servers=@(Get-Process -Name Eden.Server -ErrorAction SilentlyContinue)
    if(!$servers.Count){return $false}
    if($servers.Count -ne 1 -or $servers[0].Path -ne "$root\EpochServer\Eden.Server.exe"){throw 'Unexpected Eden process.'}
    $info=Invoke-RestMethod 'http://127.0.0.1:26002/api/v1/server' -TimeoutSec 3
    if($info.serverId -ne 'eden-local' -or $info.clientBuild -ne 3662168 -or $info.worldStatus -ne 'ready'){
        throw 'Unexpected server or build.'
    }
    $active=Get-NetTCPConnection | Where-Object {
        $_.OwningProcess -eq $servers[0].Id -and $_.State -eq 'Established' -and $_.LocalPort -in 5222,26000,26001
    }
    if($active){throw 'Wait for local Eden sessions to disconnect.'}
    return $true
}
$oldHome=$env:DOTNET_CLI_HOME
$oldData=$env:EDEN_DATA_DIR
$lock=$null
Push-Location $root
try {
    $null=New-Item -ItemType Directory -Force -Path $artifacts -WhatIf:$false
    $lock=[IO.File]::Open("$artifacts\prepare.lock",'OpenOrCreate','ReadWrite','None')
    $env:DOTNET_CLI_HOME=$artifacts
    $env:EDEN_DATA_DIR="$root\Data"
    $buildLog=& $dotnet build "$PSScriptRoot\prepare\prepare.csproj" --artifacts-path "$artifacts\build" -o "$artifacts\app" -v:q 2>&1
    $buildLog | Set-Content -LiteralPath "$artifacts\build.log" -Encoding utf8 -WhatIf:$false
    if($LASTEXITCODE){throw "Helper build failed. See $artifacts\build.log"}
    foreach($module in 'Eden.World','Eden.Gameplay','Eden.Data'){
        if((Get-FileHash "$artifacts\app\$module.dll").Hash -ne (Get-FileHash "$root\EpochServer\$module.dll").Hash){
            throw "Build output does not match installed $module.dll."
        }
    }
    $plan=Invoke-MissionHelper plan
    $ticket=$plan.Ticket
    Write-Host "$($plan.Pilot) -> $($plan.Station) / $($plan.Agent) ($($ticket.Agent)) / $($plan.Mission) ($($ticket.Mission))"
    Write-Host "$($plan.Ship) / $($plan.Fit) | standing $($ticket.PreviousStanding) -> $($plan.Standing)"
    if($null -ne $plan.Effective){Write-Host "Effective standing $($plan.Effective)"}
    if($ticket.Existing){Write-Host "Reuse offer $($ticket.Existing)"}else{Write-Host 'New offer, not accepted'}
    if($ticket.SkillChanges){Write-Host "Required skills: $($ticket.SkillChanges)"}
    if(!$Apply -or $WhatIfPreference -or !$plan.Changed){
        if(!$plan.Changed){Write-Host 'Already prepared. No changes.'}
        else {Write-Host 'Preview only. No changes.'}
        return $plan
    }
    if($ticket.SkillChanges -and !$GrantSkills){throw 'Skills required. Use -GrantSkills only if authorized.'}
    if(!(Select-String -LiteralPath "$root\Start-Eden.cmd" -SimpleMatch 'EDEN_SERVER=%~dp0EpochServer\Eden.Server.exe' -Quiet)){
        throw 'Unexpected server path in Start-Eden.cmd.'
    }
    if(!$PSCmdlet.ShouldProcess("$($plan.Pilot) / $Run","Prepare $($plan.Mission) and restart local Eden")){return}
    $request.Expected=$ticket
    if((Read-CaptureFile "$folder\capture.json").start -ne $capture.start){
        throw 'Recording was replaced during preview. Recheck the new recording.'
    }
    $wasRunning=Assert-MissionOfflineReady
    if($wasRunning){
        Write-Host 'Stopping local Eden for mission preparation.'
        & "$PSScriptRoot\Stop-MissionServer.ps1"
    }
    $saved=$null
    try {
        $saved=Invoke-MissionHelper apply
        Write-Host "Committed offer $($saved.Offer) ($($saved.State))."
    } finally {
        if($wasRunning -or $saved){& "$PSScriptRoot\Start-VerifiedEden.ps1" | Out-Host}
    }
    $verified=Invoke-MissionHelper plan
    if($verified.Changed -or $verified.Ticket.Pilot -ne $ticket.Pilot -or $verified.Offer -ne $saved.Offer){
        throw "Offer $($saved.Offer) was committed but post-start verification failed. Inspect before retrying."
    }
    return $saved
} finally {
    if($lock){$lock.Dispose()}
    $env:EDEN_DATA_DIR=$oldData
    $env:DOTNET_CLI_HOME=$oldHome
    Pop-Location
}
