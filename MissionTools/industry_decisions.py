"""Streaming summary of station production choices from an offline simulation."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from html import escape
import json


TITLES = {
    "decision": "Итог обращения к производству",
    "candidate": "Проверки товаров и резервов",
    "batch": "Проверки отдельных партий",
}

REASONS = {
    "InSpace": "Пилот в космосе",
    "Structure": "Пилот в сооружении",
    "Listed": "Готовый товар выставлен на продажу",
    "Disabled": "Производство отключено",
    "MinerTwoAction": "Выполнен шаг производства Miner II",
    "MoonSupply": "Запрошено лунное сырьё",
    "DemandAction": "Выполнен шаг по спросу или резерву",
    "SupplyPending": "Есть запрос на снабжение",
    "AmmoDisabled": "Производство боеприпасов отключено",
    "CorporationBusy": "У корпорации есть установленное задание",
    "AmmoCovered": "Боеприпасы уже есть в запасе, продаже или производстве",
    "MerlinDemand": "Приоритет заявки на комплект Merlin",
    "IronNoRecipe": "Нет рецепта Iron Charge S",
    "IronRefined": "Переработана руда для Iron Charge S",
    "IronInputBought": "Куплено сырьё для Iron Charge S",
    "IronMissingInput": "Нет материала для Iron Charge S, запрос не создан",
    "IronBlueprintBought": "Куплен чертёж Iron Charge S",
    "IronBlueprintUnavailable": "Не удалось купить чертёж Iron Charge S",
    "IronSkill": "Не удалось получить навык для Iron Charge S",
    "IronFunding": "Не удалось оплатить выпуск Iron Charge S",
    "NoSecurity": "Неизвестен уровень безопасности системы",
    "NoRuns": "Нет доступных запусков по рецепту",
    "DemandHandled": "Обработан заказ",
    "UpstreamAction": "Выполнен шаг производства компонентов",
    "InventionAction": "Выполнен шаг изобретения",
    "ReserveNotHQ": "Резерв пополняется в штаб-квартире",
    "ReserveNoFunds": "У корпорации нет средств на резерв",
    "ReserveSupplyBusy": "Участник корпорации уже ведёт снабжение",
    "ReserveAction": "Выполнен шаг пополнения резерва",
    "ReserveNotStarted": "Проверка резерва не привела к запуску",
    "UnpricedInput": "Нет расчётной цены материала",
    "FeeTooHigh": "Плата за установку не ниже выручки",
    "Refined": "Переработана руда",
    "SupplyBudget": "Бюджет не позволяет создать запрос",
    "SupplyRequested": "Подготовлен запрос материалов",
    "NoMarket": "Нет рынка",
    "NoFactory": "Нет производства на станции",
    "NoEmployer": "Нет подходящей корпорации",
    "PilotBusy": "Оператор занят",
    "NoListingSlot": "Нет свободного слота для продажи",
    "AlreadyCovered": "Потребность уже покрыта",
    "NoRecipe": "Нет рецепта",
    "Restricted": "Ограничение места производства",
    "Skill": "Не хватает навыка",
    "NoBlueprintOffer": "Не удалось купить чертёж",
    "Unprofitable": "Выручка не покрывает затраты",
    "NoFunding": "Не хватает финансирования",
    "MissingInput": "Не хватает материала",
    "Installed": "Задание установлено",
    "IronInstalled": "Запущено производство Iron Charge S",
    "IronSupply": "Запрошено сырьё для Iron Charge S",
    "ReserveNoBlueprint": "Нет чертежей для резерва",
}


def summarize(path, catalog):
    """Count one terminal event per decision. Keep retries visible in their own groups."""
    groups = {}
    pending = defaultdict(set)
    closed = set()
    through = 0
    checked_bids = empty_bids = 0
    pilots, stations = set(), set()
    counts = Counter()
    opened = ended = False
    expected = dropped = None
    malformed = 0
    items = set()
    if path.is_file():
        with path.open("rb") as stream:
            for raw in stream:
                try:
                    record = json.loads(raw)
                    kind = record["kind"]
                    if ended:
                        raise ValueError("Data after footer")
                    if kind == "industry_start" and not opened:
                        opened = True
                        continue
                    if not opened or not isinstance(record["data"], dict):
                        raise ValueError("Missing header or data")
                    data = record["data"]
                    if kind == "industry_end":
                        expected, dropped = data["events"], data["dropped"]
                        ended = True
                        continue
                    if kind != "industry" or data["stage"] not in TITLES or not isinstance(data["reason"], str):
                        raise ValueError("Unknown event")
                    if not all(type(data[k]) is int for k in ("now", "pilot", "station", "decision")):
                        raise ValueError("Invalid identifiers")
                    if not all(data.get(k) is None or type(data[k]) is int for k in ("product", "item", "blueprint")):
                        raise ValueError("Invalid item type")
                    decision, stage, reason = data["decision"], data["stage"], data["reason"]
                    if decision <= through or decision in closed:
                        raise ValueError("Repeated terminal event or late data")
                except (KeyError, TypeError, ValueError):
                    malformed += 1
                    continue
                counts[stage] += 1
                key = (stage, reason)
                group = groups.setdefault(key, dict(stage=stage, reason=reason, events=0, pilots=set(), stations=set(),
                                                    products=Counter(), items=Counter(), outcomes=Counter(), example=data.copy()))
                group["events"] += 1
                group["pilots"].add(data["pilot"])
                group["stations"].add(data["station"])
                if data.get("product"):
                    group["products"][data["product"]] += 1
                if data.get("item"):
                    group["items"][data["item"]] += 1
                items.update(data[k] for k in ("product", "blueprint", "item") if data.get(k))
                if stage != "decision":
                    pending[decision].add(key)
                    continue
                closed.add(decision)
                # Compact completed sequential IDs, even when parallel checks interleave.
                while through + 1 in closed:
                    through += 1
                    closed.remove(through)
                if data.get("bids") is not None:
                    checked_bids += 1
                    empty_bids += data["bids"] == 0
                pilots.add(data["pilot"])
                stations.add(data["station"])
                for prior in pending.pop(decision, ()):
                    detail = groups[prior]
                    detail["outcomes"][reason] += 1
                    if detail["example"]["decision"] == decision:
                        detail["example"]["outcome"] = reason
    names = {str(k): name for k, name in catalog.execute(
        "SELECT Id,Name FROM ItemType WHERE Id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(items)),))} if items else {}
    rows = []
    for group in groups.values():
        group["pilots"] = len(group["pilots"])
        group["stations"] = len(group["stations"])
        for field in ("products", "items"):
            group[field] = {str(k): v for k, v in group[field].most_common()}
        group["outcomes"] = dict(group["outcomes"].most_common())
        rows.append(group)
    rows.sort(key=lambda g: (-g["events"], g["reason"]))
    return dict(summary=dict(complete=opened and ended and expected == counts.total() and dropped == 0
                             and not malformed and not pending, events=counts.total(), expected=expected,
                             malformed=malformed, dropped=dropped, unfinished=len(pending),
                             checked_bids=checked_bids, empty_bids=empty_bids,
                             decisions=counts["decision"], candidates=counts["candidate"], batches=counts["batch"],
                             pilots=len(pilots), stations=len(stations)), groups=rows, names=names)


def _example(data, names):
    stamp = datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=data["now"] // 10)
    parts = [stamp.strftime("%d.%m.%Y %H:%M:%S UTC"), f'решение №{data["decision"]}',
             f'пилот {data["pilot"]}', f'станция {data["station"]}']
    for key, label in (("product", "товар"), ("blueprint", "чертёж"), ("item", "тип")):
        if data.get(key):
            parts.append(f"{label} {names.get(str(data[key])) or data[key]}")
    for key, label in (("runs", "циклов"), ("required", "нужно"), ("available", "доступно"), ("bids", "групп заявок")):
        if data.get(key) is not None:
            parts.append(f"{label} {data[key]}")
    for key, label in (("net", "выручка"), ("cost", "затраты")):
        if data.get(key) is not None:
            parts.append(f"{label} {data[key]/100:.2f} ISK")
    if data.get("outcome"):
        parts.append("итог — " + REASONS.get(data["outcome"], data["outcome"]))
    return escape(" · ".join(parts))


def render(trace):
    summary = trace["summary"]
    names = trace["names"]
    html = ['<section id="decisions" style="grid-column:1/-1"><h2>Решения производственного ИИ</h2>']
    if not summary["complete"]:
        html.append('<p style="color:#ffcb86">Журнал неполный или повреждён. Итоги требуют проверки.</p>')
    html.append(f'<p>Завершено решений — {summary["decisions"]}. Пилотов — {summary["pilots"]}. '
                f'Станций — {summary["stations"]}. До проверки заявок дошли {summary["checked_bids"]} '
                f'раз, из них {summary["empty_bids"]} без подходящих местных заявок.</p>'
                '<p>У одного решения бывает несколько проверок. '
                'Пропуск товара или партии допускает запуск другого задания. Раскройте строку для примера.</p>')
    for stage, title in TITLES.items():
        rows = [g for g in trace["groups"] if g["stage"] == stage]
        if not rows:
            continue
        html.append(f'<h3>{title}</h3><table><thead><tr><th>Результат</th><td>События</td>'
                    '<td>Пилоты</td><td>Станции</td></tr></thead><tbody>')
        for group in rows:
            reason = group["reason"]
            caption = escape(REASONS.get(reason, reason))
            html.append(f'<tr><th><details><summary style="cursor:pointer">{caption}</summary>'
                        f'<small>{escape(reason)}</small><p>{_example(group["example"], names)}</p>')
            products = [f"{names.get(k) or k} × {v}" for k, v in list(group["products"].items())[:8]]
            if products:
                html.append('<p>Частые товары — ' + escape(", ".join(products)) + '</p>')
            items = [f"{names.get(k) or k} × {v}" for k, v in list(group["items"].items())[:8]]
            if items:
                html.append('<p>Материалы и навыки — ' + escape(", ".join(items)) + '</p>')
            outcomes = [f"{REASONS.get(k, k)} × {v}" for k, v in group["outcomes"].items()]
            if outcomes:
                html.append('<p>Итоги по уникальным решениям — ' + escape(", ".join(outcomes)) + '</p>')
            html.append(f'</details></th><td>{group["events"]}</td><td>{group["pilots"]}</td>'
                        f'<td>{group["stations"]}</td></tr>')
        html.append('</tbody></table>')
    html.append('<p>Показаны действия до фиксации транзакций. Фактический выпуск сверяйте по сохранению.</p></section>')
    return "".join(html)
