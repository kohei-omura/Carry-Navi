#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FX Carry Navi — 金利差（キャリー）特化ナビ / スイング・ポジション向け
---------------------------------------------------------------------
元のFX Navi / FX-Signal-Notifier(USD/EUR/GBP/AUD円のスキャル・デイ)とは重ならない、
金利差が大きいクロス円＋AUD/NZDを対象。GMOクリック証券FXに存在し、GMOコインAPIで価格が取れるペアのみ。
  TRY/JPY  ZAR/JPY  MXN/JPY  HUF/JPY  NZD/JPY  CAD/JPY  AUD/NZD
判定 = トレンド(テクニカル) × キャリー(金利差/スワップ方向) を、ボラティリティで調整した
「キャリー対リスク(carry-to-risk)」でランキング。4時間足ベースのスイング設計。
GMOコイン外国為替FX Public API + GitHub Actions + LINE/メール + ダッシュボード(carry_status.json)。

⚠️ 金利・スワップは変動します。キャリー取引は急落(アンワインド)・新興国通貨下落の尾部リスクが大。
   特にTRYは超高金利＝高インフレ・減価リスク。表示は判断補助で、利益も最適値も保証しません。自己責任で。
"""
import os, sys, json, math, smtplib, datetime
from email.mime.text import MIMEText
from email.utils import formatdate
from zoneinfo import ZoneInfo
import requests
import carry_private   # 個人の記録を置く非公開リポジトリ
import carry_link   # FX Navi(FX-Signal-Notifier)との連携（円の強さ・指標カレンダー・FX保有）

JST = ZoneInfo("Asia/Tokyo")
BASE = "https://forex-api.coin.z.com/public/v1"
PRICE_TYPE = "BID"
SYMBOLS = ["TRY_JPY","ZAR_JPY","MXN_JPY","HUF_JPY","NZD_JPY","CAD_JPY","AUD_NZD"]

# ===== 政策金利(%)  as of 2026-11-04（要確認・編集可）=====
# 出典: 松井証券 政策金利一覧 https://finance.matsui.co.jp/interest-rates/index （2026-11-04 23:30更新）
#   BoJ 1.25(10/30) / CBRT 36.00(10/22) / SARB 7.25(9/23) / Banxico 6.50(9/24) / MNB 5.50(10/20)
#   RBNZ 2.75(10/28) / BoC 2.50(10/28) / RBA 4.85(11/3)
POLICY_RATES = {"JPY":1.25, "TRY":36.0, "ZAR":7.25, "MXN":6.50, "HUF":5.50, "NZD":2.75, "CAD":2.50, "AUD":4.85}
RATE_ASOF = "2026-11-04"

# ===== GMOクリック証券FXの取扱ペア一覧（アプリ表示用）=====
# role: carry=本アプリ対象 / notifier=FX-Signal-Notifier担当 / none=対象外 / nodata=クリック証券にあるがGMOコインAPIに無く価格取得不可
UNIVERSE = [
 ("USD_JPY","notifier","FX-Signal-Notifier担当（スキャル・デイ）"),
 ("EUR_JPY","notifier","FX-Signal-Notifier担当（スキャル・デイ）"),
 ("GBP_JPY","notifier","FX-Signal-Notifier担当（スキャル・デイ）"),
 ("AUD_JPY","notifier","FX-Signal-Notifier担当（スキャル・デイ）"),
 ("NZD_JPY","carry","金利差+ 低ボラ寄りの王道キャリー"),
 ("CAD_JPY","carry","金利差+ 比較的安定"),
 ("CHF_JPY","none","金利差マイナス（買いで負スワップ）"),
 ("TRY_JPY","carry","超高金利・減価リスク特大"),
 ("ZAR_JPY","carry","高金利・新興国"),
 ("MXN_JPY","carry","高金利・新興国（C/R良好）"),
 ("HUF_JPY","carry","高金利・新興国"),
 ("CZK_JPY","nodata","GMOコインAPIに無く価格取得不可"),
 ("PLN_JPY","nodata","GMOコインAPIに無く価格取得不可"),
 ("AUD_NZD","carry","★追加：JPYを介さない金利差。Notifierと値動きが独立"),
 ("EUR_USD","none","金利差が小さく対象外"),
 ("GBP_USD","none","金利差が小さく対象外"),
 ("AUD_USD","none","USD系は本アプリの対象外"),
 ("NZD_USD","none","USD系は本アプリの対象外"),
 ("EUR_GBP","none","金利差が小さく対象外"),
 ("EUR_AUD","nodata","GMOコインAPIに無く価格取得不可"),
 ("GBP_AUD","nodata","GMOコインAPIに無く価格取得不可"),
 ("EUR_CHF","nodata","GMOコインAPIに無く価格取得不可"),
 ("GBP_CHF","nodata","GMOコインAPIに無く価格取得不可"),
 ("USD_CHF","nodata","GMOコインAPIに無く価格取得不可"),
]

# ===== スイング設定（4時間足）=====
P = {"interval":"4hour","ema_f":21,"ema_s":55,"rsi":14,"macd":(12,26,9),"bb":(20,2.0),"adx":14,"atr":14}
TREND_TH   = 0.25     # トレンドスコアのしきい値
SL_ATR     = 2.0      # SL = entry - 2.0×ATR(4h)
TP_ATR     = 3.0      # TP = entry + 3.0×ATR  → リスクリワード 1:1.5
HIGH_VOL_PCT = 18.0   # 年率ボラがこれ以上なら「高ボラ」警告
PERIODS_PER_YEAR = 6*252   # 4時間足の年間本数の目安
W_EMA,W_MACD,W_RSI,W_BB = 0.40,0.30,0.15,0.15
CHART_POINTS = 60
STATUS_FILE = "carry_status.json"
MUTE_FILE = "notify_mute.json"   # ← 通知ミュート設定（muted:true で通知を止める）
_OHLC = {}

# ===== 通知の重複防止（LINE枠をFX Naviと共有しているため）=====
# 毎時実行で同じ「買い（順張り）」を繰り返し送らないよう、新しく買いに転じた時だけ通知する。
# 一度通知したペアは、トレンドが TREND_TH − REARM_GAP を下回るまで再通知しない（しきい値付近のチラつき防止）。
REARM_GAP = 0.10
# 円高警戒（FX Navi連携の円の強さ）中の扱い。False=注意書きを付けて通知 / True=通知を止める
YEN_WARN_BLOCK = False

# ===== 想定保有・勝率の検証設定 =====
STATS_WINDOW = 500    # 直近何本(4h)のシグナルを検証対象にするか（≒83日）
STATS_LOOKBACK = 220  # 各バーで指標を再計算する際の遡り本数
BAR_HOURS = 4         # 4時間足
PX_DEC = 5            # 価格の丸め桁（AUD/NZDは5桁、円クロスは3桁で十分だが共通で5）


# ---------- データ取得（4時間足は date=年 で一括）----------
def get_ohlc(symbol):
    if symbol in _OHLC: return _OHLC[symbol]
    yr = datetime.datetime.now(JST).year
    rows = {}
    for y in (yr, yr-1):
        try:
            j = requests.get(f"{BASE}/klines", timeout=20, params={
                "symbol":symbol,"priceType":PRICE_TYPE,"interval":P["interval"],"date":str(y)}).json()
            if j.get("status")==0:
                for k in j.get("data",[]):
                    rows[int(k["openTime"])] = (float(k["high"]),float(k["low"]),float(k["close"]))
        except Exception as e:
            print(f"[WARN] {symbol} klines失敗: {e}", file=sys.stderr)
        if len(rows) >= 200: break
    out = [rows[t] for t in sorted(rows)]
    _OHLC[symbol] = out
    return out

def fetch_ticker():
    out={}
    try:
        for d in requests.get(f"{BASE}/ticker",timeout=10).json().get("data",[]):
            out[d["symbol"]]={"bid":float(d["bid"]),"ask":float(d["ask"]),"ts":d.get("timestamp")}
    except Exception as e:
        print(f"[WARN] ticker失敗: {e}",file=sys.stderr)
    return out

def market_is_open():
    try:
        return requests.get(f"{BASE}/status",timeout=10).json().get("data",{}).get("status")=="OPEN"
    except Exception:
        return True


# ---------- 指標 ----------
def clamp(x,lo=-1.0,hi=1.0): return max(lo,min(hi,x))
def ema_series(v,p):
    if len(v)<p: return [None]*len(v)
    k=2/(p+1); out=[None]*len(v); e=sum(v[:p])/p; out[p-1]=e
    for i in range(p,len(v)): e=v[i]*k+e*(1-k); out[i]=e
    return out
def ema(v,p):
    s=ema_series(v,p); return s[-1] if s else None
def rsi(v,p):
    if len(v)<p+1: return None
    d=[v[i]-v[i-1] for i in range(1,len(v))]
    g=[max(x,0.0) for x in d]; l=[max(-x,0.0) for x in d]
    ag,al=sum(g[:p])/p,sum(l[:p])/p
    for i in range(p,len(d)): ag=(ag*(p-1)+g[i])/p; al=(al*(p-1)+l[i])/p
    return 100.0 if al==0 else 100.0-100.0/(1.0+ag/al)
def macd(v,f,s,sig):
    ef,es=ema_series(v,f),ema_series(v,s)
    ml=[(ef[i]-es[i]) if ef[i] is not None and es[i] is not None else None for i in range(len(v))]
    vals=[m for m in ml if m is not None]
    if len(vals)<sig+1: return None
    ss=ema_series(vals,sig)
    if ss[-1] is None or ss[-2] is None: return None
    return vals[-1],ss[-1],vals[-1]-ss[-1],vals[-2]-ss[-2]
def bollinger(v,p,k):
    if len(v)<p: return None
    w=v[-p:]; mid=sum(w)/p; sd=(sum((x-mid)**2 for x in w)/p)**0.5
    return mid,mid+k*sd,mid-k*sd,sd
def atr(o,p):
    if len(o)<p+1: return None
    tr=[]
    for i in range(1,len(o)):
        h,l,_=o[i]; pc=o[i-1][2]; tr.append(max(h-l,abs(h-pc),abs(l-pc)))
    a=sum(tr[:p])/p
    for i in range(p,len(tr)): a=(a*(p-1)+tr[i])/p
    return a
def adx(o,p):
    if len(o)<2*p+1: return None
    pdm,mdm,tr=[],[],[]
    for i in range(1,len(o)):
        h,l,c=o[i]; ph,pl,pc=o[i-1]; up,dn=h-ph,pl-l
        pdm.append(up if (up>dn and up>0) else 0.0); mdm.append(dn if (dn>up and dn>0) else 0.0)
        tr.append(max(h-l,abs(h-pc),abs(l-pc)))
    def w(a):
        s=sum(a[:p]); o2=[s]
        for i in range(p,len(a)): s=s-s/p+a[i]; o2.append(s)
        return o2
    at,pd,md=w(tr),w(pdm),w(mdm)
    pdi=[100*pd[i]/at[i] if at[i] else 0 for i in range(len(at))]
    mdi=[100*md[i]/at[i] if at[i] else 0 for i in range(len(at))]
    dx=[100*abs(pdi[i]-mdi[i])/((pdi[i]+mdi[i]) or 1) for i in range(len(pdi))]
    if len(dx)<p: av=sum(dx)/len(dx)
    else:
        av=sum(dx[:p])/p
        for i in range(p,len(dx)): av=(av*(p-1)+dx[i])/p
    return av,pdi[-1],mdi[-1]
def annual_vol_pct(closes, n=120):
    c=closes[-(n+1):]
    if len(c)<20: return None
    rets=[math.log(c[i]/c[i-1]) for i in range(1,len(c)) if c[i-1]>0]
    if len(rets)<10: return None
    m=sum(rets)/len(rets); sd=(sum((r-m)**2 for r in rets)/(len(rets)-1))**0.5
    return sd*math.sqrt(PERIODS_PER_YEAR)*100.0


# ---------- キャリー＋トレンド評価 ----------
def evaluate(symbol, o):
    closes=[r[2] for r in o]
    if len(closes) < max(P["ema_s"],P["macd"][1],P["adx"]*2)+5: return None
    price=closes[-1]
    ef,es=ema(closes,P["ema_f"]),ema(closes,P["ema_s"])
    rv=rsi(closes,P["rsi"]); md=macd(closes,*P["macd"]); bb=bollinger(closes,P["bb"][0],P["bb"][1])
    a=atr(o,P["atr"]); ax=adx(o,P["adx"]); vol=annual_vol_pct(closes)
    if None in (ef,es,rv,a,vol) or md is None or bb is None or ax is None: return None
    adx_val,_,_=ax
    adxf=max(clamp(adx_val/40,0,1),0.25)
    ema_sig=clamp((ef-es)/(a if a else 1e-9))
    macd_sig=clamp(md[2]/(0.6*a if a else 1e-9))
    if md[2]>md[3]: macd_sig=clamp(macd_sig+0.1)
    elif md[2]<md[3]: macd_sig=clamp(macd_sig-0.1)
    rsi_sig=clamp((rv-50)/50.0)
    bb_sig=clamp((price-bb[0])/(P["bb"][1]*bb[3] if bb[3] else 1e-9))
    trend=clamp(W_EMA*ema_sig*adxf+W_MACD*macd_sig*adxf+W_RSI*rsi_sig+W_BB*bb_sig)

    foreign,quote=symbol.split("_")
    diff=POLICY_RATES.get(foreign,0.0)-POLICY_RATES.get(quote,0.0)  # 金利差(年率%)（買い通貨−売り通貨）
    carry_dir="買い" if diff>=0 else "売り"                          # 高金利通貨ロング
    ctr=diff/max(vol,1e-9)                                          # キャリー対リスク

    # 総合判定（キャリー方向=買い前提でトレンドが追随しているか）
    if diff<=0:
        verdict, vcls = "対象外", "none"
    elif trend>=TREND_TH:
        verdict, vcls = "買い（順張り）", "buy"
    elif trend<=-TREND_TH:
        verdict, vcls = "様子見（下落中）", "wait"
    else:
        verdict, vcls = "買い寄り（押し目検討）", "soft"
    if diff<=0: vcls="none"

    # TP/SL（価格・%。スケール差を吸収するためpipsでなく価格/％で表現）
    sl_price=price - SL_ATR*a; tp_price=price + TP_ATR*a
    atr_pct=a/price*100
    sl_pct=(sl_price/price-1)*100; tp_pct=(tp_price/price-1)*100
    risk = vol>=HIGH_VOL_PCT
    em = symbol in ("TRY_JPY","ZAR_JPY","MXN_JPY","HUF_JPY")
    if symbol=="TRY_JPY": risk_note="超高金利＝急落・減価リスク特大。少額・長期前提で"
    elif em: risk_note="新興国通貨・尾部(急落)リスクあり"
    elif risk: risk_note="高ボラ"
    else: risk_note=""
    risk = risk or em

    reasons=[]
    reasons.append(f"金利差{diff:+.2f}%")
    if abs(ema_sig)>0.2: reasons.append(f"EMA{'上' if ema_sig>0 else '下'}({P['ema_f']}/{P['ema_s']})")
    if abs(macd_sig)>0.2: reasons.append(f"MACD{'+' if md[2]>0 else '-'}")
    reasons.append(f"RSI{rv:.0f}"); reasons.append(f"ADX{adx_val:.0f}")
    return {"symbol":symbol,"price":price,"ef":ef,"es":es,"rsi":round(rv,1),"adx":round(adx_val,1),
            "atr":round(a,6),"atr_pct":round(atr_pct,2),"vol":round(vol,1),
            "diff":round(diff,2),"foreign_rate":POLICY_RATES.get(foreign),"base":foreign,"quote":quote,"quote_rate":POLICY_RATES.get(quote),"carry_dir":carry_dir,
            "swap_sign":("+" if diff>=0 else "-"),"ctr":round(ctr,3),
            "trend":round(trend,3),"verdict":verdict,"vcls":vcls,"risk":risk,"risk_note":risk_note,
            "tp_price":round(tp_price,PX_DEC),"sl_price":round(sl_price,PX_DEC),
            "tp_pct":round(tp_pct,2),"sl_pct":round(sl_pct,2),"reasons":reasons,
            "closes":[round(c,PX_DEC) for c in closes[-CHART_POINTS:]],
            "ema_f_series":[round(x,PX_DEC) if x is not None else None for x in ema_series(closes,P["ema_f"])[-CHART_POINTS:]],
            "ema_s_series":[round(x,PX_DEC) if x is not None else None for x in ema_series(closes,P["ema_s"])[-CHART_POINTS:]]}


# ---------- 想定保有・TP勝率（過去シグナルをATRのTP/SLで検証）----------
def _median(a):
    if not a: return None
    s=sorted(a); n=len(s); m=n//2
    return s[m] if n%2 else (s[m-1]+s[m])/2.0

def atr_series(o, p):
    """各バー時点のWilder ATR系列（インデックス揃え）。"""
    n=len(o)
    if n<p+1: return [None]*n
    tr=[None]*n
    for i in range(1,n):
        h,l,_=o[i]; pc=o[i-1][2]; tr[i]=max(h-l,abs(h-pc),abs(l-pc))
    out=[None]*n
    a=sum(tr[1:p+1])/p; out[p]=a
    for i in range(p+1,n):
        a=(a*(p-1)+tr[i])/p; out[i]=a
    return out

def compute_carry_stats(o, diff):
    """キャリー＝ロング前提。各バーでロング→ATRのTP(+3)/SL(-2)のどちらに先に当たったかを集計。
       TP勝率と、TP/SL到達までの中央値(本)を時間に換算して返す。同足はSL優先（保守的）。"""
    if diff is None or diff<=0 or len(o)<60: return None
    n=len(o); ats=atr_series(o, P["atr"]); start=max(P["atr"]+1, n-STATS_WINDOW)
    tp_bars=[]; sl_bars=[]
    for i in range(start, n-1):
        a=ats[i]
        if not a: continue
        entry=o[i][2]; tp=entry+TP_ATR*a; sl=entry-SL_ATR*a
        for j in range(i+1, n):
            hi,lo,_=o[j]
            if lo<=sl: sl_bars.append(j-i); break
            if hi>=tp: tp_bars.append(j-i); break
    tot=len(tp_bars)+len(sl_bars)
    if tot<5: return None
    mt,ms=_median(tp_bars),_median(sl_bars)
    return {"tp_winrate":round(100*len(tp_bars)/tot),
            "hold_tp_h":round(mt*BAR_HOURS) if mt is not None else None,
            "hold_sl_h":round(ms*BAR_HOURS) if ms is not None else None,
            "n":tot}

def fmt_dur(h):
    if h is None: return "—"
    return f"約{h}時間" if h<24 else f"約{round(h/24,1)}日"


# ---------- スワップ（金利）収益の理論概算 ----------
REF_UNITS = 10000   # 概算の基準数量（1万通貨）

def swap_estimate(price, diff, hold_tp_h, tp_price, sl_price=None, qjpy=1.0):
    """金利差ベースの理論スワップ概算（1万通貨）。
       ⚠ 実際のスワップ付与額は業者・日々で変動し、スプレッド/税は別。あくまで目安。"""
    if price is None or diff is None or diff <= 0: return None
    notional = price * qjpy * REF_UNITS            # 円換算（決済通貨が円以外ならqjpyで換算）
    day_yen = notional * (diff/100.0) / 365.0     # 1日あたり概算スワップ(円)
    day_pct = diff / 365.0                          # 1日あたり概算(%)
    out = {"swap_day_yen": round(day_yen), "swap_day_pct": round(day_pct, 3)}
    if hold_tp_h:
        days = hold_tp_h / 24.0
        swap_yen = day_yen * days
        price_yen = (tp_price - price) * REF_UNITS * qjpy if tp_price is not None else 0.0
        out.update({
            "swap_tp_yen": round(swap_yen),
            "swap_tp_pct": round(day_pct*days, 2),
            "combo_tp_yen": round(price_yen + swap_yen),
            "combo_tp_pct": round(((tp_price/price-1)*100 if tp_price else 0.0) + day_pct*days, 2),
        })
    # 損切り1回分(1万通貨)をスワップで回収するのに必要な日数
    if sl_price is not None and day_yen > 0:
        sl_loss_yen = (price - sl_price) * REF_UNITS * qjpy
        if sl_loss_yen > 0:
            out["sl_loss_yen"] = round(sl_loss_yen)
            out["be_days"] = round(sl_loss_yen / day_yen, 1)
    return out


def _load_prev_state(key="notify_state"):
    """前回の carry_status.json から通知状態を読む（無ければ空）。"""
    try:
        with open(STATUS_FILE, encoding="utf-8") as f:
            return (json.load(f) or {}).get(key) or {}
    except Exception:
        return {}


# ---------- 保有ポジションの TP/SL 到達通知 ----------
# 画面（PWA）で登録し GitHub に保存された carry_positions.json を毎時の実行で読み、
# 現在値（買いの決済＝Bid）が TP 以上 / SL 以下になったら、そのポジションにつき1回だけ通知する。
# TP/SL を編集すると別の通知として扱う（キーに TP/SL を含める）。市場クローズ中は判定しない。
POS_FILE = "carry_positions.json"

def load_positions(path=POS_FILE):
    try:
        with open(path, encoding="utf-8") as f:
            ps = (json.load(f) or {}).get("positions") or []
        return ps if isinstance(ps, list) else []
    except Exception:
        return []

def _pos_key(q):
    return "|".join(str(q.get(k)) for k in ("sym", "entry", "date", "lot", "tp", "sl"))

def _fmt_px(sym, x):
    return f"{x:.3f}" if sym.endswith("_JPY") else f"{x:.5f}"

def check_positions(positions, ticker, prev, market_open, now_s, trends=None):
    """戻り値: (通知文のリスト, 次回へ引き継ぐ状態)。状態は {キー: {"tp": 時刻, "sl": 時刻, "exit": 時刻}}
       trends = {ペア: (判定vcls, トレンド)}。保有ペアが「様子見（下落中）」に転じたら決済検討を1回通知。
       再通知は、トレンドが −TREND_TH + REARM_GAP を上回って十分に戻った後だけ（しきい値付近のチラつき防止）。"""
    trends = trends or {}
    msgs, state = [], {}
    for q in positions:
        try:
            sym = str(q["sym"]); entry = float(q["entry"]); lot = float(q.get("lot") or 1)
            tp = float(q["tp"]) if q.get("tp") not in (None, "") else None
            sl = float(q["sl"]) if q.get("sl") not in (None, "") else None
        except (KeyError, TypeError, ValueError):
            continue
        k = _pos_key(q); st = dict(prev.get(k) or {})
        bid = (ticker.get(sym) or {}).get("bid")
        if market_open and bid is not None:
            hit = "tp" if (tp is not None and bid >= tp) else ("sl" if (sl is not None and bid <= sl) else None)
            if hit and not st.get(hit):
                quote = sym.split("_")[1]
                qj = 1.0 if quote == "JPY" else ((ticker.get(f"{quote}_JPY") or {}).get("bid") or 1.0)
                pl = (bid - entry) * lot * 10000 * qj
                lv = tp if hit == "tp" else sl
                head = "🎯 TP到達" if hit == "tp" else "⚠ SL到達"
                act = "利確を検討" if hit == "tp" else "損切りを検討"
                msgs.append(f"{head} {sym.replace('_','/')} 買い{lot:g}万通貨（建値 {_fmt_px(sym, entry)}）\n"
                            f"  現在 {_fmt_px(sym, bid)} / {'TP' if hit == 'tp' else 'SL'} {_fmt_px(sym, lv)}"
                            f" → 値幅損益めやす {pl:+,.0f}円（スワップ別）— {act}")
                st[hit] = now_s
            vt = trends.get(sym)
            if vt and st.get("exit") and vt[1] > -TREND_TH + REARM_GAP:
                st.pop("exit", None)                      # 十分に回復 → 次の下落で再び通知
            if (vt and vt[0] == "wait" and not hit and not st.get("exit")
                    and not st.get("tp") and not st.get("sl")):
                quote = sym.split("_")[1]
                qj = 1.0 if quote == "JPY" else ((ticker.get(f"{quote}_JPY") or {}).get("bid") or 1.0)
                pl = (bid - entry) * lot * 10000 * qj
                lv = f" / SL {_fmt_px(sym, sl)}" if sl is not None else ""
                msgs.append(f"📉 決済検討 {sym.replace('_','/')} 買い{lot:g}万通貨（建値 {_fmt_px(sym, entry)}）\n"
                            f"  判定が「様子見（下落中）」に転換（トレンド{vt[1]:+.2f}）\n"
                            f"  現在 {_fmt_px(sym, bid)}{lv} → 値幅損益めやす {pl:+,.0f}円（スワップ別）"
                            f"— SL前の手仕舞い・数量減らしを検討")
                st["exit"] = now_s
        state[k] = st
    return msgs, state


def compose_subject(msgs):
    parts = [name for name, heads in (("買いシグナル", ("🟢",)), ("TP/SL到達", ("🎯", "⚠ SL")), ("決済検討", ("📉",)))
             if any(m.startswith(heads) for m in msgs)]
    return "【Carry】" + ("・".join(parts) or "買いシグナル")


def _link_lines(ev, link):
    """通知文に足すFX Navi連携の注記（円の強さ・FX保有との重複）。"""
    out=[]
    y=(link or {}).get("yen") or {}
    if y.get("level")=="warn":
        out.append(f"  ⚠ 円高警戒（円の強さ{y['score']:+.2f}）— キャリーの急落(アンワインド)に注意。数量は控えめに")
    elif y.get("level")=="soft":
        out.append(f"  △ やや円高（円の強さ{y['score']:+.2f}）")
    ov=carry_link.overlap_notes(ev["symbol"], (link or {}).get("fx_positions") or [])
    if ov:
        out.append("  🔗 FX Navi保有と重複: "+" / ".join(ov))
    return ("\n"+"\n".join(out)) if out else ""


def select_notify(pairs, buys, prev_state, events, yen_lv, now_s):
    """新しく買いに転じたペアだけを通知対象にする。指標の前後は保留し、次の毎時実行で再判定。
       戻り値: (通知するペアのリスト, 次回へ引き継ぐ通知状態)"""
    out=[]; nstate={}
    buy_syms={b["symbol"] for b in buys}
    for ev in pairs:
        sym=ev["symbol"]; ps=prev_state.get(sym) or {}
        armed=ps.get("armed",True)
        if not armed and ev["vcls"]!="buy" and ev["trend"]<TREND_TH-REARM_GAP:
            armed=True                                   # 十分に買いから離れたら再び通知可能に
        hold=carry_link.news_hold(sym, events) if events else None
        if hold: ev["news_hold"]=hold                    # 画面にも「保留中」を出す
        st={"armed":armed,"last":ps.get("last")}
        if sym in buy_syms and armed:
            if hold:
                print(f"[INFO] {sym} 指標前後のため通知保留: {hold['country']} {hold['title']} ({hold['min']:+d}分)")
            elif YEN_WARN_BLOCK and yen_lv=="warn":
                print(f"[INFO] {sym} 円高警戒のため通知停止"); st={"armed":False,"last":now_s}
            else:
                out.append(ev); st={"armed":False,"last":now_s}
        nstate[sym]=st
    for sym,ps in prev_state.items():      # 一時的に評価できなかったペアの状態も引き継ぐ（再通知の防止）
        nstate.setdefault(sym, ps)
    return out, nstate


def build_status(ticker, market_open):
    pairs=[]; buys=[]
    prev_state=_load_prev_state()
    for sym in SYMBOLS:
        ev=evaluate(sym, get_ohlc(sym))
        if not ev: continue
        ev["bid"]=ticker.get(sym,{}).get("bid"); ev["ask"]=ticker.get(sym,{}).get("ask")
        # 決済通貨→円の換算レート（円クロスは1）。円換算の数量・スワップ・損益計算に使う
        ev["qjpy"]=1.0 if ev["quote"]=="JPY" else (ticker.get(f"{ev['quote']}_JPY",{}).get("bid") or 1.0)
        st=compute_carry_stats(get_ohlc(sym), ev["diff"])
        if st:
            ev["tp_winrate"]=st["tp_winrate"]; ev["hold_tp_h"]=st["hold_tp_h"]
            ev["hold_sl_h"]=st["hold_sl_h"]; ev["stats_n"]=st["n"]
        sw=swap_estimate(ev["price"], ev["diff"], ev.get("hold_tp_h"), ev["tp_price"], ev["sl_price"], ev["qjpy"])
        if sw: ev.update(sw)
        pairs.append(ev)
        if market_open and ev["vcls"]=="buy":
            buys.append(ev)

    # ---- FX Navi連携（円の強さ・指標カレンダー・FX保有）。失敗してもCarryは従来どおり動く ----
    try:
        link, events = carry_link.build_link(pairs)
    except Exception as e:
        print(f"[WARN] FX連携の作成に失敗: {e}", file=sys.stderr)
        link, events = None, []
    yen_lv=((link or {}).get("yen") or {}).get("level")
    now_s=datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M")
    targets, nstate = select_notify(pairs, buys, prev_state, events, yen_lv, now_s)
    pos_msgs, pstate = check_positions(load_positions(carry_private.positions_file(POS_FILE)), ticker, carry_private.prev_state(STATUS_FILE), market_open, now_s,
                                        {p["symbol"]: (p["vcls"], p["trend"]) for p in pairs})

    msgs=[]
    for ev in targets:
        sym=ev["symbol"]
        stxt=(f"\n  ⏱想定保有: 利確まで{fmt_dur(ev.get('hold_tp_h'))} / 損切りまで{fmt_dur(ev.get('hold_sl_h'))}"
              f" / 📊TP勝率 {ev.get('tp_winrate')}%（直近{ev.get('stats_n')}回）") if ev.get("stats_n") else ""
        swtxt=""
        if ev.get("swap_day_yen") is not None:
            swtxt=f"\n  💰スワップ概算(1万通貨): {ev['swap_day_yen']:+,}円/日"
            if ev.get("combo_tp_yen") is not None:
                swtxt+=(f"・利確までスワップ約{ev['swap_tp_yen']:+,}円"
                        f"\n  → 価格+スワップ 合算めやす 約{ev['combo_tp_yen']:+,}円（{ev['combo_tp_pct']:+.1f}%）")
            if ev.get("be_days") is not None:
                swtxt+=(f"\n  ⚖ 損切り1回(約{ev['sl_loss_yen']:,}円/1万)をスワップで回収=約{ev['be_days']}日"
                        f"（価格リスク≫金利。回収日数が長いほど要注意）")
        msgs.append(f"🟢 {sym} {ev['verdict']}（キャリー）\n"
                      f"  金利差 {ev['diff']:+.2f}%（{ev['base']} {ev['foreign_rate']}% vs {ev['quote']} {ev['quote_rate']}%）/ スワップ方向: 買いで{ev['swap_sign']}\n"
                      f"  トレンド{ev['trend']:+.2f} / 年率ボラ{ev['vol']:.1f}% / キャリー対リスク{ev['ctr']:.2f}{' ⚠高ボラ' if ev['risk'] else ''}\n"
                      f"  現在{ev['price']} / TP {ev['tp_price']}({ev['tp_pct']:+.1f}%) / SL {ev['sl_price']}({ev['sl_pct']:+.1f}%)"
                      + stxt + swtxt + _link_lines(ev, link))
    # ランキング（キャリー対リスク降順）
    rank=sorted([p for p in pairs if p["diff"]>0], key=lambda x:x["ctr"], reverse=True)
    ranking=[{"symbol":p["symbol"],"diff":p["diff"],"ctr":p["ctr"],"vol":p["vol"],
              "trend":p["trend"],"verdict":p["verdict"],"vcls":p["vcls"],"risk":p["risk"]} for p in rank]
    tss=[t["ts"] for t in ticker.values() if t.get("ts")]
    status={"price_ts":max(tss) if tss else None,"rates":POLICY_RATES,
            "universe":[{"symbol":a,"role":b,"note":c} for a,b,c in UNIVERSE],
            "generated_at":datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"),
            "market_open":market_open,"mode":"swing-4H","rate_asof":RATE_ASOF,
            "jpy_rate":POLICY_RATES["JPY"],"pairs":pairs,"ranking":ranking,
            "link":link,"notify_state":nstate,"pos_state":pstate}
    carry_private.save_status(STATUS_FILE, status)
    return pos_msgs + msgs          # 保有のTP/SL到達を先頭に（行動が必要なため）


# ---------- 通知ミュート ----------
def is_muted():
    """notify_mute.json を見て通知を止めるべきか判定。
       muted:false / ファイル無し → 通知する
       muted:true  + until:null   → 解除するまで停止
       muted:true  + until:日時   → その日時まで停止"""
    try:
        with open(MUTE_FILE, encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        return False
    if not cfg.get("muted"):
        return False
    until = cfg.get("until")
    if not until:
        print("[MUTE] 通知停止中（解除するまで）")
        return True
    try:
        limit = datetime.datetime.fromisoformat(str(until))
        if limit.tzinfo is None:
            limit = limit.replace(tzinfo=JST)
        if datetime.datetime.now(JST) < limit:
            print(f"[MUTE] 通知停止中（{until} まで）")
            return True
        return False
    except Exception:
        print("[MUTE] until の書式が読めないため停止側で判定")
        return True


# ---------- 通知 ----------
def notify_line(text, force=False):
    if not force and is_muted(): print("[MUTE] LINEをスキップ"); return
    tok=os.environ.get("LINE_CHANNEL_ACCESS_TOKEN")
    if not tok: print("[INFO] LINE未設定"); return
    try:
        r=requests.post("https://api.line.me/v2/bot/message/broadcast",
            headers={"Authorization":f"Bearer {tok}","Content-Type":"application/json"},
            json={"messages":[{"type":"text","text":text}]},timeout=15)
        print(f"[INFO] LINE {r.status_code}")
    except Exception as e: print(f"[WARN] LINE失敗 {e}",file=sys.stderr)
def notify_mail(sub,body,force=False):
    if not force and is_muted(): print("[MUTE] メールをスキップ"); return
    a=os.environ.get("GMAIL_ADDRESS"); pw=os.environ.get("GMAIL_APP_PASSWORD"); to=os.environ.get("MAIL_TO") or a
    if not(a and pw): print("[INFO] Gmail未設定"); return
    try:
        m=MIMEText(body,"plain","utf-8"); m["Subject"],m["From"],m["To"]=sub,a,to; m["Date"]=formatdate(localtime=True)
        with smtplib.SMTP_SSL("smtp.gmail.com",465,timeout=20) as s: s.login(a,pw); s.send_message(m)
        print("[INFO] mail sent")
    except Exception as e: print(f"[WARN] mail失敗 {e}",file=sys.stderr)


def xmarket_note():
    """通知に足す「株×FX地合い」の2行（株オラクル・GLOBE ORACLE・FX Navi の公開ファイルを読む）。
       補助情報なので、読めなければ空文字（通知は従来どおり送る）。Carryの判定は変えない。"""
    try:
        import xmarket
        with open(STATUS_FILE,encoding="utf-8") as f:
            own={"carry":json.load(f)}          # 自分の分は、いま書き出した最新を使う
        return xmarket.notify_line("carry", own=own)
    except Exception as e:
        print(f"[WARN] 株×FX連動の注記を作れませんでした: {e}", file=sys.stderr)
        return ""


def main():
    now=datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M JST")
    if os.environ.get("TEST_NOTIFY","").lower()=="true":
        m=f"✅ Carry Naviテスト通知\n{now}"; print(m); notify_line(m,force=True); notify_mail("【Carry】テスト",m,force=True); return
    carry_private.guard(notify_line, notify_mail)
    market_open=market_is_open(); ticker=fetch_ticker()
    notify=build_status(ticker,market_open)
    if not market_open: print(f"[INFO] {now} 市場クローズ")
    if not notify: print(f"[INFO] {now} 通知なし"); return
    body=(f"💱 FX Carry Navi 通知\n時刻: {now}\n金利基準: {RATE_ASOF}\n\n"+"\n\n".join(notify)
          +xmarket_note()
          +"\n\n※金利差・スワップは変動。キャリーは急落リスク大。自己責任で。"
          +f"\n📊 FX Navi（主要円ペア）: {carry_link.FX_APP_URL}")
    carry_private.log(body); notify_line(body); notify_mail(compose_subject(notify),body)

if __name__=="__main__":
    main()
