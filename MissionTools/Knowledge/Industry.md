# Mining, industry and production decisions

## Inspect a saved world

Run the following command from the repository root with Python 3.11 or later.
Use consistent SQLite snapshots and the matching catalog. The report opens
the input databases read-only and writes `industry.html` and `industry.json`
to a separate output directory. The HTML report is in Russian.

```powershell
python -B -X utf8 ./MissionTools/industry_report.py --world ./Data/world.sqlite --catalog ./Data/catalog.sqlite --out ./artifacts/industry
```

Add `--baseline <earlier-world.sqlite>` to measure changes since an earlier
checkpoint of the same world. Without a baseline the report uses retained
history. Inventory and active jobs always describe the final snapshot.

- A pilot can mine while a job runs. Compare `operators_mining`, `operators`
  and `mining_now` before drawing conclusions from starting careers.
- New batches account for input materials when jobs start. Output counts
  products on delivery. A job started earlier can deliver during this interval.
- Mining totals rely on retained records. A negative difference can indicate
  that older records expired. Sales can include inventory mined earlier.
- The demand checks estimate which funded bids have a usable station,
  recipe and potentially accessible blueprint. Barriers can overlap.
  Even a local candidate can fail checks for skills, ownership or materials.

## Trace actual decisions

The optional simulation requires a Windows Eden development workspace with
PowerShell, Git, the local .NET SDK in `dotnet`, the MissionTools worktree
helpers and an adjacent `Server` checkout on `tasadar/development` supporting
`--simulate-for`. The build overlay depends on the matching production AI
source. Keep the catalog in `Data/catalog.sqlite` and a frozen pair of
`world.sqlite` and `world.sqlite.mods.sqlite` files in
`Server/artifacts/compare-eden-5h/seed-5000`. These inputs are local.

```powershell
python -B -X utf8 ./MissionTools/simulate_eden.py --minutes 3
```

The runner builds an isolated server with probes, copies the inputs, and
writes results under `Server/artifacts/world-runs`. Use `--no-industry-log`
for a build without probes. To regenerate a report, set `$run` to an
instrumented run directory and use the exact seed that started the run.

```powershell
$seed = './Server/artifacts/compare-eden-5h/seed-5000/world.sqlite'
python -B -X utf8 ./MissionTools/industry_report.py --world "$run/world.sqlite" --catalog "$run/catalog.sqlite" --baseline $seed --decisions "$run/industry-events.jsonl" --out "$run/report"
```

Check `decisions.summary.complete` before interpreting refusal counts.
Each `decision` event records one outcome. The `candidate` and `batch`
events explain intermediate checks. A single decision can include multiple
rejected candidates and still succeed. Use the outcome count to measure how
often production starts and the intermediate checks to investigate why.
