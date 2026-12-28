# PowerShell 7. As in Mission.ps1, use the bundled Python without installing packages.
$ErrorActionPreference = 'Stop'
$python = (Get-ChildItem "$HOME\.cache\codex-runtimes\*\dependencies\python\python.exe" |
    Select-Object -First 1).FullName
if (!$python) { throw 'Codex Python runtime not found' }
$cli = @('-B', '-X', 'utf8', "$PSScriptRoot/peek.py") + $args
if ($MyInvocation.ExpectingInput) {
    $input | & $python @cli
} else {
    & $python @cli
}
if ($LASTEXITCODE) { throw "Peek failed ($LASTEXITCODE)" }
