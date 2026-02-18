"""Tests for the hardcoded API quota limiter."""

import logging
import time
from datetime import date, timedelta, timezone
from datetime import datetime as dt
from unittest.mock import patch

import pytest

from app.core.api_quotas import ApiQuota, ApiQuotaManager


class TestApiQuota:
    """Unit tests for the ApiQuota dataclass."""

    def test_allows_within_daily_limit(self):
        quota = ApiQuota(name="test", daily_limit=5)
        for _ in range(5):
            assert quota.check_and_increment() is True

    def test_blocks_at_daily_limit(self):
        quota = ApiQuota(name="test", daily_limit=3)
        assert quota.check_and_increment() is True
        assert quota.check_and_increment() is True
        assert quota.check_and_increment() is True
        assert quota.check_and_increment() is False

    def test_allows_within_monthly_limit(self):
        quota = ApiQuota(name="test", monthly_limit=5)
        for _ in range(5):
            assert quota.check_and_increment() is True

    def test_blocks_at_monthly_limit(self):
        quota = ApiQuota(name="test", monthly_limit=2)
        assert quota.check_and_increment() is True
        assert quota.check_and_increment() is True
        assert quota.check_and_increment() is False

    def test_no_limits_always_allows(self):
        quota = ApiQuota(name="test")
        for _ in range(100):
            assert quota.check_and_increment() is True

    def test_daily_limit_none_unlimited(self):
        quota = ApiQuota(name="test", monthly_limit=1000)
        for _ in range(50):
            assert quota.check_and_increment() is True

    def test_monthly_limit_none_unlimited(self):
        quota = ApiQuota(name="test", daily_limit=1000)
        for _ in range(50):
            assert quota.check_and_increment() is True

    def test_per_second_limit(self):
        quota = ApiQuota(name="test", per_second_limit=2)
        assert quota.check_and_increment() is True
        assert quota.check_and_increment() is True
        assert quota.check_and_increment() is False

    def test_per_second_limit_resets_after_one_second(self):
        quota = ApiQuota(name="test", per_second_limit=1)
        assert quota.check_and_increment() is True
        assert quota.check_and_increment() is False
        time.sleep(1.05)
        assert quota.check_and_increment() is True

    def test_daily_reset_on_new_day(self):
        quota = ApiQuota(name="test", daily_limit=2)
        assert quota.check_and_increment() is True
        assert quota.check_and_increment() is True
        assert quota.check_and_increment() is False

        # Simulate next day by manipulating internal state
        yesterday = dt.now(timezone.utc).date() - timedelta(days=1)
        quota._last_daily_reset = yesterday

        # Should allow again after day rollover
        assert quota.check_and_increment() is True

    def test_monthly_reset_on_new_month(self):
        quota = ApiQuota(name="test", monthly_limit=2)
        assert quota.check_and_increment() is True
        assert quota.check_and_increment() is True
        assert quota.check_and_increment() is False

        # Simulate previous month by manipulating internal state
        today = dt.now(timezone.utc).date()
        if today.month == 1:
            last_month_start = today.replace(year=today.year - 1, month=12, day=1)
        else:
            last_month_start = today.replace(month=today.month - 1, day=1)
        quota._last_monthly_reset = last_month_start

        # Should allow again after month rollover
        assert quota.check_and_increment() is True

    def test_both_limits_enforced(self):
        quota = ApiQuota(name="test", daily_limit=5, monthly_limit=3)
        assert quota.check_and_increment() is True
        assert quota.check_and_increment() is True
        assert quota.check_and_increment() is True
        # Monthly limit reached (3) before daily (5)
        assert quota.check_and_increment() is False

    def test_daily_count_increments(self):
        quota = ApiQuota(name="test", daily_limit=10)
        quota.check_and_increment()
        quota.check_and_increment()
        quota.check_and_increment()
        assert quota._daily_count == 3

    def test_monthly_count_increments(self):
        quota = ApiQuota(name="test", monthly_limit=10)
        quota.check_and_increment()
        quota.check_and_increment()
        assert quota._monthly_count == 2

    def test_both_counters_increment_together(self):
        quota = ApiQuota(name="test", daily_limit=100, monthly_limit=1000)
        for _ in range(5):
            quota.check_and_increment()
        assert quota._daily_count == 5
        assert quota._monthly_count == 5

    def test_warning_at_80_percent_daily(self, caplog):
        quota = ApiQuota(name="test_api", daily_limit=10)
        with caplog.at_level(logging.WARNING):
            for _ in range(8):
                quota.check_and_increment()
        assert "80%" in caplog.text
        assert "test_api" in caplog.text
        assert "daily" in caplog.text.lower()

    def test_warning_at_80_percent_monthly(self, caplog):
        quota = ApiQuota(name="test_api", monthly_limit=10)
        with caplog.at_level(logging.WARNING):
            for _ in range(8):
                quota.check_and_increment()
        assert "80%" in caplog.text
        assert "test_api" in caplog.text
        assert "monthly" in caplog.text.lower()

    def test_no_warning_before_80_percent(self, caplog):
        quota = ApiQuota(name="test_api", daily_limit=10)
        with caplog.at_level(logging.WARNING):
            for _ in range(7):
                quota.check_and_increment()
        # 70% — no warning yet
        assert "80%" not in caplog.text

    def test_exhaustion_logged_as_warning(self, caplog):
        quota = ApiQuota(name="test_api", daily_limit=1)
        quota.check_and_increment()
        with caplog.at_level(logging.WARNING):
            quota.check_and_increment()
        assert "exhausted" in caplog.text.lower()


