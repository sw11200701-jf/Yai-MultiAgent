"""Deterministic regression for user-visible comparisons in the workbench."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source/api/services/api"))
from app.answer_checks import comparison_notes


class Comparisons(unittest.TestCase):
    def test_distinct_bounds(self):
        s = "核对置换后规模 8600 万元不超过批件上限 8800 万元、常规线 8000 万元及硬上限 9000 万元"
        self.assertEqual(comparison_notes(s), ["8600 万元大于8000 万元，请核对原文中“不超过”的适用范围。"])
        self.assertEqual(comparison_notes("8,600万元超过常规线8,000万元，未超过批件上限8,800万元。"), [])

    def test_units_and_precision(self):
        for s in ("0.85亿元小于8,000万元", "5.0%高于5％", "-9万元大于2万元", "1元 ≥ 0.01 万元",
                  "差额，700元没有超过600元", "**3.25%** 低于 **3.20%**"):
            self.assertEqual(len(comparison_notes(s)), 1, s)

    def test_not_a_direct_claim(self):
        for s in ("授权1000万元，常规线800万元", "5%高于3万元", "200元不超过甲100元和乙120元之和",
                  "3000元不超过2000元+3000元", "5万元低于\n10元", "5万元/年低于4万元", "2万元高于|3万元|",
                  "3 万元是否超过 4 亿元人民币吗？",
                  "3.5万元比限额低于2000元", "100元高于0元，低于120元", "1.2亿元未超过12000万元"):
            self.assertEqual(comparison_notes(s), [], s)

    def test_bound(self):
        self.assertEqual(len(comparison_notes("".join(f"{k}元大于2000元。" for k in range(1000)))), 3)
        self.assertEqual(comparison_notes("1"*12000 + "0元大于1元"), [])


if __name__ == "__main__":
    unittest.main()
