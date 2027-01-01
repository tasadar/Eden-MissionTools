"""Saved market evidence for the station production path, without simulating bot decisions."""
from collections import Counter, defaultdict
from html import escape
import json

FIELDS = [
    ("funded", "Заявки с обеспечением"),
    ("bot_bids", "Из них от ботов"),
    ("products", "Запрошено видов товаров"),
    ("factory", "Заявки на станции с рынком и фабрикой"),
    ("unknown_station", "Станция вне каталога NPC"),
    ("no_recipe", "Не найден рецепт производства"),
    ("no_blueprint", "Чертёж не найден в мире"),
    ("remote_only", "Чертёж найден только вне станции"),
    ("price_barrier", "Цена чертежа не ниже выручки по заявке"),
    ("local_candidate", "Есть площадка и потенциально доступный чертёж"),
]


def _recipes(catalog, wanted):
    recipes = defaultdict(list)
    for bp, product in catalog.execute("""
        SELECT json_extract(Data,'$.blueprintTypeID'),
               json_extract(Data,'$.activities.manufacturing.products[0].typeID')
        FROM SourceRecord WHERE Dataset='client/blueprints'
          AND json_array_length(Data,'$.activities.manufacturing.products')=1
          AND json_extract(Data,'$.activities.manufacturing.time')>0
          AND json_array_length(Data,'$.activities.manufacturing.materials')>0"""):
        if bp and product in wanted:
            recipes[product].append(bp)
    return recipes


def _station_services(catalog, stations):
    factories = {int(key) for key, services in catalog.execute("""
        SELECT Key,json_extract(Data,'$.services') FROM SourceRecord
        WHERE Dataset='client/stationoperations'""") if {7, 14} <= set(json.loads(services or "[]"))}
    return {station: op in factories for station, op in catalog.execute("""
        SELECT Id,OperationId FROM Station WHERE Id IN (SELECT value FROM json_each(?))""",
        (json.dumps(sorted(stations)),))}


def _blueprints(world, ids, now):
    """Include corporate and private holdings. These are optimistic availability bounds."""
    keys = json.dumps(sorted(ids))
    owned = defaultdict(set)
    offers = defaultdict(dict)
    for bp, location in world.execute("""
        SELECT TypeId,LocationId FROM WorldItem
        WHERE TypeId IN (SELECT value FROM json_each(?)) AND BlueprintRuns<>0""", (keys,)):
        owned[bp].add(location)
    for bp, station, price in world.execute("""
        SELECT TypeId,StationId,MIN(PriceCents) FROM (
            SELECT TypeId,StationId,PriceCents FROM WorldMarketOrder WHERE Bid=0 AND Remaining>0
              AND TypeId IN (SELECT value FROM json_each(?))
            UNION ALL
            SELECT TypeId,StationId,PriceCents FROM WorldPersonalOrder
            WHERE Bid=0 AND Status=0 AND Remaining>0 AND Expires>?
              AND TypeId IN (SELECT value FROM json_each(?))
        ) WHERE PriceCents>0 GROUP BY TypeId,StationId""", (keys, now, keys)):
        offers[bp][station] = price
    return owned, offers


