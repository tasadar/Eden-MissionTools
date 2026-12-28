import os
"""Read the indexed Tranquility attempts without running OCR or exposing capture text."""
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

MANIFEST = Path(os.environ.get("EDEN_AUDIT_TREE", Path(__file__).resolve().parents[3] / "Server")) / "src/Eden.World/Agents/career-missions-3662168.json"
# Verified identities in INDEX.md and TQ-004/comparison.md. Agent and location also need OCR evidence.
AGENTS = {("Navai Mosten", "Deepari"): 3019469}
# English item names from the build 3662168 catalog. Only a granted-item observation selects a type.
GIFTS = {"Crucifier": 2161, "Civilian Warp Disruptor": 32459, "Civilian Small Remote Armor Repairer": 32469}
FRAME = re.compile(r"frames/(\d{13})\.jpg")
DESTROY = re.compile(r"Destroy (\d+)/(\d+)")
LABEL = re.compile(r"(.+?) \((\d+) of (\d+)\), (.+?)(?: \((\d+)\))?, (\d+)")


class Unsupported(ValueError):
    """Only these curated diagnostic messages can be included in the exported report."""


def _read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _stamp(event):
    match = FRAME.fullmatch(event.get("frame") or "")
    return int(match[1]) if match else 0


def _link(event):
    return f"play.html#{_stamp(event)}" if _stamp(event) else "events.json"


def _observe(row, metric, value, events):
    row["observed"][metric] = value
    row["evidence"][metric] = list(dict.fromkeys(_link(e) for e in events))


def _identity(row, definitions, label, events):
    matched = LABEL.fullmatch(label)
    if not matched:
        raise Unsupported("Нет однозначной привязки в INDEX.md")
    title, stage, length, agent, explicit, mid = matched.groups()
    row.update(title=title, stage=int(stage), agent=agent, missionId=int(mid))
    if int(mid) not in definitions:
        raise Unsupported("Задание отсутствует в карьерном каталоге")
    # Use the manifest only for identity, never to supply an observation.
    mission = definitions[int(mid)]
    root = mission["chain"]["rootMissionId"]
    chain = []
    current = root
    while current and current not in chain:
        chain.append(current)
        current = definitions[current]["chain"].get("nextMissionId")
    if current or len(chain) != int(length) or not 1 <= int(stage) <= len(chain) or chain[int(stage) - 1] != int(mid):
        raise Unsupported("Проверьте номер этапа и цепочку в индексе")
    row["root"] = root
    ocr = [e for e in events if e["source"] == "OCR"]
    known = {(name, place): num for (name, place), num in AGENTS.items()
             if name == agent or (explicit and num == int(explicit))}
    agent_id = int(explicit) if explicit else next(iter(known.values()), None)
    if not agent_id or agent_id not in mission["fixedAgentIds"]:
        raise Unsupported("Агент отсутствует в списке агентов этого задания")
    if known and not any(name == agent and agent_id == num and any(place in e["text"] for e in ocr)
                         for (name, place), num in known.items()):
        raise Unsupported("Имя агента, его ID или место противоречат известной привязке")
    pattern = re.compile(rf"(?<!\w){re.escape(agent)}(?!\w)")
    agent_proof = next((e for e in ocr if pattern.search(e["text"])), None)
    if not agent_proof:
        raise Unsupported("Имя агента не подтверждено на экране")
    row["agentId"] = agent_id
    full = f"{title} ({stage} of {length})".casefold()
    proof = next((e for e in ocr if e["kind"] in {"offer", "goals", "dialog"} and full in e["text"].casefold()), None)
    if not proof:
        raise Unsupported("Название и этап не подтверждены в окне миссии")
    row["evidence"]["identity"] = [_link(proof), _link(agent_proof)]


def _events(folder, capture):
    start, end = capture["start"], capture["end"]
    if not (0 < start < end and capture["frames"] > 0):
        raise Unsupported("Попытка не завершена")
    selected = []
    for event in _read(folder / "events.json"):
        time = datetime.fromisoformat(event["time"])
        if not time.tzinfo or not start <= time.timestamp() <= end:
            continue
        if _stamp(event) and not int(start * 1000) <= _stamp(event) <= int(end * 1000):
            continue
        if "pid" in event and event["pid"] != capture.get("pid"):
            continue
        selected.append(event)
    return sorted(selected, key=lambda e: datetime.fromisoformat(e["time"]))


