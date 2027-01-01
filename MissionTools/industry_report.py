"""Generate a read-only industrial snapshot or compare two saves of the same world."""
import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from html import escape
import json
from pathlib import Path
import sqlite3

from eden_metrics import save_json
import industry_activity
import industry_decisions

ROOT = next((p for p in Path(__file__).resolve().parents if (p / "Start-Eden.cmd").is_file()),
            Path(__file__).resolve().parents[1])


@contextmanager
def snapshot(path):
    uri = path.resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
        db.execute("BEGIN")
        yield db


def _identity(db):
    seed = db.execute("SELECT WorldSeed FROM WorldCapsuleerProvisioning").fetchone()
    ticks, = db.execute("SELECT ElapsedTicks FROM WorldCapsuleerClock").fetchone()
    return seed, ticks


def collect(world, catalog, baseline=None):
    start = None
    if baseline:
        with snapshot(baseline) as earlier:
            previous_seed, before = _identity(earlier)
            start = industry_activity.baseline(earlier)
    with snapshot(world) as db, snapshot(catalog) as definitions:
        seed, ticks = _identity(db)
        if baseline and (not seed or seed != previous_seed or ticks < before):
            raise ValueError("Expected an earlier save of the same world")
        settings, = db.execute("""
            SELECT r.Document FROM WorldConfigurationState s
            JOIN WorldConfigurationRevision r ON s.ActiveRevisionId=r.Id""").fetchone()
        settings = json.loads(settings)["settings"]
        economy = settings["economy"]
        modes = (("progressiveMarkets", "Progressive"), ("standardMarket", "Standard"), ("testingMarket", "Testing"))
        mode = next((label for key, label in modes if economy.get(key)), "Другой режим")
        enabled, miners = db.execute("""
            SELECT count(*),count(*) FILTER(WHERE Career=1)
            FROM WorldCapsuleerAgent LEFT JOIN WorldCapsuleerSuspension u USING(PilotId)
            WHERE u.PilotId IS NULL""").fetchone()
        result = industry_activity.capture(db, definitions, start=start, final=True)
        result["context"] = dict(enabled=enabled, miners=miners, market=mode, elapsed_ticks=ticks,
                                 baseline_ticks=before if baseline else None,
                                 saved_utc=datetime.fromtimestamp(world.stat().st_mtime, timezone.utc).isoformat(),
                                 industry_policy=settings["capsuleers"].get("industryRoutine", {}))
        return result


def render(result):
    context = result["context"]
    period = "Накопленная история" if result["scope"] == "history" else "Изменения с базового снимка"
    saved = datetime.fromisoformat(context["saved_utc"]).astimezone().strftime("%d.%m.%Y %H:%M")
    tables = industry_activity.sections([result], ["Значение"])
    totals = result["totals"]
    demand = result["demand"]
    balance = []
    for kind, label in (("npc", "Ордера NPC"), ("other", "Прочие продажи")):
        whole, fraction = divmod(totals[f"ore_{kind}_cents"], 100)
        amount = f"{whole:,}".replace(",", "&#8239;") + f",{fraction:02}"
        balance.append(f"<tr><th>{label}</th><td>{amount}</td></tr>")
    money = ('<section><h2>Продажи сырья, ISK</h2><table><tbody>' + "".join(balance)
             + '</tbody></table><p>Стоимость сделок до налогов и комиссий.</p></section>')
    tables[1] = '<div class="stack">' + tables[1] + money + '</div>'
    if "decisions" in result:
        tables.insert(2, industry_decisions.render(result["decisions"]))
    cards = [("Ботов включено", context["enabled"]), ("Штатных шахтёров", context["miners"]),
             ("Операторов фабрик", totals["operators"]), ("Из них добывают", totals["operators_mining"])]
    overview = "".join(f"<div>{k}<b>{v:,}</b></div>".replace(",", "&#8239;") for k, v in cards)
    return f"""<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Eden · Промышленность ботов</title>
<style>
*{{box-sizing:border-box}}body{{margin:0 auto;padding:32px 3%;max-width:1180px;background:#0b111a;
color:#dfeafa;font:15px/1.5 'Segoe UI',sans-serif;font-variant-numeric:tabular-nums}}
h1{{font-size:clamp(25px,4vw,36px);margin:4px 0}}h2{{font-size:18px;margin:0 0 8px}}
small,p,footer{{color:#adc0d3}}small{{letter-spacing:1px}}b{{display:block;font-size:26px;color:#61dfc1}}
header,main,.stack{{display:grid;gap:14px}}header{{grid-template-columns:repeat(4,1fr);margin:24px 0 12px}}
.stack{{min-width:0}}
main{{grid-template-columns:repeat(2,minmax(0,1fr))}}
section,header div{{padding:16px 19px;border:1px solid #293a4f;background:#111b28;border-radius:12px;overflow:auto}}
header div{{color:#c4d2e3}}table{{border-collapse:collapse;width:100%}}td,th{{padding:5px 3px}}
th{{font-weight:400;text-align:left}}td{{text-align:right;color:#61dfc1}}thead td{{color:#93a9c2;font-size:13px}}
tbody tr{{border-top:1px solid #27384b}}tbody tr:hover{{background:#1c2a3b}}
p,footer{{font-size:14px;margin:14px 0}}
@media(max-width:770px){{header{{grid-template-columns:1fr 1fr}}main{{grid-template-columns:1fr}}section{{padding:12px}}}}
</style>
<small>EDEN · {escape(context["market"])} · {saved}</small>
<h1>Промышленность ботов</h1>
{period} · Часы мира на момент сохранения {context["elapsed_ticks"]/36_000_000_000:.2f}
<header>{overview}</header>
<p>Из {demand["funded"]} обеспеченных заявок у {demand["local_candidate"]} есть подходящая станция
и потенциально доступный чертёж. Это предварительная проверка. Ограничения могут совпадать.</p>
<main>{''.join(tables)}</main>
<footer>Установленные задания и запасы показаны на момент снимка. Материалы относятся к запуску партий,
выпуск учитывается при сдаче. Добыча и продажи относятся к разным операциям и могут затрагивать запасы прошлых периодов.
В «Прочие продажи» входят сделки без подтверждённого совпадения с ордером NPC.</footer></html>"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--world", type=Path, default=ROOT / "Data/world.sqlite")
    parser.add_argument("--catalog", type=Path, default=ROOT / "Data/catalog.sqlite")
    parser.add_argument("--baseline", type=Path, help="Earlier checkpoint of the same world")
    parser.add_argument("--decisions", type=Path, help="industry-events.jsonl from this simulation")
    parser.add_argument("--out", type=Path, default=ROOT / "Server/artifacts/industry" /
                        datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    args = parser.parse_args()
    result = collect(args.world, args.catalog, args.baseline)
    if args.decisions:
        with snapshot(args.catalog) as catalog:
            result["decisions"] = industry_decisions.summarize(args.decisions.resolve(strict=True), catalog)
    html = render(result)
    args.out.mkdir(parents=True, exist_ok=True)
    save_json(args.out / "industry.json", result)
    (args.out / "industry.html").write_text(html, encoding="utf-8")
    print(args.out.resolve() / "industry.html")


if __name__ == "__main__":
    main()
