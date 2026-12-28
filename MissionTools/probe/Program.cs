using Eden.Server;
using Eden.World.Storage;
using Eden.Gameplay.Agents;
using Microsoft.Extensions.DependencyInjection;
long pilot=long.Parse(args[0]), agent=long.Parse(args[1]);
int mission=int.Parse(args[2]);
var db=new WorldDatabase(Path.Combine(AppContext.BaseDirectory,"world.sqlite"));
using var services=ServerServices.Build(db,liveWorld:true);
var store=services.GetRequiredService<IPilotMissions>();
if(store.Tracking(pilot).Any(e=>e.Offer.Agent.Id==agent)) { throw new Exception("Already active"); }
var offer=store.Act(pilot,agent,MissionAction.Request).Offer!;
if(offer.MissionId!=mission || offer.State!=MissionState.Offered) { throw new Exception("Wrong offer"); }
var accepted=store.Act(pilot,agent,MissionAction.Accept,offer.Id).Offer!;
var tracked=store.Tracking(pilot).Single(e=>e.Offer.Agent.Id==agent);
if(accepted.State!=MissionState.Accepted || accepted.ObjectiveComplete || tracked.Offer.Id!=offer.Id) { throw new Exception("Bad acceptance"); }
Console.WriteLine($"PASS {offer.Name} {offer.MissionId} fresh instance {offer.Id} rooms {tracked.Rooms.Count}");
