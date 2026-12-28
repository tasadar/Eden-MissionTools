using System.Text.Json;
using Eden.Gameplay.Agents;
using Eden.Gameplay.Combat;
using Eden.Gameplay.Flight;
using Eden.Protocol.Combat;
using Eden.Protocol.Exploration;
using Eden.Protocol.Flight;
using Eden.Protocol.Serialization;
using Eden.World.Agents;

namespace Eden.Protocol.Tests.Agents;

public sealed partial class CareerAuditTests
{
    // Opt in to the production population seeder. It can retire a mission actor before the pilot acts.
    private static bool ObservePopulation => Environment.GetEnvironmentVariable("EDEN_CAREER_NPC_SCENE") == "1";

    // Representative paths for quick validation before collecting the entire TRX.
    [Theory]
    [InlineData(3121)]
    [InlineData(3129)]
    [InlineData(3146)]
    [InlineData(13848)]
    [InlineData(14993)]
    [InlineData(15107)]
    [InlineData(15123)]
    public void VirtualPilotRecordsSceneEvents(int missionId) => RunStage(missionId);

    [Theory]
    [InlineData(15106, true)]
    [InlineData(15107, true)]
    [InlineData(15108, true)]
    [InlineData(15109, true)]
    [InlineData(15107, false)]
    public void AngelOfMercyDestroysStructureBeforeFrigate(int missionId, bool boardGift)
    {
        using MissionFixture f = new(live: true, configure: Configure);
        var stage = new Stage(f, CareerMissionCatalog.Find(missionId)!, output);
        var offer = stage.Prepare(boardGift);
        var site = Assert.Single(f.Missions.Sites(offer.SystemId), s => s.Id == offer.Id && s.CareerVisit != null);
        long target = site.CareerVisit!.ObjectId;
        long ship = f.Context.Pilot.ShipId;
        if (boardGift)
        {
            stage.Explore();
        }
        else
        {
            // The entrance gate normally rejects the wrong hull. Exercise the visit rejection itself.
            stage.Visit(site, site.CareerVisit);
        }
        // Another tick at the same position must not repeat either effect.
        f.Handler<CombatAnomalyHandler>().Advance(f.Context);
        f.Handler<PilotDamageMonitor>().Advance(f.Context);
        var commands = f.Context.Flight.Updates.Select(u => u.Command).ToList();
        var effects = commands.OfType<DestinyCommand.TerminalPlayDestructionEffect>().Where(e => e.Id == target);
        var removals = commands.OfType<DestinyCommand.RemoveBall>().Where(r => r.Id == target || r.Id == ship);
        var hits = f.Context.NotificationsBeforeFlight.OfType<DamageMessageNotification>();
        Assert.Equal(boardGift, f.Missions.Current(Pilot, offer.Agent.Id)!.ObjectiveComplete);
        if (!boardGift)
        {
            Assert.Empty(effects);
            Assert.Empty(removals);
            Assert.Empty(hits);
            Assert.Equal(ship, f.Context.Pilot.ShipId);
            return;
        }

        Assert.Equal(target, Assert.Single(hits).Message.ToBlue()["source"]);
        var effect = Assert.Single(effects);
        var building = Assert.Single(removals, r => r.Id == target);
        var hull = Assert.Single(removals, r => r.Id == ship);
        Assert.False(building.Explode);
        Assert.True(hull.Explode);
        Assert.Equal(commands.IndexOf(effect) + 1, commands.IndexOf(building));
        long pod = f.Context.Pilot.ShipId;
        Assert.NotEqual(ship, pod);
        var capsule = Assert.Single(
            commands.OfType<DestinyCommand.AddBalls>(),
            a => a.Addition.Slims.OfType<ShipSlimItem>().Any(s => s.Ship.Pilot.ShipId == pod)
        );
        Assert.True(commands.IndexOf(building) < commands.IndexOf(capsule));
        Assert.True(commands.IndexOf(capsule) < commands.IndexOf(hull));
    }

    private sealed partial class Stage
    {
        private void Record(object data) => log.WriteLine("Audit " + JsonSerializer.Serialize(data));

        private void Dialogue(int start, string phase)
        {
            foreach (var note in f.Context.Notifications.Skip(start))
            {
                if (note.Name == "OnIncomingAgentMessage")
                {
                    var args = BlueRead.Tuple(BlueMarshal.Decode(BlueMarshal.Encode(note.Arguments)), 2);
                    var message = BlueRead.Tuple(args[1], 2);
                    Assert.Null(message[1]);
                    Record(
                        new
                        {
                            kind = "guide",
                            phase,
                            agent = args[0],
                            text = message[0],
                        }
                    );
                }
                if (note.Name == "OnIncomingTransmission")
                {
                    var args = BlueRead.Tuple(BlueMarshal.Decode(BlueMarshal.Encode(note.Arguments)), 1);
                    var fields = BlueRead.Fields(Assert.IsType<BlueInstance>(args[0]).State);
                    Record(
                        new
                        {
                            kind = "transmission",
                            phase,
                            text = fields["text"],
                        }
                    );
                }
                if (note.Name == "OnDungeonTriggerAudio")
                {
                    var args = BlueRead.Tuple(BlueMarshal.Decode(BlueMarshal.Encode(note.Arguments)), 2);
                    Record(
                        new
                        {
                            kind = "sound",
                            phase,
                            dungeon = args[0],
                            sound = BlueRead.Text(args[1]),
                        }
                    );
                }
            }
        }

