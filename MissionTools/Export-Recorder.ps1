# Export committed public files only. Do not copy the recorder working directory.
$ErrorActionPreference = 'Stop'
$root = & "$PSScriptRoot/Get-EdenRoot.ps1"
$repo = Join-Path $root 'TestViewer'
$target = Join-Path $root 'Publish'
$gitArgs = @('-c', "safe.directory=$($repo.Replace('\','/'))", '-C', $repo)
$sha = git @gitArgs rev-parse HEAD
if ($LASTEXITCODE) {throw 'test-viewer repository not found.'}
if (git @gitArgs status --porcelain --untracked-files=no) {throw 'Commit changes before export.'}
$paths = git @gitArgs ls-tree -r --name-only $sha
$rules = git @gitArgs show "${sha}:.gitignore"
$allowed = @($rules | Where-Object { $_.StartsWith('!/') } | ForEach-Object { $_.Substring(2) })
if ($LASTEXITCODE -or !$paths -or !$allowed) { throw 'Cannot read release manifest.' }
foreach ($path in $paths) {
    # Only the two documented panel screenshots may live below the project root.
    if ($path -cin $allowed -and $path -cin @('docs/offer.png','docs/flight.png')) {continue}
    if ($path -cnotin $allowed -or $path -match '[/\\]|^INDEX\.md$|^brief\.py$|^local_reports\.py$|\.local\.|\.(log|trx|sqlite|zip)$') {
        throw "Unexpected file in release: $path"
    }
}
[void][IO.Directory]::CreateDirectory($target)
$output = Join-Path $target 'test-viewer.zip'
git @gitArgs archive --format=zip --prefix=test-viewer/ -o $output $sha
if ($LASTEXITCODE) { throw 'Export failed.' }
[pscustomobject]@{Commit=$sha;Files=$paths.Count;Archive=$output}