def diagnose(world, catalog):
    # FILETIME from this save. The host clock would expire orders when replaying an old seed.
    now = world.execute("""
        SELECT max(t) FROM (SELECT max(Time) t FROM WorldMarketTrade
            UNION ALL SELECT max(Issued) FROM WorldPersonalOrder
            UNION ALL SELECT max(Modified) FROM WorldPersonalOrder
            UNION ALL SELECT max(ClosedAt) FROM WorldPersonalOrder)""").fetchone()[0] or 0
    bids = list(world.execute("""
        SELECT o.TypeId,o.StationId,o.PriceCents,min(o.Remaining,o.EscrowCents/o.PriceCents),
               a.PilotId IS NOT NULL
        FROM WorldPersonalOrder o LEFT JOIN WorldCapsuleerAgent a USING(PilotId)
        WHERE o.Status=0 AND o.Bid=1 AND o.Remaining>0 AND o.PriceCents>0
          AND o.EscrowCents>=o.PriceCents AND o.Expires>?""", (now,)))
    summary = {k: 0 for k, _ in FIELDS}
    summary.update(market_filetime=now, by_product=[], units=0, gross_cents=0, local_blueprint=0)
    if not bids:
        return summary
    wanted = {row[0] for row in bids}
    services = _station_services(catalog, {row[1] for row in bids})
    recipes = _recipes(catalog, wanted)
    names = dict(catalog.execute("SELECT Id,Name FROM ItemType WHERE Id IN (SELECT value FROM json_each(?))",
                                 (json.dumps(sorted(wanted)),)))
    owned, offers = _blueprints(world, {bp for ids in recipes.values() for bp in ids}, now)
    grouped = defaultdict(list)
    for product, station, price, quantity, bot in sorted(bids):
        grouped[product].append((station, price, quantity, bot))
    for product, orders in sorted(grouped.items(), key=lambda pair: (-len(pair[1]), pair[0])):
        ids = sorted(recipes[product])
        cheapest = min((p for bp in ids for p in offers[bp].values()), default=None)
        any_owned = any(owned[bp] for bp in ids)
        counts = Counter({k: 0 for k, _ in FIELDS if k != "products"})
        counts.update(funded=len(orders), units=0, gross_cents=0, local_blueprint=0)
        examples = {}
        maximum = 0
        for station, price, qty, bot in orders:
            revenue = price * qty
            maximum = max(maximum, revenue)
            counts["units"] += qty
            counts["gross_cents"] += revenue
            counts["bot_bids"] += bot
            counts["factory"] += bool(services.get(station))
            counts["unknown_station"] += station not in services
            if not services.get(station):
                examples.setdefault("no_factory" if station in services else "unknown_station", station)
            if not ids:
                counts["no_recipe"] += 1
                examples.setdefault("no_recipe", station)
                continue
            if not any_owned and cheapest is None:
                counts["no_blueprint"] += 1
                examples.setdefault("no_blueprint", station)
                continue
            local_owned = any(station in owned[bp] for bp in ids)
            ask = min((offers[bp][station] for bp in ids if station in offers[bp]), default=None)
            # Use the entire funded bid as potential revenue, even for a run-limited recipe.
            # A higher purchase price rules out profit even before inputs or fees.
            if not any_owned and cheapest >= revenue:
                counts["price_barrier"] += 1
                examples.setdefault("price_barrier", station)
            if not local_owned and ask is None:
                counts["remote_only"] += 1
                examples.setdefault("remote_only", station)
            else:
                counts["local_blueprint"] += 1
                if services.get(station) and (local_owned or ask < revenue):
                    counts["local_candidate"] += 1
                    examples.setdefault("local_candidate", station)
        for key in counts:
            summary[key] = summary.get(key, 0) + counts[key]
        summary["by_product"].append(dict(counts, type_id=product, name=names.get(product) or str(product),
                                          blueprint_ids=ids, owned_anywhere=any_owned, example_station_ids=examples,
                                          min_ask_cents=cheapest, max_bid_total_cents=maximum))
    summary["products"] = len(grouped)
    return summary


def _isk(cents):
    if cents is None:
        return "—"
    whole, fraction = divmod(cents, 100)
    return f"{whole:,}".replace(",", "&#8239;") + (f",{fraction:02}" if fraction else "")


def render_demand(demand):
    products = demand.get("by_product", [])
    if not products:
        return "<p>Нет обеспеченных заявок на покупку.</p>"
    body = []
    for item in products[:10]:
        body.append(f'<tr><th>{escape(item["name"])}</th><td>{item["funded"]}</td>'
                    f'<td>{item["factory"]}</td><td>{item["local_blueprint"]}</td>'
                    f'<td>{_isk(item["max_bid_total_cents"])}</td><td>{_isk(item["min_ask_cents"])}</td></tr>')
    return ('<div style="overflow:auto"><table style="min-width:590px;table-layout:fixed">'
            '<colgroup><col style="width:29%"><col style="width:10%"><col style="width:13%">'
            '<col style="width:14%"><col style="width:17%"><col style="width:17%"></colgroup><thead><tr>'
            '<th>Товар</th><td>Заявки</td><td>С фабрикой</td><td>Чертёж на месте</td>'
            '<td>Макс. выручка, ISK</td><td>Чертёж от, ISK</td></tr></thead><tbody>'
            + "".join(body) + '</tbody></table></div>'
            '<p>До 10 товаров по числу заявок. Сравнение одной заявки с самой низкой ценой '
            'чертежа во всём сохранении. Наличие на станции не гарантирует доступ пилоту.</p>')
