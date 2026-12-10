#!/usr/bin/env python3
"""
Investment tracker helper
-------------------------
Runs on your own computer and feeds Investment-Tracker.html with:
  * live NSE/BSE prices (Yahoo Finance, through the yfinance library)
  * Screener-style company summaries: ratios, quarterly and annual results,
    balance sheet, cash flow, business profile, shareholding, peers
  * a portfolio data file on disk (portfolio-data.json) so nothing is lost
    if the browser is cleared

It only listens on this computer (127.0.0.1) and refuses requests from other websites.

Start it with Start-Tracker.bat (Windows) or:  python tracker_helper.py
Then open http://127.0.0.1:8765/
"""
import json, math, os, shutil, sys, threading, time, traceback, webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, date, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

try:
    import yfinance as yf
    import pandas as pd
except ImportError:
    print("\nThe yfinance library is missing. Install it with:\n    python -m pip install --upgrade yfinance\n")
    input("Press Enter to close...")
    sys.exit(1)

VERSION = "2.0"
PORT = int(os.environ.get("TRACKER_PORT", "8765"))
HERE = os.path.dirname(os.path.abspath(__file__))
HTML = os.path.join(HERE, "Investment-Tracker.html")
STORE = os.path.join(HERE, "portfolio-data.json")
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
ALLOWED_ORIGINS = {"null", f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}

# ---------------------------------------------------------------- small helpers
_cache, _lock = {}, threading.Lock()
pool = ThreadPoolExecutor(max_workers=8)


def cached(key, ttl, fn):
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    val = fn()
    with _lock:
        _cache[key] = (now, val)
    return val


def num(v):
    """Plain float or None (handles numpy, NaN, inf, strings)."""
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


def sub(a, b):
    return None if a is None or b is None else a - b


def div(a, b):
    return None if a is None or b in (None, 0) else a / b


def isday(ts):
    return pd.Timestamp(ts).strftime("%Y-%m-%d")


def mtime(m):
    """Market time from history metadata as (epoch seconds, exchange-local date) or (None, None).
    yfinance may give an int epoch or an already-converted datetime."""
    v = m.get("regularMarketTime")
    if v is None:
        return None, None
    try:
        if isinstance(v, (int, float)) or (hasattr(v, "__int__") and not hasattr(v, "timestamp")):
            ep = int(v)
            off = int(m.get("gmtoffset") or 0)
            return ep, datetime.fromtimestamp(ep + off, timezone.utc).strftime("%Y-%m-%d")
        ts = pd.Timestamp(v)
        return int(ts.timestamp()), ts.strftime("%Y-%m-%d")
    except Exception:
        return None, None


# ---------------------------------------------------------------- prices
def _meta(t):
    try:
        return t.history_metadata or {}
    except Exception:
        return {}


def stock(sym, rng="2y"):
    """Price history + latest quote, in the shape the page expects."""
    t = yf.Ticker(sym)
    h = t.history(period=rng, interval="1d", auto_adjust=False)
    if h is None or h.empty:
        raise ValueError(f"No price data for {sym}. NSE symbols end in .NS, BSE in .BO (e.g. INFY.NS).")
    m = _meta(t)
    pts = {}
    for d, c in h["Close"].items():
        c = num(c)
        if c:
            pts[isday(d)] = round(c, 4)
    pts = sorted(pts.items())
    price = num(m.get("regularMarketPrice")) or pts[-1][1]
    pdate = mtime(m)[1] or pts[-1][0]
    pts = [list(p) for p in pts]
    if pts and pts[-1][0] == pdate:
        pts[-1][1] = price
    elif not pts or pts[-1][0] < pdate:
        pts.append([pdate, price])
    before = [p for p in pts if p[0] < pdate]
    prev = before[-1][1] if before else num(m.get("chartPreviousClose"))
    last = h.iloc[-1]

    def f2(v):
        v = num(v)
        return None if v is None else f"{v:,.2f}"

    info = {
        "Exchange": m.get("fullExchangeName") or m.get("exchangeName"),
        "Day range": f"{f2(m.get('regularMarketDayLow') or last.get('Low'))} – {f2(m.get('regularMarketDayHigh') or last.get('High'))}",
        "52-week range": f"{f2(m.get('fiftyTwoWeekLow'))} – {f2(m.get('fiftyTwoWeekHigh'))}" if m.get("fiftyTwoWeekLow") else None,
        "Volume": f"{int(num(m.get('regularMarketVolume')) or num(last.get('Volume')) or 0):,}",
        "Symbol": sym,
        "Source": "Yahoo Finance via helper (live)",
    }
    return {
        "code": sym,
        "name": m.get("longName") or m.get("shortName") or sym,
        "price": price, "prev": prev, "priceDate": pdate,
        "currency": m.get("currency") or "INR",
        "hi52": num(m.get("fiftyTwoWeekHigh")), "lo52": num(m.get("fiftyTwoWeekLow")),
        "info": {k: v for k, v in info.items() if v},
        "hist": pts,
    }


