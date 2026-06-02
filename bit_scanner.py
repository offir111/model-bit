"""
CRYPTO MODEL BIT — Bitcoin-Only Scanner + Signal + Order Bot
=============================================================
Data:      Binance API (free, no key needed)
Execution: KuCoin API (requires API key)
Strategy:  Multi-Timeframe BTC Analysis
           4h trend filter + 15m entry signal
           RSI / MACD / Bollinger / ADX / OBV / EMA
           SMC/ICT: FVG / Order Block / Liquidity Sweep

Run: python bit_scanner.py
"""

import sys, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

import requests
import pandas as pd
import numpy as np
import time, os, json
from datetime import datetime, timezone
from dotenv import load_dotenv

load_dotenv(dotenv_path=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

# ─────────────────────────────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────────────────────────────
BINANCE_BASE    = "https://api.binance.com/api/v3"
KUCOIN_BASE     = "https://api.kucoin.com"

SYMBOL          = "BTCUSDT"        # מסחר אך ורק בביטקויין
COIN            = "BTC"

LIVE_TRADING    = False            # False = בדיקה בלבד | True = מסחר אמיתי

STARTING_BALANCE= 1000             # $ יתרה התחלתית (TEST MODE)
TRADE_USDT      = 100              # $ הון עצמי לכל עסקה (100 × 10 = $1,000 יומי)
MAX_OPEN_USDT   = 1000             # $ מקסימום עסקאות פתוחות — כל התקציב
PREMIUM_SCORE   = 5                # ציון מינימלי לעסקה נוספת כשיש כבר פוזיציה פתוחה (מתוך 9)
MAX_DAILY_TRADES= 10               # מקסימום טריידים ביום
RR_RATIO        = 2.0              # יחס סיכון/תגמול — על כל $1 סיכון → $2 יעד
STOP_BUFFER_PCT = 0.08             # % בופר מתחת לנקודת הריוורסל
MAX_STOP_PCT    = 2.0              # % מקסימלי לסטופ (גג בטיחות)
MAX_HOLD_HOURS  = 12               # שעות מקסימום לפוזיציה פתוחה
ADX_MIN         = 15               # ADX מינימלי — הורד ל-15 לקבל יותר סיגנלים
ATR_STOP_MULT   = 1.5              # מכפיל ATR לסטופ כשאין נר ריוורסל
RSI_MIN         = 25               # RSI מינימלי — הורד ל-25 לגמישות
RSI_MAX         = 70               # RSI מקסימלי — הרם ל-70 לגמישות
MIN_VOL_RATIO   = 1.5              # נפח 1h פי X מהממוצע — הורד ל-1.5 לגמישות
SCORE_THRESHOLD = 4                # מינימום תנאים מתוך 9 — הורד ל-4 לכניסות תכופות יותר

# ─────────────────────────────────────────────────────────────────
# LEVERAGE CONFIG — מינוף אוטומטי לפי עוצמת הסיגנל
# ─────────────────────────────────────────────────────────────────
# 4x → סיגנל מושלם: score=7 + כל 4 תנאי הכוח + מגמת 4h עולה
# 2x → סיגנל חזק:  score≥5 + ריוורסל + volume מאומת
# 1x → סיגנל בסיסי: score=4 (קנייה רגילה ללא מינוף)
#
# עם מינוף — ה-Stop מחושב מחדש כדי לשמור על הפסד מקסימלי קבוע:
#   max capital loss per trade = TRADE_USDT × MAX_CAPITAL_LOSS_PCT
#   ולכן: price_stop_pct = MAX_CAPITAL_LOSS_PCT / leverage
# ─────────────────────────────────────────────────────────────────
MAX_CAPITAL_LOSS_PCT = 3.0        # % הפסד מקסימלי על ההון בכל עסקה
CIRCUIT_BREAKER_PCT  = 10.0       # % ירידה מהשיא שמפעיל עצירת מסחר מלאה (Circuit Breaker)

LEV4_MIN_SCORE   = 6              # score מינימלי ל-4x (היה 7)
LEV4_REQUIRED    = ["hourly_reversal", "vol_confirm", "macd_rising", "obv_rising"]
LEV4_NEED_4H_BULL= True           # חובה מגמת 4h עולה ל-4x

LEV2_MIN_SCORE   = 3              # score מינימלי ל-2x (היה 5) — כמעט כל סיגנל יקבל 2x
LEV2_REQUIRED    = ["vol_confirm"]  # מספיק נפח בלבד ל-2x (הורדנו דרישת ריוורסל)

# ─────────────────────────────────────────────────────────────────
# SPIKE ALERT CONFIG — גילוי תנועות חדות
# ─────────────────────────────────────────────────────────────────
SPIKE_CHECK_SEC  = 180            # בדיקת spike כל 3 דקות
SPIKE_COOLDOWN   = 900            # אחרי spike — לא בודק שוב 15 דקות
SPIKE_PRICE_PCT  = 0.8            # % תנועת מחיר ב-5 דקות שמפעיל alert
SPIKE_VOL_MULT   = 3.5            # נפח פי X מהממוצע שמפעיל alert
SPIKE_PRICE_ONLY = 1.5            # % תנועה שמספיקה לבד (בלי volume)

# ─────────────────────────────────────────────────────────────────
# BINANCE — DATA
# ─────────────────────────────────────────────────────────────────

def get_klines(symbol, interval="1h", limit=120):
    """מוריד נרות מ-Binance"""
    try:
        r = requests.get(f"{BINANCE_BASE}/klines", params={
            "symbol": symbol, "interval": interval, "limit": limit
        }, timeout=10)
        data = r.json()
        df = pd.DataFrame(data, columns=[
            "open_time","open","high","low","close","volume",
            "close_time","quote_vol","trades","taker_buy","taker_quote","ignore"
        ])
        for col in ["open","high","low","close","volume","quote_vol"]:
            df[col] = pd.to_numeric(df[col])
        df["open_time"] = pd.to_datetime(df["open_time"], unit="ms")
        return df
    except:
        return pd.DataFrame()


# ─────────────────────────────────────────────────────────────────
# LEVERAGE DETERMINATION — קביעת מינוף לפי עוצמת הסיגנל
# ─────────────────────────────────────────────────────────────────

def determine_leverage(result, trend_4h):
    """
    קובע מינוף אוטומטי לפי שילוב של: score, תנאים ספציפיים, מגמת 4h

    החזרה: (leverage, stop_pct, label)
      leverage  — 1 / 2 / 4
      stop_pct  — % stop loss על המחיר (מוגבל כך שהפסד ≤ MAX_CAPITAL_LOSS_PCT)
      label     — תיאור טקסטואלי
    """
    score = result["score"]
    conds = result["conditions"]

    # ── 4x: סיגנל מושלם ──────────────────────────────────────────
    lev4_conds_met = all(conds.get(c, False) for c in LEV4_REQUIRED)
    if (score >= LEV4_MIN_SCORE and lev4_conds_met and
            (trend_4h == "bullish" or not LEV4_NEED_4H_BULL)):
        stop_pct = round(MAX_CAPITAL_LOSS_PCT / 4, 4)  # 0.75%
        return 4, stop_pct, "4x LEVERAGE — סיגנל מושלם"

    # ── 2x: סיגנל חזק ────────────────────────────────────────────
    lev2_conds_met = all(conds.get(c, False) for c in LEV2_REQUIRED)
    if score >= LEV2_MIN_SCORE and lev2_conds_met:
        stop_pct = round(MAX_CAPITAL_LOSS_PCT / 2, 4)  # 1.5%
        return 2, stop_pct, "2x LEVERAGE — סיגנל חזק"

    # ── 2x: מינוף בסיסי — מינימום בסטרטגיית High-Frequency ─────
    # אין 1x — כל טריייד מקבל לפחות 2x לפי האסטרטגיה הנוכחית
    stop_pct = round(MAX_CAPITAL_LOSS_PCT / 2, 4)  # 1.5%
    return 2, stop_pct, "2x LEVERAGE — מינוף בסיסי"


def get_btc_price():
    """מחיר BTC עדכני"""
    try:
        r = requests.get(f"{BINANCE_BASE}/ticker/price",
                        params={"symbol": SYMBOL}, timeout=5)
        return float(r.json()["price"])
    except:
        return None


# ─────────────────────────────────────────────────────────────────
# TECHNICAL INDICATORS
# ─────────────────────────────────────────────────────────────────

def calc_rsi(series, period=14):
    delta = series.diff()
    gain  = delta.clip(lower=0).rolling(period).mean()
    loss  = (-delta.clip(upper=0)).rolling(period).mean()
    rs    = gain / loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def calc_macd(series, fast=12, slow=26, signal=9):
    ema_fast    = series.ewm(span=fast, adjust=False).mean()
    ema_slow    = series.ewm(span=slow, adjust=False).mean()
    macd_line   = ema_fast - ema_slow
    signal_line = macd_line.ewm(span=signal, adjust=False).mean()
    histogram   = macd_line - signal_line
    return macd_line, signal_line, histogram


def calc_bollinger(series, period=20, std=2):
    ma    = series.rolling(period).mean()
    sigma = series.rolling(period).std()
    upper = ma + std * sigma
    lower = ma - std * sigma
    return upper, ma, lower


def calc_volume_ratio(volume_series, period=20):
    avg_vol   = volume_series.rolling(period).mean().shift(1)
    vol_ratio = volume_series / avg_vol.replace(0, np.nan)
    return vol_ratio


def calc_adx(df, period=14):
    high  = df["high"]
    low   = df["low"]
    close = df["close"]

    tr = pd.concat([
        high - low,
        (high - close.shift(1)).abs(),
        (low  - close.shift(1)).abs()
    ], axis=1).max(axis=1)

    up   = high.diff()
    down = -low.diff()
    plus_dm  = up.where((up > 0) & (up > down), 0.0)
    minus_dm = down.where((down > 0) & (down > up), 0.0)

    alpha    = 1 / period
    atr_w    = tr.ewm(alpha=alpha, adjust=False).mean()
    plus_di  = 100 * plus_dm.ewm(alpha=alpha, adjust=False).mean() / atr_w.replace(0, np.nan)
    minus_di = 100 * minus_dm.ewm(alpha=alpha, adjust=False).mean() / atr_w.replace(0, np.nan)

    dx  = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    adx = dx.ewm(alpha=alpha, adjust=False).mean()

    return adx, plus_di, minus_di


def calc_atr(df, period=14):
    high  = df["high"]
    low   = df["low"]
    close = df["close"]

    tr = pd.concat([
        high - low,
        (high - close.shift(1)).abs(),
        (low  - close.shift(1)).abs()
    ], axis=1).max(axis=1)

    return tr.ewm(alpha=1/period, adjust=False).mean()


def calc_obv(df):
    close     = df["close"]
    volume    = df["volume"]
    direction = np.sign(close.diff()).fillna(0)
    return (direction * volume).cumsum()


# ─────────────────────────────────────────────────────────────────
# SMC / ICT INDICATORS — Smart Money Concepts
# ─────────────────────────────────────────────────────────────────

def detect_fvg(df, lookback=30):
    """
    Fair Value Gap (FVG) — חלל מחיר בין נרות שלא מולא.
    Bullish FVG: candle[i].low > candle[i-2].high  →  אזור תמיכה / ביקוש
    מחזיר את ה-FVG הבולאי הקרוב ביותר מתחת למחיר הנוכחי.
    """
    current_price = float(df.iloc[-1]["close"])
    fvgs = []

    start = max(2, len(df) - lookback)
    for i in range(start, len(df)):
        low_i    = float(df.iloc[i]["low"])
        high_im2 = float(df.iloc[i - 2]["high"])

        # Bullish FVG — gap up: low של נר i מעל high של נר i-2
        if low_i > high_im2:
            fvgs.append({
                "type":   "bullish",
                "top":    low_i,
                "bottom": high_im2,
                "mid":    round((low_i + high_im2) / 2, 2),
                "idx":    i,
            })

    # FVG תקף: מתחת למחיר הנוכחי (אזור תמיכה שלא נמלא)
    below = [f for f in fvgs if f["bottom"] < current_price < f["top"] * 1.005]
    if not below:
        below = [f for f in fvgs if f["top"] < current_price]

    if not below:
        return None

    # הכי קרוב למחיר
    nearest = max(below, key=lambda f: f["bottom"])

    # בדוק האם המחיר קרוב ל-FVG (בתוך 0.5%)
    dist_pct = abs(current_price - nearest["mid"]) / current_price * 100
    nearest["dist_pct"] = round(dist_pct, 3)
    nearest["near"]     = dist_pct < 0.5

    return nearest


def detect_order_block(df, lookback=40):
    """
    Order Block (OB) — הנר הדובי האחרון לפני תנועה בולאית חזקה.
    מציין אזור שבו 'כסף גדול' נכנס לקנייה.
    מחזיר את ה-OB הקרוב ביותר מתחת למחיר הנוכחי.
    """
    current_price = float(df.iloc[-1]["close"])
    start = max(3, len(df) - lookback)

    for i in range(len(df) - 3, start, -1):
        is_bearish    = df.iloc[i]["close"] < df.iloc[i]["open"]
        next1_bullish = df.iloc[i + 1]["close"] > df.iloc[i + 1]["open"]
        next2_bullish = df.iloc[i + 2]["close"] > df.iloc[i + 2]["open"]

        # OB = נר דובי שאחריו 2 נרות בולאיים עוקבים (תנועה מוסדית)
        if is_bearish and next1_bullish and next2_bullish:
            ob_high = float(df.iloc[i]["open"])   # גוף עליון
            ob_low  = float(df.iloc[i]["close"])  # גוף תחתון

            # OB חייב להיות מתחת למחיר הנוכחי (פעל כתמיכה)
            if ob_low < current_price:
                dist_pct = (current_price - ob_high) / current_price * 100
                return {
                    "high":     round(ob_high, 2),
                    "low":      round(ob_low,  2),
                    "mid":      round((ob_high + ob_low) / 2, 2),
                    "idx":      i,
                    "dist_pct": round(dist_pct, 3),
                    "near":     dist_pct < 1.0,   # מחיר בטווח 1% מה-OB
                }

    return None


def detect_liquidity_sweep(df, lookback=50, tolerance_pct=0.15):
    """
    Liquidity Sweep — מחיר סחף equal lows (stop hunt) וחזר מעלה.
    סיגנל: כסף גדול הפעיל סטופים של קטנים ואז קנה.
    מחזיר True אם יש sweep + reversal ב-lookback האחרונים.
    """
    if len(df) < lookback + 5:
        return {"found": False}

    recent = df.iloc[-lookback:].reset_index(drop=True)
    current_price = float(df.iloc[-1]["close"])

    for i in range(5, len(recent) - 2):
        candle      = recent.iloc[i]
        candle_low  = float(candle["low"])
        candle_cls  = float(candle["close"])
        candle_opn  = float(candle["open"])

        # מצא lows דומים 10–30 נרות לפני
        prior = recent.iloc[max(0, i - 30): i - 3]
        if len(prior) < 5:
            continue

        prior_lows = prior["low"].values
        avg_low    = prior_lows.mean()

        # sweep: wick ירד מתחת לממוצע lows ב-tolerance%, וסגר מעל
        swept  = candle_low  < avg_low * (1 - tolerance_pct / 100)
        recov  = candle_cls  > avg_low                         # סגירה מעל lows
        after_up = all(
            float(recent.iloc[j]["close"]) > candle_cls
            for j in range(i + 1, min(i + 3, len(recent)))
        )

        if swept and recov and after_up and current_price > candle_cls:
            return {
                "found":        True,
                "swept_price":  round(candle_low, 2),
                "recovered_to": round(candle_cls, 2),
                "candles_ago":  len(recent) - 1 - i,
            }

    return {"found": False}


# ─────────────────────────────────────────────────────────────────
# 4H TREND FILTER — כיוון ה-Bitcoin על טווח ארוך
# ─────────────────────────────────────────────────────────────────

def get_btc_4h_trend():
    """
    בודק כיוון BTC ב-4 שעות האחרונות על טיים-פריים 4h.
    מחזיר: "bullish" / "bearish" / "neutral"
    """
    try:
        df = get_klines(SYMBOL, interval="4h", limit=210)  # 210 נרות — מספיק ל-MA200
        if df.empty or len(df) < 50:
            return "neutral", 0, 0

        close  = df["close"]
        ema21  = close.ewm(span=21, adjust=False).mean()
        ema50  = close.ewm(span=50, adjust=False).mean()
        ma50   = close.rolling(50).mean()      # SMA50 — Golden/Death Cross
        ma200  = close.rolling(200).mean()     # SMA200 — קו שוק שור/דוב
        df["adx"], df["plus_di"], df["minus_di"] = calc_adx(df)

        last     = df.iloc[-1]
        adx_val  = float(last["adx"])  if not pd.isna(last["adx"])  else 0
        plus_di  = float(last["plus_di"])  if not pd.isna(last["plus_di"])  else 0
        minus_di = float(last["minus_di"]) if not pd.isna(last["minus_di"]) else 0
        price    = float(last["close"])
        e21      = float(ema21.iloc[-1])
        e50      = float(ema50.iloc[-1])
        m50      = float(ma50.iloc[-1])  if not pd.isna(ma50.iloc[-1])  else 0
        m200     = float(ma200.iloc[-1]) if not pd.isna(ma200.iloc[-1]) else 0

        # RSI 4h
        df["rsi4h"] = calc_rsi(close)
        rsi4h = float(df["rsi4h"].iloc[-1])

        print(f"  [4h] מחיר={price:,.0f}  EMA21={e21:,.0f}  EMA50={e50:,.0f}")
        if m200 > 0:
            above_m200 = "✅ מעל" if price > m200 else "🔴 מתחת"
            above_m50  = "✅ מעל" if price > m50  else "🔴 מתחת"
            print(f"  [4h] MA50={m50:,.0f} ({above_m50})  MA200={m200:,.0f} ({above_m200})")
        print(f"  [4h] ADX={adx_val:.1f}  +DI={plus_di:.1f}  -DI={minus_di:.1f}  RSI={rsi4h:.1f}")

        bullish_signals = 0
        bearish_signals = 0

        if price > e21:  bullish_signals += 1
        else:            bearish_signals += 1
        if price > e50:  bullish_signals += 1
        else:            bearish_signals += 1
        if plus_di > minus_di:  bullish_signals += 1
        else:                   bearish_signals += 1
        if rsi4h < 70:   bullish_signals += 1  # לא overbought קיצוני
        if rsi4h < 30:   bearish_signals += 1  # oversold קיצוני — זהירות
        # ── MA50 + MA200 (4h) — ממוצעים נעים ────────────────────
        if m50 > 0:
            if price > m50:   bullish_signals += 1  # מעל MA50 — שורי
            else:             bearish_signals += 1  # מתחת MA50 — דובי
        if m200 > 0:
            if price > m200:  bullish_signals += 1  # מעל MA200 — שוק שוריי
            else:             bearish_signals += 1  # מתחת MA200 — שוק דובי

        # כעת עד 6 אותות שוריים — סף גבוה יותר
        if bullish_signals >= 4 and bearish_signals <= 2:
            print(f"  [4h] ✅ מגמה עולה ({bullish_signals}/6 שוריים) — BTC בכיוון טוב לקנייה")
            return "bullish", adx_val, rsi4h
        elif bearish_signals >= 4:
            print(f"  [4h] 🔴 מגמה יורדת ({bearish_signals}/6 דוביים) — לא קונים BTC עכשיו")
            return "bearish", adx_val, rsi4h
        else:
            print(f"  [4h] ➡️  מגמה ניטרלית ({bullish_signals}↑ {bearish_signals}↓) — מנתחים בזהירות")
            return "neutral", adx_val, rsi4h

    except Exception as e:
        print(f"  ⚠️ שגיאה בניתוח 4h: {e}")
        return "neutral", 0, 0


# ─────────────────────────────────────────────────────────────────
# 1H SIGNAL ANALYSIS — כניסה על טיים-פריים שעתי
# ─────────────────────────────────────────────────────────────────

def analyze_btc_15m():
    """
    מנתח BTC על טיים-פריים 15m ומחזיר סיגנל קנייה.
    כרף: 5/7 תנאים (מחמיר יותר מ-1h בגלל רעש גבוה יותר ב-15m)

    קריטריונים (7 תנאים):
    1. נפח 15m גבוה פי >2 מהממוצע (volume confirmation)
    2. RSI בין 30-65 (לא overbought)
    3. MACD histogram עולה (מומנטום חיובי)
    4. מחיר מעל Bollinger lower band
    5. נר ריוורסל: נר ירוק אחרי נר אדום
    6. מחיר מעל EMA50
    7. OBV עולה (לחץ קנייה)

    פילטר קשיח: ADX < 20 → שוק צדדי → לא נסחר
    """
    df = get_klines(SYMBOL, interval="15m", limit=200)
    if df.empty or len(df) < 60:
        print("  ⚠️ אין מספיק נתונים לניתוח 15m")
        return None

    close  = df["close"]
    volume = df["volume"]

    df["rsi"]        = calc_rsi(close)
    df["macd"], df["macd_signal"], df["macd_hist"] = calc_macd(close)
    df["bb_upper"], df["bb_mid"], df["bb_lower"]   = calc_bollinger(close)
    df["vol_ratio"]  = calc_volume_ratio(volume)
    df["ema50"]      = close.ewm(span=50, adjust=False).mean()
    df["ma50"]       = close.rolling(50).mean()    # SMA50 — Golden/Death Cross
    df["ma200"]      = close.rolling(200).mean()   # SMA200 — קו שוק שור/דוב
    df["adx"], df["plus_di"], df["minus_di"] = calc_adx(df)
    df["atr"] = calc_atr(df)
    df["obv"] = calc_obv(df)

    last  = df.iloc[-1]
    prev  = df.iloc[-2]
    prev2 = df.iloc[-3]

    # ── פילטר קשיח: ADX ──────────────────────────────────────────
    adx_val = float(last["adx"]) if not pd.isna(last["adx"]) else 0
    if adx_val < ADX_MIN:
        print(f"  ⚠️  ADX={adx_val:.1f} < {ADX_MIN} — שוק BTC צדדי, לא נסחר")
        return None

    # ── בדיקת 7 תנאים ────────────────────────────────────────────
    conditions = {}

    conditions["vol_confirm"] = (
        last["vol_ratio"] > MIN_VOL_RATIO or
        prev["vol_ratio"] > MIN_VOL_RATIO
    )

    conditions["rsi_ok"] = RSI_MIN < last["rsi"] < RSI_MAX

    conditions["macd_rising"] = (
        last["macd_hist"] > prev["macd_hist"] and
        prev["macd_hist"] > prev2["macd_hist"]
    )

    conditions["above_lower_bb"] = last["close"] > last["bb_lower"]

    prev_was_red     = prev["close"] < prev["open"]
    current_is_green = last["close"] > last["open"]
    conditions["hourly_reversal"] = prev_was_red and current_is_green

    conditions["above_ema50"] = last["close"] > last["ema50"]

    obv_now  = float(df["obv"].iloc[-1])
    obv_prev = float(df["obv"].iloc[-4])
    conditions["obv_rising"] = obv_now > obv_prev

    # ── MA50 + MA200 (15m) — ממוצעים נעים ────────────────────────
    ma50_val  = float(df["ma50"].iloc[-1])  if not pd.isna(df["ma50"].iloc[-1])  else 0
    ma200_val = float(df["ma200"].iloc[-1]) if not pd.isna(df["ma200"].iloc[-1]) else 0

    conditions["above_ma50"]  = bool(last["close"] > ma50_val)  if ma50_val  > 0 else False
    conditions["above_ma200"] = bool(last["close"] > ma200_val) if ma200_val > 0 else False

    # ── SMC / ICT — Smart Money Concepts ─────────────────────────
    fvg   = detect_fvg(df,               lookback=30)
    ob    = detect_order_block(df,       lookback=40)
    sweep = detect_liquidity_sweep(df,   lookback=50)

    # FVG: מחיר עברה/קרוב ל-Fair Value Gap בולאי
    conditions["near_fvg"]     = bool(fvg   is not None)
    # Order Block: יש OB בולאי מתחת — אזור ביקוש מוסדי
    conditions["order_block"]  = bool(ob    is not None and ob.get("near", False))
    # Liquidity Sweep: מחיר עשה stop-hunt ל-lows וחזר מעלה
    conditions["liq_sweep"]    = bool(sweep.get("found", False))

    # ── ציון ─────────────────────────────────────────────────────
    score     = sum(conditions.values())
    score_max = len(conditions)  # 12 (9 מקורי + 3 SMC)
    signal    = score >= SCORE_THRESHOLD

    atr_val = float(last["atr"]) if not pd.isna(last["atr"]) else 0

    # נקודת הריוורסל — low של הנר האחרון ושל הנר האדום שלפניו
    reversal_low = round(min(float(last["low"]), float(prev["low"])), 2)

    return {
        "symbol":        SYMBOL,
        "coin":          COIN,
        "price":         round(float(last["close"]), 2),
        "candle_low":    round(float(last["low"]), 2),
        "prev_low":      round(float(prev["low"]), 2),
        "reversal_low":  reversal_low,   # נקודת הציר לסטופ
        "rsi":           round(float(last["rsi"]), 1),
        "vol_ratio":     round(float(last["vol_ratio"]), 1),
        "macd_hist":     round(float(last["macd_hist"]), 4),
        "adx":           round(adx_val, 1),
        "atr":           round(atr_val, 2),
        "obv_rising":    conditions["obv_rising"],
        "score":         score,
        "score_max":     score_max,
        "signal":        signal,
        "conditions":    conditions,
        "bb_lower":      round(float(last["bb_lower"]), 2),
        "ema50":         round(float(last["ema50"]), 2),
        "ma50":          round(ma50_val,  2) if ma50_val  > 0 else 0,
        "ma200":         round(ma200_val, 2) if ma200_val > 0 else 0,
        # ── SMC / ICT ─────────────────────────────────────────────
        "fvg":           fvg,
        "order_block":   ob,
        "liq_sweep":     sweep,
    }


# ─────────────────────────────────────────────────────────────────
# KUCOIN — ORDER EXECUTION
# ─────────────────────────────────────────────────────────────────

def get_kucoin_credentials():
    api_key    = os.getenv("KUCOIN_API_KEY", "")
    api_secret = os.getenv("KUCOIN_API_SECRET", "")
    passphrase = os.getenv("KUCOIN_PASSPHRASE", "")
    if not all([api_key, api_secret, passphrase]):
        return None, None, None
    return api_key, api_secret, passphrase


def get_symbol_info(symbol):
    try:
        r = requests.get(f"{KUCOIN_BASE}/api/v1/symbols", timeout=10)
        data = r.json().get("data", [])
        for s in data:
            if s["symbol"] == symbol:
                return s
    except:
        pass
    return None


def round_to_increment(value, increment):
    if not increment or float(increment) == 0:
        return value
    inc = float(increment)
    import math
    decimals = max(0, -int(math.floor(math.log10(inc))))
    return round(round(value / inc) * inc, decimals)


def place_kucoin_order(side, price, usdt_amount, leverage=1):
    """
    מציב פקודת MARKET ב-KuCoin על BTC-USDT.

    leverage=1 → Spot (רגיל)
    leverage=2 → Isolated Margin × 2  (borrows ×1 הון עצמי)
    leverage=4 → Isolated Margin × 4  (borrows ×3 הון עצמי)

    usdt_amount = הון עצמי ($200).
    הפוזיציה בפועל = usdt_amount × leverage.
    """
    import hmac, hashlib, base64

    position_size = round(usdt_amount * leverage, 2)

    if not LIVE_TRADING:
        lev_tag = f"{leverage}x {'MARGIN' if leverage > 1 else 'SPOT'}"
        print(f"  [TEST MODE] ✓ {side.upper()} BTC-USDT | {lev_tag}")
        print(f"  [TEST MODE] הון עצמי: ${usdt_amount}  |  פוזיציה: ${position_size:,.2f}")
        print(f"  [TEST MODE] לא בוצעה קניה (LIVE_TRADING=False)")
        return {"code": "TEST", "data": {"orderId": "test_order"}, "leverage": leverage}

    api_key, api_secret, passphrase = get_kucoin_credentials()
    if not api_key:
        print("  [DEMO MODE] No KuCoin API key — simulating order")
        return {"code": "DEMO", "data": {"orderId": "demo_order"}, "leverage": leverage}

    kucoin_symbol = "BTC-USDT"
    timestamp  = str(int(time.time() * 1000))
    client_id  = f"modelbit_{timestamp}"

    if leverage == 1:
        # ── Spot order ────────────────────────────────────────────
        endpoint = "/api/v1/orders"
        body = json.dumps({
            "clientOid": client_id,
            "side":      side,
            "symbol":    kucoin_symbol,
            "type":      "market",
            "funds":     str(position_size),
        })
    else:
        # ── Isolated Margin order ─────────────────────────────────
        # KuCoin autoBorrow — לווה אוטומטית את ההפרש
        endpoint = "/api/v1/margin/order"
        body = json.dumps({
            "clientOid":   client_id,
            "side":        side,
            "symbol":      kucoin_symbol,
            "type":        "market",
            "funds":       str(position_size),   # גודל פוזיציה כולל מינוף
            "marginModel": "isolated",
            "autoBorrow":  True,
            "autoRepay":   True,
        })

    str_to_sign = timestamp + "POST" + endpoint + body
    str_to_sign_bytes = str_to_sign.encode()
    signature = base64.b64encode(
        hmac.new(api_secret.encode(), str_to_sign_bytes, hashlib.sha256).digest()
    ).decode()
    pp_sign = base64.b64encode(
        hmac.new(api_secret.encode(), passphrase.encode(), hashlib.sha256).digest()
    ).decode()

    headers = {
        "KC-API-KEY":         api_key,
        "KC-API-SIGN":        signature,
        "KC-API-TIMESTAMP":   timestamp,
        "KC-API-PASSPHRASE":  pp_sign,
        "KC-API-KEY-VERSION": "2",
        "Content-Type":       "application/json",
    }

    try:
        r = requests.post(f"{KUCOIN_BASE}{endpoint}",
                         headers=headers, data=body, timeout=10)
        result = r.json()
        result["leverage"] = leverage
        return result
    except Exception as e:
        return {"code": "ERROR", "msg": str(e), "leverage": leverage}


# ─────────────────────────────────────────────────────────────────
# POSITION MONITOR — מעקב ומכירה אוטומטית
# ─────────────────────────────────────────────────────────────────

POSITIONS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "open_positions.json")
PORTFOLIO_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "portfolio.json")


