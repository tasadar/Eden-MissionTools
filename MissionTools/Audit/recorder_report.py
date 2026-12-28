"""Local test-viewer comparison. Store only normalized checks and evidence pointers."""
import csv
from collections import Counter
from html import escape
import json
import re


LABELS = {"gap": "Сбой трекера в прогоне", "review": "Сверить", "match": "Совпало", "insufficient": "Мало данных"}
CONFIDENCE = {"limited": "Недостаточно данных", "sampled": "По выборке", "direct": "Прямое наблюдение"}
STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f4f6fa;color:#17233c;font:15px/1.5 system-ui,sans-serif}
main{max-width:1260px;padding:24px;margin:auto}h1,h2,p{margin:0}h1{font-size:clamp(22px,3vw,34px);letter-spacing:-.03em}
h2{font-size:19px}small,.hint{color:#51617b;font-size:13px;display:block}a{color:#1854a2;text-underline-offset:3px}
nav,header,.bar{display:flex;align-items:center;gap:12px;flex-wrap:wrap;justify-content:space-between}
nav{margin:18px 0}.bar{justify-content:flex-start;gap:8px}.alert{padding:10px 18px;background:#ffe4cc;color:#713400}
.eyebrow{font-size:11px;letter-spacing:1.5px;color:#0c607a;font-weight:700;text-transform:uppercase}
section{margin-bottom:20px;background:white;border-radius:12px;border:1px solid #d6deed;overflow:hidden}
.runs{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px;margin:20px 0}
.runs a{color:inherit;text-decoration:none;background:white;border:1px solid #d6deed;padding:12px;border-radius:9px}
.runs a:hover{border-color:#1854a2}.runs strong{display:block;color:#1854a2}section:target{border-color:#1854a2}
header{padding:18px}.scroll{overflow:auto}table{width:100%;border-collapse:collapse;min-width:790px;table-layout:fixed}
td,th{padding:10px 14px;vertical-align:top;text-align:left;border-top:1px solid #e4e9f2;overflow-wrap:anywhere}
th{background:#f6f9fc;color:#526282;font-size:12px}th:first-child{width:22%}th:nth-child(4){width:14%}
td:first-child{font-weight:550}td small{font-weight:400;margin-top:3px}td:last-child{font-size:13px;font-variant-numeric:tabular-nums}
td a{display:block}tr[data-status=review]{background:#fffaef}b{font-variant-numeric:tabular-nums}
tr[data-status=gap]{background:#fff1f1}.gap{color:#941728;background:#ffdcdc}
.gap,.match,.review,.insufficient{padding:4px 8px;border-radius:6px;display:inline-block;font-size:13px}
.match{color:#006143;background:#d9f6e8}.review{color:#833805;background:#ffe9bb}
.insufficient{color:#4d5c74;background:#e8edf5}button{font:inherit;border:1px solid #b9c9de;background:white;
color:#213453;padding:6px 12px;border-radius:8px;cursor:pointer}button[aria-pressed=true]{color:white;background:#193865}
details{padding:8px 18px;background:#f7f9fd}td details{padding:0;background:transparent}summary{cursor:pointer}
@media print{nav{display:none}main{padding:0}tr{break-inside:avoid}table{min-width:0}}
"""
FILTER = """
const buttons = [...document.querySelectorAll('button')];
for (const link of document.querySelectorAll('.runs a')) link.onclick = () => buttons[0].click();
for (const button of buttons) button.onclick = () => {
    for (const other of buttons) other.setAttribute('aria-pressed', other === button);
    for (const section of document.querySelectorAll('section')) {
        const rows = [...section.querySelectorAll('tbody tr')];
        for (const row of rows) row.hidden = !!button.value && button.value !== row.dataset.status;
        section.hidden = rows.every(row => row.hidden);
    }
};
"""


def show(value, field):
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "Да" if value else "Нет"
    if isinstance(value, dict):
        return ", ".join(f"{n} × {name}" for name, n in sorted(value.items()))
    if isinstance(value, list):
        return " → ".join(map(str, value))
    if field.endswith("TypeId"):
        return str(value)
    if field == "repairHp":
        return f"{value:.3f}".rstrip("0").rstrip(".").replace(".", ",")
    if isinstance(value, (float, int)):
        return f"{value:,}".replace(",", " ")
    return {"disrupt": "Дизрапция", "repair": "Ремонт"}.get(value, value)


def safe_cell(value):
    # The CSV can be opened in a spreadsheet. External labels must stay plain text.
    text = str(value)
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


def write_report(folder, data, recorder):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "audit.json").write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with (folder / "checks.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, delimiter=";")
        writer.writerow("run missionId agentId stage field status tq eden evidence confidence note".split())
        for run in data["runs"]:
            for row in run["checks"]:
                sources = " | ".join(ref["path"] for ref in row["evidence"])
                writer.writerow(map(safe_cell, [run["run"], run["missionId"], run["agentId"], run["stage"], row["field"],
                                                row["status"], show(row["tq"], row["field"]), show(row["eden"], row["field"]),
                                                sources, row["confidence"], row["note"]]))
    (folder / "index.html").write_text(render(data, recorder), encoding="utf-8")


def links(folder, sources):
    anchors = []
    for ref in sources:
        name, _, stamp = ref["path"].partition("#")
        url = (folder / name).as_uri() + ("#" + stamp if stamp else "")
        label = name
        if ref.get("time"):
            label = ref["time"][11:]
        anchors.append(f'<a href="{escape(url)}" title="{escape(ref["path"])}">{escape(label)}</a>')
    if not anchors:
        return "—"
    if len(anchors) == 1:
        return anchors[0]
    return anchors[0] + f'<details><summary>Ещё {len(anchors)-1}</summary>{"".join(anchors[1:])}</details>'


def render(data, recorder):
    stats = data["summary"]
    parts = ['<!doctype html><html lang="ru"><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width, initial-scale=1">',
             f'<title>Сверка миссий · Eden</title><style>{STYLE}</style><main>',
             '<div class="eyebrow">Eden · test-viewer</div><h1>Tranquility и виртуальные пилоты</h1>',
             f'<p>Сопоставлено попыток <b>{stats["compared"]} из {stats["attempts"]}</b>. '
             'Расхождения относятся к конкретному прохождению и требуют проверки.</p>']
    if not stats["coverage"]:
        message = data["error"] or "Часть попыток нельзя сопоставить. Проверьте записи и отчёт тестов TRX."
        parts.append(f'<p class="alert">{escape(message)}</p>')
    parts.append('<div class="runs">')
    for i, run in enumerate(data["runs"]):
        counts = Counter(row["status"] for row in run["checks"])
        parts.append(f'<a href="#run-{i}"><span class="eyebrow">{escape(run["run"])}</span>'
                     f'<strong>{escape(run.get("title") or "Нет названия")}</strong>'
                     f'<small>Трекер · сбоев {counts["gap"]} · Совпало {counts["match"]} · Сверить {counts["review"]} · '
                     f'Пробелы {counts["insufficient"]}</small></a>')
    parts.append('</div><nav><div class="bar"><button aria-pressed="true" value="">Все проверки</button>')
    for code, label in LABELS.items():
        parts.append(f'<button aria-pressed="false" value="{code}">{label} · {stats[code]}</button>')
    parts.append('</div><div class="bar"><a href="checks.csv">CSV</a><a href="audit.json">JSON</a></div></nav>')
    for i, run in enumerate(data["runs"]):
        run_id = run["run"]
        folder = recorder.resolve() / "Samples" / run_id if re.fullmatch(r"TQ-\d+", run_id) else None
        name = escape(run.get("title") or "Нет названия")
        agent = escape(run.get("agent") or "Неизвестный агент")
        parts.append(f'<section id="run-{i}"><header><div><div class="eyebrow">{escape(run_id)} · Миссия {run["missionId"] or "—"}</div>'
                     f'<h2>{name}</h2><small>{agent} · {run["agentId"] or "—"} · Этап {run["stage"] or "—"}</small></div>'
                     '<div class="bar">')
        if folder:
            for path, label in (("report.html", "Хронология"), ("comparison.md", "Сверка"), ("findings.md", "Заметки")):
                if (folder / path).is_file():
                    parts.append(f'<a href="{escape((folder / path).as_uri())}">{label}</a>')
        parts.append('</div></header>')
        if run["error"]:
            parts.append(f'<p class="alert">{escape(run["error"])}</p>')
        if run["notes"]:
            notes = "".join(f"<li>{escape(note)}</li>" for note in run["notes"])
            parts.append(f'<details><summary>Ограничения записи</summary><ul>{notes}</ul></details>')
        parts.append('<div class="scroll"><table><thead><tr><th>Проверка</th><th>Tranquility</th><th>Пилот Eden</th>'
                     '<th>Итог</th><th>Источники TQ</th></tr></thead><tbody>')
        for row in run["checks"]:
            status = row["status"]
            refs = links(folder, row["evidence"]) if folder else "—"
            qualifier = "" if status == "insufficient" else f'<small>{CONFIDENCE[row["confidence"]]}</small>'
            parts.append(f'<tr data-status="{status}"><td>{escape(row["title"])}<small>{escape(row["note"])}</small></td>'
                         f'<td>{escape(show(row["tq"], row["field"]))}</td><td>{escape(show(row["eden"], row["field"]))}</td>'
                         f'<td><b class="{status}">{LABELS[status]}</b>{qualifier}</td><td>{refs}</td></tr>')
        parts.append('</tbody></table></div></section>')
    parts.append('<p class="hint">Время кадров указано с часовым поясом компьютера, на котором создан отчёт. '
                 'Ссылки на записи открывают локальные файлы. Состояние мира Eden измерено в изолированных тестах.</p>')
    parts.append(f'</main><script>{FILTER}</script></html>')
    return "\n".join(parts)
