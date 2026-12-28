global using Eden.Data.World.Agents;
global using Eden.Data.World.Characters;
global using Eden.Data.World.Inventory;
global using Eden.Data.World.Skills;
global using Eden.Gameplay.Agents;
global using Eden.Gameplay.Dogma;
global using Eden.Gameplay.Inventory;
global using Eden.World.Agents;
global using Eden.World.Catalog;
global using Eden.World.Inventory;
global using Eden.World.Storage;
global using Microsoft.Data.Sqlite;
global using Microsoft.EntityFrameworkCore;
global using System.Reflection;
global using System.Text.Json;
global using static Guard;
using System.Diagnostics;
using System.Text;
using Eden.World.Runtime.Economy;

Console.InputEncoding = Console.OutputEncoding = new UTF8Encoding(false);
try
{
    var request = JsonSerializer.Deserialize<Request>(Console.In.ReadToEnd())!;
    Require(args is ["plan"] or ["apply"] or ["test"], "Expected plan, apply or test.");
    bool apply = args[0] == "apply";
    string root = Directory.GetCurrentDirectory();
    AppContext.SetData("APP_CONTEXT_BASE_DIRECTORY", Path.Combine(root, "EpochServer") + Path.DirectorySeparatorChar);
    var db = new WorldDatabase(Path.Combine(root, "Data", "world.sqlite"));
    Require(File.Exists(db.Path) && File.Exists(db.CatalogPath), "Run from the Eden root in the Windows owner's session.");
    using var catalog = new CatalogDbContext(db.CatalogPath);
    var directory = new NpcDirectory(db);
    var agent = Missions.ResolveAgent(request, directory);
    var setup = new Preparation(request, db, catalog, directory, agent);
    if (args[0] == "test")
    {
        Checks.Run(db,catalog,directory,request,agent);
        return 0;
    }
    if (apply)
    {
        Require(request.Expected != null && !Process.GetProcessesByName("Eden.Server").Any(), "Apply requires a plan and a stopped server.");
        using var world = new WorldDbContext(db.Path);
        var result = setup.Run(world, true);
        Console.WriteLine(JsonSerializer.Serialize(result));
    }
    else
    {
        using var memory = Scratch.Open();
        using var world = new WorldDbContext(memory);
        Scratch.Seed(world, db, request, agent);
        Console.WriteLine(JsonSerializer.Serialize(setup.Run(world, false)));
    }
    return 0;
}
catch (Exception error)
{
    Console.Error.WriteLine(error.GetBaseException().Message);
    return 1;
}

record Request(string Run, string? Pilot, long AgentId, string Agent, int Level, int StationId,
    int[] Candidates, int MissionId, string Title, string? Eft, double? Standing, bool GrantSkills, Ticket? Expected,
    int Stage=0, int Root=0);
record Ticket(long Pilot, long Ship, int From, long Agent, int Station, int Mission, long? Existing, string SkillChanges,
    string Fit, double PreviousStanding);
record Result(Ticket Ticket, string Pilot, string Agent, string Station, string Mission, string Ship, string Fit,
    double Standing, double? Effective, bool Changed, long? Offer, string State);

static class Guard
{
    internal static void Require(bool ok, string message)
    {
        if (!ok) throw new InvalidDataException(message);
    }
    internal static string Key(string value) => string.Concat(value.Where(char.IsLetterOrDigit)).ToUpperInvariant();
}

static class Scratch
{
    internal static SqliteConnection Open()
    {
        var connection = new SqliteConnection("Data Source=:memory:;Foreign Keys=False;Pooling=False");
        connection.Open();
        return connection;
    }

    // Only the tables used by the dry run are populated. No files, world backup or live services.
    internal static void Seed(WorldDbContext target, WorldDatabase db, Request request, CatalogAgent agent)
    {
        using var connection = new SqliteConnection(new SqliteConnectionStringBuilder {
            DataSource = db.Path, Mode = SqliteOpenMode.ReadOnly, Pooling = false
        }.ToString());
        connection.Open();
        using var source = new WorldDbContext(connection);
        using var snapshot = connection.BeginTransaction(deferred:true);
        source.Database.UseTransaction(snapshot);
        var pilot = Preparation.SelectPilot(source, request.Pilot);
        var id = pilot.Id;
        pilot.Appearance = pilot.Portrait = null;
        target.Database.EnsureCreated();
        target.Add(pilot);
        void Add<T>(IQueryable<T> rows) where T:class => target.AddRange(rows.AsNoTracking().ToArray());
        Add(source.Set<PilotSkill>().Where(x => x.PilotId == id));
        Add(source.Set<QueuedLevel>().Where(x => x.PilotId == id));
        Add(source.Set<SavedNpcStanding>().Where(x => x.PilotId == id &&
            (x.SourceId == agent.Id || x.SourceId == agent.CorporationId || x.SourceId == agent.FactionId)));
        Add(source.Set<SavedMission>().Where(x => x.PilotId == id && x.AgentId == agent.Id));
        if (request.Eft != null)
        {
            var items = source.Set<OwnedItem>().Where(i => i.OwnerId == id && i.LocationId == pilot.ActiveShipId);
            Add(items);
            Add(source.Set<OwnedItem>().Where(i => i.OwnerId == id && items.Select(m => m.Id).Contains(i.LocationId)));
        }
        target.SaveChanges();
        target.ChangeTracker.Clear();
    }
}

