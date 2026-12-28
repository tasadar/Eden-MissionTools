using Eden.World.Runtime.Economy;

static class Missions
{
    // Use the installed resident server's profile filter (including faction and pirate variants).
    // Only the offer writer is called. No Request/Accept cycle and no fabricated completed stages.
    static MethodInfo Method(string name, bool instance=false) =>
        typeof(PilotMissionStore).GetMethod(name,BindingFlags.NonPublic |
            (instance ? BindingFlags.Instance : BindingFlags.Static))
        ?? throw new MissingMethodException($"Installed Eden does not expose {name}.");

    internal static CatalogAgent ResolveAgent(Request input, NpcDirectory directory)
    {
        CatalogAgent? agent;
        if (input.AgentId>0) agent=directory.Agent(input.AgentId);
        else
        {
            var matches=directory.Agents().Where(a => a.StationId>0 &&
                (input.StationId==0 || input.StationId==a.StationId) && (input.Level==0 || input.Level==a.Level) &&
                Key(directory.Character(a.Id)?.Identity.Name??"")==Key(input.Agent)).Take(2).ToArray();
            Require(matches.Length==1,$"Check the TQ offer frame for '{input.Agent}' and specify -AgentId.");
            agent=matches[0];
        }
        Require(agent?.StationId>0 && agent.Space==null,"The selected agent is not at an NPC station.");
        Require((input.Level==0 || agent!.Level==input.Level) && (input.StationId==0 || agent!.StationId==input.StationId),
            "Recorded agent level or station conflicts with Eden.");
        Require(agent!.Type is AgentType.Basic or AgentType.Career,$"Unsupported agent type: {agent.Type}.");
        return agent;
    }

    internal static MissionProfile Select(Request input, CatalogDbContext catalog, CatalogAgent agent, SqlWorldAction action,
        Pilot pilot, SavedMission? existing, IQueryable<SavedMission> rows, long now)
    {
        var ids=input.Candidates.Distinct().Where(id=>id>0).ToArray();
        if (input.MissionId>0)
        {
            Require(ids.Length==0 || ids.Contains(input.MissionId),"Mission ID conflicts with the recorded candidates.");
            ids=[input.MissionId];
        }
        Require(ids.Length>0,"No mission IDs. Confirm the TQ match.");
        var candidates=ids.Select(i=>MissionCatalog.TryFind(catalog,i)).OfType<MissionProfile>().ToArray();
        if (agent.Type==AgentType.Career)
        {
            var assigned=CareerMissionCatalog.ForAgent(catalog,agent).Select(x=>x.MissionId).ToHashSet();
            Require(input.Root>0 && input.Stage>0 && input.Stage<=assigned.Count,"Missing career chain or stage.");
            int stageId=input.Root;
            for(int step=1;step<input.Stage;step++)
                stageId=CareerMissionCatalog.Find(stageId)?.Chain?.NextMissionId??0;
            int next=existing?.MissionId ?? ((MissionProfile)Method("CareerOfferProfile")
                .Invoke(null,[action,catalog,pilot,agent,now])!).Definition.MissionId;
            Require(stageId==next && assigned.Contains(input.Root),$"The current career stage is {next}. No stages skipped.");
            candidates=candidates.Where(x=>assigned.Contains(x.Definition.MissionId) && x.Definition.MissionId==next).ToArray();
        }
        else
        {
            var pool=((IEnumerable<MissionProfile>)Method("OfferProfiles")
                .Invoke(null,[catalog,agent,agent.Level,false,true])!).Select(x=>x.Definition.MissionId).ToHashSet();
            candidates=candidates.Where(p=>pool.Contains(p.Definition.Chain?.RootMissionId??p.Definition.MissionId)
                && p.AvailableTo(agent) && !p.AttacksFaction(agent.FactionId)).ToArray();
        }
        if (candidates.Length==0)
            throw new InvalidDataException($"No eligible mission for this agent and stage in installed Eden. TQ IDs: {string.Join(", ",ids)}.");
        if (candidates.Length>1)
            throw new InvalidDataException("Ambiguous mission. Check the recording and pass -MissionId: "+
                string.Join(", ",candidates.Select(p=>$"{p.Definition.MissionId} {p.Name}")));
        var profile=candidates.Single();
        if(agent.Type==AgentType.Basic && Key(input.Title)!=Key(profile.Name))
        {
            long mission=profile.Definition.MissionId;
            var other=catalog.Database.SqlQuery<string>($"SELECT json_extract(Data,'$.name.ru') AS Value FROM SourceRecord WHERE Dataset='sde/missions' AND Key={mission.ToString()}").FirstOrDefault();
            Require(other!=null && Key(input.Title)==Key(other),$"Recording title conflicts with Eden: {profile.Name}.");
        }
        Require(agent.Level==profile.Definition.Level && MissionCatalog.ChainAvailable(catalog,profile,agent),
            "Wrong level or unsupported mission chain.");
        if (profile.Definition.Chain is {} chain)
        {
            var prior=rows.Where(m=>m.ClosedAt!=null && (!profile.Definition.Career ||
                m.MissionId!=profile.Definition.MissionId || m.State!=MissionState.Failed)).OrderByDescending(m=>m.Id).FirstOrDefault();
            MissionChainRules.RequirePredecessor(chain,prior?.MissionId,prior?.State);
        }
        return profile;
    }

    internal static AgentAccess? Access(SqlWorldAction action,CatalogDbContext catalog,Pilot pilot,CatalogAgent agent,long now) =>
        // CareerAccess requires a live EconomyTransaction. Select has checked the actual next career stage.
        agent.Type==AgentType.Career ? null
        : (AgentAccess)Method("Access").Invoke(null,[action,catalog,pilot,agent,now])!;

    internal static SavedMission Offer(WorldDatabase db,NpcDirectory directory,SqlWorldAction action,
        CatalogDbContext catalog,Pilot pilot,CatalogAgent agent,MissionProfile profile,long now)
    {
        // Offer uses only its supplied action and catalog. Do not initialize a second world or start any services.
        var store=new PilotMissionStore(db,directory,TimeProvider.System,null!,null!,null!,null!,null!);
        return (SavedMission)Method("Offer",true).Invoke(store,[action,catalog,pilot,agent,agent.Level,false,now,profile,null])!;
    }
}
