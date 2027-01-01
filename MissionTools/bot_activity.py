"""Observe a pair of Eden checkpoints without logging in or changing the running servers."""
import argparse
import hashlib
import json
import sqlite3
import time
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from eden_metrics import save_json, utc
from eden_events import summarize
import industry_activity

ROOT = next((p for p in Path(__file__).resolve().parents if (p / "Start-Eden.cmd").is_file()),
            Path(__file__).resolve().parents[1])
BASE = ROOT / "Server/artifacts/performance"
BUILDS = ROOT / "Server/artifacts/compare-eden-5h"
SEED = BUILDS / "seed-5000/world.sqlite"
NAMES = ("main", "development")
ACTIONS = ("unknown", "prepare", "arrival", "gate", "lock", "collect", "trade", "retry")


def readonly(file):
    return sqlite3.connect(file.resolve(strict=True).as_uri() + "?mode=ro&immutable=1", uri=True, timeout=0)


def damage(db):
    return {(ship, weapon_ship): (target, source, value) for ship, weapon_ship, target, source, value in db.execute("""
        SELECT d.VictimId,d.AttackerId,v.PilotId,a.PilotId,d.Damage
        FROM WorldCombatDamage d JOIN WorldShip s ON s.Id=d.VictimId
        JOIN WorldCapsuleerAgent v ON v.PilotId=s.OwnerId
        JOIN WorldCapsuleerAgent a ON a.PilotId=json_extract(d.PartyJson,'$.CharacterId')
        WHERE d.Damage>0 AND v.PilotId!=a.PilotId""")}


def baseline():
    with closing(readonly(SEED)) as db:
        return (damage(db), {x[0] for x in db.execute("SELECT ShipId FROM WorldShipLoss")},
                db.execute("SELECT coalesce(max(Id),0) FROM WorldCombatReport").fetchone()[0])


def combat(db, start, details=None):
    prior, old_ships, last_report = start
    pairs = set()
    def hit(ship, attacker_ship, victim, attacker, value, final=False):
        if attacker and victim != attacker:
            before = prior.get((ship, attacker_ship))
            if final or not before or before[:2] != (victim, attacker) or value > before[2]:
                pairs.add(tuple(sorted((victim, attacker))))

    for (ship, attacker_ship), (victim, attacker, value) in damage(db).items():
        hit(ship, attacker_ship, victim, attacker, value)
    bots = {r[0] for r in db.execute("SELECT PilotId FROM WorldCapsuleerAgent")}
    if details is not None:
        details["pilots"] = bots
        details["losses"] = []
    losses = Counter()
    for ship, victim, attacker, npc in db.execute("SELECT ShipId,PilotId,AttackerPilotId,NpcId FROM WorldShipLoss"):
        if ship in old_ships or victim not in bots:
            continue
        if attacker in bots and attacker != victim:
            cause = "pvp"
            hit(ship, None, victim, attacker, 0, True)
        elif npc is not None and attacker is None:
            cause = "npc"
        else:
            cause = "other"
        losses[cause] += 1
        if details is not None:
            hull, system, tick = db.execute("SELECT TypeId,SystemId,Time FROM WorldShipLoss WHERE ShipId=?", (ship,)).fetchone()
            details["losses"].append((ship, victim, attacker, npc, hull, system, tick, cause))
    for victim, data in db.execute("SELECT PilotId,Data FROM WorldCombatReport WHERE IsLoss=1 AND Id>?", (last_report,)):
        if victim not in bots:
            continue
        report = json.loads(data)
        ship = report["Victim"]["EntityId"]
        if ship in old_ships:
            continue
        for who in [report["FinalBlow"], *(report.get("OtherAttackers") or [])]:
            source = who.get("CharacterId")
            if source in bots and who.get("Damage", 0) > 0:
                hit(ship, who.get("EntityId"), victim, source, who["Damage"])
    return losses, pairs


