import os
"""Compare build 3662168 client objective branches with isolated CareerAuditTests TRX traces."""
import argparse
import csv
import json
import re
import sqlite3
import xml.etree.ElementTree as ET
from collections import Counter
from contextlib import closing
from functools import lru_cache
from pathlib import Path

import career_events
from tracker_checks import describe, room_gaps

ROOT = Path(os.environ.get("EDEN_AUDIT_TREE", Path(__file__).resolve().parents[3] / "Server"))
BUILD = 3662168
METHOD = "Eden.Protocol.Tests.Agents.CareerAuditTests.VirtualPilotCompletesCareerStage"
COMPLETE = "AllObjectivesComplete"
# client/nodetypes in the pinned catalog
START, SUBGRAPH, WRITE, COMPARE, STOP, OBJECTIVE = 1, 13, 19, 22, 24, 52


def parameters(node):
    return {k: v.get("value") for k, v in node.get("nodeParameters", {}).items()}


def predicate(p):
    op = p.get("operator", "equalTo")
    value = p["blackboard_value"]
    if op == "in":
        return json.loads(value), "on_success"
    if op not in ("equalTo", "notEqualTo") or p.get("flipped"):
        raise ValueError(f"Unknown comparison: {p}")
    return [value], "on_failure" if op == "notEqualTo" else "on_success"


def effects(nodes, targets):
    """First possible objective/subgraph per path, stopping at a new tracker event."""
    todo = list(targets)
    seen, actions = set(), set()
    while todo:
        key = todo.pop()
        if key in seen:
            continue
        seen.add(key)
        node = nodes[key]
        kind, p = node["nodeType"], parameters(node)
        if kind == SUBGRAPH:
            actions.add("graph:" + str(p.get("node_graph_id")))
        elif kind == OBJECTIVE:
            actions.add("objective:" + str(p.get("objective_id")))
        elif kind == WRITE and p.get("blackboard_key") == "the_objective":
            actions.add("set:" + str(p.get("blackboard_value")))
        elif p.get("blackboard_key") != "objective_key":
            for port, children in node.get("connections", {}).items():
                if port not in ("nodes", "validation", "on_stop"):
                    todo.extend(children)
    return sorted(actions)


def visit_target(definition, mission, record):
    visit = definition.get("careerVisit")
    if not visit:
        return None
    dungeon = definition.get("dungeonId") or mission["killMission"]["dungeonID"]
    rooms = record("dungeons", dungeon)["rooms"]
    obj, = [o for room in rooms.values() for o in room["objects"].values() if o["objectID"] == visit["objectId"]]
    return dict(dungeon=dungeon, objectID=obj["objectID"], typeID=obj["typeID"])


def branches(graph, mid, reachable=None):
    """Walk control edges, including validators. Stop targets are references, not executions."""
    nodes = graph["nodes"]
    todo = [key for key, n in nodes.items() if n["nodeType"] == START]
    if not todo:
        raise ValueError(f"No root for mission {mid}")
    seen, listeners, approach = set(), {}, set()
    while todo:
        key = todo.pop()
        if key in seen:
            continue
        seen.add(key)
        node = nodes[key]
        kind, p = node["nodeType"], parameters(node)
        edges = node.get("connections", {})
        if kind == WRITE and (p.get("blackboard_key") == "approach_type_id" or
                              (p.get("blackboard_key") == "target" and p.get("object_path") == "type_id")):
            if str(p.get("blackboard_value")).isdigit():
                approach.add(int(p["blackboard_value"]))
        if kind == COMPARE and p.get("blackboard_key") == "agent_mission_id":
            values, yes = predicate(p)
            no = "on_failure" if yes == "on_success" else "on_success"
            todo.extend(edges.get(yes if str(mid) in map(str, values) else no, []))
            continue
        if kind == COMPARE and p.get("blackboard_key") == "objective_key":
            values, yes = predicate(p)
            for value in values:
                listeners.setdefault(value, []).append({
                    "node": key, "match": yes, "next": edges.get(yes, []),
                    "possible": effects(nodes, edges.get(yes, [])),
                })
        for port, targets in edges.items():
            if kind != STOP or port != "nodes":
                todo.extend(targets)
    if reachable is not None:
        reachable.update(seen)
    return listeners, sorted(approach)