# ─────────────────────────────────────────────────────────────────
# VIRTUAL PORTFOLIO — כספת וירטואלית למצב טסט
# ─────────────────────────────────────────────────────────────────

def load_portfolio():
    if not os.path.exists(PORTFOLIO_FILE):
        return None
    try:
        with open(PORTFOLIO_FILE, encoding="utf-8") as f:
            return json.load(f)
    except:
        return None


def init_portfolio():
    """יוצר כספת וירטואלית חדשה עם STARTING_BALANCE"""
    os.makedirs(os.path.dirname(PORTFOLIO_FILE), exist_ok=True)
    p = {
        "starting_balance": STARTING_BALANCE,
        "available":        STARTING_BALANCE,
        "in_trades":        0.0,
        "total_pnl":        0.0,
        "high_watermark":   STARTING_BALANCE,    # שיא שווי התיק — לחישוב Circuit Breaker
        "circuit_breaker":  False,               # True = בוט מושבת בגלל ירידה חדה
        "created":          datetime.now().isoformat(),
        "last_updated":     datetime.now().isoformat(),
        "daily": {
            "date":        datetime.now().strftime("%Y-%m-%d"),
            "trades":      0,
            "budget_used": 0.0,
        },
        "trades": [],
        "stats": {
            "total": 0, "wins": 0, "losses": 0, "timeouts": 0, "win_rate": 0.0,
            "avg_win_pct": 0.0, "avg_loss_pct": 0.0, "profit_factor": 0.0,
        },
    }
    with open(PORTFOLIO_FILE, "w", encoding="utf-8") as f:
        json.dump(p, f, indent=2, ensure_ascii=False)
    print(f"  ✅ כספת וירטואלית נוצרה — יתרה: ${STARTING_BALANCE:,.2f}")
    return p


