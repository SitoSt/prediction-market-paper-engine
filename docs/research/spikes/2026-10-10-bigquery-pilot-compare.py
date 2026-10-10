import json, sqlite3, bisect
from datetime import datetime, timezone
S="/private/tmp/claude-501/-Users-alfonsogarre-Workspace-Trading-bot/ecd9cd85-4913-403e-ac79-b5c15ae2e44f/scratchpad"
POOL=open(S+"/pool.txt").read().strip()
WSOL="So11111111111111111111111111111111111111112"
tx=json.load(open(S+"/pilot_tx.json"))
def ts(s):
    return datetime.fromisoformat(s.replace(" UTC","").replace("Z","")).replace(tzinfo=timezone.utc)
pts=[]
for r in tx:
    if r["status"]!="Success": continue
    res={}
    for b in r["post_token_balances"]:
        if b["owner"]==POOL: res[b["mint"]]=(int(b["amount"]),int(b["decimals"]))
    if WSOL in res and len(res)==2:
        q=res.pop(WSOL); (m,(a,d)),=res.items()
        pts.append((ts(r["block_timestamp"]), q[0]/1e9, a/10**d))
pts.sort(); print("puntos reconstruidos:",len(pts), "de", len(tx))
con=sqlite3.connect("/Users/alfonsogarre/Workspace/Trading_bot/data/memecoin.db")
rows=con.execute("select received_timestamp, raw_json from meme_snapshots where pool_address=? order by snapshot_id",(POOL,)).fetchall()
times=[p[0] for p in pts]
errp=[];errr=[];shown=0
for rt,rj in rows:
    a=json.loads(rj)["attributes"]; t=datetime.fromisoformat(rt)
    i=bisect.bisect_right(times,t)-1
    if i<0: continue
    sol,tok=pts[i][1],pts[i][2]
    solusd=float(a["quote_token_price_usd"]); px_gt=float(a["base_token_price_usd"]); res_gt=float(a["reserve_in_usd"])
    px=sol/tok*solusd; res=2*sol*solusd
    errp.append(px/px_gt-1); errr.append(res/res_gt-1)
    if shown<6 or shown%20==0: print(t.strftime("%d %H:%M"),f"precio rec/GT {px/px_gt:.4f}  reserva rec {res:,.0f} GT {res_gt:,.0f} (x{res/res_gt:.3f})  lag {(t-pts[i][0]).total_seconds():.0f}s")
    shown+=1
import statistics as st
print("n comparados",len(errp)); print("error precio mediana",f"{st.median(errp):+.2%}","abs p90",f"{sorted(map(abs,errp))[int(.9*len(errp))]:.2%}")
print("error reserva mediana",f"{st.median(errr):+.2%}","abs p90",f"{sorted(map(abs,errr))[int(.9*len(errr))]:.2%}")
