"""Fetch and parse the public sources. No derived numbers here: only what each source states."""
import concurrent.futures
import html as htmllib
import http.cookiejar
import io
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

import lxml.html
import msoffcrypto
import xlrd

UA = "Mozilla/5.0 (compatible; mpf-dashboard)"
MFP = "https://mfp.mpfa.org.hk/eng/mpp_list.jsp"
PRICE = ("https://www.mpfa.org.hk/en/-/media/files/information-centre/fund-information/"
         "monthly-fund-price/consolidated_list_for_{m}_{y}_read_only.xls")
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()


def get(url, data=None, headers=None, opener=None, tries=3, limit=None):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **(headers or {})})
    for i in range(tries):
        try:
            with (opener.open if opener else urllib.request.urlopen)(req, timeout=60) as r:
                return r.read(limit) if limit else r.read()
        except urllib.error.HTTPError as e:
            if e.code < 500 or i == tries - 1:
                raise
        except OSError:
            if i == tries - 1:
                raise
        time.sleep(3 * (i + 1))


def clean(s):
    return re.sub(r"\s+", " ", str(s).replace("\xa0", " ")).strip()


def num(s):
    s = clean(s).replace(",", "").replace("%", "")
    return float(s) if re.fullmatch(r"[+-]?\d+(\.\d+)?", s) else None


def dmy(s):
    m = re.fullmatch(r"(\d\d)-(\d\d)-(\d{4})", clean(s))
    return f"{m[3]}-{m[2]}-{m[1]}" if m else None


# ---------- MPFA fund table ----------
def fund_table(html=None):
    """All constituent funds (one row per unit class) with returns, risk and fees."""
    html = (html or get(MFP)).decode("utf-8")
    m = re.search(r"Latest information as of (\d+) (\w{3}) (\d{4})", html)
    as_of = f"{m[3]}-{MONTHS.index(m[2].lower()) + 1:02d}-{int(m[1]):02d}"
    # The fund risk indicator is in the row but commented out; the fund detail page shows it openly.
    html = re.sub(r"<!-- td style=(.*?)</td>\s*-->", r"<td data-risk='1' style=\1</td>", html, flags=re.S)
    doc = lxml.html.fromstring(html)
    # The five calendar years are labelled in the table header.
    head = " ".join(clean(x.text_content()) for x in doc.xpath("//table[@id='scrolltable']/thead"))
    years = sorted({int(y) for y in re.findall(r"\b(20\d\d)\b", head)}, reverse=True)
    if len(years) != 5:
        raise ValueError(f"expected 5 calendar years in header, found {years}")
    funds = []
    for tr in doc.xpath("//tbody[@id='tableContent']/tr"):
        td = tr.xpath("./td")
        t = [clean(x.text_content()) for x in td]
        if len(t) != 31 or td[8].get("data-risk") != "1":
            raise ValueError(f"unexpected row layout: {len(t)} cells {t[:6]}")
        funds.append({
            "id": int(tr.xpath(".//input[@name='sortlist_checkbox']/@value")[0]),
            "scheme": t[1], "name": t[3],
            "trustee": clean(td[4].xpath("./div/@title")[0]),
            "type": t[5], "launch": dmy(t[6]), "size": num(t[7]),
            "risk": num(t[8]), "riskClass": num(t[9]), "fer": num(t[10]),
            "ann": [num(x) for x in t[11:15]],   # 1Y, 5Y, 10Y, since launch
            "cum": [num(x) for x in t[15:19]],
            "cal": [num(x) for x in t[19:24]],
            # total management fee, then trustee/custodian, eMPF, member servicing, investment mgmt; guarantee charge
            "fees": t[24:30],
        })
    return {"asOf": as_of, "years": years, "funds": funds}


