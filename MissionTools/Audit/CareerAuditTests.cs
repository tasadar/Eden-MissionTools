using System.Text.Json;
using Eden.Data.Catalog.Agents;
using Eden.Data.World.Agents;
using Eden.Data.World.Combat.Npcs;
using Eden.Data.World.Inventory;
using Eden.Data.World.Loot;
using Eden.Data.World.Skills;
using Eden.Gameplay.Agents;
using Eden.Gameplay.Docking;
using Eden.Gameplay.Exploration;
using Eden.Gameplay.Flight;
using Eden.Gameplay.Information;
using Eden.Gameplay.Inventory;
using Eden.Gameplay.Loot;
using Eden.Gameplay.Mining;
using Eden.Gameplay.Propulsion;
using Eden.Gameplay.Repair;
using Eden.Protocol.Agents;
using Eden.Protocol.Exploration;
using Eden.Protocol.Flight;
using Eden.Protocol.PilotSessions;
using Eden.Protocol.Serialization;
using Eden.Protocol.Targeting;
using Eden.Protocol.Tests.Fixtures;
using Eden.World.Agents;
using Eden.World.Catalog;
using Eden.World.Combat;
using Eden.World.Runtime;
using Eden.World.Storage;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.DependencyInjection;
using Xunit.Abstractions;

namespace Eden.Protocol.Tests.Agents;

public sealed partial class CareerAuditTests(ITestOutputHelper output)
{
    private const long Pilot = MissionFixture.PilotId;
    private const int Account = 1000001;
    private const int Ibis = 601;

    public static TheoryData<int> Stages()
    {
        using var stream = ContentFiles.OpenRead("Agents/career-missions-3662168.json");
        var content = JsonSerializer.Deserialize<MissionContent>(stream, JsonSerializerOptions.Web)!;
        var ids = content.Missions.Select(m => m.MissionId).Distinct().Order().ToArray();
        if (ids.Length != 180 || ids.Length != content.Missions.Length)
        {
            throw new InvalidDataException("Expected 180 distinct career stages.");
        }
        return new TheoryData<int>(ids);
    }

    [Theory]
    [MemberData(nameof(Stages))]
    public void VirtualPilotCompletesCareerStage(int missionId) => RunStage(missionId);

    [Theory]
    [InlineData(14996)]
    [InlineData(15012)]
    [InlineData(15013)]
    [InlineData(15014)]
    public void GasSiteGuideExplainsKeyThenProof(int missionId)
    {
        Assert.Equal(new[] { (22074, 3015787L, 124755L), (22077, 3015787L, 124756L) }, RunStage(missionId));
    }

    private List<(int Room, long Agent, long Message)> RunStage(int missionId)
    {
        var definition = CareerMissionCatalog.Find(missionId)!;
        using MissionFixture fixture = new(live: true, configure: Configure, combatScene: ObservePopulation);
        var run = new Stage(fixture, definition, output);
        run.Fly();
        return run.GuideMessages;
    }

    private static void Configure(CatalogDbContext catalog)
    {
        string path = catalog.Database.GetDbConnection().DataSource;
        PassiveCatalogFixture.LoadCareerMissions(path);
        PassiveCatalogFixture.LoadSmallHulls(path, new HashSet<int> { Ibis });
        catalog.Database.ExecuteSqlRaw(
            """
            INSERT OR IGNORE INTO DogmaAttribute(Id,Name) VALUES
                (76,'maxTargetRange'),(192,'maxLockedTargets'),(564,'scanResolution');
            INSERT OR REPLACE INTO TypeAttribute VALUES (601,76,27000),(601,192,3),(601,564,475);
            UPDATE TypeAttribute SET Value=100 WHERE ItemTypeId=27275 AND AttributeId=901;
            -- The reduced catalog has no routes from the training systems. Give couriers a second local station.
            INSERT OR IGNORE INTO Station(Id,TypeId,OwnerId,SolarSystemId,OperationId,OrbitId,X,Y,Z)
                SELECT Id+100000,TypeId,OwnerId,SolarSystemId,OperationId,OrbitId,X,Y,Z FROM Station
                WHERE Id BETWEEN 60015000 AND 60015100;
            """
        );
    }

