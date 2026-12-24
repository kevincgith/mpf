"""Refresh data/ from the public sources, reconcile it, and build the static page.

  python scripts/update.py            fetch, reconcile, build
  python scripts/update.py --backfill also load every past daily price the trustees serve (about a year)
  python scripts/update.py --offline  rebuild from the data already in data/
"""
import datetime as dt
import difflib
import json
import pathlib
import re
import sys

import build
import sources

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
FIRST = (2020, 7)      # oldest monthly price file MPFA still serves
MAX_GAPS = 20          # more than this means a source changed format, so keep the last good page
TOL = 0.06             # percentage points: published returns are rounded to 0.01, prices to 2-4 decimals


# Renames confirmed by hand from consecutive MPFA files (new -> old). Name-only renames within a scheme
# that keep the Chinese name or a near-identical English name are followed automatically.
OLD_SCHEME = {
    "BCT MPF - Smart Plan": "Principal MPF - Smart Plan",
    "BCT MPF - Simple Plan": "Principal MPF - Simple Plan",
    "BCT MPF Scheme Series 800": "Principal MPF Scheme Series 800",
    "BCT Strategic MPF Scheme": "Invesco Strategic MPF Scheme",
}
OLD_NAME = {
    "Haitong Asia Pacific Fund - Class A": "Haitong Asia Pacific (excluding HK) Fund - Class A",
    "Haitong Asia Pacific Fund - Class T": "Haitong Asia Pacific (excluding HK) Fund - Class T",
    "Asian Bond Fund": "Asian Balanced Fund",      # MASS, April 2023: the mandate changed with the name
    "ValueChoice Asia Pacific Equity Tracker Fund": "ValueChoice Asia Pacific Equity Fund",
    "ValueChoice Europe Equity Tracker Fund": "ValueChoice European Equity Fund",
    "ValueChoice North America Equity Tracker Fund": "ValueChoice US Equity Fund",
}


def load(name, default):
    p = DATA / name
    return json.loads(p.read_text()) if p.exists() else default


def save(name, obj):
    (DATA / name).write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")


def norm(s):
    s = s.lower().replace("&", "and").replace("–", "-")
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", s)


def fetch_prices(store, today):
    y, m = FIRST
    while (y, m) <= (today.year, today.month):
        key = f"{y}-{m:02d}"
        recent = (today.year - y) * 12 + today.month - m <= 2     # re-read recent files: MPFA may correct them
        if key not in store or recent:
            f = sources.price_file(y, m)
            if f:
                if len(f["rows"]) < 400:
                    raise ValueError(f"{key}: only {len(f['rows'])} rows")
                store[key] = f
                save("monthly_prices.json", dict(sorted(store.items())))   # resume here if interrupted
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return dict(sorted(store.items()))


def aliases(scheme, name):
    """Names a fund may carry in an older file, most recent first."""
    old = {norm(k): v for k, v in OLD_NAME.items()}.get(norm(name))
    keys = [(scheme, name)] + ([(scheme, old)] if old else [])
    older = {norm(k): v for k, v in OLD_SCHEME.items()}.get(norm(scheme))
    if older:
        keys += [(older, name)] + ([(older, name[8:])] if name.startswith("Invesco ") else [])
    return [(norm(a), norm(b)) for a, b in keys]


def match(name, scheme, rows, price=None, zh=None):
    """Find one fund in a month's unclaimed rows. Returns (row, how) or (None, None)."""
    same = [r for r in rows if norm(r[0]) == norm(scheme)]
    for how, pool, col, val in (("exact", same, 1, name), ("chinese", same, 2, zh),
                                ("name", rows, 1, name), ("chinese-any", rows, 2, zh)):
        hit = [r for r in pool if val and norm(r[col]) == norm(val)]
        if price and how != "exact":
            hit = [r for r in hit if r[3] and 0.75 < r[3] / price < 1.33]
        if len(hit) == 1:
            return hit[0], how
    if price:
        near = [(difflib.SequenceMatcher(None, norm(name), norm(r[1])).ratio(), r) for r in rows
                if r[3] and 0.8 < r[3] / price < 1.25]
    else:
        near = [(difflib.SequenceMatcher(None, norm(name), norm(r[1])).ratio(), r) for r in same]
    near.sort(key=lambda x: -x[0])
    if near and near[0][0] > 0.8 and (len(near) == 1 or near[0][0] - near[1][0] > 0.03):
        return near[0][1], "similar"
    return None, None


