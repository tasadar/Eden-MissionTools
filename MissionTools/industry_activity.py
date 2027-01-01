"""Industry and ore flows from closed Eden saves. All reads are side-effect free."""
from collections import Counter, defaultdict
from html import escape
import json

import industry_demand


def _mining(world):
    return dict(world.execute("""
        SELECT TypeId,sum(Quantity) FROM WorldPersonalMiningLog
        JOIN WorldCapsuleerAgent USING(PilotId) GROUP BY TypeId"""))


def baseline(world):
    """Keep job identities: a pre-existing job can finish during the run."""
    return dict(jobs=dict(world.execute("SELECT Id,Status FROM WorldIndustryJob")),
                trade=world.execute("SELECT coalesce(max(Id),0) FROM WorldMarketTrade").fetchone()[0],
                mining=_mining(world))


def _supply(world):
    # A factory request and a courier actually assigned to supply it are different observations.
    requests, mining = world.execute("""
        SELECT count(json_extract(Progress,'$.FactorySupply')),
               count(*) FILTER(WHERE json_extract(Progress,'$.Activity')=4)
        FROM WorldCapsuleerCommunity LEFT JOIN WorldCapsuleerSuspension u USING(PilotId)
        WHERE u.PilotId IS NULL""").fetchone()
    waiting, couriers, planetary = world.execute("""
        SELECT count(json_extract(Progress,'$.FactorySupply')),
               count(json_extract(Progress,'$.CorporationSupply.FactorySupply')),
               count(json_extract(Progress,'$.PlanetaryProduction'))
        FROM WorldCapsuleerHauler LEFT JOIN WorldCapsuleerSuspension u USING(PilotId)
        WHERE u.PilotId IS NULL""").fetchone()
    return dict(factory_requests=requests + waiting, factory_couriers=couriers,
                planetary=planetary, mining_now=mining)


def _jobs(world, prior, totals):
    products, materials, activities = defaultdict(Counter), Counter(), defaultdict(Counter)
    operators, also_mining, producing, delivered_by, firms = set(), set(), set(), set(), set()
    started = delivered = installed = paused = 0
    for job, pilot, firm, activity, status, product, units, inputs, blocked, mining in world.execute("""
            SELECT j.Id,j.PilotId,j.OutputCorporationId,j.Activity,j.Status,j.ProductTypeId,
                   j.OutputQuantity,j.MaterialsJson,
                   u.PilotId IS NOT NULL OR j.SuspendedAt IS NOT NULL OR j.CapsuleerSuspendedTicks IS NOT NULL,
                   json_extract(c.Progress,'$.Activity')=4
            FROM WorldIndustryJob j JOIN WorldCapsuleerAgent a USING(PilotId)
            LEFT JOIN WorldCapsuleerSuspension u USING(PilotId)
            LEFT JOIN WorldCapsuleerCommunity c USING(PilotId)"""):
        # Eden.Gameplay/Industry/PilotIndustry.cs. Research and copying aren't goods delivered.
        production = activity in (1, 9)
        kind = activities[str(activity)]
        if status == 2 or (status == 1 and blocked):
            paused += 1
        elif status == 1:
            installed += 1
            kind["installed"] += 1
            operators.add(pilot)
            if firm is not None:
                firms.add(firm)
            if mining:
                also_mining.add(pilot)
            if production:
                products[str(product)]["installed"] += 1
        if job not in prior:
            started += 1
            kind["started"] += 1
            if production:
                products[str(product)]["started"] += 1
                products[str(product)]["planned_units"] += units
                materials.update(json.loads(inputs or "{}"))
        if status == 101 and prior.get(job) != 101:
            delivered += 1
            kind["delivered"] += 1
            delivered_by.add(pilot)
            if production:
                producing.add(product)
                products[str(product)]["delivered"] += 1
                products[str(product)]["units"] += units
    totals.update(started=started, delivered=delivered, delivered_by=len(delivered_by),
                  installed=installed, paused=paused, operators=len(operators),
                  operators_mining=len(also_mining), firms=len(firms), output_types=len(producing),
                  output_units=sum(item["units"] for item in products.values()))
    return dict(products=dict(products), materials=dict(materials), activities=dict(activities))


