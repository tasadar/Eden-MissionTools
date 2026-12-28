"""Compare indexed Tranquility attempts with Server's agent-specific virtual-pilot TRX."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from difflib import SequenceMatcher
from itertools import groupby
import json
import math
from pathlib import Path
import re
import sqlite3
import sys
import xml.etree.ElementTree as ET

from recorder_report import write_report
from tracker_checks import describe, room_gaps


METHOD = "Eden.Protocol.Tests.Agents.CareerAuditTests.VirtualPilotReplaysRecorderStage"
CASE = re.compile(re.escape(METHOD) + r"\(missionId: (\d+), agentId: (\d+)\)")
# MissionTrackingWire.cs. Only compare the action label visible in the client.
OBJECTIVES = {"TravelTo": "Travel to Site", "GoToGate": "Activate Gate", "DestroyAll": "Destroy",
              "Destroy": "Destroy", "Approach": "Approach", "dunTriggerEffectActivated": "Activate Module",
              "TalkToAgent": "Talk to Agent", "AllObjectivesComplete": "Complete Mission"}
FIELDS = {
    "objectives": ("Этапы трекера", "Соседние повторы и счётчики свёрнуты. Оба источника фиксируют отдельные моменты."),
    "gates": ("Активации ворот", "Сравниваем успешные активации в сценарии и отметки в журнале."),
    "peakGroup": ("Состав группы", "Крупнейшая наблюдаемая группа. Обзор игрока зависит от вкладки и дистанции."),
    "waves": ("Размер волн", "Порядок появления NPC. Состав и момент срабатывания проверяются отдельно."),
    "shipLost": ("Потеря корабля", "Проверяется сам факт потери корабля."),
    "effect": ("Действие модуля", "Событие активации само по себе не доказывает зачёт цели."),
    "creditedAfterFirstCycle": ("Зачёт после первого цикла", "Сопоставляется состояние цели после первого применения."),
    "retainedTarget": ("Цель осталась после зачёта", "TQ показывает объект в обзоре. Eden проверяет его наличие в мире."),
    "repairHp": ("Первый ремонт, HP", "Оценка зависит от дальности, оснащения и округления в журнале."),
    "giftTypeId": ("Выдача при принятии, тип", "Тип предмета по условиям миссии."),
    "rewardTypeId": ("Награда, тип", "Тип предмета за сдачу."),
    "rewardIsk": ("Награда, ISK", "Условия предложения до налогов, без бонуса и наград за NPC."),
    "bonusIsk": ("Бонус, ISK", "Условия предложения до налогов."),
    "completed": ("Выполнение цели", "Готовность к сдаче. Фактическое получение награды не проверяется."),
}
REQUIRED = {"objectives", "gates", "peakGroup", "waves", "completed"}
EVIDENCE = re.compile(r"(?:play\.html#(\d{13})|frames/(\d{13})\.jpg|(?:findings|comparison|overview)\.md|"
                      r"report\.html|(?:summary|combat|events)\.json)")


def positive(value):
    return type(value) is int and value > 0


def key(data):
    return data.get("missionId"), data.get("agentId")


def eligible(run):
    return run.get("usable") is True and all(map(positive, (*key(run), run.get("root"), run.get("stage"))))


def valid_groups(groups):
    seen = set()
    if not isinstance(groups, list):
        return False
    for group in groups:
        if (not isinstance(group, dict) or not positive(group.get("room")) or type(group.get("wave")) is not int
                or group["wave"] < 0 or not isinstance(group.get("types"), list)
                or not group["types"] or not all(map(positive, group["types"]))):
            return False
        ids = group["room"], group["wave"]
        if ids in seen:
            return False
        seen.add(ids)
    return True


def valid_telemetry(pilot):
    if not isinstance(pilot, dict) or type(pilot.get("schema")) is not int or pilot["schema"] != 1:
        return False
    if not all(map(positive, (*key(pilot), pilot.get("root"), pilot.get("stage")))):
        return False
    if not valid_groups(pilot.get("groups")) or type(pilot.get("gates")) is not int or pilot["gates"] < 0:
        return False
    if not isinstance(pilot.get("objectives"), list) or not pilot["objectives"]:
        return False
    if not all(isinstance(s, str) and s for s in pilot["objectives"]):
        return False
    for field in ("creditedAfterFirstCycle", "retainedTarget", "shipLost"):
        if pilot.get(field) is not None and type(pilot[field]) is not bool:
            return False
    for field in ("rewardIsk", "bonusIsk", "repairHp", "giftTypeId", "rewardTypeId"):
        val = pilot.get(field)
        if val is not None and (type(val) not in (int, float) or not math.isfinite(val)):
            return False
    return pilot.get("completed") is True and pilot.get("effect") in (None, "disrupt", "repair")


def read_trx(path):
    pilots = {}
    try:
        cases = ET.parse(path).iterfind(".//{*}UnitTestResult")
    except (OSError, ET.ParseError):
        return pilots, "Файл TRX отсутствует или повреждён."
    for case in cases:
        match = CASE.fullmatch(case.get("testName", ""))
        if not match:
            continue
        pair = tuple(map(int, match.groups()))
        if pair in pilots:
            pilots[pair] = "Для задания и агента в TRX есть несколько попыток. Нужен однозначный результат."
            continue
        if case.get("outcome") != "Passed":
            pilots[pair] = "Тест виртуального пилота не пройден. Проверьте TRX."
            continue
        lines = (case.findtext(".//{*}StdOut") or "").splitlines()
        try:
            line, = [v.strip()[9:] for v in lines if v.strip().startswith("Recorder ")]
            pilot = json.loads(line)
            if not valid_telemetry(pilot) or key(pilot) != pair:
                raise ValueError
            pilot["roomGaps"] = room_gaps(lines)
            pilots[pair] = pilot
        except (ValueError, OverflowError):
            pilots[pair] = "Не найден единственный корректный результат Recorder для этого теста."
    return pilots, None if pilots else "В TRX нет прогонов VirtualPilotReplaysRecorderStage."


def npc_observations(groups, catalog):
    """Eden waves use mission-wide indices. Never pool separate waves or rooms into one peak."""
    if not groups:
        return None, None, "У виртуального пилота нет наблюдений групп NPC."
    sizes = [len(g["types"]) for g in groups]
    peaks = []
    for group in groups:
        types = group["types"]
        if len(types) != max(sizes):
            continue
        names = Counter()
        for tid in types:
            row = catalog.execute("SELECT Name FROM ItemType WHERE Id=?", (tid,)).fetchone()
            if not row or not row[0]:
                return None, sizes, f"В каталоге нет имени NPC для типа {tid}."
            names[row[0]] += 1
        peaks.append(dict(names))
    if any(p != peaks[0] for p in peaks):
        return None, sizes, "У нескольких крупнейших групп разный состав."
    return peaks[0], sizes, None


def tracker(values):
    if not values:
        return None
    labels = [OBJECTIVES.get(v, re.sub(r"^Destroy \d+/\d+$", "Destroy", v)) for v in values]
    return [label if label in OBJECTIVES.values() else "Неизвестное действие" for label, _ in groupby(labels)]


def evidence(paths):
    result = []
    for path in paths or []:
        match = EVIDENCE.fullmatch(path)
        if not match:
            continue
        ref = {"path": path}
        stamp = match[1] or match[2]
        if stamp:
            date = datetime.fromtimestamp(int(stamp) / 1000, tz=timezone.utc).astimezone()
            ref.update(frame=stamp, time=date.isoformat(timespec="milliseconds"))
        result.append(ref)
    return result


def missing_steps(expected, actual):
    """Keep repeated objectives and tolerate extra intermediate samples from Eden."""
    replies = iter(actual)
    if all(action in replies for action in expected):
        return []
    deficits = Counter(expected) - Counter(actual)
    gaps = []
    for op, start, end, _, _ in SequenceMatcher(None, expected, actual, autojunk=False).get_opcodes():
        if op in ("delete", "replace"):
            for i in range(start, end):
                action = expected[i]
                gap = dict(step=i + 1, action=action)
                if deficits[action]:
                    deficits[action] -= 1
                else:
                    gap["order"] = True
                gaps.append(gap)
    return gaps


def compare(run, pilot, catalog):
    item = {k: run.get(k) for k in ("run", "title", "agent", "agentId", "missionId", "stage", "root", "notes")}
    observed = run.get("observed", {})
    if not eligible(run):
        pilot = "Запись не прошла проверку исходных данных или идентичности задания."
    elif isinstance(pilot, dict) and any(pilot.get(k) != run.get(k) for k in ("root", "stage", "missionId", "agentId")):
        pilot = "Задание, агент, цепочка или этап в TRX не совпадают с записью."
    item["error"] = None if isinstance(pilot, dict) else (pilot or "Нет прогона для этого задания и агента.")
    values = {}
    group_note = None
    if not item["error"]:
        values = {k: pilot.get(k) for k in FIELDS}
        values["peakGroup"], values["waves"], group_note = npc_observations(pilot["groups"], catalog)
        item["groups"] = [{k: g[k] for k in ("room", "wave", "types")} for g in pilot["groups"]]

    rows = []
    item["trackerGaps"] = []
    for field, (title, info) in FIELDS.items():
        tq, eden = observed.get(field), values.get(field)
        if field not in REQUIRED and tq is None and (eden is None or eden is False or eden == 0):
            continue
        partial = field == "objectives" and tq is None and bool(observed.get("knownObjectives"))
        if partial:
            tq = observed["knownObjectives"]
        if field == "objectives":
            tq, eden = tracker(tq), tracker(eden)
        sources = evidence(run.get("evidence", {}).get("knownObjectives" if partial else field, []))
        status = "insufficient"
        if item["error"]:
            info = item["error"]
        elif tq is None or not sources:
            info = "В записи нет надёжного свидетельства для этой проверки."
        elif eden is None:
            info = group_note if group_note and field in ("peakGroup", "waves") else "Нет замера виртуального пилота."
        elif field == "objectives" and not set(tq + eden).issubset(OBJECTIVES.values()):
            info = "В трекере есть действия без проверенного соответствия."
        elif field == "repairHp":
            status = "match" if math.isclose(tq, eden, abs_tol=0.01) else "insufficient"
        else:
            status = "match" if tq == eden else "review"
        if field == "objectives" and status != "insufficient":
            gaps = missing_steps(tq, eden)
            notes = [f"Шаг {g['step']} · {g['action']} " +
                     ("нарушен порядок" if g.get("order") else "отсутствует в замерах Eden") for g in gaps]
            for gap in pilot.get("roomGaps", []):
                if OBJECTIVES.get(gap["expected"]) in tq and gap["reason"] != "no-sample":
                    gaps.append(gap)
                    notes.append(describe(gap))
            if gaps:
                item["trackerGaps"] = gaps
                status = "gap"
                info = ". ".join(notes)
            elif partial:
                status = "insufficient"
                info = "Распознана только часть целей."
        if status == "review" and field in ("rewardIsk", "bonusIsk"):
            info += " Сумма относится к одной попытке."
        confidence = "limited" if status == "insufficient" else "sampled" if field in (
            "objectives", "peakGroup", "waves", "retainedTarget", "creditedAfterFirstCycle", "repairHp") else "direct"
        rows.append(dict(field=field, title=title, tq=tq, eden=eden, status=status, confidence=confidence,
                         note=info, evidence=sources))
    item["checks"] = rows
    return item


def audit(runs, trx, catalog):
    pilots, problem = read_trx(trx)
    items = [compare(r, pilots.get(key(r)), catalog) for r in runs]
    counts = Counter(row["status"] for item in items for row in item["checks"])
    compared = sum(not r["error"] for r in items)
    coverage = bool(items) and compared == len(items) and all(
        any(c["status"] != "insufficient" for c in r["checks"]) for r in items)
    totals = {s: counts[s] for s in ("match", "review", "insufficient", "gap")}
    return dict(schema=1, summary=dict(attempts=len(items), compared=compared, coverage=coverage, **totals), error=problem, runs=items)


def main(argv=None):
    from recorder_inputs import load_runs

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recorder", type=Path, required=True)
    parser.add_argument("--list-stages", action="store_true")
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--trx", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if not args.list_stages and not (args.catalog and args.trx and args.output):
        parser.error("--catalog, --trx and --output are required for comparison")
    if args.output and args.output.resolve().is_relative_to(args.recorder.resolve()):
        parser.error("Keep reports outside the TestViewer directory")
    runs = []
    for row in load_runs(args.recorder):
        # Regular missions have their own matching workflow. Keep unresolved career runs in the report.
        summary = args.recorder / "Samples" / row["run"] / "summary.json"
        if not eligible(row) and summary.is_file():
            try:
                data = json.loads(summary.read_text(encoding="utf-8-sig"))
                if data.get("run") == row["run"] and (data.get("identity") or {}).get("category") == "regular":
                    continue
            except (OSError, ValueError, AttributeError):
                pass
        runs.append(row)
    if args.list_stages:
        stages = sorted({key(r) for r in runs if eligible(r)})
        if not stages:
            parser.error("No usable indexed TQ attempts")
        print(",".join(f"{mission}:{agent}" for mission, agent in stages))
        return 0
    catalog = args.catalog.resolve(strict=True).as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(catalog, uri=True)) as db:
        data = audit(runs, args.trx, db)
    write_report(args.output, data, args.recorder)
    print(json.dumps(data["summary"], ensure_ascii=False))
    if not data["summary"]["coverage"]:
        return 1
    return 3 if data["summary"]["gap"] else 0


if __name__ == "__main__":
    sys.exit(main())
