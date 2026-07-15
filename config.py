"""טעינה ואימות של ההגדרות מ-.env / משתני סביבה + שורת הפקודה.

עיקרון אבטחה מרכזי: המפתח הפרטי נטען לזיכרון בלבד, לעולם לא נכתב ללוג,
ולעולם לא מוחזר מ-__repr__/__str__.
"""
from __future__ import annotations

import argparse
import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()  # טוען את .env אם קיים

TRUE_SET = {"1", "true", "yes", "on", "y"}


def _get(name: str, default: str | None = None) -> str | None:
    val = os.getenv(name)
    if val is None or val.strip() == "":
        return default
    return val.strip()


def _get_float(name: str, default: float) -> float:
    raw = _get(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} חייב להיות מספר (התקבל: {raw!r})") from exc


def _get_int(name: str, default: int) -> int:
    raw = _get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} חייב להיות מספר שלם (התקבל: {raw!r})") from exc


def _get_bool(name: str, default: bool) -> bool:
    raw = _get(name)
    if raw is None:
        return default
    return raw.lower() in TRUE_SET


class ConfigError(Exception):
    """הגדרה חסרה או לא תקינה."""


@dataclass
class Config:
    # סודות (לא מודפסים לעולם)
    private_key: str = field(repr=False)
    funder_address: str
    signature_type: int

    # רשת / API
    clob_host: str
    chain_id: int

    # אסטרטגיה
    market_id: str
    initial_investment: float
    entry_threshold: float
    hedge_threshold: float
    hedge_ratio: float

    # ביצוע ובטיחות
    max_slippage: float
    tick_size: float
    poll_interval_sec: int
    dry_run: bool
    log_level: str

    def __repr__(self) -> str:  # noqa: D401 - הגנה מפני הדלפת סוד
        return (
            "Config(market_id=%r, initial_investment=%s, entry=%s, hedge=%s, "
            "hedge_ratio=%s, dry_run=%s, signature_type=%s, private_key=<hidden>)"
            % (
                self.market_id,
                self.initial_investment,
                self.entry_threshold,
                self.hedge_threshold,
                self.hedge_ratio,
                self.dry_run,
                self.signature_type,
            )
        )

    def validate(self) -> None:
        errors: list[str] = []

        if not self.private_key:
            errors.append("POLYMARKET_PRIVATE_KEY חסר.")
        elif not self.private_key.startswith("0x") or len(self.private_key) < 40:
            errors.append("POLYMARKET_PRIVATE_KEY לא נראה תקין (מצופה מפתח הקסדצימלי שמתחיל ב-0x).")

        if not self.funder_address:
            errors.append("POLYMARKET_FUNDER_ADDRESS חסר.")

        if self.signature_type not in (0, 1, 2):
            errors.append("POLYMARKET_SIGNATURE_TYPE חייב להיות 0, 1 או 2.")

        if not self.market_id:
            errors.append("MARKET_ID חסר (condition_id של השוק).")

        if self.initial_investment <= 0:
            errors.append("INITIAL_INVESTMENT חייב להיות גדול מ-0.")

        for label, val in (
            ("ENTRY_THRESHOLD", self.entry_threshold),
            ("HEDGE_THRESHOLD", self.hedge_threshold),
            ("HEDGE_RATIO", self.hedge_ratio),
            ("MAX_SLIPPAGE", self.max_slippage),
        ):
            if not 0 < val < 1:
                errors.append(f"{label} חייב להיות בין 0 ל-1 (התקבל: {val}).")

        if self.entry_threshold >= self.hedge_threshold:
            errors.append("ENTRY_THRESHOLD חייב להיות קטן מ-HEDGE_THRESHOLD.")

        if self.tick_size <= 0 or self.tick_size >= 1:
            errors.append("TICK_SIZE חייב להיות בין 0 ל-1 (בד\"כ 0.01).")

        if self.poll_interval_sec < 1:
            errors.append("POLL_INTERVAL_SEC חייב להיות לפחות 1.")

        if errors:
            raise ConfigError("בעיות בהגדרות:\n- " + "\n- ".join(errors))


def load_config(argv: list[str] | None = None) -> Config:
    """טוען הגדרות מ-env, מאפשר override דרך שורת הפקודה, ומאמת."""
    parser = argparse.ArgumentParser(description="Polymarket cash-out + hedge bot")
    parser.add_argument("--market-id", help="condition_id של השוק")
    parser.add_argument("--investment", type=float, help="סכום השקעה התחלתי (USDC)")
    parser.add_argument("--entry", type=float, help="סף כניסה (0-1)")
    parser.add_argument("--hedge", type=float, help="סף גידור (0-1)")
    parser.add_argument("--hedge-ratio", type=float, help="יחס גידור ל-No (0-1)")
    parser.add_argument("--dry-run", dest="dry_run", action="store_true", help="הרצה יבשה (בלי פקודות אמיתיות)")
    parser.add_argument("--live", dest="live", action="store_true", help="הרצה חיה (שולח פקודות אמיתיות!)")
    args = parser.parse_args(argv)

    dry_run = _get_bool("DRY_RUN", True)
    if args.dry_run:
        dry_run = True
    if args.live:
        dry_run = False

    cfg = Config(
        private_key=_get("POLYMARKET_PRIVATE_KEY", "") or "",
        funder_address=_get("POLYMARKET_FUNDER_ADDRESS", "") or "",
        signature_type=_get_int("POLYMARKET_SIGNATURE_TYPE", 0),
        clob_host=_get("CLOB_HOST", "https://clob.polymarket.com"),
        chain_id=_get_int("CHAIN_ID", 137),
        market_id=(args.market_id or _get("MARKET_ID", "") or ""),
        initial_investment=(args.investment if args.investment is not None else _get_float("INITIAL_INVESTMENT", 100.0)),
        entry_threshold=(args.entry if args.entry is not None else _get_float("ENTRY_THRESHOLD", 0.25)),
        hedge_threshold=(args.hedge if args.hedge is not None else _get_float("HEDGE_THRESHOLD", 0.75)),
        hedge_ratio=(args.hedge_ratio if args.hedge_ratio is not None else _get_float("HEDGE_RATIO", 0.40)),
        max_slippage=_get_float("MAX_SLIPPAGE", 0.02),
        tick_size=_get_float("TICK_SIZE", 0.01),
        poll_interval_sec=_get_int("POLL_INTERVAL_SEC", 15),
        dry_run=dry_run,
        log_level=(_get("LOG_LEVEL", "INFO") or "INFO").upper(),
    )
    cfg.validate()
    return cfg