def _general(event, tabs, legacy):
    """Require agreement about the active view. Never count reappearing rows as spawns."""
    if not re.match(r"Overview \(General:\s*General\b", event["text"], re.I):
        return False
    if legacy:
        return True
    stamp = _stamp(event)
    if event.get("tab") != "General" or not event.get("segment"):
        return False
    span = next((s for s in tabs.get("spans", []) if s["start"] <= stamp <= s["end"]), None)
    if not span or span["tab"] != "General" or span["id"] != event["segment"]:
        return False
    if span.get("profile") and span["profile"] != event.get("profile"):
        return False
    header = tabs.get("headers", {}).get(str(stamp))
    return not header or (header[0] == "General" and header[1].split(" - ")[0] == "General")


def _group(event, types):
    # Name and Type can be identical. Count one line, not both strings. A selected item or
    # trailing label without a distance is not another target. Distance is never a spawn radius.
    group = Counter()
    for line in event["text"].split("|"):
        if not re.search(r"\d\s*(?:km|m)\s+", line):
            continue
        found = [name for name in types if name in line]
        if found:
            group[max(found, key=len)] += 1
    return tuple(sorted(group.items()))


def _overview(row, root, events, summary, legacy, tracker):
    folder = root / "Samples" / row["run"]
    if not legacy:
        layout = _read(folder / "layout.json")
        if not {"name", "type", "distance"} <= set(layout["headers"]) or layout["matched"] < 2:
            raise Unsupported("Недостаточная калибровка Overview")
    tabs = {} if legacy else _read(folder / "tabs.json")
    types = set(_read(root / "career-types.json").values())
    frames = list({e["frame"]: e for e in events if e["source"] == "OCR" and e["kind"] == "overview"
                   and _stamp(e) and _general(e, tabs, legacy)}.values())
    groups = {e["frame"]: _group(e, types) for e in frames}
    # peakFrames are only candidate timestamps. Read the actual rows, not the recorder's
    # comparison verdict, expected group or inferred types.
    peak_frames = summary.get("derived", {}).get("comparison", {}).get("peakFrames", [])
    candidates = [e for e in frames if not peak_frames or e["frame"] in peak_frames]
    counts = Counter((e.get("segment"), e.get("profile"), groups[e["frame"]]) for e in candidates)
    size = max((sum(dict(k[2]).values()) for k in counts), default=0)
    peaks = [key for key in counts if size and sum(dict(key[2]).values()) == size]
    if len({k[2] for k in peaks}) > 1:
        row["notes"].append("На максимуме видны разные составы группы, однозначной сверки нет")
    elif peaks and max(counts[k] for k in peaks) >= 2:
        best = max(peaks, key=counts.get)
        matches = [e for e in candidates if (e.get("segment"), e.get("profile"), groups[e["frame"]]) == best]
        # Prefer the first stable post-warp view over a long-distance observation while landing.
        landings = [_stamp(e) for e in events if e["source"] == "LogLite" and "StopWarpIndication" in e["text"]]
        landed = [e for e in matches if any(0 <= _stamp(e) - t <= 3000 for t in landings)]
        _observe(row, "peakGroup", dict(best[2]), (landed[:1] + matches[:2]))
    else:
        row["notes"].append("Состав группы не подтверждён повторными кадрами General")
    if legacy or summary["inputs"].get("gamelog.txt"):
        _waves(row, tracker, events, groups)
    return frames


def _waves(row, tracker, events, groups):
    total = 0
    sizes, proof = [], []
    for e in tracker:
        match = DESTROY.fullmatch(e["text"])
        if not match or int(match[2]) == total:
            continue
        count, new_total = map(int, match.groups())
        if not count or new_total - total != count or count != sum(dict(groups.get(e["frame"], ())).values()):
            return
        sizes.append(count)
        proof.append(e)
        total = new_total
    bounty = [e for e in events if e["source"] == "GameLog" and e["kind"] == "bounty"]
    if sizes and len(bounty) == total and row["observed"].get("completed"):
        _observe(row, "waves", sizes, proof + [bounty[-1]])
        row["notes"].append("Волны рассчитаны по росту счётчика целей и сверены с Overview и числом bounty")


