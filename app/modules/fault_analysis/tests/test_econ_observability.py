"""Economizer 可觀測時窗的計算條件與提交的時窗清單（REPORT 第 2 節）；不需要真實資料。"""

from pathlib import Path

import pytest

pd = pytest.importorskip("pandas")

from app.modules.fault_analysis.pipeline import econ_observability as eo  # noqa: E402

CSV = Path(eo.REPORT_DIR) / "econ_observability.csv"


def test_never_reads_test_split():
    assert eo.SPLITS == {"train", "validation"}


def test_fault_setpoint_follows_data_inference():
    """資料推論：檔名數字與設定值改變方向相反（−4 → 約 14°C，+4 → 約 6°C）；單位 °C（文件 Table E2／E3）。"""
    assert eo.file_number("Inc_Eco_SP_-4_Fall_2020") == -4.0
    assert eo.fault_setpoint_c(-4) == 14.0 and eo.fault_setpoint_c(4) == 6.0
    assert eo.observable_band(-2) == (10.0, 12.0)
    assert eo.observable_band(2) == (8.0, 10.0)
    with pytest.raises(ValueError):
        eo.file_number("ERTU_Fall_2020")


def test_official_settings_from_lbnl_document():
    assert eo.CORRECT_SETPOINT_C == 10.0                       # 50°F
    assert eo.MA_ENABLE_C == pytest.approx((45 - 32) * 5 / 9)  # 45°F
    assert eo.MIN_POSITION_PCT == 10.0


def test_committed_window_list_matches_report():
    """REPORT 寫的 9／84（validation 0／21）就是這份清單算出來的。"""
    table = pd.read_csv(CSV)
    assert len(table) == 84 and set(table["split"]) <= {"train", "validation"}
    assert (table["observable"] == (table["minutes_in_band"] >= eo.MIN_MINUTES)).all()
    assert int(table["observable"].sum()) == 9
    validation = table[table["split"] == "validation"]
    assert len(validation) == 21 and int(validation["observable"].sum()) == 0
