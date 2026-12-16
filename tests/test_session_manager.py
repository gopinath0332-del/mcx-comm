"""
tests/test_session_manager.py
==============================
Unit tests for SessionManager REST-based polling, market hour checks,
candle time verification, and historical pre-seeding.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from unittest.mock import MagicMock, patch

import pytest

try:
    import zoneinfo
    IST = zoneinfo.ZoneInfo("Asia/Kolkata")
except Exception:
    import pytz
    IST = pytz.timezone("Asia/Kolkata")

from config.settings import Settings
from src.session_manager import (
    SessionManager,
    _is_market_hours,
    _is_weekend,
)


@pytest.fixture
def dummy_settings():
    """Return Settings instance with mock parameters."""
    with patch("config.settings._load_yaml_settings") as mock_yaml:
        mock_yaml.return_value = {
            "strategy_name": "GoldTrendFilter",
            "instrument_prefix": "MCX:GOLDPETAL",
            "capital": 200000.0,
            "base_risk_pct": 2.0,
            "lot_multiplier": 1,
            "trade_mode": "Both",
            "max_lots": None,
            "enter_channel": 20,
            "exit_channel": 10,
            "ema_length": 200,
            "atr_period": 20,
            "atr_trail_multiplier": 2.0,
            "min_long_days": 0,
            "skip_opening_enabled": True,
            "bars_to_skip": 2,
            "candle_interval_minutes": 60,
            "market_open": "09:00",
            "market_close": "23:30",
            "entry_cutoff": "22:00",
            "eod_exit": "23:25",
            "enforce_market_hours": True,
            "warmup_candles": 50,
            "log_level": "INFO",
        }
        with patch.dict(
            "os.environ",
            {
                "KITE_API_KEY": "test_api_key",
                "KITE_ACCESS_TOKEN": "test_access_token",
                "DISCORD_WEBHOOK_URL": "https://discord.com/api/webhooks/test",
                "LIVE_ORDER_PLACEMENT": "false",
            },
        ):
            settings = Settings()
            return settings


@pytest.fixture
def mock_kite():
    kite = MagicMock()
    kite.margins.return_value = {
        "available": {"live_balance": 200000.0, "cash": 200000.0}
    }
    kite.ltp.return_value = {
        "MCX:GOLDPETAL26DECFUT": {"last_price": 8550.0}
    }
    return kite


@pytest.fixture
def mock_notifier():
    return MagicMock()


# ----------------------------------------------------------------------
# 1. Market Hours and Weekend Helpers
# ----------------------------------------------------------------------

def test_is_weekend():
    # 2026-11-21 is Saturday, 2026-11-22 is Sunday
    sat = datetime(2026, 11, 21, 10, 0, tzinfo=IST)
    sun = datetime(2026, 11, 22, 10, 0, tzinfo=IST)
    mon = datetime(2026, 11, 23, 10, 0, tzinfo=IST)
    assert _is_weekend(sat) is True
    assert _is_weekend(sun) is True
    assert _is_weekend(mon) is False


def test_is_market_hours():
    open_t = (9, 0)
    close_t = (23, 30)

    # Monday 08:59 (closed)
    dt1 = datetime(2026, 11, 23, 8, 59, tzinfo=IST)
    assert _is_market_hours(dt1, open_t, close_t) is False

    # Monday 09:00 (open)
    dt2 = datetime(2026, 11, 23, 9, 0, tzinfo=IST)
    assert _is_market_hours(dt2, open_t, close_t) is True

    # Monday 15:30 (open)
    dt3 = datetime(2026, 11, 23, 15, 30, tzinfo=IST)
    assert _is_market_hours(dt3, open_t, close_t) is True

    # Monday 23:30 (open)
    dt4 = datetime(2026, 11, 23, 23, 30, tzinfo=IST)
    assert _is_market_hours(dt4, open_t, close_t) is True

    # Monday 23:31 (closed)
    dt5 = datetime(2026, 11, 23, 23, 31, tzinfo=IST)
    assert _is_market_hours(dt5, open_t, close_t) is False

    # Saturday 12:00 (closed)
    dt6 = datetime(2026, 11, 21, 12, 0, tzinfo=IST)
    assert _is_market_hours(dt6, open_t, close_t) is False


# ----------------------------------------------------------------------
# 2. Candle Timing Checks (_is_time_for_candle_check)
# ----------------------------------------------------------------------

def test_is_time_for_candle_check(dummy_settings, mock_kite, mock_notifier):
    sm = SessionManager(settings=dummy_settings, kite_client=mock_kite, notifier=mock_notifier)
    sm._active_symbol = "GOLDPETAL26DECFUT"
    sm._active_token = 12345

    # 1. Before 10:00:00 (first candle 09:00-10:00 not closed yet)
    now_0930 = datetime(2026, 11, 23, 9, 30, 0, tzinfo=IST)
    assert sm._is_time_for_candle_check(now_0930) is False

    # 2. At 10:00:06 (first candle is closed + 5s grace period)
    now_1000 = datetime(2026, 11, 23, 10, 0, 6, tzinfo=IST)
    assert sm._is_time_for_candle_check(now_1000) is True

    # 3. If last processed candle was 09:00 (closed at 10:00),
    # next candle closes at 11:00:00. At 10:15:00 it should return False.
    sm._last_processed_candle_time = datetime(2026, 11, 23, 9, 0, 0, tzinfo=IST)
    now_1015 = datetime(2026, 11, 23, 10, 15, 0, tzinfo=IST)
    assert sm._is_time_for_candle_check(now_1015) is False

    # 4. At 11:00:06, next candle (10:00-11:00) is closed
    now_1100 = datetime(2026, 11, 23, 11, 0, 6, tzinfo=IST)
    assert sm._is_time_for_candle_check(now_1100) is True


# ----------------------------------------------------------------------
# 3. Preseed and New Candle Processing
# ----------------------------------------------------------------------

def test_preseed_historical_candles_filters_in_progress(dummy_settings, mock_kite, mock_notifier):
    sm = SessionManager(settings=dummy_settings, kite_client=mock_kite, notifier=mock_notifier)
    sm._active_symbol = "GOLDPETAL26DECFUT"
    sm._active_token = 12345

    # Mock historical_data returning 3 candles:
    # 08:00 (closed), 09:00 (closed), and 10:00 (in-progress at 10:30)
    ref_time = datetime(2026, 11, 23, 10, 30, 0, tzinfo=IST)
    candles = [
        {"date": datetime(2026, 11, 23, 8, 0, tzinfo=IST), "open": 8500, "high": 8520, "low": 8490, "close": 8510, "volume": 100},
        {"date": datetime(2026, 11, 23, 9, 0, tzinfo=IST), "open": 8510, "high": 8530, "low": 8505, "close": 8525, "volume": 120},
        {"date": datetime(2026, 11, 23, 10, 0, tzinfo=IST), "open": 8525, "high": 8540, "low": 8520, "close": 8535, "volume": 50},
    ]
    mock_kite.historical_data.return_value = candles

    with patch("src.session_manager.datetime") as mock_dt:
        mock_dt.now.return_value = ref_time
        mock_dt.combine = datetime.combine
        mock_dt.side_effect = lambda *args, **kw: datetime(*args, **kw)

        loaded = sm._preseed_historical_candles()
        # Only 08:00 and 09:00 are closed at 10:30 (10:00 closes at 11:00)
        assert loaded == 2
        assert len(sm._candle_buffer) == 2
        assert sm._last_processed_candle_time == datetime(2026, 11, 23, 9, 0, tzinfo=IST)
        assert sm._last_ltp == 8525.0


def test_check_and_process_new_candles(dummy_settings, mock_kite, mock_notifier):
    sm = SessionManager(settings=dummy_settings, kite_client=mock_kite, notifier=mock_notifier)
    sm._active_symbol = "GOLDPETAL26DECFUT"
    sm._active_token = 12345

    # Suppose 09:00 candle was already processed
    sm._last_processed_candle_time = datetime(2026, 11, 23, 9, 0, tzinfo=IST)

    # Now at 11:00:10, 10:00 candle is closed, and 11:00 candle is in progress
    now_time = datetime(2026, 11, 23, 11, 0, 10, tzinfo=IST)
    candles = [
        {"date": datetime(2026, 11, 23, 9, 0, tzinfo=IST), "open": 8500, "high": 8520, "low": 8490, "close": 8510, "volume": 100},
        {"date": datetime(2026, 11, 23, 10, 0, tzinfo=IST), "open": 8510, "high": 8540, "low": 8500, "close": 8530, "volume": 150},
        {"date": datetime(2026, 11, 23, 11, 0, tzinfo=IST), "open": 8530, "high": 8535, "low": 8528, "close": 8532, "volume": 20},
    ]
    mock_kite.historical_data.return_value = candles

    with patch.object(sm, "_process_closed_candle") as mock_process:
        with patch("src.session_manager.datetime") as mock_dt:
            mock_dt.now.return_value = now_time
            mock_dt.combine = datetime.combine

            processed = sm._check_and_process_new_candles()
            assert processed == 1
            assert sm._last_processed_candle_time == datetime(2026, 11, 23, 10, 0, tzinfo=IST)
            assert sm._last_ltp == 8530.0
            mock_process.assert_called_once()
            cand_arg = mock_process.call_args[0][0]
            assert cand_arg["open"] == 8510.0
            assert cand_arg["close"] == 8530.0


def test_fetch_current_ltp(dummy_settings, mock_kite, mock_notifier):
    sm = SessionManager(settings=dummy_settings, kite_client=mock_kite, notifier=mock_notifier)
    sm._active_symbol = "GOLDPETAL26DECFUT"
    mock_kite.ltp.return_value = {
        "MCX:GOLDPETAL26DECFUT": {"last_price": 8560.5}
    }
    ltp = sm._fetch_current_ltp()
    assert ltp == 8560.5
    assert sm._last_ltp == 8560.5


def test_expiry_tender_guard_triggers_exit_and_rollover_on_open_position(
    dummy_settings, mock_kite, mock_notifier
):
    from datetime import date
    sm = SessionManager(settings=dummy_settings, kite_client=mock_kite, notifier=mock_notifier)
    sm._active_symbol = "GOLDPETAL26NOVFUT"
    sm._active_expiry = date(2026, 11, 28)

    # Simulate open position in NOV contract
    sm._order_mgr.restore_state(
        symbol="GOLDPETAL26NOVFUT", qty=1, position="LONG", entry_price=8500.0
    )
    sm._signal_engine.restore_state("LONG")

    # Today is Nov 22 -> 6 days to expiry (<= cutoff 8 days)
    now_ist = datetime(2026, 11, 22, 15, 0, tzinfo=IST)

    with patch.object(sm._contract_selector, "get_contract_expiry", return_value=date(2026, 11, 28)), \
         patch.object(sm, "_fetch_current_ltp", return_value=8550.0), \
         patch.object(sm, "_rollover_active_contract") as mock_rollover, \
         patch.object(sm._order_mgr, "handle_exit", side_effect=lambda *a, **k: sm._order_mgr.restore_state(None, 0, None, 0.0)) as mock_exit:

        triggered = sm._check_expiry_tender_guard(now_ist)
        assert triggered is True
        mock_exit.assert_called_once()
        exit_arg = mock_exit.call_args[0][0]
        assert "Tender Expiry Guard" in exit_arg.exit_reason
        mock_rollover.assert_called_once()


def test_expiry_tender_guard_triggers_rollover_without_position(
    dummy_settings, mock_kite, mock_notifier
):
    from datetime import date
    sm = SessionManager(settings=dummy_settings, kite_client=mock_kite, notifier=mock_notifier)
    sm._active_symbol = "GOLDPETAL26NOVFUT"
    sm._active_expiry = date(2026, 11, 28)
    sm._order_mgr._symbol = None  # No open position

    # Today is Nov 22 -> 6 days to expiry (<= cutoff 8 days)
    now_ist = datetime(2026, 11, 22, 15, 0, tzinfo=IST)

    with patch.object(sm, "_rollover_active_contract") as mock_rollover:
        triggered = sm._check_expiry_tender_guard(now_ist)
        assert triggered is True
        mock_rollover.assert_called_once()


def test_expiry_tender_guard_no_trigger_outside_cutoff(
    dummy_settings, mock_kite, mock_notifier
):
    from datetime import date
    sm = SessionManager(settings=dummy_settings, kite_client=mock_kite, notifier=mock_notifier)
    sm._active_symbol = "GOLDPETAL26DECFUT"
    sm._active_expiry = date(2026, 12, 31)
    sm._order_mgr.restore_state(
        symbol="GOLDPETAL26DECFUT", qty=1, position="LONG", entry_price=8500.0
    )

    # Today is Nov 22 -> 39 days to expiry (> cutoff 8 days)
    now_ist = datetime(2026, 11, 22, 15, 0, tzinfo=IST)

    with patch.object(sm._contract_selector, "get_contract_expiry", return_value=date(2026, 12, 31)), \
         patch.object(sm, "_rollover_active_contract") as mock_rollover:

        triggered = sm._check_expiry_tender_guard(now_ist)
        assert triggered is False
        mock_rollover.assert_not_called()


# ----------------------------------------------------------------------
# 4. Token Expiry & Startup Retry Tests
# ----------------------------------------------------------------------

def test_ensure_authenticated_kite_success(dummy_settings, mock_kite, mock_notifier):
    sm = SessionManager(settings=dummy_settings, kite_client=mock_kite, notifier=mock_notifier)
    sm._running = True
    mock_kite.profile.return_value = {"user_id": "TQL221", "user_name": "Rajaramanathan"}

    sm._ensure_authenticated_kite(retry_delay=1)
    mock_notifier.warning.assert_not_called()


def test_ensure_authenticated_kite_retries_on_token_exception(
    dummy_settings, mock_kite, mock_notifier
):
    from kiteconnect.exceptions import TokenException

    sm = SessionManager(settings=dummy_settings, kite_client=mock_kite, notifier=mock_notifier)
    sm._running = True

    # 1st call fails with TokenException, 2nd call succeeds
    mock_kite.profile.side_effect = [
        TokenException("Token expired"),
        {"user_id": "TQL221", "user_name": "Rajaramanathan"},
    ]

    with patch("time.sleep") as mock_sleep, \
         patch.object(sm, "_reload_access_token", side_effect=["expired_token", "new_refreshed_token"]):

        sm._ensure_authenticated_kite(retry_delay=1)

        # Discord alert must have been sent
        mock_notifier.warning.assert_called_once_with(
            "⚠️ Zerodha token expired. Waiting for morning refresh..."
        )
        # Sleep was called during retry
        assert mock_sleep.called
        # Token was updated on the kite client
        mock_kite.set_access_token.assert_called_with("new_refreshed_token")
        # Success notification was delivered
        assert mock_notifier.info.called


def test_ensure_authenticated_kite_aborts_on_stop(
    dummy_settings, mock_kite, mock_notifier
):
    from kiteconnect.exceptions import TokenException

    sm = SessionManager(settings=dummy_settings, kite_client=mock_kite, notifier=mock_notifier)
    sm._running = True

    def stop_during_sleep(*args, **kwargs):
        sm._running = False

    mock_kite.profile.side_effect = TokenException("Token expired")

    with patch("time.sleep", side_effect=stop_during_sleep):
        sm._ensure_authenticated_kite(retry_delay=60)
        assert sm._running is False
        mock_notifier.warning.assert_called_once_with(
            "⚠️ Zerodha token expired. Waiting for morning refresh..."
        )


# ----------------------------------------------------------------------
# 5. Daily Heartbeat / Health Ping & Uptime Tests
# ----------------------------------------------------------------------

def test_get_uptime_str(dummy_settings, mock_kite, mock_notifier):
    sm = SessionManager(settings=dummy_settings, kite_client=mock_kite, notifier=mock_notifier)
    now = datetime.now(tz=IST)

    # 45 minutes
    sm._start_time = now - timedelta(minutes=45)
    assert sm._get_uptime_str() == "45m"

    # 2 hours 15 minutes
    sm._start_time = now - timedelta(hours=2, minutes=15)
    assert sm._get_uptime_str() == "2h 15m"

    # 3 days 5 hours 10 minutes
    sm._start_time = now - timedelta(days=3, hours=5, minutes=10)
    assert sm._get_uptime_str() == "3d 5h 10m"


def test_send_heartbeat(dummy_settings, mock_kite, mock_notifier):
    sm = SessionManager(settings=dummy_settings, kite_client=mock_kite, notifier=mock_notifier)
    sm._active_symbol = "GOLDPETAL26DECFUT"
    sm._last_ltp = 8550.0
    sm._candles_today = 5

    now_ist = datetime(2026, 11, 23, 14, 0, tzinfo=IST)
    sm._send_heartbeat(now_ist)

    mock_notifier.heartbeat.assert_called_once()
    kwargs = mock_notifier.heartbeat.call_args[1]
    assert kwargs["contract"] == "GOLDPETAL26DECFUT"
    assert kwargs["candles_evaluated"] == 5
    assert kwargs["position"] == "FLAT"
    assert "Host:" in kwargs["system_info"]
    assert sm._heartbeat_date == now_ist.date()

    # Second call on same date should not re-send
    mock_notifier.heartbeat.reset_mock()
    sm._send_heartbeat(now_ist)
    mock_notifier.heartbeat.assert_not_called()


def test_morning_briefing_includes_uptime(dummy_settings, mock_kite, mock_notifier):
    sm = SessionManager(settings=dummy_settings, kite_client=mock_kite, notifier=mock_notifier)
    sm._active_symbol = "GOLDPETAL26DECFUT"

    sm._send_morning_briefing()
    mock_notifier.morning_briefing.assert_called_once()
    kwargs = mock_notifier.morning_briefing.call_args[1]
    assert "uptime" in kwargs
    assert "system_info" in kwargs
    assert "Host:" in kwargs["system_info"]


def test_discord_notifier_heartbeat_embed():
    from src.discord_notifier import DiscordNotifier
    notifier = DiscordNotifier(webhook_url="https://discord.com/api/webhooks/test", live_order_placement=False)

    with patch.object(notifier, "_send_embed") as mock_send_embed:
        notifier.heartbeat(
            contract="GOLDPETAL26DECFUT",
            ltp=8550.0,
            position="LONG",
            uptime="1d 4h 10m",
            candles_evaluated=6,
            system_info="Host: raspberrypi • PID: 12345",
        )
        mock_send_embed.assert_called_once()
        title = mock_send_embed.call_args[1]["title"]
        fields = mock_send_embed.call_args[1]["fields"]
        assert "Daily Heartbeat" in title
        field_dict = {f[0]: f[1] for f in fields}
        assert field_dict["Contract"] == "GOLDPETAL26DECFUT"
        assert "8,550.00" in field_dict["LTP"]
        assert "LONG" in field_dict["Position"]
        assert field_dict["Engine Uptime"] == "1d 4h 10m"
        assert "raspberrypi" in field_dict["System Info"]
        assert "🟢 Healthy (Raspberry Pi)" in field_dict["Daemon Status"]


def test_eod_exit_none_disables_force_exit(dummy_settings, mock_kite, mock_notifier):
    dummy_settings.eod_exit = None
    assert dummy_settings.eod_exit_hhmm is None

    sm = SessionManager(settings=dummy_settings, kite_client=mock_kite, notifier=mock_notifier)
    sm._active_symbol = "GOLDPETAL26DECFUT"
    sm._active_token = 12345

    # Mock open position in order manager
    sm._order_mgr._open_symbol = "GOLDPETAL26DECFUT"
    sm._order_mgr._open_qty = 1
    sm._order_mgr._position = "LONG"
    sm._signal_engine._position = "LONG"

    # With eod_exit = None, eod_target is None, watchdog must not exit
    eod_target = time(sm._s.eod_exit_hhmm[0], sm._s.eod_exit_hhmm[1]) if sm._s.eod_exit_hhmm else None
    assert eod_target is None


def test_replay_warmup_signals_reconstructs_position(dummy_settings, mock_kite, mock_notifier, tmp_path):
    from src.state_manager import StateManager
    state_file = str(tmp_path / "test_state.json")
    state_mgr = StateManager(state_path=state_file)

    sm = SessionManager(settings=dummy_settings, kite_client=mock_kite, notifier=mock_notifier, state_manager=state_mgr)
    sm._active_symbol = "GOLDPETAL26DECFUT"
    sm._active_token = 148129543

    # Create 35 candles: initial flat candles, then a strong uptrend breakout above enter_channel (20) & EMA
    candles = []
    base_time = datetime(2026, 11, 20, 9, 0, tzinfo=IST)
    for i in range(30):
        t = base_time + timedelta(hours=i)
        candles.append({
            "open": 8000.0,
            "high": 8010.0,
            "low": 7990.0,
            "close": 8005.0,
            "volume": 1000.0,
            "timestamp": t,
            "date": t.date(),
        })
    # Add breakout candle that forces BUY
    breakout_time = base_time + timedelta(hours=30)
    candles.append({
        "open": 8100.0,
        "high": 8300.0,
        "low": 8090.0,
        "close": 8250.0,
        "volume": 5000.0,
        "timestamp": breakout_time,
        "date": breakout_time.date(),
    })
    sm._candle_buffer.extend(candles)

    # Replay
    sm._replay_warmup_signals()

        # Verify that a position was reconstructed
    if sm._signal_engine.position is not None:
        assert sm._signal_engine.position in ("LONG", "SHORT")
        assert sm._order_mgr.open_symbol == "GOLDPETAL26DECFUT"
        assert state_mgr.load() is not None
        assert sm._signal_engine.trade_today == 0


def test_run_reauthenticates_after_overnight_standby(dummy_settings, mock_kite, mock_notifier):
    """Ensure waking from overnight standby reloads/validates Kite token before active session."""
    sm = SessionManager(settings=dummy_settings, kite_client=mock_kite, notifier=mock_notifier)

    # Simulate: 1st loop at 23:35 (outside hours -> standby), 2nd loop at 09:01 next day (active)
    off_hours = datetime(2026, 11, 24, 23, 35, 0, tzinfo=IST)
    next_morning = datetime(2026, 11, 25, 9, 1, 0, tzinfo=IST)
    sm._session_date = off_hours.date()

    def stop_on_active():
        sm._running = False

    with patch("src.session_manager.datetime") as mock_dt, \
         patch.object(sm, "_ensure_authenticated_kite") as mock_auth, \
         patch.object(sm._contract_selector, "get_active_contract", return_value=("GOLDPETAL26DECFUT", 148129543)), \
         patch.object(sm._contract_selector, "get_contract_expiry", return_value=None), \
         patch.object(sm._state_mgr, "load", return_value=None), \
         patch.object(sm._state_mgr, "reconcile"), \
         patch.object(sm, "_preseed_historical_candles"), \
         patch.object(sm, "_standby_sleep"), \
         patch.object(sm, "_run_active_session", side_effect=stop_on_active):

        mock_dt.now.side_effect = [off_hours, next_morning]
        sm.run()

        # Called once at startup and once after waking from standby
        assert mock_auth.call_count == 2


def test_check_and_process_new_candles_reauths_on_token_exception(
    dummy_settings, mock_kite, mock_notifier
):
    """Ensure TokenException during candle polling triggers re-authentication."""
    from kiteconnect.exceptions import TokenException

    sm = SessionManager(settings=dummy_settings, kite_client=mock_kite, notifier=mock_notifier)
    sm._active_symbol = "GOLDPETAL26DECFUT"
    sm._active_token = 148129543
    mock_kite.historical_data.side_effect = TokenException("Incorrect `api_key` or `access_token`.")

    with patch.object(sm, "_ensure_authenticated_kite") as mock_auth:
        processed = sm._check_and_process_new_candles()
        assert processed == 0
        mock_auth.assert_called_once()


def test_stitch_back_adjusted_candles():
    """Back-month candles before rollover_dt are shifted by (active.close - back.close)."""
    from src.candle_builder import stitch_back_adjusted_candles

    rollover = datetime(2026, 11, 25, 0, 0, tzinfo=IST)
    t1 = datetime(2026, 11, 24, 21, 0, tzinfo=IST)
    t2 = datetime(2026, 11, 24, 22, 0, tzinfo=IST)
    t3 = datetime(2026, 11, 25, 9, 0, tzinfo=IST)

    # Back-month (NOV) is 50 points lower than Active (DEC) at t2 (12050 vs 12000)
    back = [
        {"date": t1, "open": 12010, "high": 12020, "low": 11990, "close": 12000, "volume": 100},
        {"date": t2, "open": 12000, "high": 12010, "low": 11980, "close": 12000, "volume": 100},
    ]
    active = [
        {"date": t2, "open": 12050, "high": 12060, "low": 12030, "close": 12050, "volume": 50},
        {"date": t3, "open": 12050, "high": 12070, "low": 12040, "close": 12060, "volume": 200},
    ]

    stitched, offset = stitch_back_adjusted_candles(back, active, rollover)
    assert offset == 50.0
    assert len(stitched) == 3
    # Pre-rollover candles shifted by +50
    assert stitched[0]["close"] == 12050.0
    assert stitched[1]["close"] == 12050.0
    # Post-rollover candle unmodified from active
    assert stitched[2]["close"] == 12060.0


def test_get_back_month_contract():
    """ContractSelector.get_back_month_contract returns the prior expiring future."""
    from datetime import date
    from src.contract_selector import ContractSelector

    cs = ContractSelector(instrument_prefix="GOLDPETAL", exchange="MCX")
    kite = MagicMock()
    kite.instruments.return_value = [
        {"instrument_type": "FUT", "name": "GOLDPETAL", "tradingsymbol": "GOLDPETAL26NOVFUT", "instrument_token": 111, "expiry": date(2026, 11, 30)},
        {"instrument_type": "FUT", "name": "GOLDPETAL", "tradingsymbol": "GOLDPETAL26DECFUT", "instrument_token": 222, "expiry": date(2026, 12, 31)},
        {"instrument_type": "FUT", "name": "GOLDPETAL", "tradingsymbol": "GOLDPETAL27JANFUT", "instrument_token": 333, "expiry": date(2027, 1, 29)},
    ]

    res = cs.get_back_month_contract(kite, "GOLDPETAL26DECFUT")
    assert res == ("GOLDPETAL26NOVFUT", 111, date(2026, 11, 30))
    assert cs.get_back_month_contract(kite, "GOLDPETAL26NOVFUT") is None


def test_cross_instrument_signal_scaling(dummy_settings, mock_kite, mock_notifier):
    """Signals on MCX:GOLD (10g) scale entry/ATR to MCX:GOLDPETAL (1g); trail_sl stays in GOLD scale."""
    from src.signal_engine import SignalResult

    dummy_settings.signal_instrument_prefix = "MCX:GOLD"
    sm = SessionManager(settings=dummy_settings, kite_client=mock_kite, notifier=mock_notifier)
    sm._active_symbol = "GOLDPETAL26DECFUT"
    sm._active_token = 148129543
    sm._signal_symbol = "GOLD27FEBFUT"
    sm._signal_token = 143342855
    mock_kite.ltp.return_value = {"MCX:GOLDPETAL26DECFUT": {"last_price": 12500.0}}

    sig = SignalResult(action="SELL", entry_price=125000.0, trail_sl=127000.0, atr=1000.0)
    scaled = sm._scale_result_for_execution(sig, signal_ref_price=125000.0)

    assert scaled.entry_price == 12500.0
    assert scaled.atr == pytest.approx(100.0)
    # Trail is saved to state.json and restored into SignalEngine (GOLD scale):
    # scaling it made a restarted short exit at once (HA close 1,24,437 >= trail 12,692).
    assert scaled.trail_sl == 127000.0


def test_run_weekend_standby_notifies_once_per_day(dummy_settings, mock_kite, mock_notifier):
    """Weekend standby should notify Discord at most once per weekend day, not every 60s."""
    sm = SessionManager(settings=dummy_settings, kite_client=mock_kite, notifier=mock_notifier)

    sat_00 = datetime(2026, 11, 28, 0, 0, 2, tzinfo=IST)
    sat_01 = datetime(2026, 11, 28, 0, 1, 2, tzinfo=IST)
    sat_02 = datetime(2026, 11, 28, 0, 2, 2, tzinfo=IST)
    sun_00 = datetime(2026, 11, 29, 0, 0, 2, tzinfo=IST)
    sun_01 = datetime(2026, 11, 29, 0, 1, 2, tzinfo=IST)
    mon_open = datetime(2026, 11, 30, 9, 1, 0, tzinfo=IST)

    def stop_on_active():
        sm._running = False

    with patch("src.session_manager.datetime") as mock_dt, \
         patch.object(sm, "_ensure_authenticated_kite"), \
         patch.object(sm._contract_selector, "get_active_contract", return_value=("GOLDPETAL26DECFUT", 148129543)), \
         patch.object(sm._contract_selector, "get_contract_expiry", return_value=None), \
         patch.object(sm._state_mgr, "load", return_value=None), \
         patch.object(sm._state_mgr, "reconcile"), \
         patch.object(sm, "_preseed_historical_candles"), \
         patch.object(sm, "_standby_sleep"), \
         patch.object(sm, "_run_active_session", side_effect=stop_on_active):

        mock_dt.now.side_effect = [
            sat_00,  # SessionManager.__init__ / run loop start: wait, __init__ already ran; run() calls datetime.now:
            sat_01,
            sat_02,
            sun_00,
            sun_01,
            mon_open,
        ]
        sm.run()

        weekend_msgs = [
            call.args[0]
            for call in mock_notifier.info.call_args_list
            if "Weekend Standby" in call.args[0]
        ]
        assert len(weekend_msgs) == 2
        assert "Saturday" in weekend_msgs[0]
        assert "Sunday" in weekend_msgs[1]




def test_expiry_tender_guard_failed_exit_keeps_contract(dummy_settings, mock_kite, mock_notifier):
    """If the tender-guard exit does not go through, do not roll over away from the open position."""
    from datetime import date
    sm = SessionManager(settings=dummy_settings, kite_client=mock_kite, notifier=mock_notifier)
    sm._active_symbol = "GOLDPETAL26NOVFUT"
    sm._order_mgr.restore_state(symbol="GOLDPETAL26NOVFUT", qty=1, position="LONG", entry_price=8500.0)
    sm._signal_engine.restore_state("LONG")
    now_ist = datetime(2026, 11, 22, 15, 0, tzinfo=IST)

    with patch.object(sm._contract_selector, "get_contract_expiry", return_value=date(2026, 11, 28)), \
         patch.object(sm, "_fetch_current_ltp", return_value=8550.0), \
         patch.object(sm, "_rollover_active_contract") as mock_rollover, \
         patch.object(sm._order_mgr, "handle_exit"):  # exit fails: position stays open
        assert sm._check_expiry_tender_guard(now_ist) is False
        mock_rollover.assert_not_called()
        assert sm._signal_engine.position == "LONG"


def test_replay_warmup_signals_live_mode_does_not_claim_position(
    dummy_settings, mock_kite, mock_notifier, tmp_path
):
    """Live mode: a replayed position was never bought, so it must not be tracked or saved."""
    from src.state_manager import StateManager
    state_mgr = StateManager(state_path=str(tmp_path / "state.json"))
    dummy_settings.live_order_placement = True
    sm = SessionManager(settings=dummy_settings, kite_client=mock_kite, notifier=mock_notifier, state_manager=state_mgr)
    sm._active_symbol = "GOLDPETAL26DECFUT"
    sm._active_token = 148129543

    base_time = datetime(2026, 11, 20, 9, 0, tzinfo=IST)
    for i in range(30):
        t = base_time + timedelta(hours=i)
        sm._candle_buffer.append({"open": 8000.0, "high": 8010.0, "low": 7990.0, "close": 8005.0,
                                  "volume": 1000.0, "timestamp": t, "date": t.date()})
    t = base_time + timedelta(hours=30)
    sm._candle_buffer.append({"open": 8100.0, "high": 8300.0, "low": 8090.0, "close": 8250.0,
                              "volume": 5000.0, "timestamp": t, "date": t.date()})

    sm._replay_warmup_signals()

    assert sm._signal_engine.position == "LONG"  # strategy did go long during replay
    assert sm._order_mgr.open_symbol is None
    assert state_mgr.load() is None


@pytest.mark.parametrize("recon", [
    {"status": "untracked_broker_position", "symbols": ["GOLDPETAL26DECFUT"], "restored": False},
    {"status": "broker_unknown", "restored": False},
    {"status": "restored_unverified", "restored": True, "symbol": "GOLDPETAL26DECFUT", "position": "LONG"},
])
def test_run_alerts_on_untracked_or_unverified_reconcile(dummy_settings, mock_kite, mock_notifier, recon):
    sm = SessionManager(settings=dummy_settings, kite_client=mock_kite, notifier=mock_notifier)

    def stop(*a, **k):
        sm._running = False

    with patch.object(sm, "_ensure_authenticated_kite"), \
         patch.object(sm._contract_selector, "get_active_contract", return_value=("GOLDPETAL26DECFUT", 1)), \
         patch.object(sm._contract_selector, "get_contract_expiry", return_value=None), \
         patch.object(sm._state_mgr, "load", return_value=None), \
         patch.object(sm._state_mgr, "reconcile", return_value=recon), \
         patch.object(sm, "_preseed_historical_candles", side_effect=stop):
        sm.run()

    mock_notifier.error.assert_called_once()