def quote(sym):
    """Light live quote for polling."""
    def go():
        t = yf.Ticker(sym)
        h = t.history(period="5d", interval="1d", auto_adjust=False)
        if h is None or h.empty:
            raise ValueError("no data")
        m = _meta(t)
        closes = [(isday(d), num(c)) for d, c in h["Close"].items() if num(c)]
        price = num(m.get("regularMarketPrice")) or closes[-1][1]
        ep, md = mtime(m)
        pdate = md or closes[-1][0]
        before = [c for c in closes if c[0] < pdate]
        prev = before[-1][1] if before else num(m.get("chartPreviousClose"))
        return {"price": price, "prev": prev, "priceDate": pdate,
                "time": ep or int(time.time()),
                "dayHigh": num(m.get("regularMarketDayHigh")), "dayLow": num(m.get("regularMarketDayLow")),
                "volume": num(m.get("regularMarketVolume")),
                "hi52": num(m.get("fiftyTwoWeekHigh")), "lo52": num(m.get("fiftyTwoWeekLow"))}
    return cached(("q", sym), 8, go)


def quotes(symbols):
    out = {}
    futs = {s: pool.submit(quote, s) for s in symbols}
    for s, f in futs.items():
        try:
            out[s] = f.result(timeout=25)
        except Exception as e:
            out[s] = {"error": str(e)}
    return out


def intraday(sym):
    def go():
        t = yf.Ticker(sym)
        h = t.history(period="1d", interval="5m", auto_adjust=False)
        if h is None or h.empty:
            h = t.history(period="5d", interval="15m", auto_adjust=False)
            if h is not None and not h.empty:
                lastday = isday(h.index[-1])
                h = h[[isday(i) == lastday for i in h.index]]
        if h is None or h.empty:
            return []
        return [[pd.Timestamp(d).strftime("%Y-%m-%dT%H:%M"), round(num(c), 4)] for d, c in h["Close"].items() if num(c)]
    return cached(("i", sym), 60, go)


def history(sym, rng):
    rng = rng if rng in {"1mo", "6mo", "1y", "2y", "5y", "10y", "max"} else "5y"
    return cached(("h", sym, rng), 900, lambda: stock(sym, rng)["hist"])


# ---------------------------------------------------------------- search & news
def _search(q, news=False):
    s = yf.Search(q, max_results=12, news_count=8 if news else 0)
    return s


def search(q):
    def go():
        res = []
        for x in _search(q).quotes or []:
            sym = x.get("symbol")
            if not sym:
                continue
            res.append({"code": sym, "name": x.get("longname") or x.get("shortname") or sym,
                        "sub": " · ".join(filter(None, [sym, x.get("exchDisp") or x.get("exchange"), x.get("typeDisp") or x.get("quoteType")]))})
        res.sort(key=lambda r: 0 if r["code"].endswith((".NS", ".BO")) else 1)
        return res
    return cached(("s", q.lower()), 300, go)


