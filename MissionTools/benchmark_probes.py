"""Generate a benchmark-only MSBuild overlay in the current isolated worktree."""
from pathlib import Path
from xml.etree import ElementTree as ET

# Exact anchors prevent silently dropping a probe after a refactor.
ISSUE = """
        // A fixed roster and a locally issued fit isolate combat load from market availability.
        if (BenchTrace.Fleet is { } fleet)
        {
            if (!fleet.Contains(id)) return default;
            var existing = OwnedPvpShip(world, id, organization);
            if (existing?.Id == pilot.ShipId) return default;
            if (existing is not null && allowedMilitiaFit is not null
                && !allowedMilitiaFit(existing.TypeId, world.FittedItems(id, existing.Id).Select(i => i.TypeId)))
                return default;
            if (existing is null)
            {
                var profile = CapsuleerPatrolFit.Starter(catalog);
                var loadout = profile is null ? null : SnapshotPvpKit(catalog, profile);
                if (loadout is null || loadout.Kit.HullTypeId != 603 || loadout.Kit.Magazines.Length != 2)
                {
                    SaveReview(CapsuleerPvpPurchaseBlock.UnsupportedFit);
                    return default;
                }
                var starterKit = loadout.Kit;
                traceHull = starterKit.HullTypeId;
                if (!PvpRouteAllows(catalog, starterKit.HullTypeId, visitsHighSecurity)
                    || allowedMilitiaFit is not null && !allowedMilitiaFit(starterKit.HullTypeId, starterKit.Slots.Select(s => s.TypeId)))
                {
                    SaveReview(CapsuleerPvpPurchaseBlock.RestrictedRoute);
                    return default;
                }
                foreach (var part in loadout.Parts)
                    CapsuleerCommunityStore.GrantRequirements(world, catalog, id, part.TypeId, []);
                if (!PvpFitQualified(world, catalog, pilot, starterKit, loadout.Parts, out _))
                {
                    SaveReview(CapsuleerPvpPurchaseBlock.Training);
                    return default;
                }
                foreach (var part in loadout.Parts)
                    world.Add(new OwnedItem { Id = world.NextItemId(), OwnerId = id, TypeId = part.TypeId,
                        LocationId = station, FlagId = (int)InventoryFlag.Hangar, Quantity = part.Quantity });
                long issued = BoardKit(world, catalog, pilot, starterKit, now, requireOnlineFit: true);
                foreach (var spare in starterKit.Magazines.GroupBy(m => m.TypeId))
                    world.Add(new OwnedItem { Id = world.NextItemId(), OwnerId = id, TypeId = spare.Key,
                        LocationId = issued, FlagId = (int)InventoryFlag.Cargo, Quantity = 2 * spare.Sum(m => m.Quantity) });
                var history = organization.PvpPacing ?? new();
                organization = organization with {
                    EarnedPvpShipId = issued, PvpWorkShipId = pilot.ShipId, PvpFitGoal = null,
                    PvpFitReviewAt = 0, PvpSupplierReviewAt = 0,
                    PvpPacing = history with { FirstReviewAt = history.FirstReviewAt ?? world.ActiveTicks, PurchaseBlock = null }
                };
                CapsuleerCorporations.SaveOrganization(world, id, organization);
                BenchTrace.Emit("issued", new { now, pilot = id, station, hull = starterKit.HullTypeId, ship = issued });
                return new(Boarded: true);
            }
        }
"""

