"""
MARKET INTEL — ביון שוק Bitcoin בזמן אמת
==========================================
מקורות נתונים (כולם חינמיים, ללא API key):

1. Fear & Greed Index   — alternative.me        (סנטימנט שוק כללי)
2. Open Interest        — Binance Futures        (כמה כסף פתוח בחוזים)
3. Funding Rate         — Binance Futures        (עלות החזקת פוזיציה)
4. Top Traders L/S      — Binance Futures        (פוזיציית חשבונות גדולים = כסף מוסדי)
5. Global L/S Ratio     — Binance Futures        (פוזיציית כלל השוק)
6. Taker Buy/Sell       — Binance Futures        (אגרסיביות קונים/מוכרים)
7. Mempool Activity     — mempool.space          (עומס רשת BTC = ביקוש ממשי)

מחזיר:
  intel_score (0-10) — >= 6 = תנאים נוחים לקנייה
  favorable (bool)   — האם לסחור כרגע
  blocks (list)      — חסימות קשיחות (עצור עסקה)
  notes (list)       — הסברים קצרים
"""

import sys, io
import requests
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, wait as futures_wait, ALL_COMPLETED

BINANCE_FUTURES = "https://fapi.binance.com"
SYMBOL          = "BTCUSDT"
REQUEST_TIMEOUT = 8   # שניות לכל קריאת API


# ─────────────────────────────────────────────────────────────────
# 1. FEAR & GREED INDEX — alternative.me (חינמי לחלוטין)
# ─────────────────────────────────────────────────────────────────

def get_fear_greed():
    """
    מדד פחד/חמדנות 0-100.
    <= 20  = פחד קיצוני  → הזדמנות קנייה נגדית (Warren Buffett)
    21-40  = פחד         → סביבה נוחה לקנייה
    41-60  = ניטרלי
    61-80  = חמדנות      → זהירות
    81-100 = חמדנות קיצונית → אסור לקנות
    """
    try:
        r    = requests.get("https://api.alternative.me/fng/?limit=2", timeout=REQUEST_TIMEOUT)
        data = r.json()["data"]

        current    = data[0]
        prev       = data[1] if len(data) > 1 else data[0]
        value      = int(current["value"])
        label      = current["value_classification"]
        change     = value - int(prev["value"])

        if   value <= 20: signal = "extreme_fear"
        elif value <= 40: signal = "fear"
        elif value <= 60: signal = "neutral"
        elif value <= 80: signal = "greed"
        else:             signal = "extreme_greed"

        return {"value": value, "label": label, "change": change, "signal": signal}
    except Exception as e:
        return {"value": 50, "label": "Neutral", "change": 0, "signal": "neutral", "error": str(e)}


# ─────────────────────────────────────────────────────────────────
# 2. OPEN INTEREST — כמה כסף פתוח בחוזים עתידיים
# ─────────────────────────────────────────────────────────────────

def get_open_interest():
    """
    OI עולה + מחיר עולה = כסף חדש נכנס = אישור מגמה
    OI יורד             = יציאת כסף, פחות אמינות
    """
    try:
        r1   = requests.get(f"{BINANCE_FUTURES}/fapi/v1/openInterest",
                            params={"symbol": SYMBOL}, timeout=REQUEST_TIMEOUT)
        curr = r1.json()
        oi_btc = round(float(curr["openInterest"]), 0)

        # היסטוריה לבדיקת מגמה
        r2   = requests.get(f"{BINANCE_FUTURES}/futures/data/openInterestHist",
                            params={"symbol": SYMBOL, "period": "1h", "limit": 3},
                            timeout=REQUEST_TIMEOUT)
        hist = r2.json()
        if isinstance(hist, list) and len(hist) >= 2:
            oi_now  = float(hist[-1]["sumOpenInterest"])
            oi_prev = float(hist[-2]["sumOpenInterest"])
            if   oi_now > oi_prev * 1.008: oi_trend = "rising"
            elif oi_now < oi_prev * 0.992: oi_trend = "falling"
            else:                          oi_trend = "stable"
        else:
            oi_trend = "unknown"

        return {"oi_btc": oi_btc, "oi_trend": oi_trend}
    except Exception as e:
        return {"oi_btc": 0, "oi_trend": "unknown", "error": str(e)}


