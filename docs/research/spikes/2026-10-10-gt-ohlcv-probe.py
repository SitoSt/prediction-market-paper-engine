# THROWAWAY spike: GeckoTerminal OHLCV/trades coverage for pools we already hold
import json, sqlite3, time, urllib.request, urllib.error
B="https://api.geckoterminal.com/api/v2/networks/solana/pools/"
H={"Accept":"application/json;version=20230302","User-Agent":"spike"}
def get(url):
    for _ in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url,headers=H),timeout=20) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            if e.code==429: time.sleep(20); continue
            return e.code, None
    return 429, None
db=sqlite3.connect("/Users/alfonsogarre/Workspace/Trading_bot/data/memecoin.db")
pools=["2Rw6RVkpxNM7XJwVbxrEYiyPrNnGpiv9TmRJr4agketu","12GmMZngUZrBRE1LRoisQaPrq2GbqurkhkJ3BCLto4Vc"]
extra=db.execute("select pool_address from meme_snapshots where network='solana' group by pool_address having count(*) between 3 and 5 limit 1").fetchone()
pools.append(extra[0])
out={}
for p in pools:
    n=db.execute("select count(*),min(received_timestamp),max(received_timestamp) from meme_snapshots where pool_address=?",(p,)).fetchone()
    s,o=get(B+p+"/ohlcv/minute?aggregate=1&limit=1000"); time.sleep(8)
    s2,t=get(B+p+"/trades"); time.sleep(8)
    c=o["data"]["attributes"]["ohlcv_list"] if o else []
    tr=t["data"] if t else []
    out[p]={"snapshots":n,"ohlcv_status":s,"candles":len(c),
      "first":c[-1][0] if c else None,"last":c[0][0] if c else None,
      "trades_status":s2,"trades":len(tr),
      "trade_keys":list(tr[0]["attributes"].keys()) if tr else None}
    json.dump(o,open(f"ohlcv_{p[:6]}.json","w")); json.dump(t,open(f"trades_{p[:6]}.json","w"))
print(json.dumps(out,indent=1))
