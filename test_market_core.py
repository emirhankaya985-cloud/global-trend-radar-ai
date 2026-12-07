import pandas as pd
from market_core import indicators, parse_symbols, signals

def frame(values):
    c=pd.Series(values,dtype=float)
    return pd.DataFrame({"Open":c-.1,"High":c+1,"Low":c-1,"Close":c,"Volume":100.0})

def test_symbols():
    assert parse_symbols("aapl, NVDA AAPL ^KS11 BZ=F !") == ["AAPL","NVDA","^KS11","BZ=F"]

def test_rsi_and_averages():
    f=indicators(frame(range(1,251)))
    assert f.iloc[-1].RSI==100
    assert f.iloc[-1].SMA20==240.5
    assert f.iloc[-1].Resistance==250
    assert f.iloc[-1].Support==229
    assert "RSI ≥ 70" in signals(f)

def test_flat_and_short():
    assert indicators(frame([10]*30)).iloc[-1].RSI==50
    assert signals(indicators(frame([10])))==[]
    assert pd.isna(indicators(frame([10]*10)).iloc[-1].SMA20)

def test_no_future_levels():
    f=indicators(frame(range(1,40)))
    assert f.iloc[-1].Resistance==39
    assert f.iloc[-1].BB_upper>f.iloc[-1].SMA20