        private void Removal(long id, int start, string phase)
        {
            var commands = f.Context.Flight.Updates.Skip(start).Select(u => u.Command).ToArray();
            var removed = commands.OfType<DestinyCommand.RemoveBall>().Where(r => r.Id == id).ToArray();
            Record(
                new
                {
                    kind = "removal",
                    phase,
                    id,
                    count = removed.Length,
                    explode = removed.Any(r => r.Explode),
                    terminal = commands.OfType<DestinyCommand.TerminalPlayDestructionEffect>().Any(t => t.Id == id),
                }
            );
        }

        private void ObservePopulationRefresh()
        {
            var before = Actors().Select(n => (n.Id, n.TypeId)).ToArray();
            f.Context.Flight.RefreshNpcs();
            foreach (var actor in before.ExceptBy(Actors().Select(n => n.Id), n => n.Id))
            {
                Record(
                    new
                    {
                        kind = "departed",
                        id = actor.Id,
                        type = actor.TypeId,
                    }
                );
            }
        }

        private void KillAndObserve(long id)
        {
            var flight = f.Context.Flight;
            bool visible = flight.VisibleNpcs.Any(n => n.Id == id);
            int start = flight.Updates.Count;
            f.Kill(id);
            flight.RefreshNpcs();
            if (visible)
            {
                Removal(id, start, "kill");
            }
            else
            {
                Record(new { kind = "offgrid", id });
            }
        }

        internal void Visit(MissionSite site, MissionVisitPoint visit)
        {
            var ctx = f.Context;
            var monitor = f.Handler<PilotDamageMonitor>();
            var scene = f.Handler<CombatAnomalyHandler>();
            monitor.Enter(ctx);
            var signal = Assert.IsType<PilotDamageSignal>(Service<IPilotDamageEvents>());
            List<PilotDamage> hits = [];
            signal.Applied += hits.Add;
            try
            {
                if (definition.CareerHazard is { } zone && site.CareerHazard is { } hazard)
                {
                    var point = hazard.Position + new SpacePosition(0, 0, hazard.Range * 0.75);
                    if (visit.Contains(point, ctx.Pilot.Flight.ShipRadius))
                    {
                        point = hazard.Position + new SpacePosition(0, 0, -hazard.Range * 0.75);
                    }
                    Assert.False(visit.Contains(point, ctx.Pilot.Flight.ShipRadius));
                    f.Relocate(offer.SystemId, point);
                    Tick("hazard", 0, hazard.ObjectId);
                    Tick("cooldown", 1, hazard.ObjectId);
                    Tick("repeat", zone.IntervalSeconds * 1000 - 1, hazard.ObjectId);
                }
                f.Relocate(offer.SystemId, visit.Position);
                // Relocate resets the grid. Restore pre-visit objects before the real scene tick.
                ctx.Flight.RefreshAnomalies(site.Objects);
                int start = ctx.Flight.Updates.Count;
                long ship = Ship;
                Tick("visit", 0, visit.ObjectId);
                if (definition.CareerSacrifice)
                {
                    Removal(ship, start, "ship");
                }
                Removal(visit.ObjectId, start, "visit");
                log.WriteLine("Visit");
                if (!definition.CareerSacrifice)
                {
                    Tick("same-time", 0, visit.ObjectId);
                    if (site.DungeonId == MissionRules.SmugglerGateDungeon)
                    {
                        Tick("alarm-before", 499, visit.ObjectId);
                        Tick("alarm", 1, visit.ObjectId);
                        Tick("pulse-before", 9499, visit.ObjectId);
                        Tick("pulse", 1, visit.ObjectId);
                        f.Relocate(offer.SystemId, site.Position);
                        Tick("away", 10000, visit.ObjectId);
                    }
                }
            }
            finally
            {
                signal.Applied -= hits.Add;
            }

            void Tick(string phase, int milliseconds, long source)
            {
                f.Clock.AdvanceWallTime(TimeSpan.FromMilliseconds(milliseconds));
                hits.Clear();
                int notes = ctx.Notifications.Count;
                int before = ctx.NotificationsBeforeFlight.Count;
                scene.Advance(ctx);
                monitor.Advance(ctx);
                Record(
                    new
                    {
                        kind = "tick",
                        phase,
                        milliseconds,
                        source,
                    }
                );
                Dialogue(notes, phase);
                foreach (var hit in hits)
                {
                    var hp = hit.Health.Remaining;
                    Record(
                        new
                        {
                            kind = "hit",
                            phase,
                            source = hit.AttackerShipId,
                            applied = hit.Applied,
                            thermal = hit.Damage.Thermal,
                            em = hit.Damage.Em,
                            remaining = hp.Shield + hp.Armor + hp.Structure,
                            lost = hit.Capsule != null,
                        }
                    );
                }
                foreach (var note in ctx.NotificationsBeforeFlight.Skip(before).OfType<DamageMessageNotification>())
                {
                    var args = BlueRead.Tuple(BlueMarshal.Decode(BlueMarshal.Encode(note.Arguments)), 1);
                    var fields = BlueRead.Fields(args[0]);
                    var owner = BlueRead.Tuple(fields["owner"], 2);
                    Record(
                        new
                        {
                            kind = "combat",
                            phase,
                            source = fields["source"],
                            damage = fields["damage"],
                            attack = BlueRead.Text(fields["attackType"]),
                            ownerKind = owner[0],
                            ownerId = owner[1],
                        }
                    );
                }
            }
        }
    }
}