def build_series(funds, store, log):
    """Walk back from the newest file, following each fund through scheme and fund renames."""
    months = sorted(store, reverse=True)
    state = {f["id"]: {"scheme": f["scheme"], "name": f["name"], "zh": None, "price": None, "live": True} for f in funds}
    series = {f["id"]: {} for f in funds}
    for i, mo in enumerate(months):
        free = [r for r in store[mo]["rows"]]
        todo = [f for f in funds if state[f["id"]]["live"]]
        for exact in (True, False):       # exact names claim their rows before looser matches run
            for f in list(todo):
                st = state[f["id"]]
                if exact:
                    row = how = None
                    for k in aliases(st["scheme"], st["name"]):
                        hit = [r for r in free if (norm(r[0]), norm(r[1])) == k]
                        if len(hit) == 1:
                            row, how = hit[0], "exact"
                            break
                else:
                    row, how = match(st["name"], st["scheme"], free, st["price"], st["zh"])
                if not row:
                    if not exact:
                        st["live"] = i == 0
                    continue
                if how not in ("exact",):
                    log.append([mo, how, st["scheme"], st["name"], row[0], row[1], st["price"], row[3]])
                free.remove(row)
                todo.remove(f)
                st.update(scheme=row[0], name=row[1], zh=row[2], price=row[3] or st["price"])
                if row[3]:
                    series[f["id"]][mo] = row[3]
        if i == 0 and free:
            log.append([mo, "unclaimed", len(free), [r[:2] for r in free]])
    return series


def reconcile(f, s, last, years, as_of):
    """Compare price-implied returns with MPFA's published ones. Returns {period: gap in pp}."""
    y, m = map(int, last.split("-"))
    tests = {}
    if as_of[:7] == last:     # MPFA's table and price file can be a month apart for a few days
        tests = {"1Y": (f"{y-1}-{m:02d}", last, f["cum"][0]), "5Y": (f"{y-5}-{m:02d}", last, f["cum"][1])}
    for yr, pub in zip(years, f["cal"]):
        tests[str(yr)] = (f"{yr-1}-12", f"{yr}-12", pub)
    out = {}
    for k, (a, b, pub) in tests.items():
        if pub is not None and a in s and b in s:
            out[k] = round((s[b] / s[a] - 1) * 100 - pub, 2)
    return out


def tolerance(price, pub):
    """Rounding allowance: prices are often quoted to only 2 decimals."""
    return TOL + 100 * (1 + abs(pub or 0) / 100) * (0.005 / price) * 2


