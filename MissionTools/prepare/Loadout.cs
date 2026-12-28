using System.Text.RegularExpressions;
using Eden.Gameplay.Ammunition;
using Eden.Gameplay.Skills;
using Eden.World.Ammunition;
using Eden.World.Fittings;
using Eden.World.Skills;

sealed class Loadout(WorldDbContext world, CatalogDbContext catalog, WorldDatabase db, Pilot pilot)
{
    record Part(int Type, int Flag, int Quantity, int Charge=0)
    {
        public bool Module => Flag!=(int)InventoryFlag.DroneBay && Flag!=(int)InventoryFlag.Cargo;
    }

    readonly List<Part> parts=[];
    readonly Dictionary<int,int> changes=[];
    internal string Skills => string.Join(", ",changes.OrderBy(x=>x.Key).Select(x=>$"{catalog.RequireItem(x.Key).Name} {x.Value}"));
    const int Drones=3436, ShieldUpgrades=3425;

    int Resolve(string name)
    {
        var ids=catalog.Database.SqlQuery<int>($"SELECT Id AS Value FROM ItemType WHERE Name={name} COLLATE NOCASE LIMIT 2").ToArray();
        Require(ids.Length==1,$"Missing or ambiguous EFT type: {name}");
        return ids[0];
    }

    (int Hull,string Name) Parse(string text)
    {
        var lines=text.Split('\n').Select(l=>l.Trim().TrimEnd('\\').Trim()).Where(l=>l!="").ToArray();
        var header=Regex.Match(lines.FirstOrDefault()??"", @"^\[([^,\]]+),\s*(.+)\]$");
        Require(header.Success,"Expected EFT header [Hull, Ship name].");
        int hull=Resolve(header.Groups[1].Value.Trim());
        string name=header.Groups[2].Value.Trim();
        Require(catalog.RequireItem(hull).CategoryId==(int)InventoryCategory.Ship && name.Length is >0 and <=100,
            "Invalid ship type or name.");
        Require(!SubsystemFitting.IsStrategicCruiser(catalog,new Ship{TypeId=hull}),"Subsystem fits are not supported.");
        Dictionary<ModuleRack,int> slots=[];
        int Slot(ModuleRack rack)
        {
            int index=slots.GetValueOrDefault(rack);
            Require(index<(rack==ModuleRack.Rig ? 3 : 8),$"Too many {rack} slots.");
            slots[rack]=index+1;
            return index;
        }
        foreach(var line in lines.Skip(1))
        {
            var hole=Regex.Match(line,@"^\[Empty (Low|Med|Medium|High|Rig) slot\]$",RegexOptions.IgnoreCase);
            if(hole.Success)
            {
                Slot(hole.Groups[1].Value.ToLowerInvariant() switch {
                    "low"=>ModuleRack.Low, "high"=>ModuleRack.High, "rig"=>ModuleRack.Rig, _=>ModuleRack.Medium });
                continue;
            }
            var tokens=line.Split(',',StringSplitOptions.TrimEntries);
            Require(tokens.Length<=2,$"Invalid EFT entry: {line}");
            var match=Regex.Match(tokens[0],@"^(.+?)\s+[x×](\d+)$",RegexOptions.IgnoreCase);
            int count=match.Success ? int.Parse(match.Groups[2].Value) : 1;
            Require(count>0,"Invalid EFT quantity.");
            int type=Resolve(match.Success ? match.Groups[1].Value.Trim() : tokens[0]);
            var category=(InventoryCategory)catalog.RequireItem(type).CategoryId;
            if(category==InventoryCategory.Module && !match.Success)
            {
                var definition=FittingCatalog.Definition(catalog,type) ?? throw new InvalidDataException($"Unsupported module: {line}");
                PilotFittingStore.CheckHull(catalog,type,hull);
                int charge=tokens.Length==2 ? Resolve(tokens[1]) : 0;
                Require(charge==0 || catalog.RequireItem(charge).CategoryId==(int)InventoryCategory.Charge,"Expected ammunition.");
                parts.Add(new(type,definition.FirstFlag+Slot(definition.Rack),1,charge));
            }
            else
            {
                Require(tokens.Length==1 && category is InventoryCategory.Charge or InventoryCategory.Drone or
                    InventoryCategory.Module or InventoryCategory.Commodity or InventoryCategory.Material or InventoryCategory.Deployable,
                    $"Unsupported EFT item: {line}");
                int flag=(int)(category==InventoryCategory.Drone ? InventoryFlag.DroneBay : InventoryFlag.Cargo);
                parts.Add(new(type,flag,count));
            }
        }
        return (hull,name);
    }

