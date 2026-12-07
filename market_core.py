"""Daily/intraday technical indicators; independent of data providers."""
import re
import pandas as pd

SYMBOL = re.compile(r"^[A-Z0-9^=._-]{1,30}$")
def parse_symbols(raw):
    return list(dict.fromkeys(s for x in re.split(r"[,;\s]+", raw.upper()) if (s:=x.strip()) and SYMBOL.fullmatch(s)))

def indicators(frame):
    f=frame.copy().sort_index()
    f=f.dropna(subset=["Open","High","Low","Close"])
    c=f["Close"].astype(float)
    for n in (20,50,200):
        f[f"SMA{n}"]=c.rolling(n).mean()
        f[f"EMA{n}"]=c.ewm(span=n,adjust=False,min_periods=n).mean()
    d=c.diff()
    gain=d.clip(lower=0).ewm(alpha=1/14,adjust=False,min_periods=14).mean()
    loss=(-d.clip(upper=0)).ewm(alpha=1/14,adjust=False,min_periods=14).mean()
    f["RSI"]=100-100/(1+gain/loss)
    f.loc[(loss==0)&(gain==0),"RSI"]=50
    f.loc[(loss==0)&(gain>0),"RSI"]=100
    f["MACD"]=c.ewm(span=12,adjust=False,min_periods=12).mean()-c.ewm(span=26,adjust=False,min_periods=26).mean()
    f["MACD_signal"]=f["MACD"].ewm(span=9,adjust=False,min_periods=9).mean()
    sd=c.rolling(20).std(ddof=0)
    f["BB_upper"]=f["SMA20"]+2*sd
    f["BB_lower"]=f["SMA20"]-2*sd
    f["Support"]=f["Low"].shift(1).rolling(20).min()
    f["Resistance"]=f["High"].shift(1).rolling(20).max()
    if "Volume" in f:
        f["Volume_ratio"]=f["Volume"]/f["Volume"].shift(1).rolling(20).mean().replace(0,float("nan"))
    spread=(f.High-f.Low).replace(0,float("nan"))
    body=(f.Close-f.Open).abs()
    lower=f[["Open","Close"]].min(axis=1)-f.Low
    upper=f.High-f[["Open","Close"]].max(axis=1)
    f["Pattern"]=""
    f.loc[body<=spread*.1,"Pattern"]="Doji"
    f.loc[(body>spread*.1)&(lower>=2*body)&(upper<=body),"Pattern"]="Çekiç benzeri"
    prev_o=f.Open.shift(); prev_c=f.Close.shift()
    f.loc[(prev_c<prev_o)&(f.Close>f.Open)&(f.Open<=prev_c)&(f.Close>=prev_o),"Pattern"]="Boğa yutan"
    f.loc[(prev_c>prev_o)&(f.Close<f.Open)&(f.Open>=prev_c)&(f.Close<=prev_o),"Pattern"]="Ayı yutan"
    return f

def signals(f):
    if len(f)<2: return []
    a,b=f.iloc[-2],f.iloc[-1]; out=[]
    for key,label in [("SMA20","SMA20"),("SMA50","SMA50"),("Resistance","Direnç"),("Support","Destek")]:
        if pd.notna(a[key]) and pd.notna(b[key]):
            if a.Close<=a[key] and b.Close>b[key]: out.append(label+" yukarı kesildi")
            if a.Close>=a[key] and b.Close<b[key]: out.append(label+" aşağı kesildi")
    if pd.notna(b.RSI):
        if b.RSI>=70: out.append("RSI ≥ 70")
        elif b.RSI<=30: out.append("RSI ≤ 30")
    if pd.notna(a.MACD_signal) and pd.notna(b.MACD_signal):
        if a.MACD<=a.MACD_signal and b.MACD>b.MACD_signal: out.append("MACD yukarı kesişim")
        if a.MACD>=a.MACD_signal and b.MACD<b.MACD_signal: out.append("MACD aşağı kesişim")
    return out
