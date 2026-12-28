# Build local copies of test helpers with four methods visible to the pilot.
# Never modify the source tree or the regular test project.
param([string]$Tree, [string]$Output)
$ErrorActionPreference = 'Stop'
$helpers = (New-Item -ItemType Directory -Path "$Output/helpers").FullName
foreach ($name in 'CareerExplorerTests','CareerIndustryTests') {
    $source = Get-Content -LiteralPath "$Tree/tests/Eden.Protocol.Tests/Agents/$name.cs" -Raw
    $methods = if ($name -eq 'CareerExplorerTests') { 'Resolve|Move|Dock' } else { 'Mine' }
    $source = $source -creplace "private static (?=\w+ ($methods)\(MissionFixture )", 'internal static '
    Set-Content -LiteralPath "$helpers/$name.cs" -Value $source -NoNewline -Encoding utf8
}
$helpers