# ─────────────────────────────────────────────────────────────────
# 3. FUNDING RATE — עלות מימון (מדד ל"עומס" הפוזיציות)
# ─────────────────────────────────────────────────────────────────

def get_funding_rate():
    """
    Funding Rate = % שלונגים משלמים לשורטים (או להיפך) כל 8 שעות.
    שלילי (<0)     = שורטים משלמים → לחץ קנייה פוטנציאלי
    0% – 0.02%    = נורמלי ובריא
    > 0.04%        = לונגים עמוסים מדי → סכנת Long Squeeze
    """
    try:
        r    = requests.get(f"{BINANCE_FUTURES}/fapi/v1/fundingRate",
                            params={"symbol": SYMBOL, "limit": 2},
                            timeout=REQUEST_TIMEOUT)
        data = r.json()
        if not data:
            return {"rate": 0.0, "signal": "neutral"}

        rate = round(float(data[-1]["fundingRate"]) * 100, 5)

        if   rate < -0.03:  signal = "very_negative"   # שורטים משלמים → הזדמנות
        elif rate < -0.005: signal = "negative"
        elif rate <= 0.010: signal = "neutral"          # אזור בריא
        elif rate <= 0.025: signal = "positive"         # לונגים קצת עמוסים
        else:               signal = "overleveraged"    # 🚨 מסוכן

        return {"rate": rate, "signal": signal}
    except Exception as e:
        return {"rate": 0.0, "signal": "neutral", "error": str(e)}


# ─────────────────────────────────────────────────────────────────
# 4. TOP TRADERS LONG/SHORT — פוזיציית הכסף הגדול
# ─────────────────────────────────────────────────────────────────

def get_top_traders_ratio():
    """
    Top Traders = החשבונות עם הפוזיציות הגדולות ביותר ב-Binance Futures.
    המדד הקרוב ביותר לייצוג מוסדיים / כסף חכם.

    Long >= 65%  = 🏦 מוסדיים לונג בחוזקה  → אות שורי חזק מאוד
    Long >= 55%  = 🏦 מוסדיים לונג          → אות שורי
    Short >= 65% = 🏦 מוסדיים שורט בחוזקה  → אות דובי חזק (חסום!)
    Short >= 55% = 🏦 מוסדיים שורט          → אות דובי
    """
    try:
        r    = requests.get(f"{BINANCE_FUTURES}/futures/data/topLongShortAccountRatio",
                            params={"symbol": SYMBOL, "period": "5m", "limit": 3},
                            timeout=REQUEST_TIMEOUT)
        data = r.json()
        if not isinstance(data, list) or not data:
            return {"long_pct": 50.0, "short_pct": 50.0, "signal": "neutral"}

        latest    = data[-1]
        long_pct  = round(float(latest["longAccount"]) * 100, 1)
        short_pct = round(float(latest["shortAccount"]) * 100, 1)

        if   long_pct  >= 65: signal = "strongly_long"
        elif long_pct  >= 55: signal = "long"
        elif short_pct >= 65: signal = "strongly_short"
        elif short_pct >= 55: signal = "short"
        else:                 signal = "neutral"

        return {"long_pct": long_pct, "short_pct": short_pct, "signal": signal}
    except Exception as e:
        return {"long_pct": 50.0, "short_pct": 50.0, "signal": "neutral", "error": str(e)}


# ─────────────────────────────────────────────────────────────────
# 5. GLOBAL LONG/SHORT RATIO — מה כלל השוק עושה
# ─────────────────────────────────────────────────────────────────

