"""
config/settings.py
==================
Settings for mcx-comm.

  - Secrets (API key, token, webhook URL) -> .env, class Settings
  - Strategy parameters                   -> config/settings.yml, class CrudeOrbSettings

The Kite access token is shared from nifty-strike-engine's .env file, read
at startup via NSE_ENV_PATH. If KITE_ACCESS_TOKEN is set directly in this
project's .env, it takes precedence.
"""

from __future__ import annotations

import os
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

SETTINGS_YML_PATH = os.path.join(os.path.dirname(__file__), "settings.yml")


def _read_credentials_from_nse_env(nse_env_path: str) -> dict[str, str]:
    """
    Read Kite credentials (KITE_API_KEY, KITE_ACCESS_TOKEN)
    directly from nifty-strike-engine's .env file.
    """
    creds: dict[str, str] = {}
    if not nse_env_path or not os.path.exists(nse_env_path):
        return creds
    try:
        with open(nse_env_path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if "=" in line and not line.startswith("#"):
                    k, v = line.split("=", 1)
                    k = k.strip()
                    v = v.strip().strip('"').strip("'")
                    if k in ("KITE_API_KEY", "KITE_ACCESS_TOKEN"):
                        creds[k.lower()] = v
    except Exception:
        pass
    return creds


class Settings(BaseSettings):
    """Secrets from .env."""
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    nse_env_path: str = "D:/Workspace/nifty-strike-engine/.env"
    kite_api_key: str = ""
    kite_access_token: str = ""
    discord_webhook_url: str
    # Not LIVE_ORDER_PLACEMENT: that was the gold engine's name, and an old .env may still say true.
    crude_live_order_placement: bool = False

    @classmethod
    def load(cls) -> "Settings":
        """Kite credentials come from NSE_ENV_PATH unless mcx-comm's own .env sets them."""
        from dotenv import dotenv_values
        local_env = dotenv_values(".env")
        nse_path = local_env.get("NSE_ENV_PATH", "D:/Workspace/nifty-strike-engine/.env")
        merged = {k: v for k, v in _read_credentials_from_nse_env(nse_path).items() if v}
        merged.update({k.lower(): v for k, v in local_env.items() if v})
        return cls(**merged)

    @field_validator("discord_webhook_url")
    @classmethod
    def webhook_must_not_be_placeholder(cls, v: str) -> str:
        if "YOUR_WEBHOOK_ID" in v or not v.strip():
            raise ValueError(
                "DISCORD_WEBHOOK_URL has a placeholder/empty value. Set it in .env"
            )
        return v.strip()

    @model_validator(mode="after")
    def resolve_access_token(self) -> "Settings":
        """Warn loudly if no API key or access token was resolved."""
        import warnings
        if not self.kite_api_key:
            warnings.warn(
                "KITE_API_KEY is not set. Ensure nifty-strike-engine .env exists at "
                f"{self.nse_env_path} or define it in .env",
                stacklevel=2,
            )
        if not self.kite_access_token:
            warnings.warn(
                "KITE_ACCESS_TOKEN is not set. Ensure nifty-strike-engine .env exists at "
                f"{self.nse_env_path} or define it in .env",
                stacklevel=2,
            )
        return self

    def reload_credentials(self) -> str:
        """
        Re-read Kite credentials from NSE_ENV_PATH and local .env.
        Updates self.kite_access_token and returns it.
        """
        nse_creds = _read_credentials_from_nse_env(self.nse_env_path)
        new_token = nse_creds.get("kite_access_token", "")

        # Also check local .env
        local_env = _read_credentials_from_nse_env(".env")
        if local_env.get("kite_access_token"):
            new_token = local_env["kite_access_token"]

        if new_token:
            self.kite_access_token = new_token
        return self.kite_access_token


def get_settings() -> Settings:
    return Settings.load()


class CrudeOrbSettings(BaseModel):
    """`crude_orb` section of settings.yml. Needs no secrets, so backtests run without .env."""
    model_config = {"extra": "forbid"}

    instrument: str
    range_start: str
    range_end: str
    max_entries_per_day: int = Field(ge=1, le=2)   # the rules define one entry and one reversal
    lots: int
    risk_pct: float = Field(gt=0, le=5)
    atr_period: int = Field(ge=2)
    futures_margin_pct: float = Field(gt=0)
    option_max_premium_pct: float = Field(gt=0, le=100)
    barrels_per_lot: int
    tick_size: float
    risk_reward: float
    profit_exit: Literal["target", "supertrend", "r_trail", "breakeven"]
    trail_start_r: float = Field(ge=0)
    trail_distance_r: float = Field(gt=0)
    breakeven_points: float = Field(ge=0)
    supertrend_minutes: int = Field(ge=1, le=60)
    supertrend_period: int = Field(ge=1)
    supertrend_multiplier: float = Field(gt=0)
    slippage_ticks: float
    square_off_minutes_before_close: int
    entry_cutoff_minutes_before_square_off: int
    rollover_days: int
    initial_capital: float
    min_traded_range_minutes: int
    allow_far_month: bool
    data_dir: str
    report_dir: str
    record_dir: str
    live_dir: str
    live_price_protection_pct: float = Field(gt=0, le=5)
    live_max_signal_age_seconds: int = Field(ge=1)
    daily_report_dir: str


def get_crude_orb_settings(yaml_path: str = SETTINGS_YML_PATH) -> CrudeOrbSettings:
    with open(yaml_path, "r", encoding="utf-8") as f:
        return CrudeOrbSettings(**yaml.safe_load(f)["crude_orb"])