def _effects(row, events, frames, completed):
    combat = [e for e in events if e["source"] == "GameLog" and e["kind"] == "combat"]
    repairs = [e for e in combat if e.get("effect") == "remoteRepair" and e.get("repairDirection") == "to"
               and e.get("layer") == "armor" and e.get("counterpart")]
    disrupt = [e for e in combat if e.get("effect") == "warpDisruptionAttempt" and e.get("target")]
    if repairs and not disrupt:
        first = repairs[0]
        target = first["counterpart"]
        if any(e["counterpart"] != target for e in repairs):
            return
        _observe(row, "effect", "repair", [first])
        _observe(row, "repairHp", int(first["hp"]), [first])
        total = sum(int(e["hp"]) for e in repairs)
        row["notes"].append(f"Первый ремонт сравнивается отдельно. Всего восстановлено {total} HP.")
        if completed and len(repairs) > 1 and _stamp(first) < _stamp(completed) < _stamp(repairs[1]):
            _observe(row, "creditedAfterFirstCycle", True, [first, completed, repairs[1]])
    elif disrupt and not repairs:
        first = disrupt[0]
        target = first["target"]
        _observe(row, "effect", "disrupt", [first])
        row["notes"].append("В журнале отмечена попытка дизрапции, зачёт проверяется отдельно по трекеру")
    else:
        return
    if not completed:
        return
    # Match the target across the objective change only within the same General segment.
    end = _stamp(completed)
    before = [e for e in frames if _stamp(e) < end and target in e["text"]]
    if before:
        previous = before[-1]
        following = next((e for e in frames if e.get("segment") == previous.get("segment")
                          and e.get("profile") == previous.get("profile") and target in e["text"]
                          and end < _stamp(e) <= end + 5000), None)
        if following:
            _observe(row, "retainedTarget", True, [previous, completed, following])


def _offers(row, events, summary, legacy):
    offers = [e for e in events if e["source"] == "OCR" and e["kind"] in {"offer", "dialog"}]
    if legacy:
        # Legacy cards show a separate heading above each amount. Require repeated OCR.
        cards = {}
        for e in offers:
            if "Bonus Rewards" not in e["text"]:
                continue
            parts = e["text"].replace("Ø", "0").split("Bonus Rewards")
            amounts = [re.findall(r"\b(\d{1,3}(?: \d{3})+) ISK\b", text) for text in parts]
            if len(amounts) == 2 and all(len(a) == 1 for a in amounts):
                key = tuple(int(a[0].replace(" ", "")) for a in amounts)
                cards.setdefault(key, []).append(e)
        if len(cards) == 1:
            (amounts, proof), = cards.items()
            if len(proof) >= 2:
                _observe(row, "rewardIsk", amounts[0], proof[:2])
                _observe(row, "bonusIsk", amounts[1], proof[:2])
        return
    frames = {e["frame"] for e in offers}
    for card in summary["measured"].get("rewards", {}).get("offerEvidence", []):
        if card.get("frame") not in frames:
            continue
        raw = card.get("raw", "")
        if "Granted Items" in raw:
            for name, kind in GIFTS.items():
                if f"1 x {name}" in raw and "giftTypeId" not in row["observed"]:
                    _observe(row, "giftTypeId", kind, [card])
        # Unequal amounts cannot be attributed by OCR order alone. These two column
        # layouts were checked on the specific frames linked from TestViewer/PAYOUTS.md.
        amounts = card.get("iskInReadingOrder", [])
        if ("bonusIsk" in row["observed"] or "Bonus Rewards" not in raw
                or not all(type(a) is int and a >= 0 for a in amounts)):
            continue
        if len(amounts) == 2 and (amounts[0] == amounts[1] or (row["run"], _stamp(card)) == ("TQ-004", 1798314085995)):
            _observe(row, "rewardIsk", amounts[0], [card])
            _observe(row, "bonusIsk", amounts[1], [card])
        elif len(amounts) == 1 and (row["run"], _stamp(card)) == ("TQ-005", 1798318829591):
            _observe(row, "bonusIsk", amounts[0], [card])


