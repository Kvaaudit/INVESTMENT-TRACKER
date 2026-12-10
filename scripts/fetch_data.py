"""
Builds the data files the tracker page reads on GitHub Pages.

  python scripts/fetch_data.py live   -> latest prices + today's intraday chart (every ~10 min in market hours)
  python scripts/fetch_data.py full   -> also price history, company summary, peers and news (every evening)

Symbols come from watchlist.txt (one per line, NSE ends in .NS, BSE in .BO).
"""
import json, os, re, sys, time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tracker_helper as th  # same data code as the desktop helper

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")


def fsym(s):
    return re.sub(r"[^A-Za-z0-9._-]", "_", s)


def write(rel, obj):
    path = os.path.join(DATA, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, default=str, separators=(",", ":"))


def read(rel, default=None):
    try:
        with open(os.path.join(DATA, rel), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def watchlist():
    out = []
    with open(os.path.join(ROOT, "watchlist.txt"), encoding="utf-8") as f:
        for line in f:
            s = line.split("#", 1)[0].strip().upper()
            if s and s not in out:
                out.append(s)
    return out


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "live"
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    syms = watchlist()
    print(f"{mode} update for {len(syms)} symbols")
    meta = read("meta.json", {}) or {}
    problems = []

    if mode == "full":
        known = {x["code"]: x for x in (read("symbols.json", []) or [])}
        listed = []
        for s in syms:
            name = (known.get(s) or {}).get("name") or s
            try:
                st = th.stock(s, "5y")
                write(f"stock/{fsym(s)}.json", st)
                name = st.get("name") or name
            except Exception as e:
                problems.append(f"{s}: prices — {e}")
                print("  !", s, "prices:", e)
                continue
            for label, fn, rel in (("summary", lambda: th.summary(s), f"summary/{fsym(s)}.json"),
                                   ("peers", lambda: th.peers(s), f"peers/{fsym(s)}.json"),
                                   ("news", lambda: th.news(" ".join(name.split()[:3])), f"news/{fsym(s)}.json")):
                try:
                    write(rel, fn())
                except Exception as e:
                    problems.append(f"{s}: {label} — {e}")
                    print("  !", s, label, e)
            listed.append({"code": s, "name": name, "sub": s})
            print("  ok", s)
            time.sleep(0.5)
        write("symbols.json", listed)
        meta["full"] = now

    quotes = th.quotes(syms)
    write("live/quotes.json", {"generated": now, "quotes": quotes})
    for s in syms:
        try:
            write(f"live/intraday/{fsym(s)}.json", th.intraday(s))
        except Exception as e:
            print("  ! intraday", s, e)
    meta.update({"kind": "investment-tracker", "repo": os.environ.get("GITHUB_REPOSITORY", ""),
                 "branch": os.environ.get("GITHUB_REF_NAME", "main"), "live": now, "problems": problems[:50]})
    write("meta.json", meta)
    bad = [s for s, q in quotes.items() if q.get("error")]
    for s in bad:
        print("  ! price", s, quotes[s]["error"])
    print(f"done — {len(syms) - len(bad)} prices ok" + (f", failed: {', '.join(bad)}" if bad else ""))


if __name__ == "__main__":
    main()