    int Level(int skill) => PilotSkillReader.Level(world,catalog,pilot.Id,skill);
    void Train(int skill,int level)
    {
        if(Level(skill)>=level) return;
        Require(level is >=1 and <=5,"Unsupported skill level.");
        Require(!world.Set<QueuedLevel>().Any(q=>q.PilotId==pilot.Id && q.TypeId==skill),
            $"Already queued: {catalog.RequireItem(skill).Name}. Training queue unchanged.");
        var learned=world.Set<PilotSkill>().Find(pilot.Id,skill);
        if(learned==null) world.Add(learned=new PilotSkill{PilotId=pilot.Id,TypeId=skill});
        var rank=catalog.FittingAttributes(skill)[DogmaAttributeId.SkillTimeConstant];
        learned.Points=TrainedSkill.PointsForLevel(rank,level);
        changes[skill]=level;
    }

    void Requirements(int hull)
    {
        Dictionary<int,int> levels=[];
        void Need(int type)
        {
            foreach(var (skill,level) in db.Catalog.RequiredSkills(type))
            {
                if(levels.GetValueOrDefault(skill)>=level) continue;
                levels[skill]=level;
                Need(skill);
            }
        }
        var types=parts.Where(p=>p.Flag!=(int)InventoryFlag.Cargo).SelectMany(p=>new[]{p.Type,p.Charge})
            .Append(hull).Where(id=>id>0).Distinct().ToArray();
        foreach(var type in types) Need(type);
        int drones=parts.Where(p=>p.Flag==(int)InventoryFlag.DroneBay).Sum(p=>p.Quantity);
        if(drones>0) levels[Drones]=Math.Max(levels.GetValueOrDefault(Drones),Math.Min(drones,5));
        foreach(var (skill,level) in levels) Train(skill,level);
        world.SaveChanges();
        foreach(var type in types) PilotSkillReader.CheckRequirements(world,catalog,pilot.Id,type);
    }

    bool Matches(Ship ship)
    {
        var items=world.Set<OwnedItem>().Where(i=>i.LocationId==ship.Id && i.OwnerId==pilot.Id).ToList();
        if(items.Count!=parts.Count) return false;
        foreach(var part in parts)
        {
            var item=items.Find(i=>i.TypeId==part.Type && i.FlagId==part.Flag && i.Quantity==part.Quantity &&
                (!part.Module || (i.Singleton && (i.Online || InventoryDefinitions.IsRigSlot(i.FlagId)))));
            if(item==null) return false;
            items.Remove(item);
            if(part.Module)
            {
                var loaded=world.Set<OwnedItem>().Where(i=>i.LocationId==item.Id).Select(i=>i.TypeId).SingleOrDefault();
                if(loaded!=part.Charge) return false;
            }
        }
        return true;
    }

    void Supply(Ship ship,long now)
    {
        OwnedItem Add(int type,int flag,int qty,bool fitted)
        {
            var item=new OwnedItem{Id=InventoryPersistence.NextId(world),OwnerId=pilot.Id,LocationId=ship.Id,
                TypeId=type,FlagId=flag,Quantity=qty,Singleton=fitted,Online=fitted && !InventoryDefinitions.IsRigSlot(flag)};
            world.Add(item);
            return item;
        }
        var items=parts.Select(p=>(Part:p,Item:Add(p.Type,p.Flag,p.Quantity,p.Module))).ToArray();
        world.SaveChanges();
        foreach(var (part,item) in items.Where(x=>x.Part.Charge!=0))
        {
            int group=catalog.RequireItem(part.Charge).GroupId;
            double capacity=catalog.RequireItem(part.Type).Capacity??0;
            double volume=PilotInventoryStore.Volume(catalog,part.Charge);
            int qty=AmmunitionDefinitions.IsCrystalGroup(group) || SupportModuleDefinitions.IsScript(group)
                ? 1 : checked((int)Math.Floor(capacity/volume+InventoryDefinitions.ResourceTolerance));
            Require(qty>0,"Empty magazine.");
            var stack=Add(part.Charge,(int)InventoryFlag.Cargo,qty,false);
            world.SaveChanges();
            PilotAmmunitionStore.Load(world,catalog,pilot.Id,ship.Id,[item.Id],[stack.Id],ship.Id,now);
            world.SaveChanges();
        }
    }

