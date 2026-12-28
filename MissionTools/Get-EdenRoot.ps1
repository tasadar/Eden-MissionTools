# Support both the project directory and the original MissionTools junction.
$ErrorActionPreference = 'Stop'
$parent = Split-Path -Parent $PSScriptRoot
foreach ($directory in $parent, (Split-Path -Parent $parent)) {
    if (Test-Path -LiteralPath "$directory/Start-Eden.cmd" -PathType Leaf) {
        return $directory
    }
}
throw 'Cannot find Start-Eden.cmd above MissionTools.'
