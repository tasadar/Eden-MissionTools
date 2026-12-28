using Eden.Data.World.Combat;
using Eden.Data.World.Combat.Npcs;
using Eden.Data.World.Loot;
using Eden.Gameplay.Agents;
using Eden.Protocol.Combat;
using Eden.Protocol.Exploration;
using Eden.Protocol.Flight;
using Eden.World.Agents;
using Eden.World.Runtime;

namespace Eden.Protocol.Tests.Agents;

public sealed partial class CareerAuditTests
{
    [Theory]
    [InlineData(15106)]
    [InlineData(15107)]
    [InlineData(15108)]
    [InlineData(15109)]
    [InlineData(15107, false)]
    [InlineData(15107, true, true)]
    public void AngelOfMercyBlastDestroysOnlySurvivingGuards(int missionId, bool boardGift = true, bool killFirst = false)
    {
        using MissionFixture f = new(live: true, configure: Configure, combatScene: true);
        var stage = new Stage(f, CareerMissionCatalog.Find(missionId)!, output);
        var offer = stage.Prepare(boardGift);
        var sites = f.Missions.Sites(offer.SystemId).Where(s => s.Id == offer.Id).ToArray();
        var room = Assert.Single(sites, s => s.CareerVisit != null);
        var gate = Assert.Single(sites.SelectMany(s => s.Gates));
        f.Relocate(offer.SystemId, gate.Position);
        f.Missions.Arrive(offer.SystemId, gate.Position);
        // Isolate the visit's hull check even though the gate normally excludes other ships.
        if (boardGift)
        {
            f.Missions.ActivateGate(Pilot, gate.Id, gate.Destination);
        }
        f.Relocate(offer.SystemId, room.Position);
        f.Missions.Arrive(offer.SystemId, room.Position);
        var live = LiveWorld.Find(f.Db.Path)!;
        long[] guards = live.Economy.Inspect(world =>
            world.Filter<WorldNpc>(n => n.EncounterId == MissionRules.FirstSiteId + offer.Id).Select(n => n.Id).ToArray()
        );
        Assert.Equal(3, guards.Length);
        f.Relocate(offer.SystemId, room.CareerVisit!.Position);
        var ctx = f.Context;
        var flight = ctx.Flight;
        flight.RefreshAnomalies(room.Objects);
        flight.RefreshNpcs();
        Assert.All(guards, id => Assert.Contains(flight.VisibleNpcs, n => n.Id == id));
        long? priorLoss = null;
        if (killFirst)
        {
            f.Kill(guards[0]);
            flight.RefreshNpcs();
            priorLoss = live.Economy.Inspect(world => world.Set<WorldNpc>().Find(guards[0])!.DestroyedAt);
            Assert.NotNull(priorLoss);
            f.Clock.AdvanceWallTime(TimeSpan.FromSeconds(1));
        }
        var remaining = guards.Skip(killFirst ? 1 : 0).ToArray();
        var monitor = f.Handler<PilotDamageMonitor>();
        monitor.Enter(ctx);
        flight.Updates.Clear();
        for (int tick = 0; tick < 2; tick++)
        {
            f.Handler<CombatAnomalyHandler>().Advance(ctx);
            flight.RefreshNpcs();
            monitor.Advance(ctx);
        }
        Assert.Equal(boardGift, f.Missions.Current(Pilot, offer.Agent.Id)!.ObjectiveComplete);
        var removals = flight.Updates.Select(u => u.Command).OfType<DestinyCommand.RemoveBall>().Where(r => guards.Contains(r.Id)).ToList();
        Assert.Equal(boardGift ? remaining.Length : 0, removals.Count);
        foreach (long id in remaining)
        {
            Assert.Equal(!boardGift, flight.VisibleNpcs.Any(n => n.Id == id));
            if (boardGift)
            {
                Assert.True(Assert.Single(removals, r => r.Id == id).Explode);
            }
            Assert.Equal(boardGift, live.Economy.Inspect(world => world.Set<WorldNpc>().Find(id)!.DestroyedAt.HasValue));
            Assert.False(live.Economy.Inspect(world => world.Filter<NpcBounty>(b => b.NpcId == id).Any()));
            Assert.False(live.Economy.Inspect(world => world.Filter<WorldWreck>(w => w.NpcId == id).Any()));
        }
        if (killFirst)
        {
            Assert.Equal(priorLoss, live.Economy.Inspect(world => world.Set<WorldNpc>().Find(guards[0])!.DestroyedAt));
        }
    }
}
