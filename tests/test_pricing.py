"""报价与预算测试。"""
from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.pricing import (  # noqa: E402
    MAX_ATTEMPTS,
    BudgetExceeded,
    BudgetHold,
    Measured,
    ModelProfile,
    PricingError,
    PricingRule,
    choose_profile,
    estimate_plan,
    estimate_shot,
    expected_attempts,
    make_quote,
)
from _fixtures import make_plan, make_profile  # noqa: E402


class TestPricingRule(unittest.TestCase):
    def test_per_second(self):
        rule = PricingRule(kind="per_second", unit_price_cny=0.6)
        self.assertAlmostEqual(rule.base_cost(5.0), 3.0)

    def test_per_second_with_included_seconds(self):
        rule = PricingRule(kind="per_second", unit_price_cny=1.0, included_seconds=2.0)
        self.assertAlmostEqual(rule.base_cost(5.0), 3.0)

    def test_per_generation(self):
        rule = PricingRule(kind="per_generation", unit_price_cny=4.0)
        self.assertAlmostEqual(rule.base_cost(4.0), 4.0)
        self.assertAlmostEqual(rule.base_cost(6.0), 4.0)

    def test_per_credit(self):
        rule = PricingRule(kind="per_credit", unit_price_cny=0.05, credits_per_second=2.0)
        # 5s × 2 credits/s × 0.05 = 0.5
        self.assertAlmostEqual(rule.base_cost(5.0), 0.5)

    def test_rejects_negative_price(self):
        with self.assertRaises(PricingError):
            PricingRule(kind="per_second", unit_price_cny=-1)


class TestMeasured(unittest.TestCase):
    def test_shrinks_to_prior_when_sample_small(self):
        """跑 1 条就 100%，不能当真。"""
        rate = Measured(first_pass_rate=1.0, samples=1).rate()
        self.assertLess(rate, 0.7)

    def test_converges_with_many_samples(self):
        rate = Measured(first_pass_rate=0.9, samples=500).rate()
        self.assertGreater(rate, 0.88)

    def test_falls_back_to_prior_without_data(self):
        self.assertAlmostEqual(Measured().rate(), 0.6)


class TestExpectedAttempts(unittest.TestCase):
    def test_perfect_pass_single_attempt(self):
        self.assertAlmostEqual(expected_attempts(1.0), 1.0)

    def test_geometric_series(self):
        # p=0.5 → 1 + 0.5 + 0.25 = 1.75
        self.assertAlmostEqual(expected_attempts(0.5), 1.75)

    def test_truncated_by_max_attempts(self):
        self.assertLessEqual(expected_attempts(0.1), MAX_ATTEMPTS)


class TestEstimate(unittest.TestCase):
    def test_shot_estimate_is_between_base_and_max(self):
        profile = make_profile()
        shot = make_plan().shots[0]
        est = estimate_shot(shot, profile)
        self.assertGreater(est.expected_cny, est.base_cny)
        self.assertLessEqual(est.max_cny, est.base_cny * MAX_ATTEMPTS + 1e-9)

    def test_rejects_unsupported_duration(self):
        profile = make_profile()
        plan = make_plan(duration=7.0)
        with self.assertRaises(PricingError):
            estimate_shot(plan.shots[0], profile)

    def test_plan_interval_is_ordered(self):
        profile = make_profile()
        est = estimate_plan(make_plan(shots=8, duration=5.0), profile)
        self.assertLess(est.min_cny, est.expected_cny)
        self.assertLess(est.expected_cny, est.max_cny)
        self.assertEqual(len(est.shots), 8)

    def test_cheaper_price_lowers_quote(self):
        plan = make_plan()
        cheap = estimate_plan(plan, make_profile(price_per_second=0.3))
        pricey = estimate_plan(plan, make_profile(price_per_second=0.9))
        self.assertLess(cheap.expected_cny, pricey.expected_cny)

    def test_lower_pass_rate_raises_expected_cost(self):
        plan = make_plan()
        good = estimate_plan(plan, make_profile(first_pass_rate=0.9, samples=200))
        bad = estimate_plan(plan, make_profile(first_pass_rate=0.3, samples=200))
        self.assertLess(good.expected_cny, bad.expected_cny)


class TestQuote(unittest.TestCase):
    def test_quote_keeps_snapshot_and_expires(self):
        now = datetime(2026, 11, 18, 10, 0, 0)
        est = estimate_plan(make_plan(), make_profile())
        quote = make_quote(
            est, model_id="kling-test", pricing_version="2026-11-01", now=now
        )
        self.assertEqual(quote.expected_cny, est.expected_cny)
        self.assertTrue(quote.is_valid(now + timedelta(hours=1)))
        self.assertFalse(quote.is_valid(now + timedelta(hours=25)))
        self.assertGreater(quote.spread_cny, 0)

    def test_quote_id_is_unique(self):
        now = datetime(2026, 11, 18, 10, 0, 0)
        est = estimate_plan(make_plan(), make_profile())
        ids = {
            make_quote(est, model_id="m", pricing_version="v1", now=now).quote_id
            for _ in range(20)
        }
        self.assertEqual(len(ids), 20)


class TestBudgetHold(unittest.TestCase):
    def test_hold_then_settle_releases_difference(self):
        hold = BudgetHold(cap_cny=100.0)
        hold.hold(60.0)
        self.assertAlmostEqual(hold.available_cny, 40.0)
        released = hold.settle(45.0)
        self.assertAlmostEqual(released, 15.0)
        self.assertAlmostEqual(hold.spent_cny, 45.0)
        self.assertAlmostEqual(hold.reserved_cny, 0.0)
        self.assertAlmostEqual(hold.available_cny, 55.0)

    def test_hold_over_cap_raises(self):
        hold = BudgetHold(cap_cny=50.0)
        with self.assertRaises(BudgetExceeded):
            hold.hold(60.0)

    def test_settle_over_reservation_raises(self):
        hold = BudgetHold(cap_cny=100.0)
        hold.hold(30.0)
        with self.assertRaises(BudgetExceeded):
            hold.settle(31.0)

    def test_second_hold_counts_against_remaining(self):
        hold = BudgetHold(cap_cny=100.0)
        hold.hold(60.0)
        hold.settle(60.0)
        # 已花 60，剩 40，再冻结 50 应失败
        with self.assertRaises(BudgetExceeded):
            hold.hold(50.0)


class TestRouting(unittest.TestCase):
    def test_choose_cheapest_supported(self):
        cheap = make_profile(model_id="cheap", price_per_second=0.3)
        pricey = make_profile(model_id="pricey", price_per_second=1.2)
        chosen = choose_profile([pricey, cheap], 5.0, region="cn")
        self.assertEqual(chosen.model_id, "cheap")

    def test_choose_respects_region(self):
        cn = make_profile(model_id="cn-only", price_per_second=0.3)
        glob = ModelProfile(
            model_id="global-only",
            provider="x",
            region="global",
            durations=(5.0,),
            resolutions=("1080p",),
            supports_first_frame=True,
            supports_last_frame=True,
            max_multi_ref=1,
            supports_audio=True,
            pricing=PricingRule(kind="per_second", unit_price_cny=0.1),
            measured=Measured(first_pass_rate=0.8, samples=50),
        )
        chosen = choose_profile([cn, glob], 5.0, region="cn")
        self.assertEqual(chosen.model_id, "cn-only")


if __name__ == "__main__":
    unittest.main()