def main():
    offline, backfill = "--offline" in sys.argv, "--backfill" in sys.argv
    DATA.mkdir(exist_ok=True)
    store = load("monthly_prices.json", {})
    daily = load("daily_prices.json", {})
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()
    status = load("status.json", {})
    if offline:
        table = load("fund_table.json", None)
    else:
        # MPFA's site is sometimes unreachable. Its figures change monthly, so carry on with the last good
        # copy and say so on the page. A page that loads but looks wrong still stops the update.
        old, reached = load("fund_table.json", None), True
        try:
            table = sources.fund_table()
        except OSError as e:
            if not old:
                raise
            table, reached = old, False
            print("MPFA fund table unreachable, using the saved copy:", repr(e), file=sys.stderr)
        if len(table["funds"]) < 0.9 * len(old["funds"] if old else [0] * 400):
            raise SystemExit(f"MPFA table shrank to {len(table['funds'])} rows; keeping the previous data")
        save("fund_table.json", table)
        try:
            store = fetch_prices(store, today)
        except OSError as e:
            if not store:
                raise
            store, reached = dict(sorted(store.items())), False
            print("MPFA price files unreachable, using the saved copy:", repr(e), file=sys.stderr)
        save("monthly_prices.json", store)
        status = {"checked": today.isoformat(), "daily": {},
                  "mpfa": today.isoformat() if reached else status.get("mpfa", status.get("checked"))}
        try:
            days = sources.bct_dates()
        except Exception:                   # any recent weekdays will do: sources skip days without prices
            days = [d.isoformat() for d in (today - dt.timedelta(i) for i in range(1, 12)) if d.weekday() < 5]
        # A few days each time, so a missed run or a late correction fills itself in.
        days = days if backfill else days[:4]
        for name, fn in sources.DAILY.items():
            try:
                rows = fn(days)
                if not rows:
                    raise ValueError("no prices parsed")
                for scheme, fund, date, price in rows:
                    daily.setdefault(f"{scheme}|{fund}", {})[date] = price
                status["daily"][name] = {"ok": True, "funds": len({r[:2] for r in rows}), "date": max(r[2] for r in rows)}
            except Exception as e:      # one trustee's site failing must not block the rest
                status["daily"][name] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:200]}
                print("daily source failed:", name, repr(e), file=sys.stderr)
        save("daily_prices.json", daily)
        save("status.json", status)

    log = []
    series = build_series(table["funds"], store, log)
    last = max(store)
    funds, report = [], {"links": log, "gaps": [], "noPrice": [], "dailyUnmatched": [], "dailyRejected": [], "monthEndChecks": 0}
    for f in table["funds"]:
        s = series[f["id"]]
        gaps = reconcile(f, s, last, table["years"], table["asOf"])
        pubs = {"1Y": f["cum"][0], "5Y": f["cum"][1], **{str(y): c for y, c in zip(table["years"], f["cal"])}}
        lo = min(s.values()) if s else 1
        bad = {k: g for k, g in gaps.items() if abs(g) > tolerance(lo, pubs[k])}
        if bad:
            report["gaps"].append([f["id"], f["scheme"], f["name"], bad])
        if not s:
            report["noPrice"].append([f["id"], f["scheme"], f["name"]])
        funds.append({**f, "s": s, "checks": len(gaps), "bad": bad})

    # Attach each trustee daily price to its fund. Only an exact scheme + fund + class name counts:
    # a wrong price on a fund is worse than none.
    key_of = lambda scheme, name: (norm(scheme), norm(name).replace("unitclass", "class"))
    index = {}
    for f in funds:
        index.setdefault(key_of(f["scheme"], f["name"]), []).append(f)
    for key, hist in daily.items():
        hit = index.get(key_of(*key.split("|", 1)), [])
        if not hit:     # a scheme may list "X Fund" where MPFA lists its only class, "X Fund - Class N"
            sch, nm = key_of(*key.split("|", 1))
            hit = [x for (a, b), v in index.items() for x in v if a == sch and re.fullmatch(re.escape(nm) + "class[a-z0-9]", b)]
        f = hit[0] if len(hit) == 1 else None
        d = max(hist)
        base = f and f["s"].get(last)
        if not base or not 0.6 < hist[d] / base < 1.67:
            report["dailyUnmatched"].append([key, d, hist[d], base])
            continue
        # Where a daily price falls on an MPFA month-end the two must agree, or the daily prices are not used.
        both = [(mo, hist[store[mo]["date"]], p) for mo, p in f["s"].items() if store[mo]["date"] in hist]
        # MPFA rounds or cuts to 2-4 decimals, so allow one step in the last decimal it shows.
        off = [x for x in both if abs(x[1] - x[2]) > 1.01 * 10 ** -max(2, len(str(x[2]).partition('.')[2]))]
        report["monthEndChecks"] += len(both)
        days = sorted(hist)
        jumps = [[b, hist[a], hist[b], hist[c]] for a, b, c in zip(days, days[1:], days[2:])
                 if abs(hist[b] / hist[a] - 1) > 0.08 and abs(hist[c] / hist[a] - 1) < abs(hist[b] / hist[a] - 1) / 3]
        if off or jumps:
            report["dailyRejected"].append([key, off, jumps])
        elif d > store[last]["date"]:
            f["daily"] = hist
    (DATA / "reconciliation.json").write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n")
    print(f"{len(funds)} funds, {len(store)} months to {store[last]['date']}; "
          f"{sum(f['checks'] for f in funds)} return checks, {len(report['gaps'])} funds with gaps, "
          f"{len(report['noPrice'])} without prices, {sum('daily' in f for f in funds)} with daily prices, "
          f"{len(report['dailyUnmatched'])} daily unmatched, {len(report['dailyRejected'])} rejected, "
          f"{report['monthEndChecks']} daily prices checked against month-ends")
    if len(report["gaps"]) > MAX_GAPS or sum(not f["s"] for f in funds) > MAX_GAPS:
        raise SystemExit("Too many funds fail reconciliation; page not rebuilt. See data/reconciliation.json")
    build.build(ROOT, table, funds, store, status, report["monthEndChecks"])


if __name__ == "__main__":
    main()