def workload(db):
    jobs = Counter()
    assignments = Counter()
    mining = Counter()
    defense = 0
    for action, miner, hauler in db.execute("""
        SELECT j.Action,c.Progress,h.Progress FROM WorldCapsuleerAgent a
        LEFT JOIN WorldCapsuleerJob j USING(PilotId)
        LEFT JOIN WorldCapsuleerCommunity c USING(PilotId)
        LEFT JOIN WorldCapsuleerHauler h USING(PilotId)
        WHERE NOT EXISTS (SELECT 1 FROM WorldCapsuleerSuspension s WHERE s.PilotId=a.PilotId)"""):
        jobs[ACTIONS[action] if action is not None and 0 < action < len(ACTIONS) else
             ("missing" if action is None else "unknown")] += 1
        work = json.loads(hauler or miner or "{}") or {}
        defense += int(work.get("Defense") is not None)
        if miner:
            activity = "mining"
            mining[work.get("Activity", -1)] += 1
        elif not hauler:
            activity = "unknown"
        elif work.get("MilitiaPatrol") is not None:
            activity = "militia"
        elif (work.get("Ratting") or {}).get("Patrol") is not None:
            activity = "patrol"
        elif work.get("Ratting") is not None:
            activity = "pve"
        elif work.get("Exploration") is not None:
            activity = "exploration"
        elif work.get("Freight") is not None:
            activity = "freight"
        elif ((work.get("Resupply") or {}).get("DestinationStationId") is not None or
              any(work.get(k) is not None for k in ("CorporationSupply", "FactorySupply", "PlanetaryProduction"))):
            activity = "supply"
        elif work.get("Gang") is not None or work.get("RegionalEscort") is not None:
            activity = "gang"
        else:
            activity = "travel"
        assignments[activity] += 1
    return dict(pilots=jobs.total(), with_job=jobs.total()-jobs["missing"], jobs=dict(jobs),
                assignments=dict(assignments), mining_now=mining[4], defense=defense)


def snapshot(file, start, details=None, industry_start=None, final=False):
    stamp = file.stat().st_mtime_ns
    with closing(readonly(file)) as db:
        work = workload(db)
        if industry_start is not None:
            if final:
                with closing(readonly(file.with_name("catalog.sqlite"))) as catalog:
                    work["industry"] = industry_activity.capture(db, catalog, industry_start)
            else:
                work["industry"] = industry_activity.capture(db, None, industry_start, final=False)
        losses, pairs = combat(db, start, details)
        owned = db.execute("""SELECT count(*) FROM WorldCapsuleerOrganization o
            WHERE json_extract(StateJson,'$.EarnedPvpShipId')>0
            AND NOT EXISTS (SELECT 1 FROM WorldCapsuleerSuspension s WHERE s.PilotId=o.PilotId)""").fetchone()[0]
    if file.stat().st_mtime_ns != stamp:
        raise RuntimeError("Checkpoint changed")
    return dict(checkpoint_ns=stamp, checkpoint=datetime.fromtimestamp(stamp/1e9, timezone.utc).isoformat(),
                sampled=utc(), **work, ship_owners=owned, lost=losses.total(), pvp=losses["pvp"],
                npc=losses["npc"], other=losses["other"]), pairs


def latest():
    return max((p for p in BASE.iterdir() if (p / "agent.json").is_file()), key=lambda p:p.name)


def paths(run):
    meta = json.loads((run / "agent.json").read_text(encoding="utf-8"))
    folder = (BUILDS / meta["world_directory"]).resolve()
    if folder.parent != BUILDS.resolve() or not folder.name.startswith("worlds-"):
        raise ValueError("Invalid run folder")
    with SEED.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != meta["input_sha256"]["world.sqlite"]:
            raise ValueError("Different seed")
    return {name: folder / name / "world.sqlite" for name in NAMES}


