"""
tests/test_reconciler.py
=========================
Unit tests for reconciler.reconcile() and reconciler._to_python_scalar().

reconciler.py had no dedicated test file — reconcile() and _to_python_scalar()
are pure functions (no file I/O), so they can be exercised directly with small
in-memory DataFrames. All tests are pure Python/pandas, no network calls.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

# reconciler.py lives at src/reconciler.py, outside the `src` pythonpath
# package layout used by stage_b/memory — import it directly by path.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from reconciler import _to_python_scalar, reconcile  # noqa: E402


# ===========================================================================
# reconcile() — mismatch detection
# ===========================================================================

class TestReconcileMismatchDetection:
    """Column-at-a-time diff behaviour for strings, bools, and floats."""

    def test_string_mismatch_is_flagged(self):
        truth = pd.DataFrame({"name": ["Alice", "Bob"]}, index=["ACC-1", "ACC-2"])
        actual = pd.DataFrame({"name": ["Alice", "Bobby"]}, index=["ACC-1", "ACC-2"])
        anomalies = reconcile(truth, actual)
        assert len(anomalies) == 1
        assert anomalies[0]["account_id"] == "ACC-2"
        assert anomalies[0]["column_flagged"] == "name"
        assert anomalies[0]["expected_value"] == "Bob"
        assert anomalies[0]["actual_value"] == "Bobby"

    def test_bool_mismatch_is_flagged(self):
        truth = pd.DataFrame({"is_active": [True, False]}, index=["ACC-1", "ACC-2"])
        actual = pd.DataFrame({"is_active": [True, True]}, index=["ACC-1", "ACC-2"])
        anomalies = reconcile(truth, actual)
        assert len(anomalies) == 1
        assert anomalies[0]["account_id"] == "ACC-2"
        assert anomalies[0]["expected_value"] is False
        assert anomalies[0]["actual_value"] is True

    def test_identical_frames_produce_no_anomalies(self):
        truth = pd.DataFrame(
            {"balance": [100.0, 250.5], "is_active": [True, False]},
            index=["ACC-1", "ACC-2"],
        )
        actual = truth.copy()
        assert reconcile(truth, actual) == []

    def test_float_within_tolerance_is_not_flagged(self):
        # atol=1e-6 — a 1e-9 delta must not be reported as a mismatch.
        truth = pd.DataFrame({"balance": [100.000000001]}, index=["ACC-1"])
        actual = pd.DataFrame({"balance": [100.0]}, index=["ACC-1"])
        assert reconcile(truth, actual) == []

    def test_float_beyond_tolerance_is_flagged(self):
        truth = pd.DataFrame({"balance": [100.0]}, index=["ACC-1"])
        actual = pd.DataFrame({"balance": [100.01]}, index=["ACC-1"])
        anomalies = reconcile(truth, actual)
        assert len(anomalies) == 1
        assert anomalies[0]["column_flagged"] == "balance"

    def test_matching_nan_values_are_not_flagged(self):
        # np.isclose(..., equal_nan=True) — two NaNs in the same cell must
        # not be treated as a mismatch.
        truth = pd.DataFrame({"balance": [np.nan, 50.0]}, index=["ACC-1", "ACC-2"])
        actual = pd.DataFrame({"balance": [np.nan, 50.0]}, index=["ACC-1", "ACC-2"])
        assert reconcile(truth, actual) == []

    def test_nan_vs_value_is_flagged(self):
        truth = pd.DataFrame({"balance": [np.nan]}, index=["ACC-1"])
        actual = pd.DataFrame({"balance": [50.0]}, index=["ACC-1"])
        anomalies = reconcile(truth, actual)
        assert len(anomalies) == 1


# ===========================================================================
# reconcile() — index/column alignment
# ===========================================================================

class TestReconcileAlignment:
    """Rows/columns present in only one frame must be safely ignored."""

    def test_rows_only_in_truth_are_skipped(self):
        truth = pd.DataFrame({"balance": [100.0, 200.0]}, index=["ACC-1", "ACC-2"])
        actual = pd.DataFrame({"balance": [100.0]}, index=["ACC-1"])
        # Should not raise, and the orphan row ACC-2 contributes no anomaly.
        assert reconcile(truth, actual) == []

    def test_rows_only_in_actual_are_skipped(self):
        truth = pd.DataFrame({"balance": [100.0]}, index=["ACC-1"])
        actual = pd.DataFrame({"balance": [100.0, 999.0]}, index=["ACC-1", "ACC-2"])
        assert reconcile(truth, actual) == []

    def test_columns_only_in_one_frame_are_ignored(self):
        truth = pd.DataFrame(
            {"balance": [100.0], "legacy_only_col": ["x"]}, index=["ACC-1"]
        )
        actual = pd.DataFrame({"balance": [100.0]}, index=["ACC-1"])
        # legacy_only_col has no counterpart in `actual` and must not crash
        # or appear in the comparison.
        anomalies = reconcile(truth, actual)
        assert anomalies == []
        assert all(a["column_flagged"] != "legacy_only_col" for a in anomalies)

    def test_multiple_mismatches_across_columns_are_all_collected(self):
        truth = pd.DataFrame(
            {"balance": [100.0], "is_active": [True]}, index=["ACC-1"]
        )
        actual = pd.DataFrame(
            {"balance": [150.0], "is_active": [False]}, index=["ACC-1"]
        )
        anomalies = reconcile(truth, actual)
        flagged_columns = {a["column_flagged"] for a in anomalies}
        assert flagged_columns == {"balance", "is_active"}


# ===========================================================================
# _to_python_scalar() — JSON-safe type coercion
# ===========================================================================

class TestToPythonScalar:
    def test_numpy_integer_becomes_int(self):
        result = _to_python_scalar(np.int64(42))
        assert result == 42
        assert isinstance(result, int)

    def test_numpy_float_becomes_float(self):
        result = _to_python_scalar(np.float64(3.14))
        assert result == pytest.approx(3.14)
        assert isinstance(result, float)

    def test_numpy_bool_becomes_bool(self):
        result = _to_python_scalar(np.bool_(True))
        assert result is True

    def test_nan_becomes_none(self):
        assert _to_python_scalar(float("nan")) is None

    def test_none_stays_none(self):
        assert _to_python_scalar(None) is None

    def test_plain_string_passes_through(self):
        assert _to_python_scalar("ACC-1") == "ACC-1"