def _requests(world):
    """Multiple operators can request the same input for their corporation."""
    counts, sites, firms = Counter(), set(), set()
    for (payload,) in world.execute("""
        WITH workers AS (
            SELECT PilotId,Progress FROM WorldCapsuleerCommunity
            UNION ALL SELECT PilotId,Progress FROM WorldCapsuleerHauler)
        SELECT json_extract(w.Progress,'$.FactorySupply') FROM workers w
        LEFT JOIN WorldCapsuleerSuspension u USING(PilotId)
        WHERE u.PilotId IS NULL AND json_extract(w.Progress,'$.FactorySupply') IS NOT NULL"""):
        request = json.loads(payload)
        if request.get("StationId"):
            sites.add(request["StationId"])
        if request.get("CorporationId"):
            firms.add(request["CorporationId"])
        counts.update({str(m["TypeId"]) for m in request.get("Materials") or () if m.get("RequiredQuantity", 0) > 0})
    return dict(counts), len(sites), len(firms)


def _flows(world, catalog, start, totals):
    # Category 9 = blueprints, category 25 = asteroid resources (including ice).
    groups = dict(catalog.execute("SELECT Id,CategoryId FROM ItemGroup"))
    names, blueprints, ore = {}, set(), set()
    for type_id, name, group in catalog.execute("SELECT Id,Name,GroupId FROM ItemType"):
        names[type_id] = name
        if groups.get(group) == 9:
            blueprints.add(type_id)
        if groups.get(group) == 25:
            ore.add(type_id)

    owners, stock = set(), Counter()
    for pilot, type_id in world.execute("""
            SELECT i.OwnerId,i.TypeId FROM WorldItem i JOIN WorldCapsuleerAgent a ON a.PilotId=i.OwnerId
            LEFT JOIN WorldCapsuleerSuspension u ON u.PilotId=i.OwnerId WHERE u.PilotId IS NULL"""):
        if type_id in blueprints:
            stock[str(type_id)] += 1
            owners.add(pilot)

    amounts = Counter(_mining(world))
    amounts.subtract(start["mining"])
    mining = {str(k): v for k, v in amounts.items() if v}
    sales = defaultdict(Counter)
    for type_id, npc, count, units, cents in world.execute("""
            SELECT t.TypeId,o.Id IS NOT NULL,count(*),sum(t.Quantity),sum(t.PriceCents*t.Quantity)
            FROM WorldMarketTrade t JOIN WorldCapsuleerAgent a ON a.PilotId=t.PilotId
            LEFT JOIN WorldMarketOrder o ON o.Id=t.OrderId AND o.Bid=1 AND o.OwnerId=t.CounterpartyId
              AND o.TypeId=t.TypeId AND o.StationId=t.StationId
            WHERE t.Id>? AND t.IsBuy=0 GROUP BY t.TypeId,o.Id IS NOT NULL""", (start["trade"],)):
        if type_id in ore:
            key = "npc" if npc else "other"
            sales[str(type_id)].update({key + "_trades": count, key + "_units": units, key + "_cents": cents})
    totals.update(blueprint_owners=len(owners), blueprint_types=len(stock), blueprints=stock.total(),
                  mined_units=sum(mining.values()))
    for key in ("npc_trades", "npc_units", "npc_cents", "other_trades", "other_units", "other_cents"):
        totals["ore_" + key] = sum(item[key] for item in sales.values())
    return dict(blueprints=dict(stock), mining=mining, sales=dict(sales)), names


def capture(world, catalog, start=None, final=True):
    """Current activity plus cumulative flows, optionally relative to the same world's seed."""
    totals = _supply(world)
    report = dict(scope="history" if start is None else "run", final=final, totals=totals)
    if start is None:
        start = dict(jobs={}, trade=0, mining={})
    report.update(_jobs(world, start["jobs"], totals))
    if final:
        flows, names = _flows(world, catalog, start, totals)
        report.update(flows, demand=industry_demand.diagnose(world, catalog))
        report["requested_inputs"], totals["request_stations"], totals["request_firms"] = _requests(world)
        keys = set().union(*(report[k] for k in ("products", "materials", "blueprints", "mining", "sales", "requested_inputs")))
        report["names"] = {key: names.get(int(key), key) for key in sorted(keys)}
    return report

