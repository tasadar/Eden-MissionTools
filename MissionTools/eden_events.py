"""Incremental, replayable benchmark event index. All game timestamps use FILETIME ticks."""
import json
import sqlite3
from contextlib import closing

from eden_metrics import compact, save_json

SCHEMA = """
CREATE TABLE IF NOT EXISTS cursor_state(pos INTEGER,bad INTEGER,dropped INTEGER);
CREATE TABLE IF NOT EXISTS pilots(id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS losses(ship INTEGER PRIMARY KEY,pilot INTEGER,killer INTEGER,npc INTEGER,
    hull INTEGER,system INTEGER,t INTEGER,cause TEXT);
CREATE TABLE IF NOT EXISTS trace(pos INTEGER PRIMARY KEY,utc TEXT,kind TEXT,data TEXT);
CREATE INDEX IF NOT EXISTS trace_kind ON trace(kind);
CREATE TABLE IF NOT EXISTS projection(pos INTEGER,generation INTEGER,name TEXT,rows INTEGER,
    commands INTEGER,allocated INTEGER,ms REAL);
CREATE VIEW IF NOT EXISTS reviews AS SELECT pos,utc,data->>'pilot' pilot,data->>'station' station,
    data->>'hull' hull,data->>'budget' budget,data->>'result' result,data->>'ship' ship
    FROM trace WHERE kind='review';
CREATE VIEW IF NOT EXISTS shortages AS SELECT pos,utc,data->>'pilot' pilot,data->>'station' station,
    data->>'item' item,data->>'requested' requested,data->>'quoted' quoted,data->>'budget' budget
    FROM trace WHERE kind='shortage';
CREATE VIEW IF NOT EXISTS hits AS SELECT pos,utc,data->>'now' t,data->>'system' system,
    data->>'source' source,data->>'victim' victim,data->>'sourceShip' source_ship,data->>'ship' ship,
    data->>'sourceHull' source_hull,data->>'hull' hull,data->>'damage' damage,data->>'path' path FROM trace
    WHERE kind='hit' AND source IN pilots AND victim IN pilots AND source<>victim AND damage>0;
CREATE VIEW IF NOT EXISTS fights AS
    WITH ordered AS (SELECT *,min(source,victim) a,max(source,victim) b,
        iif(source<victim,source_ship,ship) sa,iif(source<victim,ship,source_ship) sb FROM hits),
    gaps AS (SELECT *,CASE WHEN t-lag(t) OVER w<=600000000 AND lag(system) OVER w=system
        AND lag(sa) OVER w=sa AND lag(sb) OVER w=sb THEN 0 ELSE 1 END gap FROM ordered
        WINDOW w AS (PARTITION BY a,b ORDER BY t,pos)),
    numbered AS (SELECT *,sum(gap) OVER (PARTITION BY a,b ORDER BY t,pos) episode FROM gaps)
    SELECT a,b,episode,system,sa,sb,min(t) first_tick,max(t) last_tick,(max(t)-min(t))/1e7 seconds,
        count(*) hits,round(sum(iif(source=a,damage,0)),3) damage_a_to_b,
        round(sum(iif(source=b,damage,0)),3) damage_b_to_a FROM numbered GROUP BY a,b,episode;
CREATE VIEW IF NOT EXISTS sorties AS
    WITH moves AS (SELECT pos,kind,data->>'pilot' pilot,data->>'ship' ship,data->>'hull' hull,
        data->>'activity' activity,data->>'now' t,data->>'system' system FROM trace WHERE kind IN ('launch','dock')),
    legs AS (SELECT *,lead(t) OVER w next_t,lead(kind) OVER w next_kind FROM moves
        WINDOW w AS (PARTITION BY pilot,ship ORDER BY t,pos)),
    trips AS (SELECT m.pilot,m.ship,m.hull,m.activity,m.system,m.t start_tick,
        CASE WHEN l.t IS NOT NULL THEN l.t WHEN next_kind='dock' THEN next_t END end_tick,
        coalesce(l.cause,iif(next_kind='dock','docked','unresolved')) outcome
        FROM legs m LEFT JOIN losses l ON m.ship=l.ship AND m.pilot=l.pilot AND l.t>=m.t
        AND (next_t IS NULL OR l.t<=next_t) WHERE m.kind='launch')
    SELECT *,(end_tick-start_tick)/1e7 seconds FROM trips;
"""


def ingest(db, file, final):
    pos, bad, dropped = db.execute("SELECT * FROM cursor_state").fetchone()
    if not file.exists():
        return 0
    with file.open("rb") as stream:
        if file.stat().st_size < pos:
            raise RuntimeError("Event stream truncated")
        stream.seek(pos)
        while line := stream.readline():
            if not line.endswith(b"\n"):
                return len(line) if final else 0
            try:
                event = json.loads(line)
                data = event["data"]
                dropped = max(dropped, int(event["dropped"]))
                tables = [(pos, data["generation"], t["table"], t["rows"], t["commands"], t["allocated"], t["ms"])
                          for t in (data.pop("tables", None) or [])]
                db.execute("INSERT INTO trace VALUES(?,?,?,?)", (pos, event["utc"], event["kind"], compact(data)))
                db.executemany("INSERT INTO projection VALUES(?,?,?,?,?,?,?)", tables)
            except (ValueError, KeyError, TypeError, AttributeError):
                bad += 1
            pos = stream.tell()
            db.execute("UPDATE cursor_state SET pos=?,bad=?,dropped=?", (pos, bad, dropped))
    return 0


