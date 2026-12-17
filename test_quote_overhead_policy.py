import unittest

from estimate_review import Target
from pricing_options import build_options, choice_for, selected
from test_markup_rules import frame
from template_fill_test_v2 import Estimate, Category, LineItem, fill_estimate_v2


class OverheadPolicyTest(unittest.TestCase):
    def source(self, expense=34646):
        df, _ = frame([("工事", 10, "㎡", 4000), ("諸経費", 1, "式", expense)])
        return df.to_dict("records")

    def test_odd_overhead_requires_review_and_total_is_unchanged(self):
        rows = self.source()
        options = build_options(rows, [Target("全体", "全体", "上乗せ額", 0)])
        self.assertIsNone(options["no_discount"])
        with self.assertRaisesRegex(ValueError, "千円単位"):
            selected(options)
        actual = selected(options, choice_for(options, True))
        self.assertEqual(actual["rows"][1]["見積金額"], 35000)
        self.assertEqual(actual["totals"]["顧客値引き"], -354)
        self.assertEqual(actual["totals"]["税抜売価"], 74646)
        self.assertEqual(rows[1]["原価金額"], 34646)

    def test_clean_and_negative_overhead_unchanged(self):
        for fee in (35000, -555):
            with self.subTest(fee=fee):
                options = build_options(self.source(fee))
                self.assertEqual(selected(options)["rows"][1]["見積金額"], fee)
                self.assertIsNone(options["proposal"])

    def test_fixed_odd_overhead_cannot_be_overridden(self):
        rows = self.source()
        rows[1]["単価固定"] = True
        options = build_options(rows)
        self.assertIsNone(options["proposal"])
        self.assertIn("固定", options["proposal_error"])

    def test_export_guard_prevents_fractional_hundreds_overhead(self):
        for rate, ok in ((34200, False), (35000, True)):
            row = LineItem(name="諸経費", qty=1, unit="式", unit_price=rate, amount=rate)
            quote = Estimate(vendor="", customer="テスト様", project_name="テスト工事",
                             issue_date="2026年1月1日", valid_days="30日",
                             categories=[Category("諸経費", [row], summary_only=True)], pour_layout=True)
            out = fill_estimate_v2(quote, save_to_disk=False)
            self.assertEqual(out.ok, ok, out.errors)
            if not ok:
                self.assertIsNone(out.pdf_data)
                self.assertIsNone(out.data)


if __name__ == "__main__":
    unittest.main()
