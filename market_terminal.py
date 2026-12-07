"""Local-first personal market terminal. Run with streamlit on localhost."""
import os, json
from pathlib import Path
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import streamlit as st
import yfinance as yf
from market_core import parse_symbols, indicators, signals

st.set_page_config(page_title="985 Market Terminal",layout="wide")
st.title("985 Market Terminal")
st.caption("Kişisel araştırma • Ücretsiz, gecikmeli/eksik olabilen veriler • Yatırım tavsiyesi değildir.")
private=Path.home()/".985-market-terminal"
watch=private/"watchlist.json"
try:
    saved=parse_symbols(" ".join(json.loads(watch.read_text(encoding="utf-8"))))
except (OSError,ValueError,TypeError):
    saved=[]
if "watch" not in st.session_state: st.session_state.watch=saved
with st.sidebar:
    st.header("Takip listesi")
    with st.form("add",clear_on_submit=True):
        raw=st.text_area("Sembol ekle (virgül, boşluk veya satır)")
        if st.form_submit_button("Ekle"):
            st.session_state.watch=list(dict.fromkeys(st.session_state.watch+parse_symbols(raw)))
    uploaded=st.file_uploader("Sembol listesi yükle (.txt/.csv)",type=["txt","csv"])
    if uploaded and st.button("Dosyadaki sembolleri ekle"):
        st.session_state.watch=list(dict.fromkeys(st.session_state.watch+parse_symbols(uploaded.getvalue().decode("utf-8-sig",errors="replace"))))
    rem=st.multiselect("Kaldır",st.session_state.watch)
    if st.button("Seçilenleri kaldır"): st.session_state.watch=[s for s in st.session_state.watch if s not in rem]
    if st.button("Yerel listeyi kaydet"):
        try:
            private.mkdir(mode=0o700,exist_ok=True)
            tmp=watch.with_suffix(".tmp")
            tmp.write_text(json.dumps(st.session_state.watch),encoding="utf-8")
            tmp.replace(watch)
            st.success("Yerel liste kaydedildi.")
        except OSError: st.error("Liste kaydedilemedi.")
    st.download_button("Listeyi dışa aktar","\n".join(st.session_state.watch),"watchlist.txt")
    st.write(f"{len(st.session_state.watch)} sembol • Uygulama liste sınırı koymaz.")
    st.caption("Yahoo sembolü kullan: ör. ^KS11, BZ=F, GC=F. Sembolleri sağlayıcıda doğrula.")
if not st.session_state.watch:
    st.info("Sol menüden sembol ekle veya liste yükle.")
    st.stop()

@st.cache_data(ttl=900,max_entries=256,show_spinner=False)
def load(symbol,period,interval):
    f=yf.Ticker(symbol).history(period=period,interval=interval,auto_adjust=True,timeout=12)
    if f.empty: raise ValueError("Veri yok")
    return indicators(f)

selected=st.selectbox("Sembol",st.session_state.watch)
tf=st.selectbox("Zaman aralığı",["Günlük","Haftalık","Saatlik","15 dakika"])
period,interval={"Günlük":("2y","1d"),"Haftalık":("5y","1wk"),"Saatlik":("60d","1h"),"15 dakika":("30d","15m")}[tf]
if st.button("Grafik verisini yenile"): load.clear(selected,period,interval)
try:
    f=load(selected,period,interval)
    if f.empty: raise ValueError("Veri yok")
except Exception:
    st.error("Fiyat verisi alınamadı. Sembolü, ağ bağlantısını veya sağlayıcı limitini kontrol et.")
    st.stop()
