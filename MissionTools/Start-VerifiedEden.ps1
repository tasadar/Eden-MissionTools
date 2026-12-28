[CmdletBinding()]
param()
$ErrorActionPreference='Stop'
$eden=& "$PSScriptRoot/Get-EdenRoot.ps1"
if(Get-Process Eden.Server -ErrorAction SilentlyContinue){throw 'Eden.Server is already running'}
Start-Process -FilePath "$eden\Start-Eden.cmd" -WorkingDirectory $eden -WindowStyle Hidden
$serverInfo=$null
for($i=0;$i -lt 120;$i++){
    Start-Sleep -Seconds 2
    try { $serverInfo=Invoke-RestMethod 'http://127.0.0.1:26002/api/v1/server' -TimeoutSec 3 } catch {continue}
    if($serverInfo.worldStatus -eq 'ready'){break}
}
if($serverInfo.worldStatus -ne 'ready' -or $serverInfo.serverId -ne 'eden-local' -or $serverInfo.clientBuild -ne 3662168){throw 'Unexpected API status'}
$server=Get-Process Eden.Server
$protocol=$server.Modules | Where-Object FileName -eq "$eden\EpochServer\Eden.Protocol.dll"
if(!$protocol -or $server.Path -ne "$eden\EpochServer\Eden.Server.exe"){throw 'Unexpected process or module'}
"ready $($serverInfo.clientBuild) PID $($server.Id) Protocol $($protocol.FileVersionInfo.ProductVersion)"