# ---------- MPFA monthly unit prices ----------
def price_file(y, m):
    """Return {date, rows} for a month, or None when MPFA has not published it."""
    try:
        raw = get(PRICE.format(m=MONTHS[m - 1], y=f"{y % 100:02d}"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    return parse_prices(raw, y, m)


def parse_prices(raw, y, m):
    if raw[:4] != b"\xd0\xcf\x11\xe0":   # site answers 200 with an HTML page when missing
        return None
    try:
        book = xlrd.open_workbook(file_contents=raw)
    except xlrd.XLRDError as e:
        if "encrypted" not in str(e):
            raise
        # "Read-only" workbooks saved with Excel's built-in default key; Excel opens them unprompted.
        o = msoffcrypto.OfficeFile(io.BytesIO(raw))
        o.load_key(password="VelvetSweatshop")
        b = io.BytesIO()
        o.decrypt(b)
        book = xlrd.open_workbook(file_contents=b.getvalue())
    s = book.sheet_by_index(0)
    d = re.search(r"as at\s*(\d+)\.(\d+)\.(\d{4})", str(s.cell_value(4, 3)))
    if not d or (int(d[3]), int(d[2])) != (y, m):
        raise ValueError(f"{y}-{m:02d}: file is dated {s.cell_value(4, 3)!r}")
    rows, scheme = [], None
    for r in range(7, s.nrows - 1, 2):
        v = s.row_values(r)
        if clean(v[0]).startswith("Note"):
            break
        scheme = clean(v[1]) or scheme
        name = clean(v[2])
        if not name:
            continue
        p = v[3]
        if not isinstance(p, float):
            # "bid / offer" pairs: take the bid (3b), and text cells holding one number.
            p = num(clean(p).split("/")[0])
        rows.append([scheme, name, clean(s.cell_value(r + 1, 2)), p])
    return {"date": f"{y}-{m:02d}-{int(d[1]):02d}", "rows": rows}


# ---------- trustees' daily prices ----------
# Each takes the dates wanted (newest first) and returns [(scheme, fund, date, price)].
# A source that only shows its latest price ignores the dates.
BCT = "https://www.bcthk.com/bin/servlet/"


def bct_dates():
    """Valuation dates for about the past year, newest first."""
    return json.loads(get(BCT + "fundDate?lang=en"))["data"]


def each(fn, jobs):
    """Run a few requests at a time: quick enough for a backfill, light on the site."""
    with concurrent.futures.ThreadPoolExecutor(3) as ex:
        return [row for rows in ex.map(lambda j: fn(*j), jobs) for row in rows]


def daily_bct(dates):
    schemes = [(x["fundSchemeInfoId"], x["name"]) for x in
               json.loads(get(BCT + "fundschemainfolist?lang=en&page=list"))["data"]
               if x["fundSchemeInfoId"] != "orso"]

    def one(sid, scheme, d):
        data = json.loads(get(BCT + f"fundInformation?lang=en&schemaInfoId={sid}&date={d}"))["data"] or {}
        funds = data.get("fundInformationList", [])
        names = [clean(f["name"]) for f in funds]     # unit classes share one name, so add the class
        out = []
        for f, n in zip(funds, names):
            p = f.get("fundPerformanceDetail") or {}
            if num(p.get("price") or "") and p.get("priceDate"):
                out.append((scheme, f"{n} - Class {f.get('unitClass', '')}" if names.count(n) > 1 else n,
                            p["priceDate"], num(p["price"])))
        return out
    return each(one, [(sid, scheme, d) for d in dates for sid, scheme in schemes])


def daily_bea(dates):
    doc = lxml.html.fromstring(get("https://www.hkbea.com/cgi-bin/rate_mpfcfp.jsp?language=en"))
    text = clean(doc.text_content())
    m = re.search(r"as at:\s*(\d\d)/(\d\d)/(\d{4})", text)
    date, scheme, out = f"{m[3]}-{m[2]}-{m[1]}", None, []
    for el in doc.iter("h4", "tr"):
        if el.tag == "h4":
            scheme = clean(el.text_content())
            continue
        c = [clean(x.text_content()) for x in el.xpath("./td")]
        if scheme and len(c) == 2 and num(c[1]):
            out.append((scheme, re.sub(r"\s*Note [\d, ]+$", "", c[0]), date, num(c[1])))
    return out


def daily_chinalife(dates):
    def one(d):
        r = json.loads(get("https://onepartner.chinalife.com.hk/prod-api/fundInformation/getLastestFundPriceList?effDate=" + d))
        return [("China Life MPF Master Trust Scheme", x["enNm"], x["effDate"], x["bidPrice"]) for x in r["data"] or []]
    return each(one, [(d,) for d in dates])


def daily_bocpt(dates):
    out = []
    for path, scheme in (("easy-choice-mpf", "BOC-Prudential Easy-Choice Mandatory Provident Fund Scheme"),
                         ("my-choice-mpf", "My Choice Mandatory Provident Fund Scheme")):
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        page = lxml.html.fromstring(get(f"https://www.bocpt.com/homepage/en/{path}/fund-price-enquiry/", opener=op))
        form = page.xpath("//form[contains(@action,'FundPriceEnquiry')]")[0]
        for d in dates:
            body = urllib.parse.urlencode({**dict(form.form_values()), "StartDate": "/".join(d.split("-")[::-1])}).encode()
            r = json.loads(json.loads(get("https://www.bocpt.com" + form.get("action"), body,
                                          {"X-Requested-With": "XMLHttpRequest"}, op).decode("utf-8")))
            day = r["Table"][0]["price_date"]
            out += [(scheme, clean(htmllib.unescape(x["fund_name"])), day, num(x["bid_price"])) for x in r["Table1"]]
    return [x for x in out if x[3]]


def daily_aia(dates):
    base = "https://www3.aia-pt.com.hk/common_ws/aiapt/FundPrice/"
    iso = lambda d: f"{d[:4]}-{d[4:6]}-{d[6:]}"
    rows = json.loads(get(base + "getFundPriceList/mpf"))
    out = [(x["scheme"], clean(htmllib.unescape(x["constituentFund"])), iso(x["valutationDate"]), num(x["unitPrice"] or ""))
           for x in rows]
    if set(dates) - {x[2] for x in out}:      # past prices come one fund at a time
        def one(x):
            t = get(base + "getFundDetails/" + x["fundCode"]).decode("utf-8")
            return [(x["scheme"], clean(htmllib.unescape(x["constituentFund"])), iso(d), num(p))
                    for p, d in re.findall(r'"price":"([\d.]+)","pdate":"(\d{8})"', t) if iso(d) in dates]
        out += each(one, [(x,) for x in rows])
    return [x for x in out if x[3]]


def daily_bcom(dates):
    # A 5 MB script holding 26 years of prices, newest first: read only as far back as needed.
    t = get("https://www.bocomtrust.com.hk/BankCommSite/shtml/trust/tw/trust/js/pricedata.js",
            limit=60_000 + 1_300 * len(dates)).decode("utf-8", "ignore")
    codes, names = (re.findall(r'"([^"]*)"', re.search(v + r" = new Array\((.*?)\);", t, re.S)[1])
                    for v in ("fundcode", "fundEngName"))
    if len(codes) != len(names):
        raise ValueError(f"{len(codes)} codes but {len(names)} names")
    name = dict(zip(codes, names))
    return [("BCOM Joyful Retirement MPF Scheme", clean(name[c]), d, float(p))
            for d, c, p in re.findall(r'bidprice\["(\d{4}-\d\d-\d\d)-(\w+)"\]\s*=\s*"([\d.]+)"', t)
            if d in dates and c in name]


DAILY = {"AIA": daily_aia, "BCOM": daily_bcom, "BCT": daily_bct, "BEA": daily_bea, "China Life": daily_chinalife,
         "BOCI-Prudential": daily_bocpt}
