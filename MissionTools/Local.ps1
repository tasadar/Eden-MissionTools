# PowerShell 7. Forward Git switches verbatim, e.g. Local.ps1 git Server status -sb.
$ErrorActionPreference = 'Stop'
$python = (Get-ChildItem "$HOME\.cache\codex-runtimes\*\dependencies\python\python.exe" |
    Select-Object -First 1).FullName
if (!$python) { throw 'Codex Python runtime not found' }
& $python -B -X utf8 "$PSScriptRoot/local_eden.py" @args
if ($LASTEXITCODE) { throw "Local command failed ($LASTEXITCODE)" }