def get_global_ls_ratio():
    """
    כלל החשבונות (כולל קמעונאים).
    ratio > 2 = כולם לונג → לעיתים אות מכירה נגדי (שוק "עמוס")
    ratio < 0.6 = כולם שורט → לעיתים הזדמנות קנייה נגדית
    """
    try:
        r    = requests.get(f"{BINANCE_FUTURES}/futures/data/globalLongShortAccountRatio",
                            params={"symbol": SYMBOL, "period": "5m", "limit": 1},
                            timeout=REQUEST_TIMEOUT)
        data = r.json()
        if not isinstance(data, list) or not data:
            return {"ratio": 1.0, "long_pct": 50.0, "signal": "neutral"}

        latest   = data[-1]
        ratio    = round(float(latest["longShortRatio"]), 3)
        long_pct = round(float(latest["longAccount"]) * 100, 1)

        if   ratio > 2.0:  signal = "crowd_long"     # סכנה — כולם לונג
        elif ratio > 1.35: signal = "mostly_long"
        elif ratio < 0.6:  signal = "crowd_short"    # הזדמנות — כולם שורט
        elif ratio < 0.8:  signal = "mostly_short"
        else:              signal = "neutral"

        return {"ratio": ratio, "long_pct": long_pct, "signal": signal}
    except Exception as e:
        return {"ratio": 1.0, "long_pct": 50.0, "signal": "neutral", "error": str(e)}


# ─────────────────────────────────────────────────────────────────
# 6. TAKER BUY/SELL VOLUME RATIO — אגרסיביות קונים
# ─────────────────────────────────────────────────────────────────

def get_taker_ratio():
    """
    Taker = מי שמניע את השוק (קונה/מוכר ב-market order).
    ratio > 1.3 = קונים אגרסיביים → לחץ עלייה
    ratio < 0.7 = מוכרים אגרסיביים → לחץ ירידה
    """
    try:
        r    = requests.get(f"{BINANCE_FUTURES}/futures/data/takerlongshortRatio",
                            params={"symbol": SYMBOL, "period": "5m", "limit": 3},
                            timeout=REQUEST_TIMEOUT)
        data = r.json()
        if not isinstance(data, list) or not data:
            return {"ratio": 1.0, "signal": "neutral"}

        latest = data[-1]
        ratio  = round(float(latest["buySellRatio"]), 3)

        if   ratio > 1.4: signal = "aggressive_buy"
        elif ratio > 1.1: signal = "buy"
        elif ratio < 0.7: signal = "aggressive_sell"
        elif ratio < 0.9: signal = "sell"
        else:             signal = "neutral"

        return {"ratio": ratio, "signal": signal}
    except Exception as e:
        return {"ratio": 1.0, "signal": "neutral", "error": str(e)}


# ─────────────────────────────────────────────────────────────────
# 7. BITCOIN MEMPOOL — עומס רשת (ביקוש ממשי ל-BTC)
# ─────────────────────────────────────────────────────────────────

def get_mempool_activity():
    """
    Mempool = תור ממתין לאישור בבלוקצ'יין.
    עמלות גבוהות = ביקוש גבוה = שימוש פעיל = סיגנל שורי בינוני

    fastest_fee (sat/vB):
    > 50   = עומס גבוה מאוד — רשת BTC מאוד פעילה
    20-50  = עומס גבוה
    8-20   = עומס בינוני
    3-8    = נמוך
    < 3    = שקט כמעט
    """
    try:
        r1  = requests.get("https://mempool.space/api/mempool", timeout=REQUEST_TIMEOUT)
        mp  = r1.json()
        r2  = requests.get("https://mempool.space/api/v1/fees/recommended", timeout=REQUEST_TIMEOUT)
        fee = r2.json()

        pending_tx  = mp.get("count", 0)
        fastest_fee = fee.get("fastestFee", 0)
        half_fee    = fee.get("halfHourFee", 0)

        if   fastest_fee > 50: activity = "very_high"
        elif fastest_fee > 20: activity = "high"
        elif fastest_fee > 8:  activity = "moderate"
        elif fastest_fee > 3:  activity = "low"
        else:                  activity = "very_low"

        return {
            "pending_tx":  pending_tx,
            "fastest_fee": fastest_fee,
            "half_fee":    half_fee,
            "activity":    activity,
        }
    except Exception as e:
        return {"pending_tx": 0, "fastest_fee": 0, "half_fee": 0,
                "activity": "unknown", "error": str(e)}