def _attempt(root, row, label, definitions):
    folder = root / "Samples" / row["run"]
    capture = _read(folder / "capture.json")
    events = _events(folder, capture)
    _identity(row, definitions, label, events)
    legacy = row["run"] == "TQ-001" and not (folder / "summary.json").exists()
    if legacy:
        row["notes"].append("Старый формат, наблюдения восстановлены из events.json без нового OCR")
        summary = {}
    else:
        summary = _read(folder / "summary.json")
        if summary["run"] != row["run"] or summary["derived"]["comparison"]["missionId"] != row["missionId"]:
            raise Unsupported("Сводка относится к другой попытке или миссии")
        if summary["measured"]["frames"] != capture["frames"] or summary["measured"]["events"] != len(events):
            raise Unsupported("Сводка и события расходятся по числу кадров или событий")
    inputs = summary.get("inputs", {})
    tracker = [e for e in events if e["source"] == "Tracker" and e["kind"] == "objective"]
    if not tracker:
        raise Unsupported("Нет наблюдений трекера")
    tracker = [dict(e, text="Activate Gate") if e["text"] == "Use Gate" else e for e in tracker]
    objectives = [e for e in tracker if e["text"] in {"Travel to Site", "Activate Gate", "Destroy", "Activate Module", "Talk to Agent",
                                                       "Approach", "Complete Mission"} or DESTROY.fullmatch(e["text"])]
    if not objectives:
        raise Unsupported("Цели трекера не распознаны")
    if len(objectives) == len(tracker):
        _observe(row, "objectives", [e["text"] for e in objectives], objectives)
    else:
        _observe(row, "knownObjectives", [e["text"] for e in objectives], objectives)
        row["notes"].append("Последовательность целей содержит неизвестные действия, нужна ручная сверка")
    completed = next((e for e in objectives if e["text"] == "Complete Mission"), None)
    if completed:
        _observe(row, "completed", True, [completed])
    else:
        row["notes"].append("Зачёт цели не зафиксирован")
    gates = [e for e in events if e["source"] == "LogLite" and "Acceleration Gate activated" in e["text"]]
    warp = next((e for e in events if e["source"] == "LogLite" and "StopWarpIndication" in e["text"]
                 and completed and _stamp(objectives[0]) <= _stamp(e) <= _stamp(completed)), None)
    if gates:
        _observe(row, "gates", len(gates), gates)
    elif (inputs.get("loglite.txt") and warp and objectives[0]["text"] == "Travel to Site"
          and not any(e["text"] == "Activate Gate" for e in objectives)):
        _observe(row, "gates", 0, [objectives[0], warp, completed])
    else:
        row["notes"].append("Нет надёжных данных об активациях ворот")
    try:
        frames = _overview(row, root, events, summary, legacy, tracker)
    except (OSError, KeyError, ValueError, TypeError, IndexError):
        row["notes"].append("Недостаточно данных для сверки Overview")
        frames = []
    if legacy or inputs.get("gamelog.txt"):
        _effects(row, events, frames, completed)
    else:
        row["notes"].append("Нет журнала боя")
    _offers(row, events, summary, legacy)
    row["usable"] = True


def load_runs(root: Path) -> list[dict]:
    """One result per indexed TQ recording. No directory scan or cross-attempt aggregation."""
    root = Path(root)
    manifest = _read(MANIFEST)
    definitions = {m["missionId"]: m for m in manifest["missions"]}
    entries = {}
    for line in (root / "INDEX.md").read_text(encoding="utf-8-sig").splitlines():
        match = re.match(r"^\|\s*(TQ-\d+)\b[^|]*\|\s*([^|]*)\|", line)
        if match:
            entries.setdefault(match[1], []).append(match[2].strip())
    runs = []
    for name, labels in sorted(entries.items()):
        row = dict(run=name, missionId=None, agentId=None, root=None, stage=None, title="", agent="",
                   usable=False, notes=[], observed={}, evidence={})
        runs.append(row)
        try:
            if len(labels) != 1:
                raise Unsupported("Повторное имя в INDEX.md")
            _attempt(root, row, labels[0], definitions)
        except (OSError, KeyError, ValueError, TypeError, IndexError, AttributeError, OverflowError) as error:
            row["observed"].clear()
            row["evidence"].clear()
            row["notes"].append(str(error) if isinstance(error, Unsupported) else "Нет полных или корректных данных попытки")
    return runs