def save_portfolio(p):
    p["last_updated"] = datetime.now().isoformat()
    with open(PORTFOLIO_FILE, "w", encoding="utf-8") as f:
        json.dump(p, f, indent=2, ensure_ascii=False)


def get_daily_state(p):
    """מחזיר מצב יומי, מאפס אם עבר חצות"""
    today = datetime.now().strftime("%Y-%m-%d")
    daily = p.get("daily", {})
    if daily.get("date") != today:
        daily = {"date": today, "trades": 0, "budget_used": 0.0}
        p["daily"] = daily
    return daily


def portfolio_on_open(leverage, trade_amount, is_premium=False):
    """
    מנכה הון עצמי כשנפתחת עסקה.
    is_premium=True  → עסקה נוספת מעבר ל-2 הרגילות (score גבוה)
    מחזיר: (ok: bool, reason: str, remaining: float)
    """
    p = load_portfolio()
    if p is None:
        p = init_portfolio()

    daily = get_daily_state(p)

    # מגבלת טריידים יומית — מקסימום MAX_DAILY_TRADES ביום
    if daily["trades"] >= MAX_DAILY_TRADES:
        return False, f"daily_limit ({daily['trades']}/{MAX_DAILY_TRADES} טריידים היום — מגבלה יומית)", p["available"]

    # מגבלת שווי עסקאות פתוחות — לא יותר מ-MAX_OPEN_USDT בו-זמנית
    if p["in_trades"] + trade_amount > MAX_OPEN_USDT:
        room = round(MAX_OPEN_USDT - p["in_trades"], 2)
        return False, f"open_limit (${p['in_trades']:,.0f}+${trade_amount} > ${MAX_OPEN_USDT} | נותר: ${room})", p["available"]

    # בדוק יתרה זמינה בתיק
    if p["available"] < trade_amount:
        return False, f"insufficient_balance (${p['available']:,.2f} < ${trade_amount})", p["available"]

    p["available"]          = round(p["available"] - trade_amount, 2)
    p["in_trades"]          = round(p["in_trades"] + trade_amount, 2)
    daily["trades"]         += 1
    daily["budget_used"]    = round(daily["budget_used"] + trade_amount, 2)
    p["daily"]              = daily
    save_portfolio(p)
    return True, "ok", p["available"]


