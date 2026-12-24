"""Turn the reconciled data into one self-contained page, docs/index.html."""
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


def build(root, table, funds, store, status):
    keys = sorted(store)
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
            row["d"] = [d["date"], d["price"], round((d["price"] / s[last] - 1) * 100, 2)]
        out.append(row)
    data = {"asOf": table["asOf"], "years": table["years"], "priceDates": [store[k]["date"] for k in keys],
            "status": status, "checks": sum(f["checks"] for f in funds),
            "flagged": sum(bool(f["bad"]) for f in funds), "funds": out}
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    page = (root / "template" / "index.html").read_text().replace("/*DATA*/null", blob)
    (root / "docs").mkdir(exist_ok=True)
    (root / "docs" / "index.html").write_text(page)