def trace(lines):
    samples = []
    event = "Start"
    room = None
    for line in lines:
        if line.startswith("Tracker "):
            samples.append(dict(event=event, room=room, key=line.split()[1]))
        elif line.startswith("Arguments "):
            samples[-1]["args"] = json.loads(line[10:])
        elif line.startswith("Room "):
            room = int(line.split()[1])
            event = line
        elif not line.startswith(("On", "Audit ")):
            event = line
    if samples and "Turn-in" in lines:
        samples[-1].update(event="Docked", room=None)
    return samples


def read_trx(path, ids):
    results = {}
    for case in ET.parse(path).iterfind(".//{*}UnitTestResult"):
        match = re.fullmatch(re.escape(METHOD) + r"\(missionId: (\d+)\)", case.get("testName", ""))
        if not match:
            continue
        mid = int(match[1])
        if mid in results:
            raise ValueError(f"Duplicate result for {mid}")
        lines = [s.strip() for s in (case.findtext(".//{*}StdOut") or "").splitlines() if s.strip()]
        results[mid] = (case.get("outcome"), lines)
    if ids != results.keys():
        raise ValueError(f"Unexpected TRX population. Missing {ids - results.keys()}, extra {results.keys() - ids}")
    return results


def compare(mission, direct, chain, lines, samples, target, approach):
    findings = []
    keys = set(direct) | set(chain)
    observed = [s["key"] for s in samples]
    if not observed or observed[-1] != COMPLETE or not any(s.startswith("Completed next ") for s in lines):
        findings.append("incomplete-trace")
    # A shared graph is a union of possible branches. Never require every listener.
    gaps = room_gaps(lines)
    if any(g["expected"] == "Approach" and g["reason"] == "missing" for g in gaps):
        if "Approach" in direct and target and target["typeID"] in approach:
            findings.append("target-without-Approach")
        else:
            findings.append("visit-without-Approach")
    if any("args" in s and s["event"].startswith("Loaded ") for s in samples) and "TransportItemsPresent" in keys:
        if "TransportItemsPresent" not in observed:
            findings.append("loaded-without-TransportItemsPresent")
    for gap in gaps:
        if gap["reason"] == "no-sample":
            findings.append("missing-room-sample")
        elif gap["reason"] == "wrong-id":
            findings.append("wrong-gate-id")
        elif gap["expected"] == "GoToGate":
            findings.append("gate-without-GoToGate")
        elif gap["expected"] == "dunTriggerEffectActivated":
            findings.append("lesson-without-module")
        elif gap["expected"] == "room-objective":
            findings.append("travel-during-action")
    if COMPLETE in observed and any(key != COMPLETE for key in observed[observed.index(COMPLETE):]):
        findings.append("reopened-after-completion")
    active = {"Destroy", "DestroyAll", "MissionFetch", "MissionFetchContainer", "MissionFetchMineTrigger", "Approach"}
    if direct.keys() & active == {"MissionFetch"} and "MissionFetch" not in observed:
        if any(s["room"] and s["key"] in ("Destroy", "DestroyAll") for s in samples):
            findings.append("combat-without-MissionFetch")
    cargo = mission.get("killMission") or mission.get("courierMission") or {}
    for s in samples:
        key = s["key"]
        if s["room"] and key in active and key not in keys and keys & active:
            findings.append("no-branch:" + key)
        args = s.get("args")
        if args is None:
            continue
        if key in ("Approach", "Destroy", "GoToGate"):
            index = 0 if key == "GoToGate" else 1
            if len(args) <= index or not str(args[index]).isdigit() or int(args[index]) == 0:
                findings.append("missing-live-id:" + key)
            if key == "Approach" and target and (not args or args[0] != str(target["typeID"])):
                findings.append("wrong-approach-type")
        if key in ("MissionFetch", "TransportItemsMissing", "TransportItemsPresent", "FetchObjectAcquiredDungeonDone"):
            for name, pos in (("objectiveTypeID", 0), ("objectiveQuantity", -1)):
                if cargo.get(name) and (not args or str(cargo[name]) != args[pos]):
                    findings.append("cargo:" + name)
    return sorted(set(findings))