# ─────────────────────────────────────────────────────────────────
# SCORING ENGINE — ציון ביון כולל 0-10
# ─────────────────────────────────────────────────────────────────

def compute_intel_score(fg, oi, funding, top_traders, global_ls, taker, mempool):
    """
    ציון ביון שוק 0–10:
      >= 6   → תנאי שוק נוחים לקנייה (favorable=True)
       4-5   → ניטרלי — לסחור בזהירות
      < 4    → תנאי שוק שליליים — לא לסחור

    blocks = חסימות קשיחות שעוצרות עסקה גם אם score גבוה:
      - institutional_short  (מוסדיים שורט בחוזקה)
      - funding_overleveraged (funding > 0.04%)
      - extreme_greed         (F&G > 85)
    """
    score  = 5.0
    blocks = []
    notes  = []

    # ── Fear & Greed ─────────────────────────────────────────────
    fg_val = fg.get("value", 50)
    if   fg_val <= 20:
        score += 1.5
        notes.append(f"😱 Extreme Fear {fg_val} — הזדמנות קנייה נגדית")
    elif fg_val <= 40:
        score += 0.5
        notes.append(f"😟 Fear {fg_val} — סביבה נוחה לקנייה")
    elif fg_val >= 85:
        score -= 2.0
        blocks.append(f"extreme_greed ({fg_val}/100)")
    elif fg_val >= 70:
        score -= 1.0
        notes.append(f"😏 Greed {fg_val} — שוק מחומם, זהירות")

    # ── Funding Rate ─────────────────────────────────────────────
    rate = funding.get("rate", 0)
    if   rate < -0.02:
        score += 0.5
        notes.append(f"🔵 Funding שלילי {rate:+.4f}% — שורטים עמוסים")
    elif -0.005 <= rate <= 0.015:
        score += 0.5
        notes.append(f"✅ Funding בריא {rate:+.4f}%")
    elif rate > 0.04:
        score -= 2.0
        blocks.append(f"funding_overleveraged ({rate:+.4f}%)")
    elif rate > 0.025:
        score -= 1.0
        notes.append(f"⚠️ Funding גבוה {rate:+.4f}% — לונגים עמוסים")

    # ── Top Traders = כסף מוסדי ──────────────────────────────────
    tt_sig    = top_traders.get("signal", "neutral")
    tt_long   = top_traders.get("long_pct", 50)
    tt_short  = top_traders.get("short_pct", 50)
    if   tt_sig == "strongly_long":
        score += 2.5
        notes.append(f"🏦💚 מוסדיים לונג חזק! ({tt_long:.0f}% Long)")
    elif tt_sig == "long":
        score += 1.5
        notes.append(f"🏦↑ מוסדיים לונג ({tt_long:.0f}% Long)")
    elif tt_sig == "strongly_short":
        score -= 2.5
        blocks.append(f"institutional_short ({tt_short:.0f}% Short)")
    elif tt_sig == "short":
        score -= 1.5
        notes.append(f"🏦↓ מוסדיים שורט ({tt_short:.0f}% Short)")

    # ── Global L/S — קהל ─────────────────────────────────────────
    gl_sig = global_ls.get("signal", "neutral")
    if   gl_sig == "crowd_short":
        score += 1.0
        notes.append("📊 קהל שורט — הזדמנות נגדית")
    elif gl_sig == "mostly_short":
        score += 0.5
    elif gl_sig == "crowd_long":
        score -= 1.0
        notes.append("⚠️ קהל לונג — שוק עמוס")

    # ── Taker Buy Volume ─────────────────────────────────────────
    tk_sig = taker.get("signal", "neutral")
    tk_r   = taker.get("ratio", 1.0)
    if   tk_sig == "aggressive_buy":
        score += 1.0
        notes.append(f"⚡ קונים אגרסיביים (B/S={tk_r:.2f})")
    elif tk_sig == "buy":
        score += 0.5
    elif tk_sig == "aggressive_sell":
        score -= 1.0
        notes.append(f"⬇️ מוכרים אגרסיביים (B/S={tk_r:.2f})")
    elif tk_sig == "sell":
        score -= 0.5

    # ── Open Interest ─────────────────────────────────────────────
    oi_trend = oi.get("oi_trend", "unknown")
    if   oi_trend == "rising":
        score += 0.5
        notes.append("📈 OI עולה — כסף נכנס לשוק")
    elif oi_trend == "falling":
        score -= 0.5
        notes.append("📉 OI יורד — יציאת כסף")

    # ── Mempool — פעילות רשת ──────────────────────────────────────
    mp_act = mempool.get("activity", "unknown")
    mp_fee = mempool.get("fastest_fee", 0)
    if   mp_act in ("high", "very_high"):
        score += 0.5
        notes.append(f"🔗 רשת BTC פעילה (עמלה: {mp_fee} sat/vB)")
    elif mp_act == "very_low":
        score -= 0.3

    # ── סיכום ─────────────────────────────────────────────────────
    score     = round(max(0.0, min(10.0, score)), 1)
    favorable = (score >= 6.0) and (len(blocks) == 0)

    return {
        "score":     score,
        "favorable": favorable,
        "blocks":    blocks,
        "notes":     notes[:4],   # הצג עד 4 הערות
    }