CURRENT = [
    ("installed", "Установленные задания"),
    ("operators", "Операторы с заданиями"),
    ("operators_mining", "Из них сейчас добывают руду"),
    ("mining_now", "Всего в фазе добычи"),
    ("firms", "Корпорации с заданиями"),
    ("paused", "Приостановленные задания"),
    ("factory_requests", "Пилоты с запросом сырья"),
    ("request_stations", "Станции с запросами сырья"),
    ("request_firms", "Корпорации с запросами сырья"),
    ("factory_couriers", "Курьеры фабрик"),
    ("planetary", "Планетарное производство"),
]
JOBS = [
    ("started", "Запущено заданий"),
    ("delivered", "Сдано заданий"),
    ("delivered_by", "Пилоты, сдавшие задания"),
    ("output_types", "Видов готовой продукции"),
    ("output_units", "Изготовлено единиц"),
]
STOCK = [
    ("blueprint_owners", "Владельцы чертежей"),
    ("blueprints", "Предметы с чертежами"),
    ("blueprint_types", "Видов чертежей"),
]
ORE = [
    ("mined_units", "Добыто единиц по журналу"),
    ("ore_npc_trades", "Продажи по ордерам NPC"),
    ("ore_npc_units", "Единиц продано NPC"),
    ("ore_other_trades", "Прочие продажи"),
    ("ore_other_units", "Единиц в прочих продажах"),
]


def sections(rows, labels):
    """Render a standalone save or a pair. A missing phase or final measurement is not a zero."""
    if not any(rows):
        return []
    head = "".join(f"<td>{escape(label)}</td>" for label in labels)
    period = "за прогон" if any(r and r["scope"] == "run" for r in rows) else "по истории мира"

    def table(title, fields, sources):
        body = []
        for field, caption in fields:
            cells = []
            for source in sources:
                n = source.get(field) if source else None
                cells.append("<td>—</td>" if n is None else f"<td>{n:,}</td>".replace(",", "&#8239;"))
            body.append(f"<tr><th>{escape(caption)}</th>{''.join(cells)}</tr>")
        return (f'<section><h2>{title}</h2><table><thead><tr><th></th>{head}</tr></thead>'
                f'<tbody>{"".join(body)}</tbody></table></section>')

    totals = [r and r["totals"] for r in rows]
    parts = [table("Промышленность сейчас", CURRENT, totals),
             table("Производство " + period, JOBS, totals)]
    names = {k: v for row in rows if row for k, v in row.get("names", {}).items()}
    output = [row and {k: v.get("units", 0) for k, v in row["products"].items()} for row in rows]
    for title, values in (("Выпуск " + period, output),
                          ("Материалы новых партий", [r and r["materials"] for r in rows]),
                          ("Запросы фабрик по материалам", [r and r.get("requested_inputs") for r in rows])):
        keys = sorted({k for values_by_type in values if values_by_type for k in values_by_type},
                      key=lambda key: (-sum(r.get(key, 0) for r in values if r), key))
        if keys:
            fields = [(k, names.get(k) or f"Тип {k}") for k in keys[:10]]
            parts.append(table(title + (" · первые 10" if len(keys) > 10 else ""), fields,
                               [{k: r.get(k, 0) for k, _ in fields} if r is not None else None for r in values]))
    if any(r and r["final"] for r in rows):
        parts.extend([table("Чертежи включённых ботов", STOCK, totals),
                      table("Сырьё " + period, ORE, totals),
                      table("Условия производства по заявкам", industry_demand.FIELDS,
                            [row and row.get("demand") for row in rows])])
        for row, label in zip(rows, labels):
            if row and row.get("demand"):
                title = "Спрос по товарам" + (" · " + escape(label) if len(labels) > 1 else "")
                parts.append('<section style="grid-column:1/-1;min-width:0"><h2>'
                             + title + "</h2>" + industry_demand.render_demand(row["demand"]) + "</section>")
    return parts