a=f.iloc[-1]
st.caption(f"Son veri: {f.index[-1]} • Düzeltilmiş OHLC • Son mum henüz kapanmamış olabilir.")
c=st.columns(4)
c[0].metric("Son kapanış",f"{a.Close:,.2f}")
c[1].metric("RSI 14",f"{a.RSI:.1f}" if pd.notna(a.RSI) else "Yetersiz veri")
c[2].metric("20 dönem destek",f"{a.Support:,.2f}" if pd.notna(a.Support) else "—")
c[3].metric("20 dönem direnç",f"{a.Resistance:,.2f}" if pd.notna(a.Resistance) else "—")
overlays=st.multiselect("Grafik göstergeleri",["SMA20","SMA50","SMA200","EMA20","EMA50","EMA200","BB_upper","BB_lower","Support","Resistance"],default=["EMA20","EMA50","Support","Resistance"])
fig=make_subplots(rows=4,cols=1,shared_xaxes=True,vertical_spacing=.04,row_heights=[.58,.14,.14,.14])
fig.add_trace(go.Candlestick(x=f.index,open=f.Open,high=f.High,low=f.Low,close=f.Close,name=selected),row=1,col=1)
for col in overlays: fig.add_trace(go.Scatter(x=f.index,y=f[col],mode="lines",name=col),row=1,col=1)
if "Volume" in f: fig.add_trace(go.Bar(x=f.index,y=f.Volume,name="Hacim"),row=2,col=1)
fig.add_trace(go.Scatter(x=f.index,y=f.RSI,name="RSI"),row=3,col=1)
for y in (30,70): fig.add_hline(y=y,line_dash="dot",row=3,col=1)
for col in ("MACD","MACD_signal"): fig.add_trace(go.Scatter(x=f.index,y=f[col],name=col),row=4,col=1)
fig.add_trace(go.Bar(x=f.index,y=f.MACD-f.MACD_signal,name="MACD histogram"),row=4,col=1)
fig.update_layout(height=850,xaxis_rangeslider_visible=False,hovermode="x unified",template="plotly_dark")
st.plotly_chart(fig,use_container_width=True,config={"scrollZoom":True,"modeBarButtonsToAdd":["drawline","drawrect","eraseshape"]})
st.subheader("Teknik sinyaller")
st.write(" • ".join(signals(f)) or "Son iki mumda tanımlı koşul yok.")
st.write("Son mum formasyonu: "+(a.Pattern or "Belirlenen formasyon yok"))
if "Volume_ratio" in f and pd.notna(a.Volume_ratio): st.write(f"Hacim / önceki 20 dönem ortalaması: {a.Volume_ratio:.2f}x")
threshold=st.number_input("Fiyat alarm seviyesi",min_value=0.0,value=0.0)
direction=st.radio("Alarm koşulu",["Üstünde/eşit","Altında/eşit"],horizontal=True)
if threshold and ((direction=="Üstünde/eşit" and a.Close>=threshold) or (direction=="Altında/eşit" and a.Close<=threshold)):
    st.warning("Fiyat alarm koşulu gerçekleşti (panel açıkken kontrol).")
st.caption("Sinyaller mekanik kurallardır; emir değildir. Panel kapalıyken fiyat alarmı çalışmaz.")

st.subheader("Takip listesi taraması")
batch=st.selectbox("Tarama grubu",range((len(st.session_state.watch)+9)//10),format_func=lambda n:f"{n*10+1}–{min(n*10+10,len(st.session_state.watch))}")
if st.button("Bu 10 sembolü tara"):
    rows=[]
    for symbol in st.session_state.watch[batch*10:batch*10+10]:
        try:
            h=load(symbol,"2y","1d"); last=h.iloc[-1]
            rows.append({"Sembol":symbol,"Fiyat":last.Close,"RSI":last.RSI,"Sinyal":", ".join(signals(h)),"Veri tarihi":str(h.index[-1])})
        except Exception: rows.append({"Sembol":symbol,"Sinyal":"Veri alınamadı"})
    st.dataframe(pd.DataFrame(rows),use_container_width=True)
st.subheader("Global Trend Radar — haberler")
st.caption("Mevcut Neon veritabanındaki kamuya açık finans haberleri; salt okunur.")
if not os.getenv("DATABASE_URL"):
    st.info("Haber bağlantısı için yerel DATABASE_URL ortam değişkeni gerekli.")
else:
    if st.button("Haberleri getir"):
        try:
            import psycopg
            with psycopg.connect(os.environ["DATABASE_URL"],connect_timeout=8,sslmode="require") as conn:
                with conn.cursor() as cur:
                    cur.execute("SET TRANSACTION READ ONLY")
                    cur.execute("SELECT title,url,published_at FROM radar_items WHERE category=%s ORDER BY first_seen DESC LIMIT 100",("finans",))
                    rows=cur.fetchall()
            for title,url,published in rows:
                st.write(title); st.caption(published or "Yayın tarihi bilinmiyor")
                if url.startswith(("https://","http://")): st.link_button("Kaynak",url)
            if not rows: st.info("Finans haberi kaydı yok.")
        except Exception:
            st.error("Haber bağlantısı kurulamadı; kimlik bilgileri gösterilmedi.")