def news(q):
    def go():
        out = []
        for n in _search(q, news=True).news or []:
            c = n.get("content") if isinstance(n.get("content"), dict) else n
            link = n.get("link") or ((c.get("canonicalUrl") or {}).get("url") if isinstance(c.get("canonicalUrl"), dict) else None) \
                or ((c.get("clickThroughUrl") or {}).get("url") if isinstance(c.get("clickThroughUrl"), dict) else None)
            pub = n.get("publisher") or ((c.get("provider") or {}).get("displayName") if isinstance(c.get("provider"), dict) else None)
            t = n.get("providerPublishTime")
            if not t and c.get("pubDate"):
                try:
                    t = int(pd.Timestamp(c["pubDate"]).timestamp())
                except Exception:
                    t = None
            if c.get("title") or n.get("title"):
                out.append({"title": n.get("title") or c.get("title"), "pub": pub, "link": link, "t": (t or 0) * 1000})
        return out
    return cached(("n", q.lower()), 900, go)


# ---------------------------------------------------------------- company summary
def _row(df, *names):
    if df is None or df.empty:
        return None
    for n in names:
        if n in df.index:
            return df.loc[n]
    return None


def _val(s, c):
    if s is None:
        return None
    try:
        return num(s.get(c))
    except Exception:
        return None


def _cols(df, limit):
    if df is None or df.empty:
        return []
    cols = sorted(df.columns)
    return cols[-limit:]


def _label(c, quarterly):
    ts = pd.Timestamp(c)
    return ts.strftime("%b %Y") if quarterly else ts.strftime("Mar %Y") if ts.month == 3 else ts.strftime("%b %Y")


def pl_table(df, quarterly, scale, ttm_df=None):
    cols = _cols(df, 8 if quarterly else 12)
    if not cols:
        return None
    sales = _row(df, "Total Revenue", "Operating Revenue")
    ebitda = _row(df, "EBITDA", "Normalized EBITDA")
    dep = _row(df, "Reconciled Depreciation", "Depreciation And Amortization In Income Statement", "Depreciation Amortization Depletion")
    intr = _row(df, "Interest Expense", "Interest Expense Non Operating")
    pbt = _row(df, "Pretax Income")
    tax = _row(df, "Tax Provision")
    npf = _row(df, "Net Income", "Net Income Common Stockholders", "Net Income Including Noncontrolling Interests")
    eps = _row(df, "Diluted EPS", "Basic EPS")
    keys = ["sales", "exp", "op", "opm", "oth", "int", "dep", "pbt", "taxp", "np", "eps"]
    data = {k: [] for k in keys}

    def put(s, e, o, d, i, p, tx, n, ep):
        data["sales"].append(div(s, scale)); data["exp"].append(div(sub(s, o), scale)); data["op"].append(div(o, scale))
        data["opm"].append(None if div(o, s) is None else div(o, s) * 100)
        other = None if None in (p, o) else p - (o - (d or 0) - (i or 0))
        data["oth"].append(div(other, scale)); data["int"].append(div(i, scale)); data["dep"].append(div(d, scale))
        data["pbt"].append(div(p, scale)); data["taxp"].append(None if div(tx, p) is None else div(tx, p) * 100)
        data["np"].append(div(n, scale)); data["eps"].append(ep)

    for c in cols:
        put(_val(sales, c), None, _val(ebitda, c), _val(dep, c), _val(intr, c), _val(pbt, c), _val(tax, c), _val(npf, c), _val(eps, c))
    labels = [_label(c, quarterly) for c in cols]
    # trailing twelve months from the last four quarters
    if ttm_df is not None and not ttm_df.empty and len(ttm_df.columns) >= 4:
        q4 = sorted(ttm_df.columns)[-4:]

        def tsum(*names):
            r = _row(ttm_df, *names)
            vals = [_val(r, c) for c in q4]
            return None if r is None or any(v is None for v in vals) else sum(vals)
        put(tsum("Total Revenue", "Operating Revenue"), None, tsum("EBITDA", "Normalized EBITDA"),
            tsum("Reconciled Depreciation", "Depreciation And Amortization In Income Statement"),
            tsum("Interest Expense", "Interest Expense Non Operating"), tsum("Pretax Income"), tsum("Tax Provision"),
            tsum("Net Income", "Net Income Common Stockholders"), tsum("Diluted EPS", "Basic EPS"))
        labels.append("TTM")
    rows = [("Sales", "sales", "cr"), ("Expenses", "exp", "cr"), ("Operating profit", "op", "cr"), ("OPM %", "opm", "pct"),
            ("Other income", "oth", "cr"), ("Interest", "int", "cr"), ("Depreciation", "dep", "cr"),
            ("Profit before tax", "pbt", "cr"), ("Tax %", "taxp", "pct"), ("Net profit", "np", "cr"), ("EPS (₹)", "eps", "eps")]
    rows = [{"label": l, "fmt": f, "vals": data[k], "bold": k in ("sales", "op", "np")} for l, k, f in rows if any(v is not None for v in data[k])]
    return {"cols": labels, "rows": rows}


