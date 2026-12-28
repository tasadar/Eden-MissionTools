static class Checks
{
    // Test only against a fresh SQLite memory database. No local pilot or saved world is loaded.
    internal static void Run(WorldDatabase db,CatalogDbContext catalog,NpcDirectory directory,Request input,CatalogAgent agent)
    {
        const long id=90000001;
        using var connection=Scratch.Open();
        using var world=new WorldDbContext(connection);
        world.Database.EnsureCreated();
        var ship=new Ship{Id=2000000000100,OwnerId=id,TypeId=589,StationId=60003760,Name="Old ship"};
        var pilot=new Pilot{Id=id,Name="Fixture Pilot",ActiveShipId=ship.Id,ActiveShip=ship,
            AccountId=1,Account=new Account{Id=1,UserName="Solo"},RaceId=4};
        world.Add(pilot);
        world.Add(new PilotSkill{PilotId=id,TypeId=3413,Points=45255});
        world.Add(new PilotSkill{PilotId=id,TypeId=3426,Points=45255});
        world.Add(new SavedNpcStanding{PilotId=id,SourceId=agent.CorporationId,Value=0.25});
        world.SaveChanges();
        Result Execute(Request r,bool apply=false)
        {
            world.ChangeTracker.Clear();
            return new Preparation(r,db,catalog,directory,agent).Run(world,apply);
        }
        void Reject(Request r,string reason,bool apply=false)
        {
            try { Execute(r,apply); }
            catch(InvalidDataException e) when(e.Message.Contains(reason,StringComparison.OrdinalIgnoreCase)) {return;}
            throw new Exception($"Expected rejection: {reason}");
        }
        Reject(input with {Eft="[Venture, Test]\nMiner I\nMiner I\nMiner I\nMiner I"},"slot");
        Require(world.Ships.Count()==1 && world.Set<SavedNpcStanding>().Count()==1 &&
            world.Set<PilotSkill>().Count()==2 && !world.Set<SavedMission>().Any(),"Invalid fit was not rolled back");
        // Run the same preflight used by PowerShell, undo it in memory, then exercise the guarded apply path.
        var plan=Execute(input);
        var ticket=JsonSerializer.Deserialize<Ticket>(JsonSerializer.Serialize(plan.Ticket))!;
        var confirmed=input with { Expected=ticket, GrantSkills=true };
        Reject(confirmed with {GrantSkills=false},"-GrantSkills",true);
        Reject(confirmed with {Expected=ticket with {From=0}},"changed since preview",true);
        var result=Execute(confirmed,true);
        Require(result.Changed && result.State=="Offered" && result.Offer>0 && result.Standing==1.4 &&
            result.Fit.Contains("modules 9, drones 2") && ticket.SkillChanges.Contains("Shield Upgrades 3"),"Unexpected preparation");
        var repeat=Execute(input);
        Require(!repeat.Changed && repeat.Offer==result.Offer && world.Ships.Count()==2 &&
            world.Ships.AsNoTracking().Single(x=>x.Id==ship.Id).StationId==60003760 &&
            world.Set<SavedNpcStanding>().Single(x=>x.SourceId==agent.CorporationId).Value==0.25,"Repeated setup changed state");
        var row=world.Set<SavedMission>().Single();
        row.State=MissionState.Accepted;
        row.AcceptedAt=DateTime.UtcNow.ToFileTimeUtc();
        world.SaveChanges();
        Reject(input,"already has instance");
        Require(world.Set<SavedMission>().AsNoTracking().Single().State==MissionState.Accepted,"Accepted mission overwritten");
        Console.WriteLine("PASS: rollback, skill consent, changed plan, Venture, standings, repeat and accepted offer protection");
        Result Another(Request request)
        {
            world.ChangeTracker.Clear();
            var other=Missions.ResolveAgent(request,directory);
            return new Preparation(request,db,catalog,directory,other).Run(world,false);
        }
        var combat=input with {AgentId=3008838, Agent="Lenau Ganeme", MissionId=0,
            Candidates=[2231,2232,2233,2234], Title="Threat From Afar", Standing=null,
            Eft="[Executioner, Test]\nGatling Pulse Laser I, Standard S\nStandard S x3"};
        var armed=Another(combat);
        Require(armed.Ticket.Mission==2232 && armed.Fit.Contains("loaded 1"),"Ammunition or faction mismatch");
        var career=input with {AgentId=3018932, Agent="", Candidates=[3096], MissionId=3096,
            Eft=null, Standing=null, Root=3096, Stage=1};
        Require(Another(career).Ticket.Mission==3096,"Career root unavailable");
        try
        {
            Another(career with {Candidates=[3179], MissionId=3179, Stage=2});
            throw new Exception("Skipped a career stage");
        }
        catch(InvalidDataException e) when(e.Message.Contains("current career stage")) {}
        Console.WriteLine("PASS: combat profile, loaded charge, career root and skipped-stage protection");
    }
}
