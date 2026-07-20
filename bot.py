#!/usr/bin/env python3
"""בוט מסחר Polymarket — Cash Out חלקי + גידור.

הרצה:
    python bot.py               # מצב לפי DRY_RUN ב-.env (ברירת מחדל: יבש)
    python bot.py --dry-run     # אילוץ מצב יבש (בלי פקודות אמיתיות)
    python bot.py --live        # מצב חי — שולח פקודות אמיתיות! (אישור נדרש)

⚠️ התחל תמיד ב-DRY_RUN, ורק אחרי שאימתת שההחלטות נכונות עבור ל---live.
"""
from __future__ import annotations

import signal
import sys
import time

from config import ConfigError, load_config
from logger import get_logger
from polymarket_client import (
    BUY,
    InsufficientLiquidityError,
    MarketClosedError,
    PolymarketClient,
    PolymarketError,
    SlippageError,
)
from strategy import ENTERED, HEDGED, State, Strategy

log = get_logger("polymarket-bot")


def _log_paper_pnl(strat, yes_price, no_price):
    """מציג רווח/הפסד של הפוזיציה מול המחירים האמיתיים (מסחר נייר / מעקב חי)."""
    s = strat.state
    if s.phase == ENTERED and s.shares_held > 0:
        value = s.shares_held * yes_price
        pnl = value - s.entry_cost
        pct = (pnl / s.entry_cost * 100) if s.entry_cost else 0.0
        log.info(
            "📊 פוזיציה: %.1f מניות Yes (כניסה @%.3f, עלות $%.2f) | שווי נוכחי $%.2f | רווח/הפסד %+.2f$ (%+.1f%%)",
            s.shares_held, s.entry_price, s.entry_cost, value, pnl, pct,
        )
    elif s.phase == HEDGED:
        yes_val = s.shares_held * yes_price
        no_val = s.no_shares * no_price
        total = s.recovered + yes_val + no_val
        pnl = total - s.entry_cost
        log.info(
            "📊 מגודר: קרן שחזרה $%.2f + Yes נותר $%.2f + No $%.2f = שווי כולל $%.2f | רווח/הפסד %+.2f$",
            s.recovered, yes_val, no_val, total, pnl,
        )

_STOP = False


def _handle_signal(signum, _frame):
    global _STOP
    _STOP = True
    log.info("התקבל אות עצירה (%s) — מסיים בעדינות אחרי הסבב הנוכחי…", signum)


def _token_id(client: PolymarketClient, key: str) -> str:
    return client.yes_token if key == "yes" else client.no_token


def _execute_plan(client: PolymarketClient, strat: Strategy, plan, yes_price, no_price) -> None:
    log.info("── תוכנית %s ── %s", plan.kind, plan.note)

    if plan.kind == "ENTRY":
        order = plan.orders[0]
        res = client.place_limit_order(
            _token_id(client, order.token_key), order.size, order.side,
            expected_price=order.expected_price,
        )
        # מחיר מילוי בפועל לא תמיד זמין מיידית — משתמשים בהערכת הספר
        avg = res.get("est_avg") or order.expected_price
        strat.record_entry(res.get("size", order.size), avg)
        log.info("✅ כניסה בוצעה: %.2f מניות Yes @ ~%.3f", res.get("size", order.size), avg)
        return

    if plan.kind == "HEDGE":
        yes_sold = 0.0
        no_bought = 0.0
        # מוכרים Yes תחילה (הקרן + מימון הגידור), ואז קונים No מהתמורה
        for order in plan.orders:
            tid = _token_id(client, order.token_key)
            res = client.place_limit_order(tid, order.size, order.side, expected_price=order.expected_price)
            if order.token_key == "yes" and order.side != BUY:
                yes_sold = res.get("size", order.size)
            elif order.token_key == "no":
                no_bought = res.get("size", order.size)
        strat.record_hedge(yes_sold, no_bought, yes_price, no_price)
        log.info("✅ גידור בוצע: נמכרו %.2f Yes, נקנו %.2f No.", yes_sold, no_bought)
        return


def run() -> int:
    try:
        cfg = load_config()
    except ConfigError as exc:
        log.error("שגיאת הגדרות:\n%s", exc)
        return 2

    log.setLevel(cfg.log_level)
    mode = "יבש (DRY-RUN)" if cfg.dry_run else "חי (LIVE — פקודות אמיתיות!)"
    log.info("═══════════════════════════════════════════════")
    log.info(" Polymarket Bot — מצב: %s", mode)
    log.info(" %s", cfg)  # __repr__ מסתיר את המפתח הפרטי
    log.info("═══════════════════════════════════════════════")
    if not cfg.dry_run:
        log.warning("⚠️ מצב חי! הבוט ישלח פקודות אמיתיות עם כסף אמיתי.")

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    client = PolymarketClient(cfg)
    try:
        client.connect()
        client.load_market_tokens()
    except PolymarketError as exc:
        log.error("החיבור ל-Polymarket נכשל: %s", exc)
        return 3

    state = State.load(cfg.market_id)
    strat = Strategy(cfg, state)

    log.info("מתחיל ניטור (כל %ds). מצב נוכחי: %s", cfg.poll_interval_sec, state.phase)

    while not _STOP:
        cycle_start = time.time()
        try:
            yes_price = client.get_mid_price(client.yes_token)
            no_price = client.get_mid_price(client.no_token)
            log.info("מחיר: Yes=%.3f | No=%.3f | phase=%s", yes_price, no_price, strat.state.phase)
            _log_paper_pnl(strat, yes_price, no_price)

            plan = strat.decide(yes_price, no_price)
            if plan:
                try:
                    _execute_plan(client, strat, plan, yes_price, no_price)
                except SlippageError as exc:
                    log.warning("פקודה בוטלה עקב slippage: %s (ננסה שוב בסבב הבא)", exc)
                except InsufficientLiquidityError as exc:
                    log.warning("נזילות לא מספיקה: %s (ננסה שוב בסבב הבא)", exc)
                except PolymarketError as exc:
                    log.error("ביצוע התוכנית נכשל: %s", exc)

            if strat.state.phase == "HEDGED":
                log.info("🎯 האסטרטגיה הושלמה (גידור בוצע). הבוט מסיים.")
                break
        except MarketClosedError as exc:
            log.warning("⛔ %s הבוט עוצר — עדכן את MARKET_ID לשוק פעיל והפעל מחדש.", exc)
            break
        except PolymarketError as exc:
            log.error("שגיאת Polymarket בסבב: %s", exc)
        except Exception as exc:  # noqa: BLE001 - הלולאה לעולם לא קורסת
            log.exception("שגיאה לא צפויה בסבב: %s", exc)

        # שינה עם יכולת עצירה מהירה
        elapsed = time.time() - cycle_start
        remaining = max(0.0, cfg.poll_interval_sec - elapsed)
        slept = 0.0
        while slept < remaining and not _STOP:
            time.sleep(min(0.5, remaining - slept))
            slept += 0.5

    log.info("הבוט נעצר. מצב אחרון נשמר ב-state.json.")
    return 0


if __name__ == "__main__":
    sys.exit(run())