def portfolio_on_close(pos, exit_price, result_label):
    """
    מחזיר הון + רווח/הפסד בסגירת עסקה.
    result_label: "win" / "loss" / "timeout"
    """
    p = load_portfolio()
    if p is None:
        return

    entry      = pos["entry_price"]
    lev        = pos.get("leverage", 1)
    amount     = pos.get("amount_usdt", TRADE_USDT)
    price_pct  = (exit_price - entry) / entry * 100
    cap_pnl    = round(price_pct * lev, 2)
    pnl_usd    = round(amount * cap_pnl / 100, 2)
    returned   = round(amount + pnl_usd, 2)   # הון חזרה + רווח/הפסד

    p["available"] = round(p["available"] + returned, 2)
    p["in_trades"] = round(max(0, p["in_trades"] - amount), 2)
    p["total_pnl"] = round(p["total_pnl"] + pnl_usd, 2)

    # סטטיסטיקות
    s = p["stats"]
    s["total"] += 1
    if   result_label == "win":     s["wins"]     += 1
    elif result_label == "loss":    s["losses"]   += 1
    else:                           s["timeouts"] += 1
    s["win_rate"] = round(s["wins"] / s["total"] * 100, 1) if s["total"] else 0

    # ממוצעי רווח/הפסד
    all_wins   = [t["cap_pnl_pct"] for t in p["trades"] if t["result"] == "win"]
    all_losses = [t["cap_pnl_pct"] for t in p["trades"] if t["result"] == "loss"]
    if cap_pnl > 0: all_wins.append(cap_pnl)
    else:           all_losses.append(cap_pnl)
    s["avg_win_pct"]  = round(sum(all_wins)   / len(all_wins),   2) if all_wins   else 0
    s["avg_loss_pct"] = round(sum(all_losses) / len(all_losses), 2) if all_losses else 0

    # ── Profit Factor — סך רווחים / סך הפסדים (יעד: >1.5) ────────
    # חישוב לפני append — ואז כולל את העסקה הנוכחית ידנית
    pf_wins_usd   = [t["pnl_usd"] for t in p["trades"] if t["pnl_usd"] > 0]
    pf_losses_usd = [abs(t["pnl_usd"]) for t in p["trades"] if t["pnl_usd"] <= 0]
    if pnl_usd > 0: pf_wins_usd.append(pnl_usd)
    else:           pf_losses_usd.append(abs(pnl_usd))
    pf_total_won  = sum(pf_wins_usd)
    pf_total_lost = sum(pf_losses_usd)
    s["profit_factor"] = (round(pf_total_won / pf_total_lost, 2) if pf_total_lost > 0
                          else (99.0 if pf_total_won > 0 else 0.0))

    # שמור רשומת עסקה
    p["trades"].append({
        "entry_price":   entry,
        "exit_price":    exit_price,
        "leverage":      lev,
        "lev_label":     pos.get("lev_label", f"{lev}x"),
        "trade_amount":  amount,
        "position_size": pos.get("position_size", amount),
        "price_pct":     round(price_pct, 2),
        "cap_pnl_pct":   cap_pnl,
        "pnl_usd":       pnl_usd,
        "result":        result_label,
        "close_reason":  result_label,
        "open_time":     pos.get("open_time", ""),
        "close_time":    datetime.now().isoformat(),
    })

    # ── Circuit Breaker — עדכון שיא תיק ובדיקת ירידה חדה ─────────
    total_val_cb = round(p["available"] + p["in_trades"], 2)
    watermark    = p.get("high_watermark", p["starting_balance"])
    if total_val_cb > watermark:
        p["high_watermark"] = total_val_cb   # שיא חדש!
        watermark = total_val_cb
    cb_triggered = (not p.get("circuit_breaker", False) and
                    total_val_cb < watermark * (1 - CIRCUIT_BREAKER_PCT / 100))
    if cb_triggered:
        p["circuit_breaker"] = True

    save_portfolio(p)

    total_val  = round(p["available"] + p["in_trades"], 2)
    total_pnl  = round(p["total_pnl"], 2)
    total_pct  = round(total_pnl / p["starting_balance"] * 100, 2)
    emoji      = "💚" if pnl_usd >= 0 else "🔴"
    pf_val     = s.get("profit_factor", 0)
    pf_tag     = "✅" if pf_val >= 1.5 else ("⚠️" if pf_val > 0 else "—")
    print(f"  {emoji} עסקה סגורה | P&L: ${pnl_usd:+.2f} ({cap_pnl:+.1f}% הון)")
    print(f"  💼 תיק: ${total_val:,.2f}  |  סה\"כ P&L: ${total_pnl:+.2f} ({total_pct:+.1f}%)")
    print(f"  📊 Win rate: {s['win_rate']}%  |  Profit Factor: {pf_tag} {pf_val:.2f}  |  עסקאות: {s['total']}")
    if cb_triggered:
        print(f"\n  🚨 {'='*44}")
        print(f"  🚨  CIRCUIT BREAKER הופעל!")
        print(f"  🚨 {'='*44}")
        print(f"     שיא תיק  : ${watermark:,.2f}")
        print(f"     עכשיו    : ${total_val:,.2f}  (ירידה >{CIRCUIT_BREAKER_PCT:.0f}% מהשיא)")
        print(f"     MODEL BIT מפסיק לסחור עד הפעלה מחדש ידנית.")
        print(f"     לחידוש   : ערוך data/portfolio.json → \"circuit_breaker\": false")