    private sealed partial class Stage(
        MissionFixture f,
        MissionDefinition definition,
        ITestOutputHelper log,
        RecorderTrace? recorder = null
    )
    {
        private readonly LiveWorld live = LiveWorld.Find(f.Db.Path)!;
        private readonly long agent = recorder?.AgentId ?? definition.FixedAgentIds[0];
        private MissionOffer offer = null!;
        private int station;
        private long Ship => f.Context.Pilot.ShipId;

        private T Service<T>()
            where T : notnull => f.Services.GetRequiredService<T>();

        internal List<(int Room, long Agent, long Message)> GuideMessages { get; } = [];

        internal MissionOffer Prepare(bool boardGift = true)
        {
            Record(
                new
                {
                    kind = "start",
                    schema = 1,
                    population = ObservePopulation,
                }
            );
            var issuer = Service<INpcDirectory>().Agent(agent)!;
            station = issuer.StationId!.Value;
            log.WriteLine($"Agent {agent} faction {issuer.FactionId} root {definition.Chain!.RootMissionId}");
            // Isolate each stage. A failure must not mask every later mission in the chain.
            using (var world = live.Economy.Begin(new(pilots: [Pilot])))
            {
                world.Pilots.Find(Pilot)!.ActiveShip.StationId = station;
                if (definition.Chain.PreviousMissionId is > 0 and var previous)
                {
                    world.Add(
                        new SavedMission
                        {
                            AgentId = agent,
                            PilotId = Pilot,
                            MissionId = previous,
                            Level = 1,
                            State = MissionState.Completed,
                            ObjectiveComplete = true,
                            OfferedAt = f.Clock.Now - 3,
                            AcceptedAt = f.Clock.Now - 2,
                            ClosedAt = f.Clock.Now - 1,
                            ExpiresAt = long.MaxValue,
                            SystemId = issuer.SystemId!.Value,
                            DestinationStation = station,
                        }
                    );
                }
                world.Commit();
            }
            var request = f.Request(agent);
            Assert.Equal(definition.MissionId, request.MissionId);
            var accepted = f.Missions.Act(Pilot, agent, MissionAction.Accept, request.Id);
            offer = accepted.Offer!;
            Assert.Equal(MissionState.Accepted, offer.State);
            log.WriteLine($"Accepted {offer.Kind} {offer.Name}");
            Assert.NotNull(MissionFixture.Reply(f.Call($"@agent:{agent}", "GetMissionJournalInfo", [Pilot, (long)offer.MissionId])));
            Track();
            if (boardGift && (definition.CareerSacrifice || definition.CareerShipLoss))
            {
                BoardGift(accepted.Items.Single(i => i.Item.TypeId == offer.CareerGift!.TypeId).Item.Id);
            }
            if (offer.Cargo is { } cargo)
            {
                LoadCargo(cargo.PickupStation, cargo.TypeId);
                Track();
            }
            return offer;
        }

        internal void Fly()
        {
            Prepare();
            long departureShip = Ship;
            if (offer.DungeonId.HasValue)
            {
                Explore();
            }
            if (offer.Retrieval is { } item && (definition.Trade || item.TypeId is 34 or 1230))
            {
                Supply(item);
            }
            CareerExplorerTests.Dock(f, offer.Cargo?.DestinationStation ?? station);
            f.Context.ChangeShip(f.Db.Store.FindPilot(Account)!);
            Track();
            log.WriteLine("Turn-in");
            long balance = recorder is null ? 0 : RecorderTrace.Balance(live);
            var result = f.Missions.Act(Pilot, agent, MissionAction.Complete, offer.Id);
            Assert.Equal(MissionState.Completed, result.Offer!.State);
            Assert.Equal(definition.Chain!.NextMissionId, result.Continuation?.MissionId ?? 0);
            Assert.Null(MissionFixture.Reply(f.Call("missionTrackerMgr", "GetMissionInfoItems", [agent])));
            log.WriteLine($"Completed next {result.Continuation?.MissionId ?? 0}");
            recorder?.Write(log, live, offer, departureShip, result, balance);
        }

        private void Track(MissionSite? arrival = null)
        {
            var start = f.Context.Notifications.Count;
            f.Handler<MissionTrackerHandler>().Advance(f.Context);
            foreach (var update in f.Context.Notifications.Skip(start).OfType<MissionsUpdated>())
            {
                Assert.NotNull(BlueMarshal.Decode(BlueMarshal.Encode(update.Arguments)));
                log.WriteLine("OnMissionsUpdated");
            }
            var info = Assert.IsType<List<object?>>(MissionFixture.Reply(f.Call("missionTrackerMgr", "GetMissionInfoItems", [agent])));
            var key = BlueMarshal.Text(info[0]);
            log.WriteLine($"Tracker {key}");
            recorder?.Objectives.Add(key);
            // TQ-002 shows both steps before the pilot reaches the hideout.
            if (arrival is not null && offer.MissionId == MissionTrackingRules.AngelOfMercyAmarr)
            {
                if (arrival.CareerVisit is { } visit)
                {
                    var body = arrival.Objects.Single(o => o.Id == visit.ObjectId);
                    Assert.Equal(new[] { "Approach", $"{body.TypeId}", $"{body.Id}" }, info.Select(BlueMarshal.Text));
                }
                else
                {
                    Assert.Equal(new[] { "GoToGate", $"{Assert.Single(arrival.Gates).Id}" }, info.Select(BlueMarshal.Text));
                }
            }
            // Module objectives carry lists of group and target IDs alongside text arguments.
            var arguments = info.Skip(1).Select(value => value is byte[] ? BlueMarshal.Text(value) : value);
            log.WriteLine($"Arguments {JsonSerializer.Serialize(arguments)}");
        }

        private void LoadCargo(int source, int type)
        {
            var inventory = Service<IPilotInventory>();
            var item = inventory.List(Pilot, source).First(i => i.TypeId == type);
            Assert.NotEmpty(inventory.Move(Pilot, [item.Id], source, Ship, (int)InventoryFlag.Cargo, null));
            log.WriteLine($"Loaded {type}");
        }

        private void Supply(MissionRetrieval item)
        {
            using var world = live.Economy.Begin(new(pilots: [Pilot]));
            world.Add(
                new OwnedItem
                {
                    Id = world.NextItemId(),
                    OwnerId = Pilot,
                    LocationId = station,
                    FlagId = (int)InventoryFlag.Hangar,
                    TypeId = item.TypeId,
                    Quantity = item.Quantity,
                }
            );
            world.Commit();
            log.WriteLine($"Supplied {item.Quantity} x {item.TypeId}");
        }

        private void BoardGift(long gift)
        {
            var fleet = Service<IPilotFleet>();
            long assembled = Assert.Single(fleet.Assemble(Pilot, [gift], null).ShipIds);
            using (var world = live.Economy.Begin(new(pilots: [Pilot])))
            {
                // Racial frigate skills for the four training hulls in build 3662168.
                foreach (int type in new[] { 3328, 3329, 3330, 3331 })
                {
                    var skill =
                        world.Set<PilotSkill>().Find(Pilot, type) ?? world.Add(new PilotSkill { PilotId = Pilot, TypeId = type }).Entity;
                    skill.Points = Math.Max(skill.Points, 500);
                }
                world.Commit();
            }
            fleet.Board(Pilot, assembled, Ship);
            f.Context.ChangeShip(f.Db.Store.FindPilot(Account)!);
            log.WriteLine("Boarded");
        }

        internal void Explore()
        {
            var sites = f.Missions.Sites(offer.SystemId).Where(s => s.Id == offer.Id).ToArray();
            Assert.NotEmpty(sites);
            foreach (var key in sites.SelectMany(s => s.Gates).Select(g => g.Access.Key).OfType<MissionGateKey>())
            {
                LoadCargo(station, key.TypeId);
            }
            if (offer.RequiresScanner)
            {
                var signature = Assert.Single(f.Missions.TrainingSites(Pilot, offer.SystemId));
                if (signature.IsSignature)
                {
                    CareerExplorerTests.Resolve(f, signature);
                    log.WriteLine("Scanned");
                }
            }
            var room = sites.Single(s => s.Position == s.Entrance);
            HashSet<int> visited = [];
            while (visited.Add(room.RoomId))
            {
                Enter(room);
                Track();
                if (room.Gates.Count == 0)
                {
                    break;
                }
                var gate = Assert.Single(room.Gates);
                Move(gate.Position);
                f.Missions.ActivateGate(Pilot, gate.Id, gate.Destination);
                if (recorder is not null)
                {
                    recorder.Gates++;
                }
                log.WriteLine($"Gate {gate.Id}");
                room = sites.Single(s => s.Position == gate.Destination);
            }
            Assert.Equal(sites.Length, visited.Count);
            Assert.Equal(definition.Gates.Length, sites.Sum(s => s.Gates.Count));
        }

        private void Move(SpacePosition position) => CareerExplorerTests.Move(f, offer.SystemId, position);

        private void Enter(MissionSite site)
        {
            log.WriteLine($"Room {site.RoomId}");
            f.Relocate(offer.SystemId, site.Position);
            f.Missions.Arrive(offer.SystemId, site.Position);
            f.Context.Notifications.Clear();
            var handler = f.Handler<CombatAnomalyHandler>();
            handler.Advance(f.Context);
            handler.Advance(f.Context);
            Dialogue(0, "arrival");
            foreach (var note in f.Context.Notifications.Where(n => n.Name is "OnIncomingAgentMessage" or "OnIncomingTransmission"))
            {
                var decoded = BlueMarshal.Decode(BlueMarshal.Encode(note.Arguments));
                Assert.NotNull(decoded);
                if (note.Name == "OnIncomingAgentMessage")
                {
                    var args = BlueRead.Tuple(decoded, 2);
                    var message = BlueRead.Tuple(args[1], 2);
                    Assert.Null(message[1]);
                    GuideMessages.Add((site.RoomId, Assert.IsType<long>(args[0]), Assert.IsType<long>(message[0])));
                }
                log.WriteLine(note.Name);
            }
            Assert.Equal(site.AgentMessage is null ? 0 : 1, f.Context.Notifications.Count(n => n.Name == "OnIncomingAgentMessage"));
            Assert.Equal(site.Transmission is null ? 0 : 1, f.Context.Notifications.Count(n => n.Name == "OnIncomingTransmission"));
            Track(site);
            recorder?.Observe(live, offer, site);
            if (site.CareerVisit is { } visit)
            {
                Visit(site, visit);
            }
            if (definition.CareerSacrifice)
            {
                return;
            }
            if (definition.CareerEffect is { } lesson)
            {
                Lesson(lesson);
                return;
            }
            if (site.Objects.FirstOrDefault(o => MissionMiningRules.IsDeposit(o.Id)) is { } rock)
            {
                Move(rock.Position);
                long miner = Fit((int)MiningLaserType.MinerI, InventoryFlag.HighSlot0);
                Assert.True(CareerIndustryTests.Mine(f, miner, rock.Id).Extracted > 0);
                log.WriteLine("Mined");
                Track();
            }
            if (!definition.CareerRescue)
            {
                Combat(site);
            }
            if (definition.SalvageObjectId.HasValue && site.Gates.Count == 0)
            {
                Salvage();
            }
            foreach (var target in site.Objects.Where(o => MissionContainerRules.IsContainer(o.Id)))
            {
                Recover(target);
            }
        }

        private long Fit(int type, InventoryFlag flag)
        {
            long ship = Ship;
            using var world = live.Economy.Begin(new(pilots: [Pilot]));
            foreach (var old in world.Filter<OwnedItem>(i => i.LocationId == ship && i.FlagId == (int)flag).ToArray())
            {
                old.LocationId = station;
                old.FlagId = (int)InventoryFlag.Hangar;
                old.Online = false;
            }
            if (type == (int)MiningLaserType.MinerI && world.Set<PilotSkill>().Find(Pilot, (int)MiningSkill.Mining) is null)
            {
                world.Add(
                    new PilotSkill
                    {
                        PilotId = Pilot,
                        TypeId = (int)MiningSkill.Mining,
                        Points = 250,
                    }
                );
            }
            long id = world.NextItemId();
            world.Add(
                new OwnedItem
                {
                    Id = id,
                    OwnerId = Pilot,
                    LocationId = ship,
                    TypeId = type,
                    Quantity = 1,
                    FlagId = (int)flag,
                    Singleton = true,
                    Online = true,
                }
            );
            world.Commit();
            return id;
        }

        private WorldNpc[] Actors() =>
            live.Economy.Inspect(world =>
                world
                    .Filter<WorldNpc>(n =>
                        n.EncounterId == MissionRules.FirstSiteId + offer.Id && n.DestroyedAt == null && n.RetiredAt == null
                    )
                    .ToArray()
            );

        private void Combat(MissionSite site)
        {
            var center = site.Position;
            if (ObservePopulation)
            {
                ObservePopulationRefresh();
            }
            int kills = 0;
            while (Actors().FirstOrDefault(n => center.DistanceTo(new(n.X, n.Y, n.Z)) < MissionGateRules.RoomSpacing / 2) is { } npc)
            {
                if (definition.CareerShipLoss && kills > 0)
                {
                    using var catalog = new CatalogDbContext(new WorldDatabase(f.Db.Path).CatalogPath);
                    using var world = live.Economy.Begin(new(pilots: [Pilot]));
                    var pilot = world.Pilots.Find(Pilot)!;
                    ShipLossPersistence.Apply(
                        world,
                        catalog,
                        pilot,
                        npc.Id,
                        pilot.ActiveShipId,
                        offer.SystemId,
                        pilot.ActiveShip.Position!,
                        f.Clock.Now,
                        Service<IShipLootRoll>()
                    );
                    world.Commit();
                    log.WriteLine("Ship loss");
                    return;
                }
                Assert.True(kills++ < 100);
                if (ObservePopulation)
                {
                    KillAndObserve(npc.Id);
                }
                else
                {
                    f.Kill(npc.Id);
                }
                if (recorder is not null)
                {
                    recorder.Observe(live, offer, site);
                    Track();
                }
            }
            if (kills > 0)
            {
                log.WriteLine($"Kills {kills}");
                Track();
            }
            if (offer.Retrieval is { } item)
            {
                var loot = live.Economy.Inspect(world =>
                    world
                        .Filter<OwnedItem>(i => i.TypeId == item.TypeId)
                        .AsEnumerable()
                        .Select(i => (i.Id, Wreck: world.Set<WorldWreck>().Find(i.LocationId)))
                        .Where(x => x.Wreck != null)
                        .ToArray()
                );
                foreach (var (id, wreck) in loot)
                {
                    Move(new(wreck!.X, wreck.Y, wreck.Z));
                    Assert.NotEmpty(Service<IWrecks>().Take(Pilot, Ship, wreck.Id, [id], null, f.Clock.Now));
                    log.WriteLine("Wreck loot");
                }
            }
        }

        private void Lesson(MissionCareerEffect lesson)
        {
            var target = Actors().Single(n => n.TypeId == lesson.TypeId);
            // TQ-005 first armor cycle near 11 km. Match the separation in NavaiRepairCompletesBeforeVesselWarpsAway.
            int distance = recorder is not null && offer.MissionId == MissionTrackingRules.FriendInNeedAmarr ? 11800 : 500;
            Move(new(target.X + distance, target.Y, target.Z));
            var locked = new HashSet<long> { target.Id };
            if (lesson.Effect is DogmaEffect.RemoteShieldBoost or DogmaEffect.RemoteArmorRepair)
            {
                long module = Fit(offer.CareerGift!.TypeId, InventoryFlag.HighSlot0);
                var repair = Service<IPilotRemoteRepairing>();
                var cycle = repair.Start(Pilot, module, lesson.Effect, target.Id, locked, f.Clock.Now).Cycle;
                f.Clock.AdvanceWallTime(TimeSpan.FromTicks(cycle.CompletesAt - f.Clock.Now));
                bool armor = lesson.Effect == DogmaEffect.RemoteArmorRepair;
                double before = armor ? target.ArmorDamage : target.ShieldCharge;
                repair.CompleteCareer(Pilot, cycle, f.Clock.Now);
                if (recorder is not null)
                {
                    recorder.Effect = "repair";
                    var current = live.Economy.Inspect(world => world.Set<WorldNpc>().Find(target.Id));
                    if (current is not null)
                    {
                        recorder.RepairHp = armor ? before - current.ArmorDamage : current.ShieldCharge - before;
                    }
                }
            }
            else
            {
                long module = Fit(offer.CareerGift!.TypeId, InventoryFlag.MediumSlot0);
                Service<IPilotTackle>().Activate(Pilot, module, lesson.Effect, new(target.Id, TackleTargetKind.Npc), locked, f.Clock.Now);
            }
            if (recorder is not null)
            {
                if (lesson.Effect == DogmaEffect.WarpDisruptor)
                {
                    recorder.Effect = "disrupt";
                }
                recorder.CreditedAfterFirstCycle = f.Missions.Current(Pilot, agent)!.ObjectiveComplete;
                recorder.RetainedTarget = Actors().Any(n => n.Id == target.Id);
            }
            log.WriteLine($"Lesson {lesson.Effect}");
        }

        private void Salvage()
        {
            long id = MissionSalvageRules.WreckId(offer.Id);
            var wreck = live.Economy.Inspect(world => world.Set<WorldWreck>().Find(id))!;
            Move(new(wreck.X, wreck.Y, wreck.Z));
            long module = Fit(offer.CareerGift!.TypeId, InventoryFlag.HighSlot0);
            var info = Service<IPilotInformation>();
            var cycle = info.Begin(Pilot, module, DogmaEffect.Salvaging, id, new HashSet<long> { id }, f.Clock.Now).Cycle;
            f.Clock.UtcNow = DateTimeOffset.FromFileTime(cycle.ReadyAt);
            Assert.True(info.Complete(Pilot, module, cycle.ReadyAt, f.Clock.Now).Salvage!.Success);
            log.WriteLine("Salvaged");
        }

        private void Recover(StaticSpaceObject target)
        {
            // Test relocation replaces the grid even when the old anomaly list compares equal.
            f.Context.Flight.RefreshAnomalies([]);
            f.Relocate(offer.SystemId, target.Position);
            var handler = f.Handler<CombatAnomalyHandler>();
            int checkpoint = f.Context.Notifications.Count;
            handler.Advance(f.Context);
            Dialogue(checkpoint, "container");
            var containers = Service<IPilotMissionContainers>();
            int index = checked((int)(target.Id - MissionContainerRules.Id(offer.Id, 0)));
            var spec = definition.Containers[index];
            if (spec.Analyzer is { } kind)
            {
                Assert.Throws<InvalidDataException>(() => containers.Read(Pilot, target.Id));
                var targeting = f.Handler<TargetingHandler>();
                var acquisition = f.Call("dogmaIM", "AddTarget", [target.Id]);
                Assert.True(acquisition is PilotCallResult.Success, acquisition.ToString());
                f.Clock.AdvanceElapsed(TimeSpan.FromSeconds(30));
                targeting.Advance(f.Context);
                Assert.True(targeting.IsLocked(target.Id));
                log.WriteLine("Locked");
                int checkpointAfterApproach = f.Context.Notifications.Count;
                long module = Fit(kind == ExplorationKind.Data ? 27014 : 27019, InventoryFlag.MediumSlot0);
                var hacking = Service<IPilotHacking>();
                var board = hacking.Begin(Pilot, module, target.Id, new HashSet<long> { target.Id }, f.Clock.Now).Board;
                while (board.Outcome == HackingOutcome.Running)
                {
                    var core = board.Tiles.Single(t => t.Type == HackingNode.Core);
                    var tile = core.Hidden
                        ? board.Tiles.First(t => t.Hidden && !t.Blocked && HackingRules.Accessible(board.Tiles, t))
                        : core;
                    board = hacking.Act(Pilot, new(HackingActionKind.Click, tile.Coordinate), f.Clock.Now).Current;
                }
                Assert.Equal(HackingOutcome.Won, board.Outcome);
                handler.Advance(f.Context);
                Dialogue(checkpointAfterApproach, "hack");
                var update = f
                    .Context.Flight.Updates.Select(u => u.Command)
                    .OfType<DestinyCommand.OnSlimItemChange>()
                    .Last(u => u.Id == target.Id);
                var fields = BlueRead.Fields(Assert.IsType<BlueInstance>(BlueMarshal.Decode(BlueMarshal.Encode(update.Item))).State);
                Record(
                    new
                    {
                        kind = "hack",
                        id = target.Id,
                        state = fields["hackingSecurityState"],
                        owner = fields["ownerID"],
                    }
                );
                Assert.Equal(2L, fields["hackingSecurityState"]);
                Assert.Equal(Pilot, fields["ownerID"]);
                log.WriteLine("Hacked");
                Track();
            }
            var cargo = containers.Read(Pilot, target.Id).Items.First(i => i.TypeId == spec.TypeId);
            Assert.NotEmpty(containers.Take(Pilot, Ship, new([cargo.Id], target.Id, (int)InventoryFlag.Cargo, cargo.Quantity)));
            log.WriteLine($"Loot {cargo.TypeId}");
        }
    }
}
