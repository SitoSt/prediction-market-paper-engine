"""Exploratory (NOT evidence) backtest of simple rules on consolidated Solana pools, GeckoTerminal OHLCV 15m.

Rules fixed before running. Look-ahead/survivorship caveat: the pool universe is "top by 24h volume today".
Usage: python3 2026-10-10-consolidated-ohlcv-backtest.py SCRATCH_DIR   (needs cand.json from the universe step)
"""
import hashlib
import json
import os
import random
import statistics as st
import sys
import time
import urllib.request

S = sys.argv[1]
COST = 0.025          # round-trip cost, fraction of ticket
MAX_HOLD = 96         # candles (24 h of 15 m)
VARIANTS = {"main (stop 10%, tp 20%)": (0.10, 0.20), "sens (stop 5%, tp 10%)": (0.05, 0.10)}


def fetch(addr):
    path = f"{S}/ohlcv_{addr}.json"
    if os.path.exists(path):
        return json.load(open(path))
    url = f"https://api.geckoterminal.com/api/v2/networks/solana/pools/{addr}/ohlcv/minute?aggregate=15&limit=1000"
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"accept": "application/json;version=20230302"})
            d = json.load(urllib.request.urlopen(req, timeout=30))
            lst = sorted(d["data"]["attributes"]["ohlcv_list"])  # [ts,o,h,l,c,v]
            json.dump(lst, open(path, "w"))
            time.sleep(9)
            return lst
        except Exception as e:  # 429 etc.
            print("retry", addr[:6], e)
            time.sleep(35)
    return []


def simulate(c, i, stop, tp):
    """Enter at open of candle i; return net return."""
    entry = c[i][1]
    if entry <= 0:
        return None
    last = None
    for j in range(i, min(i + MAX_HOLD, len(c))):
        lo, hi = c[j][3], c[j][2]
        if lo <= entry * (1 - stop):
            return -stop - COST
        if hi >= entry * (1 + tp):
            return tp - COST
        last = c[j][4]
    return None if last is None else last / entry - 1 - COST


def signals(c):
    brk, dip = [], []
    for i in range(17, len(c) - 1):
        if c[i][4] > max(x[2] for x in c[i - 16:i]):
            brk.append(i + 1)
        if c[i][4] <= c[i - 4][4] * 0.95:
            dip.append(i + 1)
    return brk, dip


def boot(a, b, n=2000):
    rnd = random.Random(1)
    diffs = []
    for _ in range(n):
        diffs.append(st.mean(rnd.choices(a, k=len(a))) - st.mean(rnd.choices(b, k=len(b))))
    diffs.sort()
    return diffs[int(0.025 * n)], diffs[int(0.975 * n)]


cand = json.load(open(f"{S}/cand.json"))
seen, pools = set(), []
for r in sorted(cand, key=lambda r: -r["liq"]):
    t = r["name"].split(" / ")[0]
    if t not in seen:
        seen.add(t)
        pools.append(r)
data = {}
for r in pools:
    c = fetch(r["addr"])
    if len(c) > 200:
        data[r["name"]] = c
print(len(data), "pools con velas:", ", ".join(f"{k.split(' / ')[0]}({len(v)})" for k, v in data.items()))

for label, (stop, tp) in VARIANTS.items():
    res = {"ruptura": [], "caida": [], "azar": []}
    for name, c in data.items():
        brk, dip = signals(c)
        rate = (len(brk) + len(dip)) / 2 / max(len(c) - 18, 1)
        for kind, idxs in (("ruptura", brk), ("caida", dip)):
            last_exit = -1
            for i in idxs:
                if i <= last_exit:
                    continue
                r_ = simulate(c, i, stop, tp)
                if r_ is not None:
                    res[kind].append(r_)
                    last_exit = i + 4  # crude non-overlap
        for i in range(17, len(c) - 1):
            h = int(hashlib.sha256(f"{name}|{c[i][0]}".encode()).hexdigest()[:8], 16) / 2**32
            if h < rate:
                r_ = simulate(c, i + 1, stop, tp)
                if r_ is not None:
                    res["azar"].append(r_)
    print(f"\n== {label}; coste ida y vuelta {COST:.1%}; salida máx 24 h")
    for k, v in res.items():
        if v:
            print(f"  {k:8s} n={len(v):5d} media neta {st.mean(v):+.2%}  gana {sum(x>0 for x in v)/len(v):.0%}  peor {min(v):+.1%}")
    for k in ("ruptura", "caida"):
        if res[k] and res["azar"]:
            lo, hi = boot(res[k], res["azar"])
            print(f"  {k} - azar: dif {st.mean(res[k])-st.mean(res['azar']):+.2%}  IC95 [{lo:+.2%}, {hi:+.2%}]")
