using System.Globalization;
using System.Text.Json;
using Eden.Data.World.Agents;
using Eden.Data.World.Combat;
using Eden.Data.World.Combat.Npcs;
using Eden.Data.World.Market;
using Eden.Gameplay.Agents;
using Eden.Gameplay.Flight;
using Eden.World.Agents;
using Eden.World.Runtime;
using Xunit.Abstractions;

namespace Eden.Protocol.Tests.Agents;

public sealed partial class CareerAuditTests
{
    // Keep discovery independent of local recorder files. The wrapper supplies validated mission/agent pairs.
    public static TheoryData<int, long> RecordedStages()
    {
        const string navai = "15102:3019469,15107:3019469,15111:3019469,15116:3019469";
        var stages = new TheoryData<int, long>();
        HashSet<(int, long)> seen = [];
        foreach (var pair in (Environment.GetEnvironmentVariable("EDEN_RECORDER_STAGES") ?? navai).Split(','))
        {
            if (
                pair.Split(':', StringSplitOptions.TrimEntries) is not [var mission, var agent]
                || !int.TryParse(mission, NumberStyles.None, CultureInfo.InvariantCulture, out var missionId)
                || !long.TryParse(agent, NumberStyles.None, CultureInfo.InvariantCulture, out var agentId)
                || missionId <= 0
                || agentId <= 0
            )
            {
                throw new InvalidDataException("Expected EDEN_RECORDER_STAGES in mission:agent,mission:agent format.");
            }
            if (seen.Add((missionId, agentId)))
            {
                stages.Add(missionId, agentId);
            }
        }
        return stages;
    }

    [Theory]
    [MemberData(nameof(RecordedStages))]
    public void VirtualPilotReplaysRecorderStage(int missionId, long agentId)
    {
        var definition = CareerMissionCatalog.Find(missionId) ?? throw new InvalidDataException("Unknown career mission.");
        Assert.Contains(agentId, definition.FixedAgentIds);
        using MissionFixture fixture = new(live: true, configure: Configure, combatScene: ObservePopulation);
        new Stage(fixture, definition, output, new RecorderTrace(agentId)).Fly();
    }

    private sealed class RecorderTrace(long agentId)
    {
        private readonly HashSet<long> _seen = [];
        private readonly Dictionary<(int Room, int Wave), List<int>> _groups = [];
        public long AgentId => agentId;
        public List<string> Objectives { get; } = [];
        public int Gates { get; set; }
        public string? Effect { get; set; }
        public double? RepairHp { get; set; }
        public bool? RetainedTarget { get; set; }
        public bool? CreditedAfterFirstCycle { get; set; }

        // Snapshot the resident actors before visits and lessons, and after each kill that can spawn a new wave.
        // Include passive ships. Visibility on a particular Overview tab is a separate observation.
        public void Observe(LiveWorld live, MissionOffer offer, MissionSite room)
        {
            var members = live.Economy.Inspect(world =>
                world
                    .Filter<SavedMissionMember>(m => m.MissionId == offer.Id)
                    .AsEnumerable()
                    .Select(m => (m.Wave, Npc: world.Set<WorldNpc>().Find(m.NpcId)))
                    .ToArray()
            );
            foreach (var (wave, npc) in members)
            {
                if (
                    npc is not { DestroyedAt: null, RetiredAt: null }
                    || room.Position.DistanceTo(new SpacePosition(npc.X, npc.Y, npc.Z)) >= MissionGateRules.RoomSpacing / 2
                    || !_seen.Add(npc.Id)
                )
                {
                    continue;
                }
                var key = (room.RoomId, wave);
                if (!_groups.TryGetValue(key, out var types))
                {
                    _groups.Add(key, types = []);
                }
                types.Add(npc.TypeId);
            }
        }

        public static long Balance(LiveWorld live) => live.Economy.Inspect(world => world.Set<PilotWallet>().Find(Pilot)?.Cents ?? 0);

        public void Write(ITestOutputHelper log, LiveWorld live, MissionOffer offer, long ship, MissionUpdate result, long balance)
        {
            Assert.Equal(AgentId, offer.Agent.Id);
            var part = CareerMissionCatalog.Find(offer.MissionId)!.Chain!;
            int stage = 1;
            while (part.PreviousMissionId > 0)
            {
                part = CareerMissionCatalog.Find(part.PreviousMissionId)!.Chain!;
                stage++;
            }
            var trace = new
            {
                schema = 1,
                missionId = offer.MissionId,
                agentId = offer.Agent.Id,
                root = part.RootMissionId,
                stage,
                gates = Gates,
                objectives = Objectives,
                groups = _groups.Select(pair => new
                {
                    room = pair.Key.Room,
                    wave = pair.Key.Wave,
                    types = pair.Value.Order().ToArray(),
                }),
                effect = Effect,
                shipLost = live.Economy.Inspect(world => world.Set<ShipLoss>().Find(ship) is not null),
                completed = result.Offer!.State == MissionState.Completed,
                creditedAfterFirstCycle = CreditedAfterFirstCycle,
                repairHp = RepairHp,
                retainedTarget = RetainedTarget,
                rewardIsk = offer.Rewards.IskCents / 100m,
                bonusIsk = (offer.Bonus?.IskCents ?? 0) / 100m,
                netIsk = (result.BalanceCents - balance) / 100m,
                giftTypeId = offer.CareerGift?.TypeId,
                rewardTypeId = offer.ItemReward?.TypeId,
            };
            log.WriteLine("Recorder " + JsonSerializer.Serialize(trace));
        }
    }
}
