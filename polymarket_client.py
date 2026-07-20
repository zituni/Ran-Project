"""עטיפה ל-Polymarket CLOB API עם ניהול שגיאות, retry, והערכת slippage.

⚠️ נכתב מול ה-API המתועד של py-clob-client. חתימות מדויקות עשויות להשתנות
בין גרסאות — לכן הקוד מגן על עצמו (getattr, טיפול גם ב-dict וגם באובייקט),
ומומלץ להריץ קודם ב-DRY_RUN ואז בסכומים קטנים לפני מסחר מלא.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from logger import get_logger

log = get_logger(__name__)

# ── ייבוא py-clob-client (נדחה כדי ש-DRY_RUN יעבוד גם בלי התקנה מלאה) ──
try:
    from py_clob_client.client import ClobClient
    from py_clob_client.clob_types import OrderArgs, OrderType
    from py_clob_client.order_builder.constants import BUY, SELL

    _CLOB_AVAILABLE = True
except Exception as exc:  # pragma: no cover - סביבת פיתוח בלי החבילה
    _CLOB_AVAILABLE = False
    _IMPORT_ERROR = exc
    BUY, SELL = "BUY", "SELL"


class PolymarketError(Exception):
    """שגיאה בתקשורת/פעולה מול Polymarket."""


class SlippageError(PolymarketError):
    """המחיר בפועל חרג מהסטייה המותרת — הפקודה בוטלה."""


class InsufficientLiquidityError(PolymarketError):
    """אין מספיק נזילות בספר להשלמת הפקודה."""


class MarketClosedError(PolymarketError):
    """השוק נסגר/נפתר — אין ספר פקודות (404). לא שגיאה חולפת, אין טעם ב-retry."""


@dataclass
class FillEstimate:
    avg_price: float
    fillable_size: float
    enough_liquidity: bool
    best_price: float


def _to_float(x, default: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _retry(fn, *, tries: int = 4, base_delay: float = 1.0, what: str = "פעולה"):
    """מריץ fn עם retry ו-backoff מעריכי על שגיאות תקשורת חולפות."""
    last: Exception | None = None
    for attempt in range(1, tries + 1):
        try:
            return fn()
        except (SlippageError, InsufficientLiquidityError, MarketClosedError):
            raise  # שגיאות לוגיות — לא ל-retry
        except Exception as exc:  # noqa: BLE001 - כולל שגיאות רשת של הספרייה
            msg = str(exc)
            # 404 / "אין ספר פקודות" = השוק נסגר/נפתר — שגיאה קבועה, אין טעם לנסות שוב
            if "No orderbook exists" in msg or "status_code=404" in msg or "404" in msg:
                raise MarketClosedError(
                    "השוק נסגר או נפתר — אין ספר פקודות זמין (404). הצבע על שוק פעיל חדש."
                ) from exc
            last = exc
            if attempt == tries:
                break
            delay = base_delay * (2 ** (attempt - 1))
            log.warning("%s נכשלה (ניסיון %d/%d): %s — retry בעוד %.0fs", what, attempt, tries, exc, delay)
            time.sleep(delay)
    raise PolymarketError(f"{what} נכשלה אחרי {tries} ניסיונות: {last}")


class PolymarketClient:
    def __init__(self, cfg):
        self.cfg = cfg
        self._client = None
        self._tokens: dict[str, str] | None = None

    # ── חיבור ──
    def connect(self) -> None:
        if not _CLOB_AVAILABLE:
            raise PolymarketError(
                "py-clob-client לא מותקן. הרץ: pip install -r requirements.txt "
                f"(שגיאת ייבוא: {_IMPORT_ERROR})"
            )
        kwargs = dict(
            host=self.cfg.clob_host,
            key=self.cfg.private_key,
            chain_id=self.cfg.chain_id,
            signature_type=self.cfg.signature_type,
        )
        if self.cfg.funder_address:
            kwargs["funder"] = self.cfg.funder_address

        def _init():
            client = ClobClient(**kwargs)
            creds = client.create_or_derive_api_creds()
            client.set_api_creds(creds)
            return client

        self._client = _retry(_init, what="התחברות ל-Polymarket")
        log.info("מחובר ל-Polymarket CLOB (%s, chain=%s, sig_type=%s)", self.cfg.clob_host, self.cfg.chain_id, self.cfg.signature_type)

    # ── טוקנים של השוק (Yes/No) ──
    def load_market_tokens(self) -> dict[str, str]:
        def _fetch():
            return self._client.get_market(self.cfg.market_id)

        market = _retry(_fetch, what="שליפת נתוני שוק")
        tokens = market.get("tokens") if isinstance(market, dict) else getattr(market, "tokens", None)
        if not tokens:
            raise PolymarketError(f"לא נמצאו טוקנים לשוק {self.cfg.market_id}.")

        mapping: dict[str, str] = {}
        for tok in tokens:
            outcome = (tok.get("outcome") if isinstance(tok, dict) else getattr(tok, "outcome", "")) or ""
            token_id = tok.get("token_id") if isinstance(tok, dict) else getattr(tok, "token_id", "")
            key = outcome.strip().lower()
            if key in ("yes", "no") and token_id:
                mapping[key] = str(token_id)

        if "yes" not in mapping or "no" not in mapping:
            raise PolymarketError(f"שוק {self.cfg.market_id} אינו בינארי Yes/No (נמצא: {list(mapping)}).")
        self._tokens = mapping
        log.info("טוקנים נטענו — Yes=%s… No=%s…", mapping['yes'][:10], mapping['no'][:10])
        return mapping

    @property
    def yes_token(self) -> str:
        if not self._tokens:
            self.load_market_tokens()
        return self._tokens["yes"]

    @property
    def no_token(self) -> str:
        if not self._tokens:
            self.load_market_tokens()
        return self._tokens["no"]

    # ── ספר פקודות ומחירים ──
    def get_order_book(self, token_id: str):
        return _retry(lambda: self._client.get_order_book(token_id), what="שליפת ספר פקודות")

    @staticmethod
    def _levels(book, side: str):
        """מחזיר רשימת (price, size) ממוינת: asks עולה, bids יורד."""
        raw = getattr(book, side, None)
        if raw is None and isinstance(book, dict):
            raw = book.get(side)
        levels = []
        for lvl in raw or []:
            price = lvl.get("price") if isinstance(lvl, dict) else getattr(lvl, "price", None)
            size = lvl.get("size") if isinstance(lvl, dict) else getattr(lvl, "size", None)
            p, s = _to_float(price), _to_float(size)
            if p > 0 and s > 0:
                levels.append((p, s))
        levels.sort(key=lambda x: x[0], reverse=(side == "bids"))
        return levels

    def get_mid_price(self, token_id: str) -> float:
        """מחיר אמצע בין best bid ל-best ask (הערכת שווי הוגן)."""
        book = self.get_order_book(token_id)
        asks = self._levels(book, "asks")
        bids = self._levels(book, "bids")
        best_ask = asks[0][0] if asks else None
        best_bid = bids[0][0] if bids else None
        if best_ask is not None and best_bid is not None:
            return (best_ask + best_bid) / 2
        if best_ask is not None:
            return best_ask
        if best_bid is not None:
            return best_bid
        raise PolymarketError(f"ספר הפקודות ריק לטוקן {token_id[:10]}…")

    def estimate_fill(self, token_id: str, size: float, side: str) -> FillEstimate:
        """מהלך על הספר ומעריך מחיר מילוי ממוצע ל-size מניות.

        side=BUY → מהלך על asks; side=SELL → מהלך על bids.
        """
        book = self.get_order_book(token_id)
        levels = self._levels(book, "asks" if side == BUY else "bids")
        if not levels:
            return FillEstimate(0.0, 0.0, False, 0.0)
        best = levels[0][0]
        remaining = size
        cost = 0.0
        filled = 0.0
        for price, avail in levels:
            take = min(remaining, avail)
            cost += take * price
            filled += take
            remaining -= take
            if remaining <= 1e-9:
                break
        avg = cost / filled if filled > 0 else 0.0
        return FillEstimate(avg_price=avg, fillable_size=filled, enough_liquidity=(remaining <= 1e-9), best_price=best)

    # ── עיגול מחיר ל-tick ──
    def round_to_tick(self, price: float, *, direction: str) -> float:
        tick = self.cfg.tick_size
        n = price / tick
        # BUY מעגלים כלפי מעלה (מוכנים לשלם קצת יותר כדי להתמלא), SELL כלפי מטה
        import math

        rounded = math.ceil(n) * tick if direction == BUY else math.floor(n) * tick
        rounded = max(tick, min(1 - tick, rounded))
        return round(rounded, 6)

    # ── פקודת LIMIT עם הגנת slippage ──
    def place_limit_order(self, token_id: str, size: float, side: str, *, expected_price: float) -> dict:
        """מציב פקודת limit. מבטל אם ה-slippage הצפוי חורג מהמותר.

        expected_price — המחיר שממנו נגזרת האסטרטגיה; ממנו נמדדת החריגה.
        """
        est = self.estimate_fill(token_id, size, side)
        if not est.enough_liquidity:
            raise InsufficientLiquidityError(
                f"נזילות חלקית בלבד: ניתן למלא {est.fillable_size:.2f} מתוך {size:.2f} מניות."
            )

        # חריגת slippage מול המחיר הצפוי
        max_slip = self.cfg.max_slippage
        if side == BUY:
            slip = (est.avg_price - expected_price) / expected_price if expected_price > 0 else 0
        else:  # SELL — חריגה = מחיר נמוך מהצפוי
            slip = (expected_price - est.avg_price) / expected_price if expected_price > 0 else 0
        if slip > max_slip:
            raise SlippageError(
                f"slippage צפוי {slip * 100:.2f}% > המותר {max_slip * 100:.2f}% "
                f"(צפוי {expected_price:.3f}, ספר {est.avg_price:.3f}) — הפקודה בוטלה."
            )

        # מחיר ה-limit: המחיר הגרוע-ביותר-המקובל = expected × (1 ± slippage), מעוגל ל-tick
        if side == BUY:
            limit_price = self.round_to_tick(expected_price * (1 + max_slip), direction=BUY)
        else:
            limit_price = self.round_to_tick(expected_price * (1 - max_slip), direction=SELL)

        base = {"limit_price": limit_price, "est_avg": est.avg_price, "size": round(size, 2)}

        if getattr(self.cfg, "dry_run", True):
            log.info(
                "[DRY-RUN] היה נשלח %s | %.2f מניות @ limit %.3f (ממוצע ספר צפוי %.3f) — לא נשלחה פקודה אמיתית.",
                side, size, limit_price, est.avg_price,
            )
            return {"result": None, "dry_run": True, **base}

        def _post():
            args = OrderArgs(price=limit_price, size=round(size, 2), side=side, token_id=token_id)
            return self._client.create_and_post_order(args, OrderType.GTC)

        log.info(
            "שולח %s | %.2f מניות @ limit %.3f (ממוצע ספר צפוי %.3f) | token=%s…",
            side, size, limit_price, est.avg_price, token_id[:10],
        )
        result = _retry(_post, what="שליחת פקודה")
        return {"result": result, "dry_run": False, **base}
