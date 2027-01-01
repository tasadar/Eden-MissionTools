# Eden MissionTools

PowerShell, Python and .NET tools for developing and testing missions on a local [Eden Server](https://github.com/Deep-Space-Simulations/Eden-Server). Compare Tranquility recordings with virtual pilot runs, inspect objective tracking and test a change in a dedicated Git worktree.

[Русское руководство и справочник команд](README.ru.md) · [Workflow](MissionTools/Workflow.md) · [Code map](MissionTools/Knowledge/Map.md)

## Try a read-only command

With Python 3.11 or later, run this from the repository root. It lists the source files associated with mission objectives and requires no game data.

```powershell
python -B -X utf8 ./MissionTools/peek.py json ./MissionTools/Knowledge/map.json routes objectives
python -B -X utf8 -m unittest discover -s ./MissionTools -p test_peek.py
```

Install ripgrep (`rg`) for text searches and the search tests. The code map describes a specific server revision. Check the current sources before relying on it.

## Tool guide

| Tool | Purpose |
|---|---|
| [Peek](MissionTools/Peek.ps1) | Search source files, page through logs, inspect JSON and query SQLite in read-only mode. |
| [Mission](MissionTools/Mission.ps1) | Build recording summaries, compare results, track a task, run a targeted test and inspect TRX reports. |
| [Industry](MissionTools/Knowledge/Industry.md) | Compare mining, demand and production across snapshots and trace decisions in an isolated simulation. |
| [Audit](MissionTools/Audit/) | Compare career mission events, dialogue, room transitions and tracker steps with virtual pilot traces. |
| [Prepare-Mission](MissionTools/Prepare-Mission.ps1) | Preview a pilot, ship, agent and mission offer. [Venture.eft](MissionTools/examples/Venture.eft) is an example ship fit. |
| [Test-MissionOffer](MissionTools/Test-MissionOffer.ps1) | Check the request and acceptance flow against a separate save snapshot. |
| [Worktree](MissionTools/Worktree.ps1) and [Contribution](MissionTools/Contribution.ps1) | Manage server checkouts and an ordered contribution queue for the configured fork. |
| [Stop-MissionServer](MissionTools/Stop-MissionServer.ps1) and [Start-VerifiedEden](MissionTools/Start-VerifiedEden.ps1) | Shut down the local server gracefully or verify startup, client build and loaded module. |
| [Export-Recorder](MissionTools/Export-Recorder.ps1) | Export the allowed public files from a separate recorder repository. |

## Local layout

The full workflow targets Windows, PowerShell 7.3+, Git, a local .NET 10 SDK and client build 3662168. Several PowerShell wrappers look for Python in the Codex runtime cache. The scripts expect an existing development installation with this layout.

```text
<EdenRoot>/
  Eden-MissionTools/MissionTools/    # source in this repository
  MissionTools/                      # junction to the source directory
  Start-Eden.cmd
  Merge-EdenTask.ps1
  Server/                            # separate Git checkout
  TestViewer/                        # recorder and local report modules
  EpochServer/                       # installed binaries and content
  Data/                              # local catalog and saves
  dotnet/                            # local SDK
```

Clone into the installation root. Create the compatibility junction only if the destination is free. If you already have a MissionTools directory, review its contents before changing the layout.

```powershell
$EdenRoot = (Get-Location).Path
git clone https://github.com/tasadar/Eden-MissionTools.git
$source = Join-Path $EdenRoot 'Eden-MissionTools/MissionTools'
$link = Join-Path $EdenRoot 'MissionTools'
if ((Test-Path -LiteralPath $source) -and !(Test-Path -LiteralPath $link)) {
    New-Item -ItemType Junction -Path $link -Target $source
}
```

The repository contains the tools. Supply the surrounding installation, local recorder modules, task integration script and queue state separately. The contribution tools target `tasadar/development` and the `tasadar/Eden-Server` fork. Review those settings before using a different fork. Some integration tests require historical recordings and TRX archives that are excluded from this repository.

**Use a test world.** Running `Prepare-Mission.ps1` without `-Apply` previews a plan. Applying the plan can change the save and restart the server. Deployment commands can stop the server and replace binaries. Review the [workflow](MissionTools/Workflow.md) and [runtime checks](MissionTools/Knowledge/Runtime.md) before using them.