def bs_table(df, scale):
    cols = _cols(df, 12)
    if not cols:
        return None
    cap = _row(df, "Capital Stock", "Common Stock")
    eq = _row(df, "Stockholders Equity", "Common Stock Equity")
    debt = _row(df, "Total Debt")
    ta = _row(df, "Total Assets")
    ppe = _row(df, "Net PPE")
    cwip = _row(df, "Construction In Progress")
    inv = _row(df, "Investments And Advances", "Long Term Equity Investment", "Investmentin Financial Assets")
    cash = _row(df, "Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments")
    out = {k: [] for k in ["cap", "res", "debt", "othl", "tl", "fa", "cwip", "inv", "cash", "otha", "ta"]}
    for c in cols:
        cp, e, d, t = _val(cap, c), _val(eq, c), _val(debt, c), _val(ta, c)
        f, w, i, ch = _val(ppe, c), _val(cwip, c), _val(inv, c), _val(cash, c)
        out["cap"].append(div(cp, scale)); out["res"].append(div(sub(e, cp), scale)); out["debt"].append(div(d, scale))
        out["othl"].append(div(None if None in (t, e) else t - e - (d or 0), scale)); out["tl"].append(div(t, scale))
        out["fa"].append(div(f, scale)); out["cwip"].append(div(w, scale)); out["inv"].append(div(i, scale)); out["cash"].append(div(ch, scale))
        out["otha"].append(div(None if t is None else t - (f or 0) - (w or 0) - (i or 0) - (ch or 0), scale)); out["ta"].append(div(t, scale))
    rows = [("Equity capital", "cap"), ("Reserves", "res"), ("Borrowings", "debt"), ("Other liabilities", "othl"), ("Total liabilities", "tl"),
            ("Fixed assets", "fa"), ("CWIP", "cwip"), ("Investments", "inv"), ("Cash & equivalents", "cash"), ("Other assets", "otha"), ("Total assets", "ta")]
    return {"cols": [_label(c, False) for c in cols],
            "rows": [{"label": l, "fmt": "cr", "vals": out[k], "bold": k in ("tl", "ta", "debt")} for l, k in rows if any(v is not None for v in out[k])]}


def cf_table(df, scale):
    cols = _cols(df, 12)
    if not cols:
        return None
    spec = [("Cash from operating activity", ("Operating Cash Flow", "Cash Flow From Continuing Operating Activities")),
            ("Cash from investing activity", ("Investing Cash Flow", "Cash Flow From Continuing Investing Activities")),
            ("Cash from financing activity", ("Financing Cash Flow", "Cash Flow From Continuing Financing Activities")),
            ("Net cash flow", ("Changes In Cash",)), ("Free cash flow", ("Free Cash Flow",)), ("Capital expenditure", ("Capital Expenditure",))]
    rows = []
    for label, names in spec:
        r = _row(df, *names)
        vals = [div(_val(r, c), scale) for c in cols]
        if any(v is not None for v in vals):
            rows.append({"label": label, "fmt": "cr", "vals": vals, "bold": label.startswith(("Cash from op", "Free"))})
    return {"cols": [_label(c, False) for c in cols], "rows": rows}


def _safe(fn):
    try:
        v = fn()
        return v if v is not None else None
    except Exception:
        return None