def save_open_position(sig, is_premium=False):
    os.makedirs(os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"), exist_ok=True)
    positions = load_open_positions()
    lev = sig.get("leverage", 1)
    # מפתח ייחודי לכל פוזיציה — מאפשר מספר פוזיציות BTC בו-זמנית
    pos_key = f"{SYMBOL}_{int(time.time())}"
    positions[pos_key] = {
        "symbol":        SYMBOL,
        "entry_price":   sig["price"],
        "stop_price":    sig["stop_price"],
        "target_price":  sig["target_price"],
        "amount_usdt":   TRADE_USDT,
        "leverage":      lev,
        "lev_label":     sig.get("lev_label", f"{lev}x"),
        "position_size": round(TRADE_USDT * lev, 2),
        "open_time":     datetime.now().isoformat(),
        "status":        "open",
        "is_premium":    is_premium,
    }
    with open(POSITIONS_FILE, "w", encoding="utf-8") as f:
        json.dump(positions, f, indent=2)

    if not LIVE_TRADING:
        ok, reason, remaining = portfolio_on_open(lev, TRADE_USDT, is_premium=is_premium)
        tag = " [פרמיום⭐]" if is_premium else ""
        print(f"  💼 [TEST]{tag} יתרה פנויה: ${remaining:,.2f}")


def load_open_positions():
    if not os.path.exists(POSITIONS_FILE):
        return {}
    try:
        with open(POSITIONS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except:
        return {}


def close_position(symbol, reason):
    positions = load_open_positions()
    if symbol in positions:
        del positions[symbol]
    with open(POSITIONS_FILE, "w", encoding="utf-8") as f:
        json.dump(positions, f, indent=2)
    print(f"  ✅ נסגרה: {symbol} | סיבה: {reason}")


def get_current_price(symbol):
    try:
        r = requests.get(f"{BINANCE_BASE}/ticker/price",
                        params={"symbol": symbol}, timeout=5)
        return float(r.json()["price"])
    except:
        return None


# ─────────────────────────────────────────────────────────────────
# PUSH TO RAILWAY — שולח נתוני MODEL BIT לשרת לצפייה באפליקציה
# ─────────────────────────────────────────────────────────────────
RAILWAY_URL    = "https://oh-my-god-production.up.railway.app"
MODELBIT_TOKEN = "mb2025"

def pull_from_server():
    """
    מוריד מצב תיק + פוזיציות מ-Railway לפני ריצה.
    אם הקבצים כבר קיימים מקומית (מ-GitHub repo) — משתמש בהם ישירות.
    """
    # אם הקבצים כבר קיימים (נמשכו מ-GitHub repo) — אין צורך לטעון מ-Railway
    if os.path.exists(PORTFOLIO_FILE):
        try:
            with open(PORTFOLIO_FILE, encoding='utf-8') as f:
                pf = json.load(f)
            total = round(pf.get('available', 0) + pf.get('in_trades', 0), 2)
            print(f"  📁 תיק נטען מ-GitHub repo: ${total:,.2f}")
            return True
        except Exception:
            pass  # אם הקובץ פגום — ממשיך למשוך מ-Railway

    import urllib.request as _ur
    try:
        url = f"{RAILWAY_URL}/api/modelbit/state?token={MODELBIT_TOKEN}"
        with _ur.urlopen(url, timeout=10) as resp:
            if resp.getcode() != 200:
                return False
            data = json.loads(resp.read().decode())

        os.makedirs(os.path.dirname(PORTFOLIO_FILE), exist_ok=True)

        # שחזר portfolio.json
        pf = data.get('portfolio')
        if pf:
            with open(PORTFOLIO_FILE, 'w', encoding='utf-8') as f:
                json.dump(pf, f, indent=2)
            total = round(pf.get('available', 0) + pf.get('in_trades', 0), 2)
            print(f"  ☁️  נטען תיק מ-Railway: ${total:,.2f}")

        # שחזר open_positions.json (list → dict)
        pos_list = data.get('positions', [])
        pos_dict = {p['pos_key']: {k: v for k, v in p.items() if k != 'pos_key'}
                    for p in pos_list if 'pos_key' in p}
        with open(POSITIONS_FILE, 'w', encoding='utf-8') as f:
            json.dump(pos_dict, f, indent=2)
        if pos_dict:
            print(f"  ☁️  נטענו {len(pos_dict)} פוזיציות פתוחות מ-Railway")

        return True
    except Exception as e:
        print(f"  ⚠️  pull_from_server נכשל: {e.__class__.__name__}: {e}")
        return False


def push_to_server(btc_price=None, verbose=True):
    """
    דוחף את מצב הבוט לשרת Railway כדי שהאפליקציה (stb-scanner.vercel.app)
    תוכל להציג נתונים עדכניים בזמן אמת.
    נקרא לאחר כל פתיחה/סגירת עסקה וכל 15 דקות בלולאה הראשית.
    """
    import urllib.request as _ur

    try:
        portfolio  = load_portfolio() or {}
        pos_dict   = load_open_positions()
        positions  = [{"pos_key": k, **v} for k, v in pos_dict.items()]

        if btc_price is None:
            btc_price = get_btc_price()

        daily = get_daily_state(portfolio) if portfolio else {}

        payload = {
            "token":            MODELBIT_TOKEN,
            "portfolio":        portfolio,
            "positions":        positions,
            "btc_price":        btc_price,
            "daily_trades":     daily.get("trades", 0),
            "max_daily_trades": MAX_DAILY_TRADES,
        }

        def _safe(obj):
            if hasattr(obj, 'item'):  return obj.item()
            if hasattr(obj, 'tolist'): return obj.tolist()
            raise TypeError(f"not serializable: {type(obj)}")

        body = json.dumps(payload, default=_safe).encode("utf-8")
        req  = _ur.Request(
            f"{RAILWAY_URL}/api/modelbit/update",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with _ur.urlopen(req, timeout=10) as resp:
            if resp.getcode() == 200 and verbose:
                n_pos = len(positions)
                print(f"  ☁️  Railway ← נתונים נשלחו (פוזיציות: {n_pos}  BTC: ${btc_price:,.0f})" if btc_price else
                      f"  ☁️  Railway ← נתונים נשלחו (פוזיציות: {n_pos})")
    except Exception as e:
        print(f"  ⚠️  push_to_server נכשל: {e.__class__.__name__}: {e}")


def monitor_positions():
    """בודק פוזיציית BTC — מוכר אוטומטית לפי תנאים"""
    positions = load_open_positions()
    if not positions:
        return

    now = datetime.now()
    print(f"\n📊 מעקב BTC ({len(positions)} פוזיציות) — {now.strftime('%H:%M:%S')}")

    for pos_key, pos in list(positions.items()):
        # השתמש ב-pos["symbol"] ולא במפתח — תומך במפתחות ייחודיים (BTCUSDT_timestamp)
        actual_symbol = pos.get("symbol", SYMBOL)
        current = get_current_price(actual_symbol)
        if current is None:
            continue

        entry      = pos["entry_price"]
        stop       = pos["stop_price"]
        target     = pos["target_price"]
        lev        = pos.get("leverage", 1)
        pos_size   = pos.get("position_size", pos["amount_usdt"])
        open_time  = datetime.fromisoformat(pos["open_time"])
        held_hours = (now - open_time).total_seconds() / 3600

        price_pct    = (current - entry) / entry * 100
        capital_pnl  = round(price_pct * lev, 2)
        profit_usd   = round(pos["amount_usdt"] * capital_pnl / 100, 2)
        lev_tag      = f"{lev}x" if lev > 1 else "spot"
        prem_tag     = " ⭐" if pos.get("is_premium") else ""

        risk_usd   = round(pos["amount_usdt"] * abs((entry - stop) / entry * 100) * lev / 100, 2)
        target_usd = round(risk_usd * RR_RATIO, 2)

        print(f"  BTC{prem_tag} [{lev_tag}]  כניסה=${entry:,.2f}  עכשיו=${current:,.2f}  "
              f"P&L={capital_pnl:+.2f}%  (${profit_usd:+.2f})  זמן={held_hours:.1f}h  "
              f"stop=${stop:,.2f}  target=${target:,.2f}")

        reason = None
        if current >= target:
            reason = f"🎯 Target הושג! +${profit_usd:.2f} (1:{RR_RATIO} R:R)"
        elif current <= stop:
            reason = f"🛑 Stop Loss | -${abs(profit_usd):.2f} (הפסד מתוכנן)"
        elif held_hours >= MAX_HOLD_HOURS:
            reason = f"⏰ Timeout {MAX_HOLD_HOURS}h | סגירה ב-{capital_pnl:+.2f}% (${profit_usd:+.2f})"

        if reason:
            result_label = "win" if current >= target else ("loss" if current <= stop else "timeout")
            if LIVE_TRADING:
                order = place_kucoin_order("sell", current, pos["amount_usdt"], lev)
                print(f"  מכירה: {order.get('code')}")
            else:
                portfolio_on_close(pos, current, result_label)
            close_position(pos_key, reason)   # העבר מפתח ייחודי
            print(f"  {reason}")
            # ── שלח עדכון לשרת Railway לאחר סגירת עסקה ──────────
            push_to_server(btc_price=current, verbose=True)


# ─────────────────────────────────────────────────────────────────
# SPIKE DETECTOR — אנטנה לתנועות חדות
# ─────────────────────────────────────────────────────────────────

def detect_spike():
    """
    בודק תנועת מחיר ונפח חריגה ב-5 דקות האחרונות.
    מחזיר: (is_spike, direction, reason, price_pct, vol_ratio)
      is_spike  — האם יש spike
      direction — "up" / "down"
      reason    — תיאור קצר להדפסה
    """
    try:
        df = get_klines(SYMBOL, interval="1m", limit=15)
        if df.empty or len(df) < 8:
            return False, "", "", 0, 0

        # ── תנועת מחיר ב-5 דקות ──────────────────────────────────
        price_now  = float(df.iloc[-1]["close"])
        price_5m   = float(df.iloc[-6]["open"])   # לפני 5 נרות של דקה
        price_pct  = (price_now - price_5m) / price_5m * 100

        # ── נפח: 5 נרות אחרונים vs 5 נרות לפניהם ────────────────
        vol_recent = df.iloc[-5:]["volume"].sum()
        vol_prev   = df.iloc[-10:-5]["volume"].sum()
        vol_ratio  = round(vol_recent / vol_prev, 1) if vol_prev > 0 else 1.0

        direction  = "up" if price_pct > 0 else "down"

        # ── קריטריונים ────────────────────────────────────────────
        price_and_vol = abs(price_pct) >= SPIKE_PRICE_PCT and vol_ratio >= SPIKE_VOL_MULT
        price_alone   = abs(price_pct) >= SPIKE_PRICE_ONLY

        is_spike = price_and_vol or price_alone

        if is_spike:
            arrow  = "⬆️" if direction == "up" else "⬇️"
            reason = f"{arrow} מחיר {price_pct:+.2f}% ב-5 דקות | נפח {vol_ratio:.1f}x"
        else:
            reason = ""

        return is_spike, direction, reason, round(price_pct, 2), vol_ratio

    except Exception as e:
        return False, "", f"שגיאה: {e}", 0, 0


# ─────────────────────────────────────────────────────────────────
# MAIN SCANNER
# ─────────────────────────────────────────────────────────────────

def run_scanner():
    data_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

    print(f"\n{'='*60}")
    print(f"  CRYPTO MODEL BIT — {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"  מסחר ייעודי: Bitcoin (BTC-USDT) בלבד")
    print(f"{'='*60}\n")

    # ── שחזר מצב מ-Railway (נחוץ ב-GitHub Actions / ענן) ──────────
    pull_from_server()

    # ── טען / אתחל כספת ──────────────────────────────────────────
    if not LIVE_TRADING:
        pf = load_portfolio()
        if pf is None:
            pf = init_portfolio()

        # ── Circuit Breaker — עצור אם ירידה > CIRCUIT_BREAKER_PCT% ──
        if pf.get("circuit_breaker", False):
            cb_mark    = pf.get("high_watermark", pf["starting_balance"])
            cb_current = round(pf["available"] + pf["in_trades"], 2)
            cb_drop    = round((cb_mark - cb_current) / cb_mark * 100, 1) if cb_mark > 0 else 0
            print(f"\n  🚨 {'='*46}")
            print(f"  🚨  CIRCUIT BREAKER פעיל — MODEL BIT מושבת!")
            print(f"  🚨 {'='*46}")
            print(f"     שיא תיק  : ${cb_mark:,.2f}")
            print(f"     עכשיו    : ${cb_current:,.2f}  (-{cb_drop}%)")
            print(f"     הסף      : -{CIRCUIT_BREAKER_PCT:.0f}% מהשיא")
            print(f"     לחידוש   : ערוך data/portfolio.json → \"circuit_breaker\": false")
            push_to_server(verbose=False)   # עדכן אפליקציה שה-CB פעיל
            return []

        daily    = get_daily_state(pf)
        total_val= round(pf["available"] + pf["in_trades"], 2)
        total_pct= round(pf["total_pnl"] / pf["starting_balance"] * 100, 2)

        open_val  = round(pf["in_trades"], 2)
        open_room = round(MAX_OPEN_USDT - open_val, 2)
        bar_used  = int(open_val / MAX_OPEN_USDT * 10)
        bar_str   = "█" * bar_used + "░" * (10 - bar_used)
        print(f"  💼 תיק וירטואלי : ${total_val:,.2f}  |  P&L: ${pf['total_pnl']:+.2f} ({total_pct:+.1f}%)")
        print(f"     פנוי          : ${pf['available']:,.2f}  |  בפוזיציות: ${open_val:,.2f} / ${MAX_OPEN_USDT}  [{bar_str}]  נותר: ${open_room:,.2f}")
        trades_today = daily.get("trades", 0)
        trades_left  = MAX_DAILY_TRADES - trades_today
        bar_t = "█" * trades_today + "░" * (MAX_DAILY_TRADES - trades_today)
        print(f"     טריידים היום  : {trades_today}/{MAX_DAILY_TRADES}  [{bar_t}]  נותרו: {trades_left}")
        s = pf["stats"]
        if s["total"] > 0:
            print(f"     Win rate      : {s['win_rate']}%  ({s['wins']}W/{s['losses']}L/{s['timeouts']}T)  |  ממוצע רווח: {s['avg_win_pct']:+.1f}%  הפסד: {s['avg_loss_pct']:+.1f}%")
            pf_v = s.get("profit_factor", 0)
            if pf_v > 0:
                pf_e = "✅" if pf_v >= 1.5 else "⚠️"
                print(f"     Profit Factor : {pf_e} {pf_v:.2f}  (יעד: >1.5)")
        print()

        # עצור רק אם אין מקום לעסקה חדשה
        if open_val + TRADE_USDT > MAX_OPEN_USDT:
            print(f"  🔒 מגבלת פוזיציות פתוחות: ${open_val:,.0f}+${TRADE_USDT} > ${MAX_OPEN_USDT} — ממתין לסגירת פוזיציה.")
            push_to_server(verbose=False)
            return []
        # תזכורת: יש פוזיציה פתוחת — כניסה נוספת דורשת ציון גבוה
        if open_val > 0:
            print(f"  ⭐ יש פוזיציה פתוחה (${open_val:,.0f}) — כניסה נוספת דורשת ציון ≥{PREMIUM_SCORE}/9")

    # ── מחיר עדכני ───────────────────────────────────────────────
    current_price = get_btc_price()
    if current_price:
        print(f"  💰 מחיר BTC עכשיו: ${current_price:,.2f}\n")

    # ── שלב 1: ניתוח כיוון 4h ────────────────────────────────────
    print("  📡 שלב 1: ניתוח מגמה (4h)...")
    trend_4h, adx_4h, rsi_4h = get_btc_4h_trend()

    if trend_4h == "bearish":
        print(f"\n  🔴 BTC בירידה על 4h — MODEL BIT לא קונה. ממתין לסריקה הבאה.")
        push_to_server(btc_price=current_price)
        return []

    # ── שלב 1.5: ביון שוק מוסדי ─────────────────────────────────
    print(f"\n  🔭 שלב 1.5: ביון שוק מוסדי + סנטימנט...")
    intel_score_val = 5.0
    intel_favorable = True
    intel_blocks    = []
    try:
        from market_intel import get_full_intel
        intel_data      = get_full_intel(verbose=True)
        intel_score_val = intel_data["intel_score"]["score"]
        intel_favorable = intel_data["intel_score"]["favorable"]
        intel_blocks    = intel_data["intel_score"]["blocks"]

        if intel_blocks:
            block_str = " | ".join(intel_blocks)
            print(f"\n  🚫 INTEL BLOCK — {block_str}")
            print(f"  🔴 MODEL BIT לא נכנס — תנאי שוק מסוכנים")
            push_to_server(btc_price=current_price)
            return []
    except Exception as _e:
        print(f"  ⚠️  ביון שוק לא זמין ({_e.__class__.__name__}) — ממשיך ללא ביון")

    # ── שלב 2: ניתוח כניסה (15m) ─────────────────────────────────
    print(f"\n  🔍 שלב 2: ניתוח סיגנל כניסה (15m)...")
    result = analyze_btc_15m()

    if result is None:
        print("  ⚠️  לא נמצא סיגנל — ADX נמוך מדי או חסר נתונים")
        # שמור לוג ריק
        os.makedirs(data_dir, exist_ok=True)
        log_file = os.path.join(data_dir, f"signals_{datetime.now().strftime('%Y%m%d_%H%M')}.json")
        with open(log_file, "w", encoding="utf-8") as f:
            json.dump({"signals": [], "trend_4h": trend_4h}, f, indent=2)
        push_to_server(btc_price=current_price)
        return []

    # ── הצג ניתוח מפורט ──────────────────────────────────────────
    print(f"\n  📊 ניתוח BTC 15m:")
    print(f"     מחיר  : ${result['price']:,.2f}")
    print(f"     RSI   : {result['rsi']}")
    print(f"     Vol   : {result['vol_ratio']}x ממוצע")
    print(f"     ADX   : {result['adx']}")
    print(f"     MACD↑ : {'כן' if result['conditions']['macd_rising'] else 'לא'}")
    print(f"     OBV↑  : {'כן' if result['conditions']['obv_rising'] else 'לא'}")
    ma50_v  = result.get('ma50', 0)
    ma200_v = result.get('ma200', 0)
    if ma50_v > 0:
        m50_rel  = "✅ מעל" if result['price'] > ma50_v  else "🔴 מתחת"
        m200_rel = "✅ מעל" if result['price'] > ma200_v else "🔴 מתחת"
        print(f"     MA50  : ${ma50_v:,.0f}  ({m50_rel})")
        print(f"     MA200 : ${ma200_v:,.0f}  ({m200_rel})")
    print(f"     Score : {result['score']}/{result['score_max']}  (סף: {SCORE_THRESHOLD})")
    print(f"     Intel : {intel_score_val}/10  ({'✅ נוח' if intel_favorable else '⚠️ ניטרלי'})")

    # ── הדפסת SMC ────────────────────────────────────────────────
    fvg_r  = result.get("fvg")
    ob_r   = result.get("order_block")
    sw_r   = result.get("liq_sweep", {})
    if fvg_r:
        print(f"     FVG   : ✅ ${fvg_r['bottom']:,.0f}–${fvg_r['top']:,.0f}  (mid=${fvg_r['mid']:,.0f}  dist={fvg_r['dist_pct']}%)")
    else:
        print(f"     FVG   : ❌ לא זוהה")
    if ob_r:
        near_tag = "✅ קרוב" if ob_r.get("near") else "⚠️ רחוק"
        print(f"     OB    : ✅ ${ob_r['low']:,.0f}–${ob_r['high']:,.0f}  ({near_tag}  dist={ob_r['dist_pct']}%)")
    else:
        print(f"     OB    : ❌ לא זוהה")
    if sw_r.get("found"):
        print(f"     Sweep : ✅ סחף ${sw_r['swept_price']:,.0f} → חזרה ${sw_r['recovered_to']:,.0f}  לפני {sw_r['candles_ago']} נרות")
    else:
        print(f"     Sweep : ❌ לא זוהה")

    cond_str = "  תנאים: "
    for k, v in result["conditions"].items():
        cond_str += f"{'✅' if v else '❌'}{k}  "
    print(f"\n{cond_str}")

    signals = []

    if not result["signal"]:
        status = f"score={result['score']}/{result['score_max']} — מתחת לסף ({SCORE_THRESHOLD})"
        print(f"\n  ⚪ אין סיגנל קנייה — {status}")
    else:
        # ── בדיקת סף פרמיום (כשיש כבר פוזיציה פתוחת) ───────────
        pf_now     = load_portfolio()
        open_now   = round(pf_now["in_trades"], 2) if pf_now else 0
        is_premium = (open_now > 0)  # יש כבר פוזיציה פתוחה → דרוש ציון גבוה

        if is_premium and result["score"] < PREMIUM_SCORE:
            # ציון לא מספיק לעסקה פרמיום — מדלגים
            print(f"\n  ⛔ מצב פרמיום — ציון {result['score']}/{result['score_max']} לא מספיק")
            print(f"     נדרש ציון {PREMIUM_SCORE}+/9 לפוזיציה נוספת כשיש עסקה פתוחה")
            print(f"     ממתין לסיגנל חזק יותר...")

        else:
            # ── עסקה תקינה (רגילה או פרמיום שעוברת סף) ──────────
            if is_premium:
                print(f"\n  ⭐ פוזיציה נוספת (פרמיום) — ציון {result['score']}/9 ≥ {PREMIUM_SCORE}"
                      f"  (יש כבר פוזיציה פתוחה בשווי ${open_now:,.0f})")

            # ── קבע מינוף לפי עוצמת הסיגנל ──────────────────────
            leverage, lev_stop_pct, lev_label = determine_leverage(result, trend_4h)

            # ── התאמת מינוף לפי Intel Score ──────────────────────
            if not intel_favorable:
                if leverage == 4:
                    leverage  = 2
                    lev_label = "2x LEVERAGE — הורד (Intel Score נמוך)"
                    print(f"  ⬇️  מינוף הורד 4x → 2x  (Intel={intel_score_val}/10 < 6)")
                elif leverage == 2:
                    leverage  = 1
                    lev_label = "1x SPOT — הורד (Intel Score נמוך)"
                    print(f"  ⬇️  מינוף הורד 2x → 1x  (Intel={intel_score_val}/10 < 6)")

            position_size = TRADE_USDT * leverage

            print(f"\n  *** BUY SIGNAL *** BTC score={result['score']}/{result['score_max']}")
            print(f"\n  {'='*50}")
            lev_emoji = {1: "⚪", 2: "🟡", 4: "🔴"}[leverage]
            print(f"  {lev_emoji} {lev_label}")
            print(f"     הון עצמי  : ${TRADE_USDT}")
            print(f"     פוזיציה   : ${position_size:,.0f}  ({leverage}x)")
            print(f"  {'='*50}")

            # ── Stop: מתחת לנקודת הריוורסל + בופר ───────────────
            entry        = result["price"]
            reversal_low = result.get("reversal_low", entry)
            has_reversal = result["conditions"].get("hourly_reversal", False)

            if has_reversal and reversal_low < entry:
                raw_stop   = reversal_low * (1 - STOP_BUFFER_PCT / 100)
                stop_basis = "ריוורסל"
            else:
                atr_val  = result.get("atr", 0)
                raw_stop = entry - ATR_STOP_MULT * atr_val if atr_val > 0 else entry * 0.99
                stop_basis = "ATR"

            # ── SMC Stop: אם יש Order Block — שקול להשתמש בתחתיתו כסטופ ──
            ob_data = result.get("order_block")
            if ob_data and ob_data.get("low", 0) > 0:
                ob_stop = ob_data["low"] * (1 - STOP_BUFFER_PCT / 100)
                # העדף OB-stop אם הוא גבוה מ-ATR/ריוורסל stop (סטופ הדוק יותר)
                if ob_stop > raw_stop and ob_stop < entry:
                    raw_stop   = ob_stop
                    stop_basis = f"Order Block (${ob_data['low']:,.0f})"

            max_stop_floor = entry * (1 - MAX_STOP_PCT / 100)
            stop_price     = round(max(raw_stop, max_stop_floor), 2)

            # ── חישוב Risk ו-Target (1:2) ─────────────────────────
            risk_usd     = entry - stop_price
            risk_pct     = round(risk_usd / entry * 100, 3)
            target_price = round(entry + RR_RATIO * risk_usd, 2)
            tp_pct       = round((target_price - entry) / entry * 100, 3)

            capital_loss = round(risk_pct * leverage, 2)
            capital_gain = round(tp_pct   * leverage, 2)
            loss_usd     = round(TRADE_USDT * capital_loss / 100, 2)
            profit_usd   = round(TRADE_USDT * capital_gain / 100, 2)

            print(f"     כניסה     : ${entry:,.2f}")
            print(f"     Stop Loss : ${stop_price:,.2f}  (-{risk_pct}% מחיר | -{capital_loss}% הון | -${loss_usd}) [{stop_basis}]")
            print(f"     Target    : ${target_price:,.2f}  (+{tp_pct}% מחיר | +{capital_gain}% הון | +${profit_usd})")
            print(f"     יחס R:R   : 1:{RR_RATIO}  (סיכון ${loss_usd} → רווח ${profit_usd})")

            # ── ביצוע עסקה ───────────────────────────────────────
            # בדיקה אחרונה: לא עוברים את מגבלת $700 פתוחות
            pf_check   = load_portfolio()
            open_check = round(pf_check["in_trades"], 2) if pf_check else 0

            if open_check + TRADE_USDT > MAX_OPEN_USDT:
                room = round(MAX_OPEN_USDT - open_check, 2)
                print(f"\n  🔒 מגבלת פוזיציות פתוחות: ${open_check:,.0f}+${TRADE_USDT} > ${MAX_OPEN_USDT}  (נותר: ${room})")
            else:
                order = place_kucoin_order("buy", result["price"], TRADE_USDT, leverage)
                print(f"     Order     : {order.get('code')} | {order.get('data', {}).get('orderId', '')}")

                result["stop_price"]      = stop_price
                result["target_price"]    = target_price
                result["entry_price"]     = result["price"]
                result["leverage"]        = leverage
                result["lev_label"]       = lev_label
                result["position_size"]   = position_size
                result["order"]           = order
                result["time"]            = datetime.now().isoformat()
                result["status"]          = "open"
                result["trend_4h"]        = trend_4h
                result["trade_amount"]    = TRADE_USDT
                result["intel_score"]     = intel_score_val
                result["intel_favorable"] = intel_favorable
                result["is_premium"]      = is_premium

                save_open_position(result, is_premium=is_premium)
                signals.append(result)

    # ── שמור לוג ─────────────────────────────────────────────────
    os.makedirs(data_dir, exist_ok=True)
    log_file = os.path.join(data_dir, f"signals_{datetime.now().strftime('%Y%m%d_%H%M')}.json")

    def json_safe(obj):
        if isinstance(obj, (np.integer, np.int64)):   return int(obj)
        if isinstance(obj, (np.floating, np.float64)): return float(obj)
        if isinstance(obj, np.bool_):                  return bool(obj)
        raise TypeError(f"Not serializable: {type(obj)}")

    with open(log_file, "w", encoding="utf-8") as f:
        json.dump({"signals": signals, "analysis": result, "trend_4h": trend_4h}, f, indent=2, default=json_safe)
    print(f"\nSaved: {log_file}")

    # ── שלח נתונים לשרת Railway (לתצוגה באפליקציה) ───────────────
    push_to_server(btc_price=current_price)

    return signals


# ─────────────────────────────────────────────────────────────────
# RUN
# ─────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--loop", action="store_true", help="Run in loop mode")
    parser.add_argument("--interval", type=int, default=3600, help="Seconds between hourly scans")
    args = parser.parse_args()

    if args.loop:
        print(f"\n{'='*60}")
        print(f"  MODEL BIT — מצב האזנה פעיל")
        print(f"{'='*60}")
        print(f"  📡 סריקה מלאה   : כל {args.interval//60} דקות")
        print(f"  🚨 אנטנת Spike  : כל {SPIKE_CHECK_SEC//60} דקות")
        print(f"  🔍 מעקב פוזיציות: כל דקה")
        print(f"  Ctrl+C להפסקה\n")

        last_scan        = 0          # זמן סריקה שעתית אחרונה
        last_spike_check = 0          # זמן בדיקת spike אחרונה
        last_spike_scan  = 0          # זמן סריקה מלאה שהופעלה ע"י spike
        tick             = 0          # מונה דקות

        while True:
            try:
                now = time.time()

                # ── כל דקה: מעקב פוזיציות ───────────────────────
                monitor_positions()
                tick += 1

                # ── כל 3 דקות: בדיקת spike ───────────────────────
                if now - last_spike_check >= SPIKE_CHECK_SEC:
                    last_spike_check = time.time()
                    is_spike, direction, reason, price_pct, vol_ratio = detect_spike()

                    if is_spike:
                        print(f"\n{'!'*60}")
                        print(f"  🚨 SPIKE ALERT — {datetime.now().strftime('%H:%M:%S')}")
                        print(f"  {reason}")
                        print(f"{'!'*60}")

                        # cooldown: לא מפעיל סריקה מלאה אם עשינו אחת לאחרונה
                        cooldown_ok = (now - last_spike_scan) >= SPIKE_COOLDOWN

                        if not cooldown_ok:
                            waited = int((now - last_spike_scan) / 60)
                            print(f"  ⏳ סריקה spike בוצעה לפני {waited} דקות — ממתין לcooldown")
                        else:
                            if direction == "down" and abs(price_pct) < SPIKE_PRICE_ONLY:
                                print(f"  ⬇️  ירידה קלה — לא נכנסים, ממתינים לריוורסל")
                            else:
                                print(f"  🔍 מפעיל סריקה מיידית...\n")
                                run_scanner()
                                last_spike_scan = time.time()
                                last_scan       = time.time()  # מאפס גם שעון השעתי
                    else:
                        # הדפס "שקט" כל 15 דקות (5 בדיקות × 3 דקות)
                        if tick % 15 == 0:
                            price_now = get_btc_price()
                            p_str = f"${price_now:,.0f}" if price_now else "N/A"
                            print(f"  [{datetime.now().strftime('%H:%M')}] BTC={p_str}  "
                                  f"תנועה 5m={price_pct:+.2f}%  נפח={vol_ratio:.1f}x  — שקט")
                            push_to_server(btc_price=price_now, verbose=False)   # עדכן Railway כל 15 דקות

                # ── כל שעה: סריקה מלאה ───────────────────────────
                if now - last_scan >= args.interval:
                    print(f"\n  ⏰ סריקה שעתית — {datetime.now().strftime('%H:%M')}")
                    run_scanner()
                    last_scan = time.time()
                    next_min  = args.interval // 60
                    print(f"  סריקה הבאה בעוד {next_min} דקות")

                time.sleep(60)

            except KeyboardInterrupt:
                print("\n\n  עצור — MODEL BIT כבוי.")
                break
            except Exception as e:
                print(f"  ⚠️ שגיאה בלולאה: {e} — ממשיך...")
                time.sleep(60)
    else:
        run_scanner()