TEST_EDITS = [
    ("using Eden.World.Capsuleers;", "using Eden.World;\nusing Eden.World.Capsuleers;"),
    ("[InlineData(true)]\n    [InlineData(false)]", """[InlineData(true, 0)]
    [InlineData(false, 0)]
    [InlineData(false, 1)]
    [InlineData(true, 2)]"""),
    ("OnlyWithCompleteStock(bool stocked)", "OnlyWithCompleteStock(bool stocked, int benchmark)"),
    ("foreach (int type in types)", "if (benchmark == 0) foreach (int type in types)"),
    ("var turn = host.GetRequiredService<CapsuleerIndustry>()", """var previousFleet = BenchTrace.Fleet;
        try
        {
        BenchTrace.Fleet = benchmark switch { 1 => [id], 2 => [id + 1], _ => null };
        var turn = host.GetRequiredService<CapsuleerIndustry>()"""),
    ("Assert.Equal(stocked, turn.Boarded);", "Assert.Equal(benchmark == 1 || benchmark == 0 && stocked, turn.Boarded);"),
    ("if (!stocked)", "if (benchmark == 2 || benchmark == 0 && !stocked)"),
    ("Assert.Equal(types.Order(), purchases.Select(trade => trade.TypeId).Order());", """if (benchmark == 1)
        {
            Assert.Empty(purchases);
            Assert.Null(organization.PvpPacing?.FirstPurchaseAt);
            var merlin = world.Ships.Find(pilot.ActiveShipId)!;
            Assert.Equal(frigate, merlin.TypeId);
            var items = world.Filter<OwnedItem>(i => i.OwnerId == id && i.TypeId == ammo).ToArray();
            var guns = world.FittedItems(id, pilot.ActiveShipId).Where(i => i.TypeId == gun).ToArray();
            Assert.All(guns, module => Assert.Contains(items, i => i.LocationId == module.Id && i.Quantity > 0));
            Assert.Contains(items, i => i.LocationId == merlin.Id && i.Quantity > 0);
            var ready = host.GetRequiredService<SqliteWorld>().FindPilot(world, CapsuleerCommunityStore.MinerAccountId, id)!;
            var again = host.GetRequiredService<CapsuleerIndustry>()
                .TryBuyEarnedPvpShip(world, catalog, fixture.Database.Traffic, ready, fixture.Clock.Now);
            Assert.False(again.Boarded);
            Assert.Equal(merlin.Id, pilot.ActiveShipId);
            CapsuleerIndustry.RecordEarnedPvpSortie(world, id, merlin.Id);
            Assert.NotNull(CapsuleerCorporations.Organization(world, id).PvpPacing?.FirstSortieAt);
        }
        else Assert.Equal(types.Order(), purchases.Select(trade => trade.TypeId).Order());"""),
    ("world.Commit();", "world.Commit();\n        }\n        finally { BenchTrace.Fleet = previousFleet; }"),
]

