f=0.005; net=0.05
def legs(size,R):
    q=R/2; x=1.0
    sin=size*(1-f); out=x*sin/(q+sin)
    buy_short=sin/q                      # exec price vs mid, buy leg
    t=out                                # sell the same tokens against the SAME snapshot reserves
    gross=q*t/(x+t); sell_short=1-gross/(q/x*t)
    return buy_short, sell_short
def cost(size,R):
    b,s=legs(size,R)
    return 2*f+b+s+2*net/size
sizes=[10,25,50,100,250]
print("Suelo (solo comisiones, impacto reversible): 2x0,5% + 2x0,05$ red ->",*[f"{(2*f+2*net/s)*100:.1f}% @ {s}$" for s in sizes])
print("\nCoste ida y vuelta CONSERVADOR (impacto en ambas patas, como el simulador), % del ticket")
print("liq USD   "+"".join(f"{s:>8}$" for s in sizes))
for R in (1000,2000,2500,5000,10000,20000,50000):
    print(f"{R:>8,}  "+"".join(f"{cost(s,R)*100:>8.1f}%" for s in sizes))
print("\nTicket máximo para que el coste ida y vuelta <= 3% / 5% (conservador)")
for R in (2000,2500,5000,10000,20000,50000):
    out=[]
    for lim in (.03,.05):
        best=0
        for s in range(1,5001):
            if cost(s,R)<=lim: best=s
        out.append(best)
    print(f"  liq {R:>6,}$: <=3% -> {out[0]}$ | <=5% -> {out[1]}$")
