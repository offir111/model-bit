"""
מציג המלצות קנייה עדכניות של בוט MODEL BIT (Bitcoin בלבד)
"""
import sys, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

import json, os, glob
from datetime import datetime

data_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
files    = sorted(glob.glob(os.path.join(data_dir, "signals_*.json")))

if not files:
    print("אין סיגנלים שמורים. הרץ תחילה: python bit_scanner.py")
    sys.exit()

latest = files[-1]
fname  = os.path.basename(latest)
try:
    parts   = fname.replace("signals_", "").replace(".json", "")
    scan_dt = datetime.strptime(parts, "%Y%m%d_%H%M")
    age_min = int((datetime.now() - scan_dt).total_seconds() / 60)
    time_str= scan_dt.strftime("%d/%m/%Y %H:%M")
except:
    age_min  = 0
    time_str = "לא ידוע"

with open(latest, encoding="utf-8") as f:
    data = json.load(f)

signals  = data.get("signals", [])
analysis = data.get("analysis", {})
trend_4h = data.get("trend_4h", "לא ידוע")

trend_emoji = {"bullish": "✅ עולה", "bearish": "🔴 יורד", "neutral": "➡️ ניטרלי"}.get(trend_4h, trend_4h)

print()
print("=" * 55)
print("  ₿  MODEL BIT — Bitcoin Signal")
print(f"  🕐 סריקה אחרונה: {time_str}  (לפני {age_min} דקות)")
print(f"  📈 מגמת 4h: {trend_emoji}")
print("=" * 55)

if analysis:
    print(f"\n  ניתוח BTC אחרון:")
    print(f"     מחיר : ${analysis.get('price', 0):,.2f}")
    print(f"     RSI  : {analysis.get('rsi', 0)}")
    print(f"     ADX  : {analysis.get('adx', 0)}")
    print(f"     נפח  : {analysis.get('vol_ratio', 0)}x ממוצע")
    print(f"     Score: {analysis.get('score', 0)}/{analysis.get('score_max', 7)}")

if not signals:
    print("\n  ❌ אין סיגנל קנייה כרגע — BTC לא עומד בקריטריונים\n")
else:
    s         = signals[0]  # BTC — תמיד עסקה אחת
    price     = s.get("price", 0)
    stop      = s.get("stop_price",  round(price * 0.985, 2))
    target    = s.get("target_price", round(price * 1.04, 2))
    score     = s.get("score", 0)
    rsi       = s.get("rsi", 0)
    adx       = s.get("adx", 0)
    vol       = s.get("vol_ratio", 0)
    leverage  = s.get("leverage", 1)
    lev_label = s.get("lev_label", "1x SPOT")
    capital   = s.get("trade_amount", 200)
    pos_size  = s.get("position_size", capital)

    lev_emoji = {1: "⚪", 2: "🟡", 4: "🔴"}.get(leverage, "⚪")
    stop_pct  = round((price - stop) / price * 100, 2)
    tp_pct    = round((target - price) / price * 100, 2)
    cap_loss  = round(stop_pct * leverage, 2)
    cap_gain  = round(tp_pct * leverage, 2)
    profit_usd= round(capital * cap_gain / 100, 2)

    print(f"\n  *** BUY SIGNAL — Bitcoin ***  Score: {score}/7")
    print(f"  {lev_emoji} {lev_label}\n")
    print(f"     💰 מחיר קנייה : ${price:,.2f}")
    print(f"     📦 פוזיציה    : ${pos_size:,.0f}  (הון: ${capital} × {leverage})")
    print(f"     🛑 Stop Loss  : ${stop:,.2f}  (-{stop_pct}% מחיר | -{cap_loss}% הון)")
    print(f"     🎯 Target     : ${target:,.2f}  (+{tp_pct}% מחיר | +{cap_gain}% הון | +${profit_usd})")
    print(f"     📊 RSI={rsi}  |  ADX={adx}  |  נפח: {vol}x")
    print()

print("=" * 55)
if age_min > 60:
    print(f"  ⚠️  הסריקה ישנה ({age_min} דקות) — מומלץ לרענן:")
    print(f"     python bit_scanner.py")
else:
    print(f"  ✅ נתונים עדכניים")
print("=" * 55)
print()