HOOKS = {
    "Runtime/LiveWorld.cs": [
        ("internal bool MeasureCheckpoints { get; set; }", "internal bool MeasureCheckpoints { get; set; } = BenchTrace.Enabled;"),
        ('string timing = string.Create(\n                CultureInfo.InvariantCulture,\n                $"World checkpoint',
         'BenchTrace.Checkpoint(completed);\n            string timing = string.Create(\n                CultureInfo.InvariantCulture,\n                $"World checkpoint')],
    "Characters/PilotInteractionHistoryStore.Resident.cs": [
        ("Damage(world, victim.ActiveShipId, attacker, damage);", """Damage(world, victim.ActiveShipId, attacker, damage);
        if (BenchTrace.Enabled && damage > 0 && attacker.CharacterId is long attackerId)
            BenchTrace.Hit(now, system, attackerId, attacker.EntityId, attacker.ShipTypeId, victim.Id,
                victim.ActiveShipId, world.Ships.Find(victim.ActiveShipId)?.TypeId, damage, "transaction");""")],
    "Runtime/Combat/LivePilotWeapons.cs": [
        ("_ships[victim.PilotId] = other with { Health = plan.Target.Health, Contributions = plan.Target.Contributions };",
         """_ships[victim.PilotId] = other with { Health = plan.Target.Health, Contributions = plan.Target.Contributions };
        BenchTrace.Hit(now, ship.SystemId, pilot, ship.ShipId, ship.TypeId, victim.PilotId,
            other.ShipId, other.TypeId, plan.Volley.Shot.Applied, "weapon");""")],
    "Runtime/Combat/LiveDrones.cs": [
        ("var hit = shot.Hit;\n            damageEvents.Publish(", """var hit = shot.Hit;
            var targetTrace = pilotTargets[shot.Victim.PilotId];
            BenchTrace.Hit(now, ship.SystemId, pilotId, ship.ShipId, ship.TypeId, targetTrace.PilotId,
                targetTrace.ShipId, targetTrace.TypeId, hit.Applied, "drone");
            damageEvents.Publish(""")],
    "Capsuleers/CapsuleerIndustry.EarnedPvp.cs": [
        ("if (\n            !world.Settings.Economy.StandardMarket && !RegionalMarketStore.Enabled(world)",
         "if (BenchTrace.Fleet is not null) return null;\n        if (\n            !world.Settings.Economy.StandardMarket && !RegionalMarketStore.Enabled(world)"),
        ("var organization = original;\n        if (!StationCapabilities.Has",
         "var organization = original;\n" + ISSUE + "\n        if (!StationCapabilities.Has"),
        ("var original = CapsuleerCorporations.Organization(world, id);", """int? traceHull = null;
        long? traceBudget = null;
        long? traceBought = null;
        var original = CapsuleerCorporations.Organization(world, id);"""),
        ("var kit = goal.Kit();", "var kit = goal.Kit();\n        traceHull = kit.HullTypeId;"),
        ("bool permitted = PvpRouteAllows(catalog, kit.HullTypeId, visitsHighSecurity);",
         "traceBudget = budget;\n        bool permitted = PvpRouteAllows(catalog, kit.HullTypeId, visitsHighSecurity);"),
        ("kit = starter;", "kit = starter;\n                traceHull = kit.HullTypeId;"),
        ("SaveReview(null);\n        return new(Boarded: true, MarketChanged: true);",
         "traceBought = ship;\n        SaveReview(null);\n        return new(Boarded: true, MarketChanged: true);"),
        ("if (block.HasValue || organization.PvpPacing is not null)", """BenchTrace.Emit("review", new { now, pilot = id, station, hull = traceHull, budget = traceBudget,
                ship = traceBought, result = block?.ToString() ?? (traceBought.HasValue ? "Purchased" : "NoBlock") });
            if (block.HasValue || organization.PvpPacing is not null)""")],
    "Capsuleers/CapsuleerIndustry.PvpPacing.cs": [
        ("bool first = pacing.FirstPurchaseAt.HasValue && !pacing.FirstSortieAt.HasValue;", """BenchTrace.Emit("pvp_sortie", new { pilot, ship, ticks = world.ActiveTicks });
        bool first = (pacing.FirstPurchaseAt.HasValue || BenchTrace.Fleet?.Contains(pilot) == true)
            && !pacing.FirstSortieAt.HasValue;""")],
    "Capsuleers/CapsuleerIndustry.SnapshotPvpFits.cs": [
        ("return new(null, CapsuleerPvpPurchaseBlock.MissingStock);", """BenchTrace.Emit("shortage", new { pilot, station, item = part.TypeId, requested = part.Quantity,
                    quoted = quote?.Quantity ?? 0, budget });
                return new(null, CapsuleerPvpPurchaseBlock.MissingStock);""")],
    "Capsuleers/CapsuleerHauler.Ratting.cs": [
        ("var launch = StationUndocking.Launch(Pilot.ShipId, Pilot.Home, Pilot.Flight);",
         """BenchTrace.Emit("launch", new { now = Now, pilot = pilotId, ship = Pilot.ShipId, hull = Pilot.ShipTypeId,
            system = Pilot.SystemId, activity = Work.Ratting?.Patrol?.Kind.ToString() ??
                (Work.Ratting != null ? "Pve" : Work.MilitiaPatrol != null ? "Militia" :
                Work.Gang != null ? "Gang" : Work.Journey?.Kind.ToString() ?? "Other") });
        var launch = StationUndocking.Launch(Pilot.ShipId, Pilot.Home, Pilot.Flight);""")],
    "Capsuleers/CapsuleerHauler.cs": [
        ("_navigation.Dock();", """_navigation.Dock();
            BenchTrace.Emit("dock", new { now = Now, pilot = pilotId, ship = Pilot.ShipId, system = Pilot.SystemId });""")],
}