class TestApiQuotaGetUsage:
    """Tests for the get_usage() method."""

    def test_initial_usage(self):
        quota = ApiQuota(name="test", daily_limit=100, monthly_limit=1000, per_second_limit=5)
        usage = quota.get_usage()
        assert usage["name"] == "test"
        assert usage["daily_used"] == 0
        assert usage["daily_limit"] == 100
        assert usage["daily_pct"] == 0.0
        assert usage["monthly_used"] == 0
        assert usage["monthly_limit"] == 1000
        assert usage["monthly_pct"] == 0.0
        assert usage["per_second_limit"] == 5

    def test_usage_after_calls(self):
        quota = ApiQuota(name="test", daily_limit=100, monthly_limit=1000)
        for _ in range(10):
            quota.check_and_increment()
        usage = quota.get_usage()
        assert usage["daily_used"] == 10
        assert usage["daily_pct"] == 10.0
        assert usage["monthly_used"] == 10
        assert usage["monthly_pct"] == 1.0

    def test_usage_no_limits_returns_none_pct(self):
        quota = ApiQuota(name="test")
        usage = quota.get_usage()
        assert usage["daily_limit"] is None
        assert usage["daily_pct"] is None
        assert usage["monthly_limit"] is None
        assert usage["monthly_pct"] is None
        assert usage["per_second_limit"] is None


class TestApiQuotaManager:
    """Tests for the ApiQuotaManager class."""

    def test_register_and_check(self):
        mgr = ApiQuotaManager()
        mgr.register(ApiQuota(name="api1", daily_limit=5))
        assert mgr.check("api1") is True

    def test_check_unknown_api_allows(self):
        mgr = ApiQuotaManager()
        assert mgr.check("nonexistent") is True

    def test_check_exhausted_returns_false(self):
        mgr = ApiQuotaManager()
        mgr.register(ApiQuota(name="api1", daily_limit=1))
        assert mgr.check("api1") is True
        assert mgr.check("api1") is False

    def test_multiple_apis_independent(self):
        mgr = ApiQuotaManager()
        mgr.register(ApiQuota(name="api1", daily_limit=1))
        mgr.register(ApiQuota(name="api2", daily_limit=1))
        assert mgr.check("api1") is True
        assert mgr.check("api1") is False
        # api2 should still be fine
        assert mgr.check("api2") is True

    def test_get_usage_returns_dict(self):
        mgr = ApiQuotaManager()
        mgr.register(ApiQuota(name="api1", daily_limit=100))
        mgr.check("api1")
        usage = mgr.get_usage("api1")
        assert usage is not None
        assert usage["name"] == "api1"
        assert usage["daily_used"] == 1

    def test_get_usage_unknown_returns_none(self):
        mgr = ApiQuotaManager()
        assert mgr.get_usage("nonexistent") is None

    def test_get_all_usage(self):
        mgr = ApiQuotaManager()
        mgr.register(ApiQuota(name="api1", daily_limit=100))
        mgr.register(ApiQuota(name="api2", daily_limit=200))
        mgr.check("api1")
        mgr.check("api1")
        mgr.check("api2")

        all_usage = mgr.get_all_usage()
        assert "api1" in all_usage
        assert "api2" in all_usage
        assert all_usage["api1"]["daily_used"] == 2
        assert all_usage["api2"]["daily_used"] == 1

    def test_get_all_usage_sorted(self):
        mgr = ApiQuotaManager()
        mgr.register(ApiQuota(name="zebra", daily_limit=10))
        mgr.register(ApiQuota(name="alpha", daily_limit=10))
        mgr.register(ApiQuota(name="middle", daily_limit=10))
        keys = list(mgr.get_all_usage().keys())
        assert keys == ["alpha", "middle", "zebra"]