def cagr(vals, years):
    vals = [v for v in vals if v is not None]
    if len(vals) < years + 1:
        return None
    a, b = vals[-years - 1], vals[-1]
    if a is None or b is None or a <= 0 or b <= 0:
        return None
    return ((b / a) ** (1 / years) - 1) * 100


def summary(sym):
    def go():
        t = yf.Ticker(sym)
        info = _safe(lambda: t.info) or {}
        cur = info.get("financialCurrency") or info.get("currency") or "INR"
        scale = 1e7 if cur == "INR" else 1e6
        unit = "₹ Cr" if cur == "INR" else f"{cur} M"
        qi = _safe(lambda: t.quarterly_income_stmt)
        ai = _safe(lambda: t.income_stmt)
        bs = _safe(lambda: t.balance_sheet)
        cf = _safe(lambda: t.cashflow)
        quarters = pl_table(qi, True, scale)
        annual = pl_table(ai, False, scale, ttm_df=qi)
        balance = bs_table(bs, scale)
        cash = cf_table(cf, scale)

        price = num(info.get("currentPrice")) or num(info.get("regularMarketPrice"))
        mcap = num(info.get("marketCap"))
        # ROCE = EBIT / (total assets - current liabilities), latest year
        roce = None
        if ai is not None and bs is not None and not ai.empty and not bs.empty:
            c_i, c_b = sorted(ai.columns)[-1], sorted(bs.columns)[-1]
            ebit = _val(_row(ai, "EBIT", "Operating Income"), c_i)
            ta = _val(_row(bs, "Total Assets"), c_b)
            cl = _val(_row(bs, "Current Liabilities"), c_b)
            if ebit is not None and ta and cl is not None and ta - cl > 0:
                roce = ebit / (ta - cl) * 100
        de = None
        if balance:
            rows = {r["label"]: r["vals"] for r in balance["rows"]}
            d, cap, res = (rows.get("Borrowings") or [None])[-1], (rows.get("Equity capital") or [None])[-1], (rows.get("Reserves") or [None])[-1]
            if d is not None and cap is not None and res is not None and cap + res > 0:
                de = d / (cap + res)
        dy = None
        if num(info.get("dividendRate")) and price:
            dy = num(info.get("dividendRate")) / price * 100
        elif num(info.get("trailingAnnualDividendYield")) is not None:
            dy = num(info.get("trailingAnnualDividendYield")) * 100
        roe = num(info.get("returnOnEquity"))
        roe = roe * 100 if roe is not None else None
        ins = num(info.get("heldPercentInsiders"))
        inst = num(info.get("heldPercentInstitutions"))

        ratios = [
            ("Market cap", div(mcap, scale), "crs"), ("Current price", price, "money"),
            ("High / low (52 wk)", [num(info.get("fiftyTwoWeekHigh")), num(info.get("fiftyTwoWeekLow"))], "hilo"),
            ("Stock P/E", num(info.get("trailingPE")), "x"), ("Forward P/E", num(info.get("forwardPE")), "x"),
            ("Book value", num(info.get("bookValue")), "money"), ("Price to book", num(info.get("priceToBook")), "x"),
            ("Dividend yield", dy, "pct"), ("ROCE", roce, "pct"), ("ROE", roe, "pct"),
            ("Debt to equity", de, "x2"), ("EPS (TTM)", num(info.get("trailingEps")), "money"),
            ("EV / EBITDA", num(info.get("enterpriseToEbitda")), "x"),
            ("Profit margin", None if num(info.get("profitMargins")) is None else num(info.get("profitMargins")) * 100, "pct"),
            ("Sales growth (YoY, latest qtr)", None if num(info.get("revenueGrowth")) is None else num(info.get("revenueGrowth")) * 100, "pct"),
            ("Beta", num(info.get("beta")), "x2"),
        ]
        ratios = [{"label": l, "value": v, "fmt": f} for l, v, f in ratios if v is not None and v != [None, None]]

        # compounded growth like Screener's boxes
        growth = []
        if annual:
            rows = {r["label"]: r["vals"] for r in annual["rows"]}
            yr_cols = [c for c in annual["cols"] if c != "TTM"]
            n = len(yr_cols)
            for label, key in (("Compounded sales growth", "Sales"), ("Compounded profit growth", "Net profit")):
                vals = (rows.get(key) or [])[:n]
                g = {f"{y} years": cagr(vals, y) for y in (1, 3, 5, 10) if len(vals) >= y + 1}
                g = {k: v for k, v in g.items() if v is not None}
                if g:
                    growth.append({"label": label, "vals": g})
        hist = _safe(lambda: history(sym, "5y")) or []
        if hist:
            last = hist[-1]
            pr = {}
            for y in (1, 3, 5):
                target = (pd.Timestamp(last[0]) - pd.DateOffset(years=y)).strftime("%Y-%m-%d")
                old = [p for p in hist if p[0] <= target]
                if old and old[-1][1] > 0:
                    pr[f"{y} years"] = ((last[1] / old[-1][1]) ** (1 / y) - 1) * 100
            if pr:
                growth.append({"label": "Stock price CAGR", "vals": pr})
        if roe is not None:
            growth.append({"label": "Return on equity", "vals": {"Latest": roe}})

        # automatic pros / cons from the numbers
        pros, cons = [], []
        if de is not None and de <= 0.05:
            pros.append("Company is almost debt free.")
        elif de is not None and de > 1:
            cons.append(f"Borrowings are high relative to equity (debt to equity {de:.2f}).")
        if roe is not None:
            if roe >= 18:
                pros.append(f"Strong return on equity of {roe:.1f}%.")
            elif roe < 8:
                cons.append(f"Low return on equity of {roe:.1f}%.")
        for g in growth:
            if g["label"] == "Compounded sales growth":
                v = g["vals"].get("3 years") or g["vals"].get("1 years")
                if v is not None and v >= 15:
                    pros.append(f"Sales have compounded at {v:.1f}% a year.")
                elif v is not None and v < 5:
                    cons.append(f"Poor sales growth of {v:.1f}% a year.")
        if num(info.get("priceToBook")) and num(info.get("priceToBook")) > 8:
            cons.append(f"Stock is trading at {num(info.get('priceToBook')):.1f} times its book value.")
        if dy is not None and dy >= 2.5:
            pros.append(f"Healthy dividend yield of {dy:.1f}%.")
        if annual:
            rows = {r["label"]: r["vals"] for r in annual["rows"]}
            npv = [v for v in (rows.get("Net profit") or [])[: len([c for c in annual["cols"] if c != "TTM"])] if v is not None]
            if len(npv) >= 2 and npv[-1] < npv[-2]:
                cons.append("Net profit fell in the latest financial year.")
        if cash and annual:
            cfo = next((r["vals"] for r in cash["rows"] if r["label"].startswith("Cash from op")), None)
            npr = next((r["vals"] for r in annual["rows"] if r["label"] == "Net profit"), None)
            if cfo and npr:
                a, b = sum(v for v in cfo if v is not None), sum(v for v in npr[: len(cfo)] if v is not None)
                if b > 0 and a < 0.7 * b:
                    cons.append("Cash from operations has lagged reported profits over these years.")
                elif b > 0 and a >= b:
                    pros.append("Cash from operations has matched or exceeded reported profits.")

        holding = [{"label": "Promoters & insiders", "value": ins * 100 if ins is not None else None},
                   {"label": "Institutions (FII + DII + funds)", "value": inst * 100 if inst is not None else None}]
        if ins is not None and inst is not None:
            holding.append({"label": "Public & others", "value": max(0.0, 100 - (ins + inst) * 100)})
        holding = [h for h in holding if h["value"] is not None]

        profile = {k: v for k, v in {
            "about": info.get("longBusinessSummary"), "sector": info.get("sector"), "industry": info.get("industry"),
            "website": info.get("website"), "employees": info.get("fullTimeEmployees"),
            "city": ", ".join(filter(None, [info.get("city"), info.get("country")])) or None,
            "name": info.get("longName") or info.get("shortName") or sym,
            "exchange": info.get("fullExchangeName") or info.get("exchange"),
        }.items() if v}
        return {"symbol": sym, "currency": cur, "unit": unit, "profile": profile, "ratios": ratios, "growth": growth,
                "pros": pros, "cons": cons, "holding": holding,
                "quarters": quarters, "annual": annual, "balance": balance, "cash": cash,
                "fetched": int(time.time()),
                "note": "Yahoo Finance usually holds about 4–5 years of annual and 5–6 quarters of results for Indian companies."}
    return cached(("sum", sym), 6 * 3600, go)