# ─────────────────────────────────────────────────────────────────
# MAIN — אסוף כל הנתונים במקביל (7 קריאות API בו-זמנית)
# ─────────────────────────────────────────────────────────────────

def get_full_intel(verbose=True):
    """
    מריץ כל 7 בדיקות במקביל (ThreadPool) ומחזיר תמונה מלאה.
    זמן ריצה: ~3-5 שניות (מוגבל ל-15s timeout)
    """
    tasks = {
        "fear_greed":    get_fear_greed,
        "open_interest": get_open_interest,
        "funding":       get_funding_rate,
        "top_traders":   get_top_traders_ratio,
        "global_ls":     get_global_ls_ratio,
        "taker":         get_taker_ratio,
        "mempool":       get_mempool_activity,
    }

    results = {}
    with ThreadPoolExecutor(max_workers=len(tasks)) as ex:
        future_map = {ex.submit(fn): key for key, fn in tasks.items()}
        done, _    = futures_wait(future_map.keys(), timeout=15, return_when=ALL_COMPLETED)
        for f in future_map:
            key = future_map[f]
            try:
                results[key] = f.result() if f in done else {"error": "timeout"}
            except Exception as e:
                results[key] = {"error": str(e)}

    intel = compute_intel_score(
        results.get("fear_greed",    {}),
        results.get("open_interest", {}),
        results.get("funding",       {}),
        results.get("top_traders",   {}),
        results.get("global_ls",     {}),
        results.get("taker",         {}),
        results.get("mempool",       {}),
    )

    if verbose:
        _print_intel(results, intel)

    return {**results, "intel_score": intel, "timestamp": datetime.now().isoformat()}


# ─────────────────────────────────────────────────────────────────
# DISPLAY — הצגת הביון בטרמינל
# ─────────────────────────────────────────────────────────────────

