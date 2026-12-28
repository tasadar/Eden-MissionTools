"""Build 3662168 career scene checks. Never infer client playback from a server notification."""
from collections import Counter, defaultdict
import json
import math

# Reviewed Explorer entrance bindings from the career baseline and GasSiteGuideExplainsKeyThenProof.
GUIDES = {22052: 124536, 22053: 124439, 22056: 124396, 22055: 124395, 22057: 124397,
          22073: 124488, 22071: 124404, 22074: 124755, 22077: 124756}
# Textual leads from Audit-Missions.py. The localization file does not establish a trigger.
LEADS = {(22066, "arrival"): 124593, (22071, "container"): 124405, (22071, "hack"): 124406}
GATE = 2051
ALARM = "dungeon_trigger_uiwarning01_play"


def read_events(lines):
    room = None
    events = []
    for line in lines:
        if line.startswith("Room "):
            room = int(line.split()[1])
        elif line.startswith("Audit "):
            events.append(dict(json.loads(line[6:]), room=room))
    return events


def conversations(nodes, reachable, listeners, record):
    """Resolve literal conversation calls and mission-specific blackboard writes, without executing the graph."""
    writes = defaultdict(set)
    for key in reachable:
        node = nodes[key]
        params = node.get("nodeParameters", {})
        value = params.get("blackboard_value", {}).get("value")
        if node["nodeType"] == 19 and str(value).isdigit():
            writes[params["blackboard_key"]["value"]].add(int(value))
    triggers = defaultdict(set)
    for name, checks in listeners.items():
        todo = [key for check in checks for key in check["next"]]
        seen = set()
        while todo:
            key = todo.pop()
            if key in seen or key not in reachable:
                continue
            seen.add(key)
            node = nodes[key]
            if node.get("nodeParameters", {}).get("blackboard_key", {}).get("value") == "objective_key":
                continue
            triggers[key].add(name)
            for port, children in node.get("connections", {}).items():
                if port not in ("nodes", "validation", "on_stop"):
                    todo.extend(children)
    calls = []
    for key in sorted(reachable):
        arg = nodes[key].get("atomParameters", {}).get("conversation_id")
        if not arg:
            continue
        if "value" in arg:
            ids = [int(arg["value"])]
        else:
            getter = nodes[arg["connection"]["node"]]
            ids = sorted(writes[getter["nodeParameters"]["blackboard_key"]["value"]])
        for cid in ids or [None]:
            lines = record("conversations", cid)["lines"] if cid else []
            calls.append(dict(node=key, id=cid, keys=sorted(triggers[key]),
                              texts=[line["text"] for line in lines if line.get("text")],
                              sounds=[line["sound"] for line in lines if line.get("sound")]))
    return calls


def dialogue(rooms, events, calls, observed, names, report):
    for rid, room in rooms.items():
        local = [e for e in events if e["room"] == rid]
        tx = [e["text"] for e in local if e["kind"] == "transmission"]
        expected = room.get("messageTextID") if room.get("messageHeaderID") else None
        if tx != ([expected] if expected else []):
            report("dialogue", "mismatch", "room-transmission", f"Комната {rid}, передача {expected}, получено {tx}")
        guides = [e for e in local if e["kind"] == "guide"]
        start = [(e["agent"], e["text"]) for e in guides if e["phase"] == "arrival"]
        if rid in GUIDES and start != [(3015787, GUIDES[rid])]:
            report("dialogue", "mismatch", "room-guide", f"Комната {rid}, ожидается реплика {GUIDES[rid]}, получено {start}")
        for (room_id, phase), text in LEADS.items():
            if rid == room_id and (phase == "arrival" or any(e["kind"] == "hack" for e in local)):
                if not any(e["text"] == text and e["phase"] == phase for e in guides) and text not in tx:
                    report("dialogue", "lead", "guide-candidate", f"Комната {rid}, {phase}, возможная реплика {text}")
    for call in calls:
        if call["id"] and call["keys"] and not observed.intersection(call["keys"]):
            report("dialogue", "lead", "dialogue-key", f"Диалог {call['id']}, не наблюдалось условие {call['keys']}")
        for tid, name in call.get("mentions", {}).items():
            if names and name not in names:
                report("dialogue", "client", "wrong-landmark", f"Текст {tid} называет {name}, цель {', '.join(names)}")


