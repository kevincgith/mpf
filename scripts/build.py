"""Turn the reconciled data into one self-contained page, docs/index.html."""
import datetime as dt
import json
import math
import statistics


def months_back(key, n):
    y, m = map(int, key.split("-"))
    t = y * 12 + m - 1 - n
    return f"{t // 12}-{t % 12 + 1:02d}"


def metrics(s, last):
    """Figures MPFA does not publish, calculated from its month-end prices. None when history is short."""
    out = {"ytd": None, "r3": None, "vol": None, "mdd": None}
    if last not in s:
        return out
    dec = f"{int(last[:4]) - 1}-12"
    if dec in s:
        out["ytd"] = round((s[last] / s[dec] - 1) * 100, 2)
    window = [s.get(months_back(last, i)) for i in range(36, -1, -1)]
    if all(window):
        out["r3"] = round(((window[-1] / window[0]) ** (1 / 3) - 1) * 100, 2)
        rets = [b / a - 1 for a, b in zip(window, window[1:])]
        out["vol"] = round(statistics.stdev(rets) * math.sqrt(12) * 100, 2)
    five = [s.get(months_back(last, i)) for i in range(60, -1, -1)]
    if all(five):
        peak, worst = 0, 0
        for p in five:
            peak = max(peak, p)
            worst = min(worst, p / peak - 1)
        out["mdd"] = round(worst * 100, 2)
    return out


def days_between(a, b):
    return (dt.date.fromisoformat(b) - dt.date.fromisoformat(a)).days


def build(root, table, funds, store, status, checks):
    keys = sorted(store)
    newest = max((max(f["daily"]) for f in funds if "daily" in f), default=None)
    since = newest and f"{int(newest[:4]) - 1}{newest[4:7]}-01"      # daily points for the past year, months before
    days = sorted({d for f in funds for d in f.get("daily", {}) if d >= since})
    last = keys[-1]
    out = []
    for f in funds:
        s, d = f["s"], f.get("daily")
        kind, _, cat = f["type"].partition(" - ")
        row = {k: f[k] for k in ("id", "scheme", "name", "trustee", "launch", "size", "risk", "riskClass",
                                 "fer", "ann", "cum", "cal", "fees")}
        row.update(kind=kind, cat=cat.replace("Default Investment Strategy", "DIS") or kind,
                   dis="Default Investment Strategy" in f["type"], bad=bool(f["bad"]),
                   s=[s.get(k) for k in keys], **metrics(s, last))
        if d:
            new = max(d)
            past = sorted(d)
            ratio = lambda base: round((d[new] / base - 1) * 100, 2) if base else None
            dec = f"{int(new[:4]) - 1}-12"
            year = f"{int(new[:4]) - 1}{new[4:]}"         # same day a year earlier, or the last price before it
            before = [x for x in past if x <= year]
            old = d[before[-1]] if before and days_between(before[-1], year) <= 7 else None
            prev = d[past[-2]] if len(past) > 1 and days_between(past[-2], new) <= 7 else None
            # date, price, since month-end, one day, year to date, one year
            row["d"] = [new, d[new], ratio(s[last]), ratio(prev), ratio(s.get(dec)), ratio(old)]
            line = [d.get(x) for x in days]
            at = next(i for i, x in enumerate(line) if x)
            row["dp"] = [at] + line[at:]
        out.append(row)
    data = {"asOf": table["asOf"], "years": table["years"], "priceDates": [store[k]["date"] for k in keys],
            "days": days, "monthEndChecks": checks, "status": status, "checks": sum(f["checks"] for f in funds),
            "flagged": sum(bool(f["bad"]) for f in funds), "funds": out}
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    page = (root / "template" / "index.html").read_text().replace("/*DATA*/null", blob)
    (root / "docs").mkdir(exist_ok=True)
    (root / "docs" / "index.html").write_text(page)