def write_report(output, rows, evidence, summary):
    from html import escape

    labels = {
        "pilot-failed": "Пилот не завершил проверку",
        "target-without-Approach": "Тип объекта совпал с графом, но перед посещением нет Approach",
        "visit-without-Approach": "Проверить подсказку сближения",
        "wrong-gate-id": "Другие ворота в трекере",
        "missing-room-sample": "Нет замера",
        "travel-during-action": "Во время действия осталась цель перелёта",
        "lesson-without-module": "Нет подсказки активации модуля",
        "combat-without-MissionFetch": "В бою не замечен MissionFetch из графа миссии",
        "gate-without-GoToGate": "Переход через ворота без GoToGate в этой комнате",
        "loaded-without-TransportItemsPresent": "После погрузки нет TransportItemsPresent",
        "no-branch:Destroy": "Нет явного сравнения с Destroy в двух графах",
        "no-branch:DestroyAll": "Нет явного сравнения с DestroyAll в двух графах",
    }
    factions = {500001: "Caldari", 500002: "Minmatar", 500003: "Amarr", 500004: "Gallente"}
    counts = summary["scene"]["counts"]
    areas = summary["scene"]["stagesByArea"]
    names = {"dialogue": "Реплики", "damage": "Урон", "visual": "Эффекты", "sound": "Сигналы", "npc": "NPC"}
    totals = " · ".join(f"{label} {areas.get(key, 0)}" for key, label in names.items())
    parts = ["""<!doctype html><html lang="ru"><meta charset="utf-8"><title>Eden · Карьерные миссии</title>
<style>
body{max-width:1080px;margin:3em auto;padding:0 1em;color:#183346;background:#f6f8fa;font:16px/1.5 system-ui}
details{background:white;border-left:4px solid #879eac;padding:12px;margin:6px 0}
details[data-review="1"]{border-color:#ce7014}summary{cursor:pointer}small{display:block;color:#80501c}
details[data-area~="failed"]{border-color:#ad293b;background:#fff2f3}
select{font:inherit;padding:6px}summary:hover b{color:#197783}details[open] summary{margin-bottom:12px}
.stats{border-radius:8px;padding:12px 18px;background:#16364b;color:white;line-height:1.75}
pre{overflow:auto;background:#edf3f7;padding:12px}input{font:inherit;padding:6px}label{margin-left:1em}
</style><h1>Карьерные миссии · 3662168</h1>""",
             f"<b>Сдано {summary['passed']} из {len(rows)} · Замеров {summary['samples']} · "
             f"Трекер · {summary['review']} с замечаниями</b>",
             f"<p>На {summary['trackerGapStages']} этапах есть расхождения перед действиями или пропуски замеров. "
             f"Из них на {summary['staleTravelStages']} этапах пилот уже действовал в комнате с целью TravelTo. "
             "Ожидаемая команда выведена из действия пилота. Сверьте её с записью клиента.</p>",
             f"<p>События записаны для {summary['scene']['recorded']} этапов. "
             f"Обновление NPC включено для {summary['scene']['population']}. "
             f"На проверку отобрано {summary['scene']['flagged']}. "
             "Клиентские диалоги вычислены по графам. Показ и воспроизведение в игре требуют проверки.</p>",
             f'<p class="stats">Этапы с замечаниями · {totals}<br>'
             f'Получено реплик {counts["guide"]}, передач {counts["transmission"]}, сигналов {counts["sound"]}, '
             f'ударов {counts["hit"]}, сообщений об уроне {counts["combat"]}, '
             f'команд взрыва {summary["scene"]["explosionCommands"]}</p>',
             '<input id="query" placeholder="ID, название, граф, цель"><label>Область <select id="area">'
             '<option value="">Все этапы</option><option value="scene">Замечания по событиям</option>'
             '<option value="dialogue">Реплики</option><option value="visual">Эффекты</option>'
             '<option value="damage">Урон</option><option value="sound">Сигналы</option>'
             '<option value="npc">Исчезновение NPC</option><option value="failed">Провал прогона</option>'
             '<option value="gap">Цель перед действием</option>'
             '<option value="stale">Осталась TravelTo</option>'
             '<option value="tracker">Трекер</option></select></label> <span id="count"></span>']
    levels = {"mismatch": "Расхождение", "review": "Проверить в игре", "client": "Данные клиента", "lead": "Гипотеза"}
    for row in sorted(rows, key=lambda r: (r["result"] == "Passed", not r["staleTravel"], not r["sceneReview"], not r["review"], r["name"])):
        mid = row["id"]
        e = evidence[mid]
        title = f"{mid} · {row['name']} · {factions.get(row['faction'], row['faction'])}"
        info = " · ".join(labels.get(f, f) for f in e["findings"])
        scene = e["scene"]
        areas = {issue["area"] for issue in scene["issues"]}
        if areas:
            areas.add("scene")
        if row["result"] != "Passed":
            areas.add("failed")
        if info:
            areas.add("tracker")
        if e["trackerGaps"]:
            areas.update(("tracker", "gap"))
        if row["staleTravel"]:
            areas.add("stale")
        if not areas:
            info = "Без замечаний по проверенным правилам" if e["chain"] or e["mission"] else "Нет явных сравнений objective_key"
        parts.append(f'<details id="m{mid}" data-review="{int(bool(areas))}" data-area="{" ".join(sorted(areas))}"><summary><b>{escape(title)}</b>'
                     f'<small>{escape(info)}</small>')
        for issue in scene["issues"]:
            parts.append(f'<small>{levels[issue["level"]]} · {escape(issue["message"])}</small>')
        for gap in e["trackerGaps"]:
            parts.append(f'<small>{escape(describe(gap))}</small>')
        parts.append("</summary>")
        if not scene["available"]:
            parts.append("<p>В этом журнале нет данных о событиях сцены.</p>")
        for call in scene["conversations"]:
            keys = ", ".join(call["keys"]) or "условие не определено"
            if not call["id"]:
                parts.append("ID диалога не определяется статически<br>")
                continue
            parts.append(escape(f"Диалог {call['id']} · {keys} · текст {call['texts']} · звук {call['sounds']}") + "<br>")
        if scene["events"]:
            for event in scene["events"]:
                if event["kind"] == "hit":
                    parts.append(f'<div>Удар · {escape(event["phase"])} · применено {event["applied"]:.2f} · '
                                 f'осталось {event["remaining"]:.2f} HP</div>')
            log = [json.dumps(item, ensure_ascii=False) for item in scene["events"] if item["kind"] != "start"]
            if log:
                parts.append("<b>События сцены</b><pre>" + escape("\n".join(log)) + "</pre>")
        if e["visit"]:
            parts.append(f'<p>Тип объекта {e["visit"]["typeID"]} · Типы в графе {e["graphTypes"]}</p>')
        for field, label in [("mission", "Миссия"), ("chain", "Цепочка")]:
            if not e[field + "Graph"]:
                continue
            parts.append(f"<b>{label} · граф {e[field + 'Graph']}</b>")
            for key, tests in sorted(e[field].items()):
                actions = sorted({a for test in tests for a in test["possible"]})
                parts.append("<div>" + escape(key + (" → " + ", ".join(actions) if actions else "")) + "</div>")
        parts.append("<pre>" + escape("\n".join(e["events"])) + "</pre></details>")
    parts.append("""<script>
const q=document.querySelector('#query'),area=document.querySelector('#area');
function filter(){
 let n=0;
 for(const d of document.querySelectorAll('details')){
  d.hidden=(area.value && !d.dataset.area.split(' ').includes(area.value)) || !d.textContent.toLowerCase().includes(q.value.toLowerCase());
  if(!d.hidden)n++;
 }
 document.querySelector('#count').textContent='Показано '+n;
}
q.oninput=area.onchange=filter;filter();
const stage=document.getElementById(location.hash.slice(1));
if(stage && stage.tagName==='DETAILS'){stage.open=true;stage.scrollIntoView();}
</script></html>""")
    (output / "index.html").write_text("\n".join(parts), encoding="utf-8")