def visuals(definition, events, report):
    for e in events:
        if e["kind"] == "departed":
            report("npc", "mismatch", "npc-disappeared",
                   f"После обновления сцены до боя исчез NPC типа {e['type']} в комнате {e['room']}")
        if e["kind"] == "hack" and e["state"] != 2:
            report("visual", "mismatch", "hacking-state", f"После взлома у контейнера {e['id']} состояние {e['state']}")
        if e["kind"] != "removal":
            continue
        visit = definition.get("careerVisit", {})
        expected = e["phase"] != "visit" or visit.get("removeObject", False)
        effect = e["explode"] or e["terminal"]
        if e["count"] != int(expected) or (not expected and effect):
            report("visual", "mismatch", "removal-count", f"{e['phase']} {e['id']}, число удалений {e['count']}")
        elif expected and not effect:
            report("visual", "review", "no-explosion", f"{e['phase']} {e['id']}, удаление без команды взрыва")


def damage(definition, dungeon, events, report, *, hotel=False):
    ticks = {e["phase"]: e for e in events if e["kind"] == "tick"}
    hits = defaultdict(list)
    messages = defaultdict(list)
    sounds = defaultdict(list)
    for e in events:
        if e["kind"] in ("hit", "combat", "sound"):
            {"hit": hits, "combat": messages, "sound": sounds}[e["kind"]][e["phase"]].append(e)
    visit = definition.get("careerVisit", {})
    hazard = definition.get("careerHazard")
    sacrifice = definition.get("careerSacrifice")
    expected = {}
    if visit:
        expected["visit"] = int(bool(visit.get("thermalDamage") or sacrifice))
        if not sacrifice:
            expected["same-time"] = 0
    if hazard:
        expected.update(hazard=1, cooldown=0, repeat=1)
    if dungeon == GATE:
        # Player observations and EnforcerCareerTests. Slow frames emit one sound, without catching up.
        expected = {"visit": 6, "same-time": 0, "alarm-before": 0, "alarm": 0, "pulse-before": 0, "pulse": 6, "away": 0}
        for phase in expected:
            audio = [(e["dungeon"], e["sound"]) for e in sounds[phase]]
            if audio != ([(GATE, ALARM)] if phase in ("visit", "alarm", "pulse-before") else []):
                report("sound", "mismatch", "alarm", f"Звук ворот в точке {phase}, получено {audio}")
    for phase in sorted(set(expected) | set(hits) | set(messages)):
        group = hits[phase]
        if phase not in ticks or len(group) != expected.get(phase, 0):
            report("damage", "mismatch", "hit-count", f"{phase}, ожидалось {expected.get(phase, 0)}, ударов {len(group)}")
        if len(group) != len(messages[phase]):
            report("damage", "mismatch", "message-count", f"{phase}, ударов {len(group)}, сообщений {len(messages[phase])}")
        for i, hit in enumerate(group):
            applied = hit["applied"]
            if not math.isfinite(applied) or applied <= 0 or hit["source"] != ticks.get(phase, {}).get("source"):
                report("damage", "mismatch", "invalid-hit", f"{phase}, неверный источник или урон {applied}")
            if i and not math.isclose(group[i - 1]["remaining"] - hit["remaining"], applied, abs_tol=1e-6):
                report("damage", "mismatch", "health", f"{phase}, изменение прочности не совпадает с уроном")
            if hit["lost"] != bool(sacrifice):
                report("damage", "mismatch", "ship-loss", f"{phase}, потеря корабля {hit['lost']}")
            if dungeon == GATE and not 8 <= hit["thermal"] * 0.8 <= 15:
                report("damage", "mismatch", "gate-thermal", f"{phase}, вне диапазона для контрольного сопротивления")
            if visit.get("thermalDamage") and hit["thermal"] != visit["thermalDamage"]:
                report("damage", "mismatch", "thermal", f"{phase}, базовый термический урон {hit['thermal']}")
            if hazard and hit["em"] != hazard["electromagneticDamage"]:
                report("damage", "mismatch", "em", f"{phase}, базовый ЭМ-урон {hit['em']}")
        for hit, msg in zip(group, messages[phase]):
            if hit["source"] != msg["source"] or not math.isclose(hit["applied"], msg["damage"], abs_tol=1e-6):
                report("damage", "mismatch", "combat-delta", f"{phase}, боевой журнал расходится с событием урона")
            # Build 3662168 resolves the hotel by source even with owner (2, 0), observed on 3146.
            named_hotel = (hotel and phase == "visit" and msg.get("attack") == "otherPlayer"
                           and 0 < (msg["source"] or 0) == hit["source"] == ticks.get(phase, {}).get("source"))
            if msg["ownerKind"] == 2 and not msg["ownerId"] and not named_hotel:
                report("damage", "review", "zero-owner", "В боевом сообщении ID владельца источника равен нулю")