TRACE = """
namespace Eden.World;

internal static class BenchTrace
{
    private static readonly string? Path = Environment.GetEnvironmentVariable("EDEN_BENCH_EVENTS");
    internal static readonly bool Enabled = !string.IsNullOrEmpty(Path);
    internal static HashSet<long>? Fleet { get; set; } =
        Enabled && Environment.GetEnvironmentVariable("EDEN_BENCH_ROSTER") is { Length: > 0 } roster
            ? System.IO.File.ReadLines(roster).Select(long.Parse).ToHashSet() : null;
    private static readonly object Gate = new();
    private static System.IO.StreamWriter? output;
    private static long dropped;

    internal static void Emit(string kind, object data)
    {
        if (!Enabled) return;
        lock (Gate)
        {
            try
            {
                output ??= new System.IO.StreamWriter(new System.IO.FileStream(Path!, System.IO.FileMode.Append,
                    System.IO.FileAccess.Write, System.IO.FileShare.ReadWrite | System.IO.FileShare.Delete)) { AutoFlush = true };
                output.WriteLine(System.Text.Json.JsonSerializer.Serialize(new { utc = DateTimeOffset.UtcNow, kind, data, dropped }));
            }
            catch (Exception)
            {
                if (++dropped == 1) System.Console.Error.WriteLine("[ERROR] Benchmark event write failed");
            }
        }
    }

    internal static void Hit(long now, int system, long source, long sourceShip, int? sourceHull,
        long victim, long ship, int? hull, double damage, string path)
    {
        if (Enabled && damage > 0 && source != victim)
            Emit("hit", new { now, system, source, sourceShip, sourceHull, victim, ship, hull, damage, path });
    }

    internal static void Checkpoint(Runtime.WorldCheckpoint c)
    {
        if (!Enabled) return;
        Emit("checkpoint", new {
            generation = c.Generation, completed = c.CompletedAt, bytes = c.Bytes, wait_ms = c.Wait.TotalMilliseconds,
            capture_ms = c.Capture.TotalMilliseconds, copy_ms = c.Copy.TotalMilliseconds,
            project_ms = c.Projection.TotalMilliseconds, write_ms = c.Write.TotalMilliseconds,
            capture_alloc = c.CaptureAllocatedBytes, copy_alloc = c.CopyAllocatedBytes,
            project_alloc = c.ProjectionAllocatedBytes, write_alloc = c.WriteAllocatedBytes,
            tables = c.ProjectionTables?.Select(t => new { table = t.Table, rows = t.Rows,
                commands = t.Commands, allocated = t.AllocatedBytes, ms = t.Elapsed.TotalMilliseconds })
        });
    }
}
"""


def generate(root):
    if not (root / ".git").is_file():
        raise ValueError("Run from an isolated linked worktree")
    output = root / "artifacts/telemetry"
    output.mkdir(parents=True, exist_ok=True)
    project = ET.Element("Project")
    for name in ("Eden.World", "Eden.Server", "Eden.Protocol.Tests"):
        group = ET.SubElement(project, "ItemGroup", Condition=f"'$(MSBuildProjectName)' == '{name}'")
        edits = HOOKS if name == "Eden.World" else {
            "Administration/ServerPerformanceMonitor.cs": [
                ("GC.GetTotalAllocatedBytes(precise: false)", "GC.GetTotalAllocatedBytes(precise: true)")]}
        if name == "Eden.Protocol.Tests":
            edits = {"Capsuleers/CapsuleerAmmunitionSupplyTests.LocalPvp.cs": TEST_EDITS}
        if name == "Eden.World":
            trace = output / "BenchTrace.cs"
            if not trace.exists() or trace.read_text(encoding="utf-8") != TRACE:
                trace.write_text(TRACE, encoding="utf-8")
            ET.SubElement(group, "Compile", Include=str(trace))
        # Preserve partial-class field initialization order across the original compile items.
        original = ET.SubElement(group, "_BenchSource", Include="@(Compile)")
        ET.SubElement(original, "BenchPath").text = "%(Identity)"
        for file, changes in edits.items():
            source = root / ("tests" if name.endswith(".Tests") else "src") / name / file
            code = source.read_text(encoding="utf-8-sig")
            for before, after in changes:
                if code.count(before) != 1:
                    raise ValueError(f"{file}: expected one occurrence of {before[:60]!r}, got {code.count(before)}")
                code = code.replace(before, after)
            target = output / source.name
            if not target.exists() or target.read_text(encoding="utf-8") != code:
                target.write_text(code, encoding="utf-8")
            changed = ET.SubElement(group, "_BenchSource", Update=file)
            ET.SubElement(changed, "BenchPath").text = str(target)
        ET.SubElement(group, "Compile", Remove="@(Compile)")
        ET.SubElement(group, "Compile", Include="@(_BenchSource->'%(BenchPath)')")
    targets = output / "EdenTelemetry.targets"
    content = ET.tostring(project, encoding="utf-8")
    if not targets.exists() or targets.read_bytes() != content:
        targets.write_bytes(content)


if __name__ == "__main__":
    generate(Path.cwd())