def peers(sym, custom=None):
    def row_from_quote(q):
        mc = num(q.get("marketCap"))
        return {"symbol": q.get("symbol"), "name": q.get("longName") or q.get("shortName") or q.get("symbol"),
                "price": num(q.get("regularMarketPrice") or q.get("currentPrice")), "pe": num(q.get("trailingPE")),
                "mcap": mc / 1e7 if mc else None, "pb": num(q.get("priceToBook")),
                "dy": (num(q.get("dividendRate")) / num(q.get("regularMarketPrice") or q.get("currentPrice")) * 100)
                if num(q.get("dividendRate")) and num(q.get("regularMarketPrice") or q.get("currentPrice")) else None,
                "roe": num(q.get("returnOnEquity")) * 100 if num(q.get("returnOnEquity")) is not None else None,
                "chg52": num(q.get("fiftyTwoWeekChangePercent")) if q.get("fiftyTwoWeekChangePercent") is not None
                else (num(q.get("52WeekChange")) * 100 if num(q.get("52WeekChange")) is not None else None)}

    def info_row(s):
        try:
            i = yf.Ticker(s).info or {}
            i["symbol"] = s
            return row_from_quote(i)
        except Exception:
            return {"symbol": s, "name": s}

    def go():
        if custom:
            syms = [s.strip().upper() for s in custom.split(",") if s.strip()][:12]
            if sym not in syms:
                syms.insert(0, sym)
            return {"source": "your list", "rows": list(pool.map(info_row, syms))}
        info = _safe(lambda: yf.Ticker(sym).info) or {}
        ind = info.get("industry")
        if not ind:
            return {"source": None, "rows": [], "note": "Industry not known for this company — add peers yourself."}
        exch = "BSE" if sym.endswith(".BO") else "NSI"
        try:
            q = yf.EquityQuery("and", [yf.EquityQuery("eq", ["region", "in"]), yf.EquityQuery("eq", ["exchange", exch]),
                                       yf.EquityQuery("eq", ["industry", ind])])
            res = yf.screen(q, sortField="intradaymarketcap", sortAsc=False, size=12)
            rows = [row_from_quote(x) for x in (res or {}).get("quotes", [])]
        except Exception as e:
            return {"source": None, "rows": [], "note": f"Automatic peer list unavailable ({e}). Add peers yourself."}
        if rows and not any(r["symbol"] == sym for r in rows):
            rows.insert(0, info_row(sym))
        # ROE is not in screener results: fill for up to 10 peers
        need = [r for r in rows if r.get("roe") is None][:10]
        for r, full in zip(need, pool.map(lambda r: info_row(r["symbol"]), need)):
            for k, v in full.items():
                if r.get(k) is None and v is not None:
                    r[k] = v
        return {"source": f"{ind} · {'BSE' if exch == 'BSE' else 'NSE'}", "rows": rows}
    return cached(("peers", sym, custom or ""), 6 * 3600, go)