class TestSingletonQuotas:
    """Tests for the module-level quota_manager singleton."""

    def test_singleton_has_all_apis(self):
        from app.core.api_quotas import quota_manager

        expected = {
            "here", "os_features", "mapillary", "overpass",
            "open_meteo", "open_elevation", "postcodes_io",
        }
        all_usage = quota_manager.get_all_usage()
        assert set(all_usage.keys()) == expected

    def test_singleton_limits_correct(self):
        from app.core.api_quotas import quota_manager

        usage = quota_manager.get_all_usage()

        assert usage["here"]["daily_limit"] == 800
        assert usage["here"]["monthly_limit"] == 24_000
        assert usage["here"]["per_second_limit"] == 5

        assert usage["os_features"]["daily_limit"] == 500
        assert usage["os_features"]["monthly_limit"] == 3_200

        assert usage["mapillary"]["daily_limit"] == 8_000
        assert usage["mapillary"]["monthly_limit"] is None

        assert usage["overpass"]["daily_limit"] == 8_000

        assert usage["open_meteo"]["daily_limit"] == 8_000

        assert usage["open_elevation"]["daily_limit"] == 25
        assert usage["open_elevation"]["monthly_limit"] == 800

        assert usage["postcodes_io"]["daily_limit"] == 5_000


class TestApiQuotaSnapshot:
    """Tests for snapshot/restore and dirty flag (DB persistence support)."""

    def test_snapshot_returns_correct_data(self):
        quota = ApiQuota(name="test", daily_limit=100, monthly_limit=1000)
        quota.check_and_increment()
        quota.check_and_increment()
        snap = quota.snapshot()
        assert snap["daily_count"] == 2
        assert snap["monthly_count"] == 2
        assert snap["last_daily_reset"] == dt.now(timezone.utc).date()
        assert snap["last_monthly_reset"] == dt.now(timezone.utc).date().replace(day=1)

    def test_restore_applies_counters(self):
        quota = ApiQuota(name="test", daily_limit=100, monthly_limit=1000)
        today = dt.now(timezone.utc).date()
        month_start = today.replace(day=1)
        quota.restore(
            daily_count=50,
            monthly_count=200,
            last_daily_reset=today,
            last_monthly_reset=month_start,
        )
        assert quota._daily_count == 50
        assert quota._monthly_count == 200

    def test_restore_triggers_reset_if_new_day(self):
        quota = ApiQuota(name="test", daily_limit=100)
        yesterday = dt.now(timezone.utc).date() - timedelta(days=1)
        month_start = dt.now(timezone.utc).date().replace(day=1)
        quota.restore(
            daily_count=99,
            monthly_count=500,
            last_daily_reset=yesterday,
            last_monthly_reset=month_start,
        )
        # Daily count should have been reset because last_daily_reset is yesterday
        assert quota._daily_count == 0

    def test_restore_triggers_monthly_reset_if_new_month(self):
        quota = ApiQuota(name="test", monthly_limit=1000)
        today = dt.now(timezone.utc).date()
        if today.month == 1:
            old_month_start = today.replace(year=today.year - 1, month=12, day=1)
        else:
            old_month_start = today.replace(month=today.month - 1, day=1)
        quota.restore(
            daily_count=10,
            monthly_count=999,
            last_daily_reset=today,
            last_monthly_reset=old_month_start,
        )
        # Monthly count should have been reset
        assert quota._monthly_count == 0

    def test_dirty_flag_set_on_increment(self):
        quota = ApiQuota(name="test", daily_limit=10)
        assert quota._dirty is False
        quota.check_and_increment()
        assert quota._dirty is True

    def test_dirty_flag_cleared_on_restore(self):
        quota = ApiQuota(name="test", daily_limit=10)
        quota.check_and_increment()
        assert quota._dirty is True
        today = dt.now(timezone.utc).date()
        quota.restore(
            daily_count=5,
            monthly_count=5,
            last_daily_reset=today,
            last_monthly_reset=today.replace(day=1),
        )
        assert quota._dirty is False

    def test_snapshot_is_thread_safe(self):
        """Snapshot acquires lock — should not deadlock."""
        quota = ApiQuota(name="test", daily_limit=100)
        for _ in range(10):
            quota.check_and_increment()
        snap = quota.snapshot()
        assert snap["daily_count"] == 10