def _print_intel(r, intel):
    fg  = r.get("fear_greed",    {})
    oi  = r.get("open_interest", {})
    fd  = r.get("funding",       {})
    tt  = r.get("top_traders",   {})
    gl  = r.get("global_ls",     {})
    tk  = r.get("taker",         {})
    mp  = r.get("mempool",       {})

    FG_EMOJI = {
        "extreme_fear": "😱", "fear": "😟", "neutral": "😐",
        "greed": "😏", "extreme_greed": "🤑",
    }
    TT_EMOJI = {
        "strongly_long": "🏦💚", "long": "🏦↑",
        "neutral": "🏦→",
        "short": "🏦↓", "strongly_short": "🏦🔴",
    }

    fg_emoji  = FG_EMOJI.get(fg.get("signal", "neutral"), "😐")
    tt_emoji  = TT_EMOJI.get(tt.get("signal", "neutral"), "🏦→")
    fd_rate   = fd.get("rate", 0)
    fd_emoji  = "✅" if -0.01 <= fd_rate <= 0.02 else ("🔴" if fd_rate > 0.03 else "🔵")

    score     = intel["score"]
    bar       = "█" * int(score) + "░" * (10 - int(score))
    score_ic  = "✅" if intel["favorable"] else ("⚠️" if score >= 4 else "🔴")

    print(f"\n  {'─'*56}")
    print(f"  📡 MARKET INTEL — מוסדיים + סנטימנט BTC")
    print(f"  {'─'*56}")

    # Fear & Greed
    if fg.get("value"):
        ch_str = f"  ({fg['change']:+d}d)" if fg.get("change") else ""
        print(f"  {fg_emoji} Fear & Greed   : {fg['value']}/100 — {fg['label']}{ch_str}")

    # Top Traders
    if tt.get("long_pct"):
        print(f"  {tt_emoji} כסף מוסדי     : Long {tt['long_pct']:.0f}%  /  Short {tt['short_pct']:.0f}%")

    # Global L/S
    if gl.get("ratio"):
        print(f"  📊 Global L/S   : {gl['ratio']:.2f}  (Long {gl['long_pct']:.0f}%)")

    # Funding Rate
    if fd.get("rate") is not None:
        print(f"  {fd_emoji} Funding Rate   : {fd_rate:+.4f}%  [{fd['signal']}]")

    # Open Interest
    if oi.get("oi_btc"):
        oi_arrow = {"rising": "↑ עולה", "falling": "↓ יורד", "stable": "→ יציב"}.get(
            oi.get("oi_trend", ""), "")
        print(f"  💰 Open Interest : {oi['oi_btc']:,.0f} BTC  {oi_arrow}")

    # Taker
    if tk.get("ratio"):
        print(f"  ⚡ Taker B/S     : {tk['ratio']:.2f}  [{tk['signal']}]")

    # Mempool
    if mp.get("fastest_fee"):
        print(f"  🔗 Mempool       : {mp['pending_tx']:,} tx ממתינות  |  "
              f"עמלה: {mp['fastest_fee']} sat/vB  [{mp['activity']}]")

    # Score
    print(f"  {'─'*56}")
    print(f"  {score_ic} Intel Score    : {score}/10  [{bar}]")

    # Notes
    if intel.get("notes"):
        for note in intel["notes"]:
            print(f"     • {note}")

    # Blocks
    if intel["blocks"]:
        for b in intel["blocks"]:
            print(f"  🚫 חסום: {b}")
        print(f"  🔴 תנאי שוק מסוכנים — MODEL BIT לא נכנס לעסקה")
    elif intel["favorable"]:
        print(f"  ✅ תנאי שוק נוחים לקנייה")
    else:
        print(f"  ⚠️  תנאי שוק ניטרליים ({score}/10) — מסחר בזהירות")

    print(f"  {'─'*56}")


# ─────────────────────────────────────────────────────────────────
# STANDALONE TEST
# ─────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("\n  בודק ביון שוק BTC...\n")
    t0   = datetime.now()
    data = get_full_intel(verbose=True)
    t1   = datetime.now()
    print(f"\n  זמן בדיקה: {(t1-t0).seconds}s")
    print(f"  Intel Score : {data['intel_score']['score']}/10")
    print(f"  Favorable   : {data['intel_score']['favorable']}")
    if data['intel_score']['blocks']:
        print(f"  Blocks      : {data['intel_score']['blocks']}")
    print()
