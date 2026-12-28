"""Compare the last tracker reply before each action, within one room entry."""
import json
import re


def room_gaps(lines):
    gaps = []
    room = key = args = None
    for raw in lines:
        line = raw.strip()
        if match := re.fullmatch(r"Room (\d+)", line):
            room = int(match[1])
            key = args = None
        elif room is None:
            continue
        elif line.startswith("Tracker "):
            key, args = line[8:], None
        elif line.startswith("Arguments "):
            try:
                args = json.loads(line[10:])
            except ValueError:
                args = None
        elif line == "Turn-in":
            room = None
        else:
            gate = re.fullmatch(r"Gate (\d+)", line)
            if gate:
                expected = "GoToGate"
            elif line == "Visit":
                expected = "Approach"
            elif line.startswith("Lesson "):
                expected = "dunTriggerEffectActivated"
            elif (line.startswith(("Kills ", "Loot ")) or line in ("Mined", "Salvaged", "Hacked")) and key == "TravelTo":
                expected = "room-objective"
            else:
                continue
            wrong_id = gate and key == expected and args is not None and (
                not isinstance(args, list) or not args or str(args[0]) != gate[1])
            if key != expected or wrong_id:
                gaps.append(dict(room=room, expected=expected, actual=key,
                                 reason="wrong-id" if wrong_id else "missing" if key else "no-sample"))
            if gate:
                room = None
    return gaps


def describe(gap):
    prefix = f"Комната {gap['room']} · {gap['expected']}"
    if gap["expected"] == "room-objective":
        return f"Комната {gap['room']} · во время действия осталась TravelTo"
    if gap["reason"] == "wrong-id":
        return prefix + " указывает на другие ворота"
    if gap["reason"] == "no-sample":
        return prefix + " не проверено, нет замера в комнате"
    return prefix + " отсутствует перед действием, трекер выдал " + gap["actual"]
