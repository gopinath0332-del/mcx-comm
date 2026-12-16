"""
tests/test_candle_builder.py
Tests for HeikinAshiConverter.
"""
import pandas as pd

from src.candle_builder import HeikinAshiConverter


class TestHeikinAshiConverter:
    def _make_df(self, rows):
        return pd.DataFrame(rows, columns=["open", "high", "low", "close"])

    def test_first_bar_ha_close(self):
        df = self._make_df([[100, 110, 90, 105]])
        result = HeikinAshiConverter.convert(df)
        expected_close = (100 + 110 + 90 + 105) / 4
        assert abs(result["ha_close"].iloc[0] - expected_close) < 1e-9

    def test_first_bar_ha_open(self):
        df = self._make_df([[100, 110, 90, 105]])
        result = HeikinAshiConverter.convert(df)
        expected_open = (100 + 105) / 2
        assert abs(result["ha_open"].iloc[0] - expected_open) < 1e-9

    def test_second_bar_ha_open(self):
        df = self._make_df([
            [100, 110, 90, 105],
            [106, 115, 100, 112],
        ])
        result = HeikinAshiConverter.convert(df)
        prev_ha_open  = result["ha_open"].iloc[0]
        prev_ha_close = result["ha_close"].iloc[0]
        expected = (prev_ha_open + prev_ha_close) / 2
        assert abs(result["ha_open"].iloc[1] - expected) < 1e-9

    def test_ha_high_is_max(self):
        df = self._make_df([[100, 90, 80, 85]])   # high=90 < open=(100+85)/2=92.5
        result = HeikinAshiConverter.convert(df)
        ha_open  = result["ha_open"].iloc[0]
        ha_close = result["ha_close"].iloc[0]
        assert result["ha_high"].iloc[0] == max(90, ha_open, ha_close)

    def test_ha_low_is_min(self):
        df = self._make_df([[100, 110, 95, 108]])
        result = HeikinAshiConverter.convert(df)
        ha_open  = result["ha_open"].iloc[0]
        ha_close = result["ha_close"].iloc[0]
        assert result["ha_low"].iloc[0] == min(95, ha_open, ha_close)

    def test_empty_df_returns_empty(self):
        df = pd.DataFrame(columns=["open", "high", "low", "close"])
        result = HeikinAshiConverter.convert(df)
        assert result.empty
