"""
MODEL BIT — מצב תיק וירטואלי (TEST MODE)
"""
import sys, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

import json, os
from datetime import datetime

PORTFOLIO_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "portfolio.json")

if not os.path.exists(PORTFOLIO_FILE):
    print("\n  אין עדיין תיק וירטואלי. הרץ תחילה: python bit_scanner.py")
    sys.exit()

with open(PORTFOLIO_FILE, encoding="utf-8") as f:
    p = json.load(f)

start      = p["starting_balance"]
available  = p["available"]
in_trades  = p["in_trades"]
total_val  = round(available + in_trades, 2)
total_pnl  = round(p["total_pnl"], 2)
total_pct  = round(total_pnl / start * 100, 2)
s          = p["stats"]
trades     = p.get("trades", [])
updated    = p.get("last_updated", "")[:16].replace("T", " ")

pnl_emoji  = "📈" if total_pnl >= 0 else "📉"

print()
print("=" * 58)
print("  ₿  MODEL BIT — תיק וירטואלי (TEST MODE)")
print(f"  🕐 עדכון אחרון: {updated}")
print("=" * 58)

print(f"\n  💼 יתרה התחלתית  : ${start:>10,.2f}")
print(f"  💰 שווי כולל      : ${total_val:>10,.2f}")
print(f"  {pnl_emoji} רווח/הפסד כולל : ${total_pnl:>+10.2f}  ({total_pct:+.2f}%)")
print(f"\n  📂 פנוי לעסקה     : ${available:>10,.2f}")
print(f"  🔒 בפוזיציות פתוחות: ${in_trades:>9,.2f}")

print(f"\n{'─'*58}")
print(f"  📊 סטטיסטיקות")
print(f"{'─'*58}")
if s["total"] == 0:
    print(f"  אין עדיין עסקאות סגורות")
else:
    print(f"  סה\"כ עסקאות : {s['total']}")
    print(f"  ✅ הצלחות    : {s['wins']}   ({s['win_rate']}%)")
    print(f"  ❌ הפסדים    : {s['losses']}   ({round(s['losses']/s['total']*100,1)}%)")
    print(f"  ⏰ Timeout   : {s['timeouts']}   ({round(s['timeouts']/s['total']*100,1)}%)")
    if s["avg_win_pct"]:
        print(f"  📈 ממוצע רווח : {s['avg_win_pct']:+.2f}% על ההון")
    if s["avg_loss_pct"]:
        print(f"  📉 ממוצע הפסד : {s['avg_loss_pct']:+.2f}% על ההון")
    if s["wins"] and s["losses"]:
        rr = abs(s["avg_win_pct"] / s["avg_loss_pct"]) if s["avg_loss_pct"] else 0
        exp = (s["win_rate"]/100 * s["avg_win_pct"]) + ((1 - s["win_rate"]/100) * s["avg_loss_pct"])
        print(f"  ⚖️  יחס R:R    : 1:{rr:.1f}")
        print(f"  💡 Expectancy  : {exp:+.2f}% לעסקה")
    # Profit Factor — חישוב live מהעסקאות (תומך גם בתיקים ישנים)
    if trades:
        _wins_usd   = sum(t.get("pnl_usd", 0) for t in trades if t.get("pnl_usd", 0) > 0)
        _losses_usd = sum(abs(t.get("pnl_usd", 0)) for t in trades if t.get("pnl_usd", 0) <= 0)
        if _losses_usd > 0:
            s["profit_factor"] = round(_wins_usd / _losses_usd, 2)
        elif _wins_usd > 0:
            s["profit_factor"] = 99.0
    pf_val = s.get("profit_factor", 0)
    if pf_val > 0:
        pf_emoji = "✅" if pf_val >= 1.5 else "⚠️"
        pf_label = "מצוין 🏆" if pf_val >= 2.0 else ("טוב" if pf_val >= 1.5 else "נמוך — שפר")
        print(f"  📊 Profit Factor : {pf_emoji} {pf_val:.2f}  (יעד >1.5 | {pf_label})")

if trades:
    print(f"\n{'─'*58}")
    print(f"  📋 היסטוריית עסקאות ({len(trades)} אחרונות)")
    print(f"{'─'*58}")
    print(f"  {'כניסה':>10}  {'יציאה':>10}  {'מינוף':>6}  {'הון%':>7}  {'$':>7}  {'תוצאה'}")
    print(f"  {'─'*54}")
    for t in trades[-10:]:
        res_icon = {"win": "✅", "loss": "❌", "timeout": "⏰"}.get(t["result"], "❓")
        lev_str  = t.get("lev_label", f"{t.get('leverage',1)}x").split("—")[0].strip()
        print(f"  ${t['entry_price']:>9,.0f}  ${t['exit_price']:>9,.0f}  "
              f"{lev_str:>6}  {t['cap_pnl_pct']:>+6.1f}%  "
              f"${t['pnl_usd']:>+6.2f}  {res_icon}")

# ── Circuit Breaker & High Watermark ─────────────────────────
watermark = p.get("high_watermark", start)
if p.get("circuit_breaker"):
    cb_drop = round((watermark - total_val) / watermark * 100, 1) if watermark > 0 else 0
    print(f"\n{'─'*58}")
    print(f"  🚨 CIRCUIT BREAKER פעיל!")
    print(f"     שיא תיק  : ${watermark:,.2f}  |  ירידה: -{cb_drop:.1f}%")
    print(f"     מסחר מושבת — ערוך portfolio.json → \"circuit_breaker\": false לחידוש")
elif watermark > start:
    wm_pct = round((watermark - start) / start * 100, 1)
    print(f"\n  🔝 High Watermark: ${watermark:,.2f}  ({wm_pct:+.1f}% מההתחלה)")

print(f"\n{'='*58}\n")