def summarize(path, final=False, pilots=None, losses=(), industry=None):
    with closing(sqlite3.connect(path / "bots.sqlite")) as db, db:
        db.executescript(SCHEMA)
        if not db.execute("SELECT 1 FROM cursor_state").fetchone():
            db.execute("INSERT INTO cursor_state VALUES(0,0,0)")
        if pilots is not None and not db.execute("SELECT 1 FROM pilots").fetchone():
            db.executemany("INSERT INTO pilots VALUES(?)", ((p,) for p in pilots))
        db.executemany("INSERT OR REPLACE INTO losses VALUES(?,?,?,?,?,?,?,?)", losses)
        tail = ingest(db, path / "events.jsonl", final)
        pos, bad, dropped = db.execute("SELECT * FROM cursor_state").fetchone()
        counts = dict(db.execute("SELECT kind,count(*) FROM trace GROUP BY kind"))
        def rows(query):
            cur = db.execute(query)
            return [dict(zip((c[0] for c in cur.description), row)) for row in cur]
        fights = db.execute("SELECT count(*),coalesce(sum(hits),0) FROM fights").fetchone()
        reviews = dict(db.execute("SELECT result,count(*) FROM reviews GROUP BY result"))
        fleet = dict(issued=counts.get("issued", 0), pvp_sorties=counts.get("pvp_sortie", 0),
                     recipients=db.execute("SELECT count(DISTINCT data->>'pilot') FROM trace WHERE kind='issued'").fetchone()[0],
                     pvp_pilots=db.execute("SELECT count(DISTINCT data->>'pilot') FROM trace WHERE kind='pvp_sortie'").fetchone()[0],
                     engaged=db.execute("SELECT count(*) FROM (SELECT source FROM hits UNION SELECT victim FROM hits)").fetchone()[0])
        detail = dict(events=counts, bytes_indexed=pos, malformed=bad, dropped=dropped, unfinished_bytes=tail,
                      fleet=fleet,
                      fights=fights[0], hits=fights[1], reviews=reviews, purchased=reviews.get("Purchased", 0),
                      buyers=db.execute("SELECT count(DISTINCT pilot) FROM reviews WHERE result='Purchased'").fetchone()[0],
                      shortages=rows("""SELECT item,station,count(*) quotes,count(DISTINCT pilot) pilots FROM shortages
                          GROUP BY item,station ORDER BY quotes DESC,item,station LIMIT 20"""),
                      loss_causes=dict(db.execute("SELECT cause,count(*) FROM losses GROUP BY cause")),
                      projection=rows("""SELECT name,count(*) calls,sum(rows) rows,sum(commands) commands,
                          sum(allocated) allocated,round(sum(ms),2) total_ms,round(max(ms),2) max_ms
                          FROM projection GROUP BY name ORDER BY total_ms DESC LIMIT 20"""))
        if final:
            detail["sorties"] = rows("""SELECT activity,outcome,count(*) trips,round(sum(seconds)/3600,4) hours
                FROM sorties GROUP BY activity,outcome ORDER BY trips DESC""")
            detail["exposure"] = rows("""SELECT activity,count(*) resolved,
                round(sum(seconds)/3600,4) hours,sum(outcome IN ('npc','pvp','other')) lost,
                round(360000.0*sum(outcome IN ('npc','pvp','other'))/nullif(sum(seconds),0),3) losses_per_100h
                FROM sorties WHERE end_tick IS NOT NULL GROUP BY activity ORDER BY hours DESC""")
            detail["totals"] = dict(**fleet, fights=fights[0], hits=fights[1], launches=counts.get("launch",0),
                                   reviews=sum(reviews.values()), purchased=detail["purchased"], buyers=detail["buyers"],
                                   shortages=counts.get("shortage",0), checkpoints=counts.get("checkpoint",0),
                                   lost=sum(detail["loss_causes"].values()),
                                   pvp=detail["loss_causes"].get("pvp",0), npc=detail["loss_causes"].get("npc",0))
            detail["integrity"] = db.execute("PRAGMA integrity_check").fetchone()[0]
        detail["healthy"] = bool(not (bad or dropped or tail) and counts.get("checkpoint") and detail["projection"]
                                 and db.execute("SELECT 1 FROM pilots").fetchone() and detail.get("integrity","ok") == "ok")
    if industry is None and (path / "bots.json").is_file():
        industry = json.loads((path / "bots.json").read_text(encoding="utf-8")).get("industry")
    if industry is not None:
        detail["industry"] = industry
    save_json(path / "telemetry.json", detail)
    return detail
