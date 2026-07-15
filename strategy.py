"""האסטרטגיה: כניסה בזול → Cash Out חלקי (החזרת קרן) → גידור ל-No.

מכונת מצבים עמידה ל-restart (נשמרת ל-state.json):
    WAITING_ENTRY → ENTERED → HEDGED (סופי)

מתמטיקת הגידור (כשה-Yes עולה מעל HEDGE_THRESHOLD):
  1. מוכרים מספיק Yes כדי להחזיר 100% מהקרן:
        shares_to_recover = principal / yes_price
  2. היתרה = "מניות חינמיות" (רווח טהור):
        free_shares = shares_held - shares_to_recover
  3. ממירים HEDGE_RATIO מהמניות החינמיות ל-No (מוכרים אותן ב-Yes וקונים No):
        yes_to_sell_for_hedge = hedge_ratio * free_shares
        no_shares = (yes_to_sell_for_hedge * yes_price) / no_price
  → אם Yes מנצח: הרווח מ-remaining_free_yes. אם Yes מתרסק ל-0: ה-No משלם.
     כך מובטח רווח נאה בשני הכיוונים, מעבר לקרן שכבר חזרה.

⚠️ פרשנות: "40% מהיתרה" מיושמת כמכירת 40% מהמניות החינמיות ומימון קניית No —
   כך הקרן נשמרת והגידור ממומן מעצמו. ראה README אם רצית פרשנות אחרת.
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field

from polymarket_client import BUY, SELL
from logger import get_logger

log = get_logger(__name__)

WAITING_ENTRY = "WAITING_ENTRY"
ENTERED = "ENTERED"
HEDGED = "HEDGED"

STATE_FILE = os.getenv("STATE_FILE", os.path.join(os.path.dirname(__file__), "state.json"))


@dataclass
class Order:
    token_key: str          # 'yes' | 'no'
    side: str               # BUY | SELL
    size: float             # מספר מניות
    expected_price: float   # מחיר צפוי (ממנו נמדד slippage)
    reason: str = ""


@dataclass
class Plan:
    kind: str               # 'ENTRY' | 'HEDGE'
    orders: list[Order]
    note: str = ""


@dataclass
class State:
    market_id: str = ""
    phase: str = WAITING_ENTRY
    shares_held: float = 0.0      # מניות Yes שברשותנו
    entry_cost: float = 0.0       # כמה USDC הושקעו בפועל
    entry_price: float = 0.0      # מחיר כניסה ממוצע
    no_shares: float = 0.0        # מניות No שנקנו בגידור
    recovered: float = 0.0        # כמה קרן הוחזרה בפועל
    history: list = field(default_factory=list)

    @classmethod
    def load(cls, market_id: str) -> "State":
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            st = cls(**{k: data.get(k, getattr(cls, k, None)) for k in cls.__annotations__})
            if st.market_id and st.market_id != market_id:
                log.warning(
                    "state.json שייך לשוק אחר (%s) — מתחילים מצב חדש עבור %s.",
                    st.market_id, market_id,
                )
                return cls(market_id=market_id)
            st.market_id = market_id
            log.info("מצב נטען: phase=%s shares=%.2f", st.phase, st.shares_held)
            return st
        except FileNotFoundError:
            return cls(market_id=market_id)
        except Exception as exc:  # noqa: BLE001
            log.warning("קריאת state.json נכשלה (%s) — מתחילים נקי.", exc)
            return cls(market_id=market_id)

    def save(self) -> None:
        """שמירה אטומית (כתיבה לקובץ זמני ואז rename)."""
        data = asdict(self)
        d = os.path.dirname(STATE_FILE) or "."
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".state-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, STATE_FILE)
        except Exception:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise


def compute_hedge_plan(shares_held, principal, yes_price, no_price, hedge_ratio, tick_size):
    """מחשב את פקודות הגידור. מחזיר (orders, breakdown) — טהור, נבדק ביחידה."""
    if yes_price <= 0:
        raise ValueError("yes_price חייב להיות חיובי לגידור.")

    shares_to_recover = min(shares_held, principal / yes_price)
    free_shares = max(0.0, shares_held - shares_to_recover)
    yes_to_sell_for_hedge = hedge_ratio * free_shares
    total_yes_to_sell = min(shares_held, shares_to_recover + yes_to_sell_for_hedge)

    # קניית No ממומנת מהתמורה של 40% מהמניות החינמיות
    cash_for_no = yes_to_sell_for_hedge * yes_price
    no_shares = 0.0
    if no_price > max(tick_size, 1e-6) and cash_for_no > 0:
        no_shares = cash_for_no / no_price

    remaining_free_yes = free_shares - yes_to_sell_for_hedge

    orders: list[Order] = []
    if total_yes_to_sell > 0:
        orders.append(Order("yes", SELL, round(total_yes_to_sell, 2), yes_price,
                            "מכירת Yes: החזרת קרן + מימון גידור"))
    if no_shares > 0:
        orders.append(Order("no", BUY, round(no_shares, 2), no_price,
                            "קניית No כגידור מתוך המניות החינמיות"))

    breakdown = {
        "shares_to_recover": shares_to_recover,
        "free_shares": free_shares,
        "yes_to_sell_for_hedge": yes_to_sell_for_hedge,
        "total_yes_to_sell": total_yes_to_sell,
        "no_shares": no_shares,
        "remaining_free_yes": remaining_free_yes,
        "cash_recovered": shares_to_recover * yes_price,
        # רווח צפוי בכל תרחיש (מעבר לקרן שחזרה):
        "profit_if_yes_wins": remaining_free_yes,          # Yes→1, No→0
        "profit_if_yes_crashes": no_shares,                # Yes→0, No→1
    }
    return orders, breakdown


class Strategy:
    def __init__(self, cfg, state: State):
        self.cfg = cfg
        self.state = state

    def decide(self, yes_price: float, no_price: float) -> Plan | None:
        phase = self.state.phase

        if phase == WAITING_ENTRY:
            if yes_price < self.cfg.entry_threshold:
                size = self.cfg.initial_investment / yes_price
                return Plan(
                    kind="ENTRY",
                    orders=[Order("yes", BUY, round(size, 2), yes_price,
                                  f"כניסה: Yes={yes_price:.3f} מתחת לסף {self.cfg.entry_threshold}")],
                    note=f"קונים Yes ב-{self.cfg.initial_investment:.2f} USDC (~{size:.2f} מניות)",
                )
            return None

        if phase == ENTERED:
            if yes_price > self.cfg.hedge_threshold:
                principal = self.state.entry_cost or self.cfg.initial_investment
                orders, bd = compute_hedge_plan(
                    self.state.shares_held, principal, yes_price, no_price,
                    self.cfg.hedge_ratio, self.cfg.tick_size,
                )
                if not orders:
                    return None
                note = (
                    f"גידור: מוכרים {bd['total_yes_to_sell']:.2f} Yes (מחזירים קרן ~{bd['cash_recovered']:.2f}), "
                    f"קונים {bd['no_shares']:.2f} No. "
                    f"רווח אם Yes מנצח ~{bd['profit_if_yes_wins']:.2f} מניות, "
                    f"אם Yes מתרסק ~{bd['profit_if_yes_crashes']:.2f} מניות."
                )
                return Plan(kind="HEDGE", orders=orders, note=note)
            return None

        return None  # HEDGED — סיימנו

    # ── עדכון מצב אחרי ביצוע ──
    def record_entry(self, filled_shares: float, avg_price: float) -> None:
        self.state.phase = ENTERED
        self.state.shares_held = filled_shares
        self.state.entry_price = avg_price
        self.state.entry_cost = filled_shares * avg_price
        self.state.history.append({"event": "ENTRY", "shares": filled_shares, "price": avg_price})
        self.state.save()

    def record_hedge(self, yes_sold: float, no_bought: float, yes_price: float, no_price: float) -> None:
        self.state.phase = HEDGED
        self.state.shares_held = max(0.0, self.state.shares_held - yes_sold)
        self.state.no_shares = no_bought
        self.state.recovered = yes_sold * yes_price
        self.state.history.append(
            {"event": "HEDGE", "yes_sold": yes_sold, "no_bought": no_bought,
             "yes_price": yes_price, "no_price": no_price}
        )
        self.state.save()