# ---------------------------------------------------------------- data store on disk
_store_lock = threading.Lock()


def store_get():
    if not os.path.exists(STORE):
        return {}
    with open(STORE, "r", encoding="utf-8") as f:
        return json.load(f)


def store_put(data):
    with _store_lock:
        if os.path.exists(STORE):
            day = date.today().strftime("%Y-%m-%d")
            bdir = os.path.join(HERE, "backups")
            os.makedirs(bdir, exist_ok=True)
            bfile = os.path.join(bdir, f"portfolio-data-{day}.json")
            if not os.path.exists(bfile):
                shutil.copy2(STORE, bfile)
                olds = sorted(os.listdir(bdir))
                for o in olds[:-30]:
                    try:
                        os.remove(os.path.join(bdir, o))
                    except OSError:
                        pass
        tmp = STORE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, STORE)


# ---------------------------------------------------------------- web server
class Handler(BaseHTTPRequestHandler):
    server_version = "TrackerHelper/" + VERSION

    def log_message(self, fmt, *args):
        pass

    def _origin_ok(self):
        host = self.headers.get("Host", "")
        if host not in ALLOWED_HOSTS:
            return False
        o = self.headers.get("Origin")
        return o is None or o in ALLOWED_ORIGINS

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        o = self.headers.get("Origin")
        if o in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", o)
            self.send_header("Vary", "Origin")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        if not self._origin_ok():
            return self._send(403, {"error": "forbidden"})
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", self.headers.get("Origin") or "null")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Tracker")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Access-Control-Max-Age", "600")
        self.end_headers()

    def do_GET(self):
        if not self._origin_ok():
            return self._send(403, {"error": "Requests from other websites are refused."})
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        p = u.path
        try:
            if p in ("/", "/index.html", "/Investment-Tracker.html"):
                if not os.path.exists(HTML):
                    return self._send(404, b"Investment-Tracker.html must sit in the same folder as tracker_helper.py", "text/plain; charset=utf-8")
                with open(HTML, "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            if p == "/api/ping":
                return self._send(200, {"ok": True, "version": VERSION, "yfinance": getattr(yf, "__version__", "?"), "store": os.path.exists(STORE)})
            if p == "/api/search":
                return self._send(200, search(q.get("q", "")))
            if p == "/api/stock":
                return self._send(200, stock(q["symbol"]))
            if p == "/api/quotes":
                syms = [s for s in q.get("symbols", "").split(",") if s][:60]
                return self._send(200, quotes(syms))
            if p == "/api/intraday":
                return self._send(200, intraday(q["symbol"]))
            if p == "/api/history":
                return self._send(200, history(q["symbol"], q.get("range", "5y")))
            if p == "/api/news":
                return self._send(200, news(q.get("q", "")))
            if p == "/api/summary":
                return self._send(200, summary(q["symbol"]))
            if p == "/api/peers":
                return self._send(200, peers(q["symbol"], q.get("list")))
            if p == "/api/store":
                return self._send(200, store_get())
            return self._send(404, {"error": "not found"})
        except KeyError as e:
            return self._send(400, {"error": f"missing parameter {e}"})
        except Exception as e:
            traceback.print_exc()
            return self._send(500, {"error": str(e) or e.__class__.__name__})

    def do_POST(self):
        if not self._origin_ok() or self.headers.get("X-Tracker") != "1":
            return self._send(403, {"error": "forbidden"})
        if urlparse(self.path).path != "/api/store":
            return self._send(404, {"error": "not found"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 20 * 1024 * 1024:
                return self._send(413, {"error": "too large"})
            data = json.loads(self.rfile.read(n).decode("utf-8"))
            if not isinstance(data, dict) or not isinstance(data.get("assets"), list):
                return self._send(400, {"error": "not tracker data"})
            store_put(data)
            return self._send(200, {"ok": True})
        except Exception as e:
            return self._send(500, {"error": str(e)})


def main():
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        print(f"\nPort {PORT} is busy — the helper is probably already running.")
        print(f"Open http://127.0.0.1:{PORT}/ in your browser.\n")
        webbrowser.open(f"http://127.0.0.1:{PORT}/")
        input("Press Enter to close...")
        return
    url = f"http://127.0.0.1:{PORT}/"
    print("=" * 60)
    print(f" Investment tracker helper {VERSION} (yfinance {getattr(yf, '__version__', '?')})")
    print(f" Open: {url}")
    print(f" Data file: {STORE}")
    print(" Keep this window open while you use the tracker. Close it to stop.")
    print("=" * 60)
    if "--no-browser" not in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