    internal string Equip(string text,int station,long now)
    {
        var (hull,name)=Parse(text);
        Requirements(hull);
        var ship=pilot.ActiveShip;
        bool reuse=ship.TypeId==hull && ship.Name==name && ship.StationId==station && Matches(ship);
        if(!reuse)
        {
            ship=new Ship{Id=InventoryPersistence.NextId(world),OwnerId=pilot.Id,Name=name,TypeId=hull,StationId=station};
            world.Ships.Add(ship);
            world.SaveChanges();
            pilot.ActiveShip=ship;
            pilot.ActiveShipId=ship.Id;
            world.SaveChanges();
            Supply(ship,now);
        }
        Require(Matches(ship),"EFT verification failed.");
        return (reuse?"reuse ":"new ")+catalog.RequireItem(hull).Name+" "+Validate(ship);
    }

    string Validate(Ship ship)
    {
        while(true)
        {
            var fit=FittingCalculation.Read(world,catalog,pilot);
            var hull=fit.Graph.Attributes(ship.Id);
            var capacity=HullFittingCapacity.Read(hull);
            double calibration=0;
            foreach(var module in fit.Modules)
            {
                var definition=FittingCatalog.Definition(catalog,module.Item.TypeId)!;
                Require(module.Item.FlagId>=definition.FirstFlag &&
                    module.Item.FlagId<definition.FirstFlag+capacity.Slots(definition.Rack),"Slot outside hull capacity.");
                if(definition.Rack!=ModuleRack.Rig) continue;
                var rig=catalog.FittingAttributes(module.Item.TypeId);
                RigRules.CheckFit(hull,rig,calibration);
                calibration+=rig.GetValueOrDefault(DogmaAttributeId.CalibrationCost);
            }
            var limits=FittingChanges.ReadConstraints(catalog,fit);
            ModuleFittingConstraints.CheckFitted(limits);
            ModuleFittingConstraints.CheckOnline(limits);
            FittingSlotRules.Check(capacity,fit.ResourceUsage(catalog));
            var stats=PilotFittingStore.ShipAttributes(world,catalog,pilot,calculation:fit);
            double cpu=stats[DogmaAttributeId.CpuLoad],maxCpu=stats[DogmaAttributeId.CpuOutput];
            double power=stats[DogmaAttributeId.PowerLoad],maxPower=stats[DogmaAttributeId.PowerOutput];
            string result=$"CPU {cpu:0.##}/{maxCpu:0.##}, MW {power:0.##}/{maxPower:0.##}";
            int skill=0;
            if(cpu>maxCpu+1e-6) skill=(int)FittingSkill.CpuManagement;
            else if(power>maxPower+1e-6)
            {
                bool extender=fit.Modules.Any(m=>m.GroupId==(int)PassiveModuleGroup.ShieldExtender);
                skill=extender && Level(ShieldUpgrades)<5 ? ShieldUpgrades : (int)FittingSkill.PowerGridManagement;
            }
            if(skill!=0)
            {
                Require(Level(skill)<5,"Insufficient resources: "+result);
                Train(skill,Level(skill)+1);
                world.SaveChanges();
                continue;
            }
            foreach(var (flag,attribute) in new[]{(InventoryFlag.Cargo,DogmaAttributeId.CargoCapacity),
                (InventoryFlag.DroneBay,DogmaAttributeId.DroneCapacity)})
            {
                double used=InventoryPersistence.UsedVolume(world,catalog,pilot.Id,ship.Id,(int)flag);
                Require(used<=stats.GetValueOrDefault(attribute)+1e-6,$"{flag} overflow ({used}).");
            }
            int drones=parts.Where(p=>p.Flag==(int)InventoryFlag.DroneBay).Sum(p=>p.Quantity);
            return $"{result}, modules {fit.Modules.Count}, drones {drones}, loaded {fit.Charges.Count}";
        }
    }
}