sealed class Preparation(Request input, WorldDatabase db, CatalogDbContext catalog, NpcDirectory directory, CatalogAgent agent)
{
    internal static Pilot SelectPilot(WorldDbContext world, string? name)
    {
        var pilots = world.Pilots.Include(p=>p.Account).Include(p=>p.ActiveShip).ThenInclude(s=>s.Position)
            .Where(p => p.Account.UserName=="Solo" && (name==null || name==p.Name)).Take(2).ToArray();
        Require(pilots.Length==1, "Expected one Solo pilot. Specify -Pilot with the exact current name.");
        var pilot=pilots[0];
        Require(pilot.ActiveShip is { Position:null, StructureId:null, StoredInId:null, StationId: >0 } &&
            pilot.ActiveShip.OwnerId==pilot.Id, "Dock the pilot at an NPC station in a personal ship first.");
        return pilot;
    }

    internal Result Run(WorldDbContext world, bool apply)
    {
        Require(apply || new SqliteConnectionStringBuilder(world.Database.GetConnectionString()).DataSource==":memory:",
            "Preview requires in-memory SQLite.");
        using var tx = world.Database.BeginTransaction();
        long now = DateTime.UtcNow.ToFileTimeUtc();
        var pilot = SelectPilot(world,input.Pilot);
        var original=pilot.ActiveShip;
        int from=original.StationId, station=agent.StationId!.Value;
        var action = new SqlWorldAction(world);
        var rows=world.Set<SavedMission>().Where(m=>m.PilotId==pilot.Id && m.AgentId==agent.Id);
        var existing=rows.SingleOrDefault(m=>m.ClosedAt==null);
        var profile=Missions.Select(input,catalog,agent,action,pilot,existing,rows,now);
        int mid=profile.Definition.MissionId;
        Require(existing==null || (existing.MissionId==mid && existing.State==MissionState.Offered &&
            existing.ExpiresAt>now && existing.AcceptedAt==null && !existing.ObjectiveComplete),
            $"Agent already has instance {existing?.Id} ({existing?.MissionId}, {existing?.State}). No missions were reset.");
        var standing=world.Set<SavedNpcStanding>().Find(pilot.Id,agent.Id);
        double previous=standing?.Value??0;
        bool editStanding=input.Standing is double requested && requested!=(standing?.Value??0);
        if (editStanding)
        {
            double value=input.Standing!.Value;
            Require(value is >= -10 and <= 10,"Standing outside [-10,10].");
            if (standing==null) world.Add(standing=new SavedNpcStanding {PilotId=pilot.Id,SourceId=agent.Id});
            standing.Value=value;
            world.SaveChanges();
        }
        var access=Missions.Access(action,catalog,pilot,agent,now);
        if(access is {Allowed:false})
            throw new InvalidDataException($"Agent access denied ({access.Agent:F2}, required {access.Required:F2}): {access.Reason}");
        var fit=new Loadout(world,catalog,db,pilot);
        string info=input.Eft==null ? "current ship" : fit.Equip(input.Eft,station,now);
        var ticket=new Ticket(pilot.Id,original.Id,from,agent.Id,station,mid,existing?.Id,fit.Skills,info,previous);
        if (apply)
        {
            Require(input.Expected==ticket, "Pilot, ship, offer, skills or mission changed since preview. Recheck the plan.");
            Require(input.GrantSkills || fit.Skills=="","Missing -GrantSkills.");
        }
        pilot.ActiveShip.StationId=station;
        world.SaveChanges();
        var offer=existing ?? Missions.Offer(db,directory,action,catalog,pilot,agent,profile,now);
        world.SaveChanges();
        var saved=rows.AsNoTracking().Single(m=>m.ClosedAt==null);
        Require(saved.Id==offer.Id && saved.MissionId==mid && saved.State==MissionState.Offered &&
            saved.AcceptedAt==null && !saved.ObjectiveComplete && saved.ExpiresAt>now && saved.Level==agent.Level,
            "Offer verification failed.");
        Require(world.Pilots.AsNoTracking().Any(p=>p.Id==pilot.Id && p.ActiveShipId==pilot.ActiveShipId &&
            p.ActiveShip.StationId==station && p.ActiveShip.OwnerId==pilot.Id),"Docking verification failed.");
        var raw=world.Set<SavedNpcStanding>().AsNoTracking().SingleOrDefault(x=>x.PilotId==pilot.Id && x.SourceId==agent.Id)?.Value??0;
        Require(input.Standing==null || input.Standing==raw,"Standing verification failed.");
        bool changed=existing==null || editStanding || from!=station || pilot.ActiveShipId!=original.Id || fit.Skills!="";
        var result=new Result(ticket,pilot.Name,directory.Character(agent.Id)!.Identity.Name,catalog.StationName(station)!,
            profile.Name,pilot.ActiveShip.Name,info,raw,access?.Agent,changed,apply ? saved.Id : existing?.Id,saved.State.ToString());
        if (apply && world.WorldPath.Length>0) Require(!Process.GetProcessesByName("Eden.Server").Any(),"Server started unexpectedly.");
        if(apply) tx.Commit();
        else tx.Rollback();
        return result;
    }
}