def audit(db, trx, output):
    content = json.loads((ROOT / "src/Eden.World/Agents/career-missions-3662168.json").read_text(encoding="utf-8"))
    definitions = {m["missionId"]: m for m in content["missions"]}
    ids = set(definitions)
    if content["build"] != BUILD or len(ids) != 180:
        raise ValueError("Unexpected career manifest")
    results = read_trx(trx, ids)

    @lru_cache(None)
    def record(dataset, key):
        row = db.execute("SELECT Data FROM SourceRecord WHERE Dataset=? AND Key=?", ("client/" + dataset, str(key))).fetchone()
        if not row:
            raise ValueError(f"Missing client/{dataset}/{key}")
        return json.loads(row[0])

    missions = {mid: record("missions", mid) for mid in ids}
    hotels = career_events.hotel_names(definitions, missions, record)
    rows, evidence = [], {}
    for mid in sorted(ids):
        mission = missions[mid]
        cid = mission["clientObjectives"]["objectiveChainID"]
        chain = record("objectivechains", cid)
        gid = mission.get("nodeGraphID")
        shared = chain["nodeGraph"]
        reachable = set()
        direct, approach = branches(record("nodegraphs", gid), mid, reachable) if gid else ({}, [])
        common, _ = branches(record("nodegraphs", shared), mid)
        target = visit_target(definitions[mid], mission, record)
        outcome, lines = results[mid]
        samples = trace(lines)
        gaps = room_gaps(lines)
        findings = compare(mission, direct, common, lines, samples, target, approach) if outcome == "Passed" else ["pilot-failed"]
        scene = career_events.inspect(mid, mission, definitions[mid], lines, samples, record, reachable, direct, hotels)
        name = next((s.split(" ", 2)[2] for s in lines if s.startswith("Accepted ")), "")
        rows.append(dict(id=mid, name=name, faction=mission.get("factionID"), chain=cid, missionGraph=gid,
                         chainGraph=shared, result=outcome, visitType=target["typeID"] if target else "",
                         graphTypes=" ".join(map(str, approach)), review=" | ".join(findings),
                         trackerGaps=" | ".join(map(describe, gaps)),
                         staleTravel=any(gap["actual"] == "TravelTo" for gap in gaps),
                         missionKeys=" ".join(sorted(direct)), chainKeys=" ".join(sorted(common)),
                         sceneRecorded=scene["available"], sceneReview=" | ".join(sorted({i["code"] for i in scene["issues"]})),
                         observed=" > ".join(s["key"] for s in samples)))
        evidence[mid] = dict(mission=direct, chain=common, trace=samples, scene=scene, findings=findings, trackerGaps=gaps,
                             events=[line for line in lines if not line.startswith("Audit ")],
                             visit=target, graphTypes=approach, missionGraph=gid, chainGraph=shared)
    summary = dict(build=BUILD, scene=career_events.summarize(evidence), stages=len(rows), passed=sum(r["result"] == "Passed" for r in rows),
                   missionGraphs=len({r["missionGraph"] for r in rows if r["missionGraph"]}),
                   chainGraphs=len({r["chainGraph"] for r in rows}),
                   withMissionGraph=sum(bool(r["missionGraph"]) for r in rows),
                   withListeners=sum(bool(r["missionKeys"] or r["chainKeys"]) for r in rows),
                   samples=sum(len(e["trace"]) for e in evidence.values()),
                   trackerGapStages=sum(bool(e["trackerGaps"]) for e in evidence.values()),
                   staleTravelStages=sum(r["staleTravel"] for r in rows),
                   arguments=sum("args" in s for e in evidence.values() for s in e["trace"]),
                   review=sum(bool(r["review"]) for r in rows),
                   findings=Counter(f for e in evidence.values() for f in e["findings"]))
    output.mkdir(parents=True, exist_ok=True)
    with (output / "stages.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0], delimiter=";")
        writer.writeheader()
        writer.writerows(rows)
    with (output / "scene-review.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["id", "name", "area", "level", "code", "message"], delimiter=";")
        writer.writeheader()
        for row in rows:
            for issue in evidence[row["id"]]["scene"]["issues"]:
                writer.writerow(dict(id=row["id"], name=row["name"], **issue))
    for filename, data in [("summary", summary), ("evidence", evidence)]:
        (output / (filename + ".json")).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    write_report(output, rows, evidence, summary)
    print(json.dumps(summary, indent=2))
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--trx", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with closing(sqlite3.connect(args.catalog.resolve(strict=True).as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        report = audit(db, args.trx, args.output)
    if report["scene"]["recorded"] not in (0, 180) or report["scene"]["population"] not in (0, 180):
        raise SystemExit("Incomplete or mixed scene telemetry")
    if report["passed"] != 180 or report["findings"].get("incomplete-trace"):
        raise SystemExit("Failed or incomplete virtual pilot run")
