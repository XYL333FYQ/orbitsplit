"""Offline unit tests: money math, policy, invoice, replay protection."""

import unittest

from orbitsplit.policy import (
    BudgetPolicy,
    PolicyViolation,
    invoice_memo_hash,
    split_stroops,
    stroops_to_xlm,
    xlm_to_stroops,
)
from orbitsplit.server import PaidReportService
from orbitsplit.store import ReplayStore


class TestMoney(unittest.TestCase):
    def test_roundtrip(self):
        for text in ["0", "1", "2.5", "0.0000001", "10000", "3.1415926"]:
            self.assertEqual(stroops_to_xlm(xlm_to_stroops(text)), text)

    def test_rejects_bad_amounts(self):
        for bad in ["", "-1", "1.00000001", "abc", "1.2.3"]:
            with self.assertRaises(ValueError):
                xlm_to_stroops(bad)

    def test_split_exact_with_remainder(self):
        parts = split_stroops(101, [9000, 1000])
        self.assertEqual(sum(parts), 101)
        self.assertEqual(parts, [91, 10])

    def test_split_three_way(self):
        parts = split_stroops(xlm_to_stroops("10"), [5000, 3000, 2000])
        self.assertEqual([stroops_to_xlm(p) for p in parts], ["5", "3", "2"])

    def test_split_rejects_bad_weights(self):
        with self.assertRaises(ValueError):
            split_stroops(100, [9000, 999])
        with self.assertRaises(ValueError):
            split_stroops(0, [10000])

    def test_memo_hash_stable_and_distinct(self):
        self.assertEqual(len(invoice_memo_hash("a")), 32)
        self.assertEqual(invoice_memo_hash("a"), invoice_memo_hash("a"))
        self.assertNotEqual(invoice_memo_hash("a"), invoice_memo_hash("b"))


class TestPolicy(unittest.TestCase):
    def setUp(self):
        self.policy = BudgetPolicy(
            max_per_payment_stroops=xlm_to_stroops("5"),
            max_total_stroops=xlm_to_stroops("12"),
            allowlist=frozenset({"GPROVIDER", "GPLATFORM"}),
        )

    def test_per_payment_cap(self):
        with self.assertRaises(PolicyViolation):
            self.policy.check("GPROVIDER", xlm_to_stroops("5.0000001"))

    def test_allowlist(self):
        with self.assertRaises(PolicyViolation):
            self.policy.check("GSTRANGER", xlm_to_stroops("1"))

    def test_split_cannot_dodge_cap(self):
        with self.assertRaises(PolicyViolation):
            self.policy.check_split(
                ["GPROVIDER", "GPLATFORM"],
                [xlm_to_stroops("4"), xlm_to_stroops("4")],
            )

    def test_total_budget(self):
        self.policy.record(xlm_to_stroops("10"))
        with self.assertRaises(PolicyViolation):
            self.policy.check("GPROVIDER", xlm_to_stroops("3"))
        self.policy.check("GPROVIDER", xlm_to_stroops("2"))  # exactly fits


class FakeClient:
    def __init__(self, verdict=True):
        self.verdict = verdict

    def verify_split_payment(self, tx_hash, invoice_id, expected):
        return self.verdict


class TestPaidService(unittest.TestCase):
    def make(self, verdict=True):
        return PaidReportService(
            FakeClient(verdict), "GPROVIDER", "GPLATFORM",
            price_stroops=xlm_to_stroops("2.5"), provider_bps=9000,
            invoice_id="report-test",
        )

    def test_invoice_legs_sum_to_price(self):
        inv = self.make().invoice()
        legs = [xlm_to_stroops(leg["amount_xlm"]) for leg in inv["split"]]
        self.assertEqual(sum(legs), xlm_to_stroops("2.5"))
        self.assertEqual(inv["split"][0]["amount_xlm"], "2.25")
        self.assertEqual(inv["split"][1]["amount_xlm"], "0.25")

    def test_redeem_then_replay_blocked(self):
        svc = self.make()
        status, _ = svc.redeem("a"*64)
        self.assertEqual(status, 200)
        status, body = svc.redeem("a"*64)
        self.assertEqual(status, 409)
        self.assertEqual(body["error"], "payment_already_redeemed")

    def test_unverified_payment_stays_402(self):
        status, body = self.make(verdict=False).redeem("b"*64)
        self.assertEqual(status, 402)
        self.assertEqual(body["error"], "payment_not_verified")


class TestReplayStore(unittest.TestCase):
    def test_claim_once(self):
        store = ReplayStore()
        self.assertTrue(store.claim("c" * 64, "inv-1"))
        self.assertFalse(store.claim("c" * 64, "inv-1"))
        self.assertTrue(store.contains("c" * 64))
        self.assertEqual(store.count(), 1)

    def test_persists_across_reopen(self):
        import os, tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "replay.db")
            ReplayStore(path).claim("d" * 64, "inv-2")
            self.assertTrue(ReplayStore(path).contains("d" * 64))

    def test_invalid_tx_hash_rejected(self):
        svc = PaidReportService(
            FakeClient(True), "GPROVIDER", "GPLATFORM",
            price_stroops=xlm_to_stroops("2.5"), invoice_id="report-test",
        )
        status, body = svc.redeem("not-a-hash")
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "invalid_tx_hash")


if __name__ == "__main__":
    unittest.main()