def record(run, name, file, start, industry_start=None, final=False):
    details = {}
    row, pairs = snapshot(file, start, details, industry_start, final)
    extra = summarize(run / name, industry=row.get("industry"), **details)
    row.update(**extra["fleet"], fights=extra["fights"], hits=extra["hits"], purchased=extra["purchased"],
               buyers=extra["buyers"], reviews=extra["reviews"], launches=extra["events"].get("launch", 0))
    with closing(sqlite3.connect(run / name / "bots.sqlite")) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS pairs (a INTEGER,b INTEGER,PRIMARY KEY(a,b))""")
        db.execute("""CREATE TABLE IF NOT EXISTS history (checkpoint_ns INTEGER PRIMARY KEY,
            sampled TEXT,with_job INTEGER,pairs INTEGER,lost INTEGER,pvp INTEGER,npc INTEGER,details TEXT)""")
        db.executemany("INSERT OR IGNORE INTO pairs VALUES (?,?)", sorted(pairs))
        row["pairs"] = db.execute("SELECT count(*) FROM pairs").fetchone()[0]
        db.execute("INSERT OR REPLACE INTO history VALUES(?,?,?,?,?,?,?,?)",
                   (row["checkpoint_ns"], row["sampled"], row["with_job"], row["pairs"], row["lost"],
                    row["pvp"], row["npc"], json.dumps(row, separators=(",", ":"))))
    save_json(run / name / "bots.json", row)
    return row


def render(run, results, finished=False):
    rows = [results.get(name) for name in NAMES]

    def table(title, fields, section=None):
        data = []
        for key, label in fields:
            vals = [(r.get(section, {}) if section else r).get(key, 0) if r else 0 for r in rows]
            scale = max(*vals, 1)
            cells = "".join(f'<td style="--pct:{100*v/scale:.2f}%">{v:,}</td>'.replace(",", "&#8239;")
                            if row else "<td>—</td>" for row, v in zip(rows, vals))
            data.append(f'<tr><th>{label}</th>{cells}</tr>')
        return f'<section><h2>{title}</h2><table><thead><tr><th></th><td>Main + fit</td><td>Development</td></tr></thead><tbody>{"".join(data)}</tbody></table></section>'

    tables = [
        table("Участие в PvP", [("recipients", "Получили Merlin"), ("issued", "Выдано кораблей"),
            ("pvp_pilots", "Пилотов с PvP-вылетом"), ("pvp_sorties", "Всего PvP-вылетов"),
            ("engaged", "Участников обмена уроном")]),
        table("Загрузка", [("pilots", "Ботов включено"), ("with_job", "Есть задача"),
                           ("ship_owners", "Владельцы PvP-кораблей"), ("mining_now", "Добывают руду сейчас")]),
        table("Бои и потери за прогон", [("pairs", "Пар по сохранениям"), ("fights", "Схваток по урону"),
            ("hits", "Событий урона PvP"), ("launches", "Вылетов LaunchActivity"), ("lost", "Кораблей ботов потеряно"),
            ("pvp", "Уничтожено ботами"), ("npc", "Уничтожено NPC"), ("other", "Другие потери")]),
        table("Проверки PvP-фитов", [("Purchased", "Куплено"), ("NoListedFit", "Нет подходящего фита"),
            ("MissingStock", "Нет в наличии"), ("InsufficientBudget", "Не хватает средств"),
            ("Training", "Нужны навыки"), ("RestrictedRoute", "Запрет маршрута"),
            ("NoStationMarket", "Нет рынка"), ("UnsupportedFit", "Фит не поддержан"),
            ("OwnedShipElsewhere", "Корабль на другой станции"), ("NoBlock", "Без покупки и блокировки")], "reviews"),
        table("Покупатели и защита", [("buyers", "Уникальных покупателей"), ("defense", "Активная защита")]),
        table("Следующий шаг планировщика", [("collect", "Сбор"), ("arrival", "Прибытие"), ("trade", "Торговля"),
            ("retry", "Повтор"), ("gate", "Переход через врата"), ("lock", "Захват цели"), ("prepare", "Подготовка"),
            ("missing", "Без задачи"), ("unknown", "Прочее")], "jobs"),
        table("Занятия по состоянию пилотов", [("mining", "Шахтёры"), ("freight", "Перевозка груза"),
            ("supply", "Снабжение и производство"), ("patrol", "Боевой патруль"), ("militia", "Ополчение"),
            ("pve", "Охота на NPC"), ("exploration", "Разведка"), ("gang", "Группа или эскорт"),
            ("travel", "Другие рейсы и стоянки"), ("unknown", "Нет данных")], "assignments")]
    tables[2:2] = industry_activity.sections([r and r.get("industry") for r in rows], ["Main + fit", "Development"])
    times = [datetime.fromisoformat(r["checkpoint"]).astimezone().strftime("%H:%M:%S")
             if r else "нет снимка" for r in rows]
    auto = '' if finished else '<meta http-equiv="refresh" content="15">'
    state = "Последний снимок" if finished else "Сохранения мира"
    meta = json.loads((run / "agent.json").read_text(encoding="utf-8"))
    fleet = meta.get("pvp", {})
    mode = f"Merlin · назначено {int(fleet['target'])} пилотов" if fleet.get("target") else "Рыночные фиты"
    active = meta.get("active")
    if not finished and active in NAMES:
        state = "Этап 1 из 2 · Main + fit" if active == "main" else "Этап 2 из 2 · Development"
    metrics = [run / name / "metrics.sqlite" for name in NAMES if name == active]
    stalled = not finished and any(p.exists() and time.time()-p.stat().st_mtime>45 for p in metrics)
    warning = ('<aside>Основная запись метрик отстаёт. Проверьте окно Measure-Eden. Если выделен текст, нажмите Esc.</aside>'
               if stalled else '')
    html = f"""<!DOCTYPE html><html lang="ru"><meta charset="utf-8">{auto}
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Eden · Активность ботов</title>
<style>
*{{box-sizing:border-box}} body{{margin:0 auto;max-width:1160px;padding:3.5vh 3%;background:#0b111a;color:#eaf1f8;font:15px/1.45 'Segoe UI',sans-serif}}
header{{display:flex;align-items:end;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-bottom:20px}}
small{{color:#8aa3b8;letter-spacing:1.6px}}h1{{font-size:clamp(24px,3vw,36px);line-height:1.2;margin:5px 0}}
b{{color:#5ce0c7}}i{{color:#a7afff;font-style:normal;font-weight:600}}
main{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(445px,100%),1fr));gap:16px}}
section{{padding:16px 21px 20px;border:1px solid #253548;background:#111b28;border-radius:12px}}
h2{{font-size:18px;margin:0 0 8px}}table{{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}}
th{{font-weight:400;text-align:left;width:48%;color:#c5d3e2}}td{{text-align:right;width:26%;padding:6px 4px;color:#5ce0c7;--line:#247e73}}
td+td{{color:#a7afff;--line:#545daf}}thead td{{font-size:12px}}tbody td{{font-weight:600;background:linear-gradient(to left,var(--line),var(--line)) right bottom / var(--pct) 2px no-repeat}}
tbody tr{{border-top:1px solid #233143}}tbody tr:hover{{background:#1b2b40}}
footer{{color:#9baec3;font-size:14px;padding-top:16px}}aside{{color:#ffcb86;margin-bottom:14px}}
@media(max-width:540px){{section{{padding:12px}}body{{font-size:13px}}}}
</style>
<header><div><small>EDEN / {run.name}</small><h1>Активность ботов</h1>{mode}</div>
<div>{state} · местное время<br><b>Main + fit {times[0]}</b> &nbsp; <i>Development {times[1]}</i></div></header>
{warning}<main>{''.join(tables)}</main>
<footer>Пары считаются один раз по снимкам мира. В журнале урона новая схватка начинается после паузы более 60 с,
смены системы или корабля. Потери сгруппированы по последнему удару. Начальное состояние вычтено.
Занятия определены по сохранённой работе пилота. У шахтёров учитываются и перелёты.
 Производство совмещается с добычей. Продажи сырья, добыча, чертежи и спрос доступны по завершении этапа.
 Признаки по заявкам на последнем записанном рыночном событии могут пересекаться. Они не показывают решения пилотов.
 Полоски сравнивают две сборки внутри строки.</footer></html>"""
    temp = run / "bots.html.tmp"
    temp.write_text(html, encoding="utf-8")
    temp.replace(run / "bots.html")


def render_saved(run, finished=True):
    results = {}
    for name in NAMES:
        old = run / name / "bots.json"
        if old.exists():
            results[name] = json.loads(old.read_text(encoding="utf-8"))
    render(run, results, finished)
    return results


def watch(run, stop=None, phase=None):
    files = paths(run)
    start = baseline()
    with closing(readonly(SEED)) as db:
        industry_start = industry_activity.baseline(db)
    rows = {}
    if phase:
        files = {phase: files[phase]}
        rows = render_saved(run, finished=False)
    last = {}
    last_change = time.monotonic()
    while True:
        finished = stop is not None and stop.is_set()
        if stop is None:
            try:
                status = json.loads((run / "agent.json").read_text(encoding="utf-8"))["state"]
                finished = status not in ("running", "preparing")
            except (OSError, ValueError):
                pass
        changed = False
        for name, file in files.items():
            if not (run / name).is_dir():
                continue
            try:
                stamp = file.stat().st_mtime_ns
                # Read only a newly installed, closed checkpoint, well before the next replacement.
                previous = last.get(name)
                if not finished and previous is None:
                    last[name] = stamp
                    continue
                if not finished and previous == stamp:
                    continue
                rows[name] = record(run, name, file, start, industry_start, finished)
                if finished and not (run / "industry-start.json").is_file():
                    # Heavy catalog reads happen outside the measured interval.
                    with closing(readonly(SEED)) as seed, closing(readonly(file.with_name("catalog.sqlite"))) as catalog:
                        save_json(run / "industry-start.json", industry_activity.capture(seed, catalog))
                last[name] = stamp
                changed = True
                last_change = time.monotonic()
            except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
                with (run / "bot-observer.log").open("a", encoding="utf-8") as log:
                    log.write(f"{utc()} {name} {type(exc).__name__}\n")
                if finished:
                    raise
        if changed or finished:
            try:
                render(run, rows, finished and phase != "main")
            except OSError:
                pass
        if finished or (stop is None and time.monotonic()-last_change > 300):
            return
        if stop is not None:
            stop.wait(1)
        else:
            time.sleep(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", type=Path)
    args = parser.parse_args()
    watch((args.run or latest()).resolve())