def hotel_names(definitions, missions, record):
    names = {}
    for mid, definition in definitions.items():
        visit = definition.get("careerVisit")
        if not visit:
            continue
        dungeon = definition.get("dungeonId") or missions[mid]["killMission"]["dungeonID"]
        for room in record("dungeons", dungeon)["rooms"].values():
            for obj in room["objects"].values():
                if obj["objectID"] == visit["objectId"] and obj.get("typeID") == 64184:
                    names[mid] = obj["localName"]
    return names


def inspect(mid, mission, definition, lines, samples, record, reachable, direct, hotels):
    events = read_events(lines)
    issues = []

    def report(area, level, code, message):
        issue = dict(area=area, level=level, code=code, message=message)
        if issue not in issues:
            issues.append(issue)

    if not events:
        return dict(events=[], issues=[], conversations=[], available=False)
    if events[0].get("kind") != "start" or events[0].get("schema") != 1:
        raise ValueError(f"Bad event schema in {mid}")
    dungeon = definition.get("dungeonId") or mission.get("killMission", {}).get("dungeonID")
    if not dungeon:
        params = mission.get("clientObjectives", {}).get("contextParameters", [])
        dungeon = next((p["value"] for p in params if p["key"] == "dungeon_id"), None)
    visited = [int(s.split()[1]) for s in lines if s.startswith("Room ")]
    rooms = {rid: record("dungeons", dungeon)["rooms"][str(rid)] for rid in visited}
    gid = mission.get("nodeGraphID")
    calls = conversations(record("nodegraphs", gid)["nodes"], reachable, direct, record) if gid else []
    if mid in hotels:
        for call in calls:
            for tid in call["texts"]:
                text = record("localization_fsd_en-us", tid)["text"]
                for name in hotels.values():
                    if name in text:
                        call.setdefault("mentions", {})[tid] = name
    dialogue(rooms, events, calls, {s["key"] for s in samples}, {hotels[mid]} if mid in hotels else set(), report)
    visuals(definition, events, report)
    damage(definition, dungeon, events, report, hotel=mid in hotels)
    counts = Counter(e["kind"] for e in events)
    if lines.count("Hacked") != counts["hack"]:
        report("visual", "mismatch", "missing-hack", "Не все взломы имеют обновление состояния контейнера")
    if definition.get("careerVisit") and not any(e.get("phase") == "visit" and e["kind"] == "removal" for e in events):
        report("visual", "mismatch", "missing-visit", "Нет замера удаления у цели")
    if definition.get("careerSacrifice") and not any(e.get("phase") == "ship" for e in events):
        report("visual", "mismatch", "missing-ship", "Нет замера уничтожения корабля")
    killed = sum(int(s.split()[1]) for s in lines if s.startswith("Kills "))
    if events[0].get("population") and killed > counts["offgrid"] + sum(e.get("phase") == "kill" for e in events):
        report("visual", "mismatch", "missing-kill", "Не все уничтожения NPC записаны")
    return dict(events=events, issues=issues, conversations=calls, available=True)


def summarize(evidence):
    scenes = [e["scene"] for e in evidence.values()]
    return dict(
        population=sum(bool(s["events"] and s["events"][0].get("population")) for s in scenes),
        unresolved=sum(not c["id"] for s in scenes for c in s["conversations"]),
        recorded=sum(scene["available"] for scene in scenes),
        flagged=sum(bool(scene["issues"]) for scene in scenes),
        counts=Counter(e["kind"] for scene in scenes for e in scene["events"]),
        stagesByCode=Counter(code for scene in scenes for code in sorted({i["code"] for i in scene["issues"]})),
        stagesByArea=Counter(area for scene in scenes for area in sorted({i["area"] for i in scene["issues"]})),
        conversations=sum(bool(c["id"]) for s in scenes for c in s["conversations"]),
        removals=Counter(e["phase"] for s in scenes for e in s["events"] if e["kind"] == "removal"),
        explosionCommands=sum(e["explode"] or e["terminal"] for s in scenes for e in s["events"] if e["kind"] == "removal"),
    )
