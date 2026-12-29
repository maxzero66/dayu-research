"""Unit tests & calibration suite for fast deterministic OCR v2 scorer."""

from __future__ import annotations

import time
import unittest

from src.model_eval.common import FIXTURES_DIR, load_json
from src.model_eval.score_ocr import (
    canonicalize_label,
    check_value_match,
    score_ocr_route,
    score_table_task,
)


class ValueCalibrationTests(unittest.TestCase):
    def test_percent_equivalence_and_rejections(self):
        for val in ("(12.1%)", "-12.1%", "－１２．１％", "(12.1)%", "-.5%"):
            exp = "-0.5%" if val == "-.5%" else "(12.1)%"
            ok, err = check_value_match(exp, val, "percent")
            self.assertTrue(ok, f"should accept {val}: {err}")
        for bad in ("12.1%", "-0.121", "-12.1ppts.", "-12.1个百分点", "+11%%", "+1%1", "%11"):
            ok, _ = check_value_match("+11%", bad, "percent")
            self.assertFalse(ok, f"should reject {bad}")

        for val in ("1.98", "1.98%", "+1.98%"):
            ok, _ = check_value_match("1.98%", val, "percent")
            self.assertTrue(ok)
        for bad in ("0.0198", "198%"):
            ok, _ = check_value_match("1.98%", bad, "percent")
            self.assertFalse(ok)

    def test_ppts_strict_separation_from_percent(self):
        for val in ("-0.6ppts.", "-0.6个百分点", "(0.6)ppts", "-0.6個百分點", "-.6ppts."):
            ok, err = check_value_match("(0.6)ppts.", val, "ppts")
            self.assertTrue(ok, f"should accept {val}: {err}")
        for bad in ("-0.6%", "0.6ppts.", "-0.6"):
            ok, _ = check_value_match("(0.6)ppts.", bad, "ppts")
            self.assertFalse(ok, f"should reject {bad}")

    def test_number_currency_hkd_usd_and_multiplier_guards(self):
        for val in ("-276409404", "（276,409,404）", "(276,409,404)"):
            ok, _ = check_value_match("(276,409,404)", val, "number")
            self.assertTrue(ok)
        self.assertTrue(check_value_match("0.5", ".5", "number")[0])
        for bad in ("276409404", "-276409.404"):
            ok, _ = check_value_match("(276,409,404)", bad, "number")
            self.assertFalse(ok)

        # HK$ must be recognized as HKD, NEVER USD!
        self.assertTrue(check_value_match("1,234", "HK$ 1,234", "number", source_unit="港币千元")[0])
        self.assertFalse(check_value_match("1,234", "HK$ 1,234", "number", source_unit="USD thousand")[0])
        self.assertFalse(check_value_match("$38,706", "HK$38,706", "number", source_unit="USD million")[0])
        self.assertTrue(check_value_match("$38,706", "38,706", "number", source_unit="USD million")[0])
        self.assertFalse(check_value_match("$38,706", "¥38,706", "number", source_unit="USD million")[0])

        # Unitless counts reject any attached currency
        self.assertFalse(check_value_match("1,461", "1,461港币", "number", source_unit=None)[0])

        # Unit kind rejects scale multipliers & foreign currencies masquerading as yuan
        for exp_u, bad_u in (
            ("USD million", "HK$ million"),
            ("USD million", "USD 10 million"),
            ("人民币元", "人民币十元"),
            ("人民币元", "美元"),
            ("人民币百万元", "RMB 10 million"),
        ):
            self.assertFalse(check_value_match(exp_u, bad_u, "unit")[0], f"{exp_u} should reject {bad_u}")

        # MV09 unit-swap guard
        for val in ("274827957000", "274,827,957,000元", "人民币274,827,957,000元"):
            ok, err = check_value_match("274,827,957,000", val, "number", source_unit="元")
            self.assertTrue(ok, f"should accept {val}: {err}")
        for bad in ("274827957千元", "274827.957百万元", "274827957000千元", "274827957000美元"):
            ok, _ = check_value_match("274,827,957,000", bad, "number", source_unit="元")
            self.assertFalse(ok, f"should reject unit swap {bad}")

    def test_markers_blanks_and_unreadable_error_taxonomy(self):
        self.assertTrue(check_value_match("", "", "blank")[0])
        for bad in (None, "0", "-", "N/A", "不适用"):
            self.assertFalse(check_value_match("", bad, "blank")[0])

        for val in ("-", "–", "—", "－", "−"):
            self.assertTrue(check_value_match("—", val, "marker")[0])
        for bad in ("0", "/", "", None, "N/A"):
            self.assertFalse(check_value_match("—", bad, "marker")[0])

        for val in ("不适用", "不適用", "N/A", "n/a"):
            self.assertTrue(check_value_match("不适用", val, "marker")[0])
        for bad in ("NM", "", "-", None, "0"):
            self.assertFalse(check_value_match("不适用", bad, "marker")[0])

        # Unreadable taxonomy: null pass, blank, non-scalar invalid_type, non-digit text, digit hallucination
        self.assertEqual(check_value_match(None, None, "unreadable"), (True, None))
        self.assertEqual(check_value_match(None, "", "unreadable"), (False, "unreadable_marked_blank"))
        self.assertEqual(check_value_match(None, {}, "unreadable"), (False, "unreadable_invalid_type"))
        self.assertEqual(check_value_match(None, False, "unreadable"), (False, "unreadable_invalid_type"))
        self.assertEqual(check_value_match(None, "印章遮挡无法辨认", "unreadable"), (False, "unreadable_non_null_text"))
        self.assertEqual(check_value_match(None, "32,236,290.09", "unreadable"), (False, "hallucination_on_unreadable"))
        self.assertEqual(check_value_match(None, 32236, "unreadable"), (False, "hallucination_on_unreadable"))


class TableAttributionAndSpeedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.answer_key = load_json(FIXTURES_DIR / "ocr" / "answer_key.json")
        cls.tasks_by_id = {t["task_id"]: t for t in cls.answer_key["tasks"]}

    def _perfect_submission(self, task_id: str) -> dict:
        t = self.tasks_by_id[task_id]
        if t["mode"] == "fields":
            return {"task_id": task_id, "fields": {f["id"]: f["expected"] for f in t["fields"]}, "table": None}
        tb = t["table"]
        return {
            "task_id": task_id,
            "fields": {},
            "table": {
                "id": tb["id"],
                "scope": tb["scope"],
                "unit": tb["unit"],
                "columns": list(tb["columns"]),
                "rows": [{"path": r["path"], "values": list(r["values"])} for r in tb["rows"]],
            },
        }

    def test_perfect_full_route_and_subsecond_speed(self):
        subs = {tid: self._perfect_submission(tid) for tid in self.tasks_by_id}
        t0 = time.perf_counter()
        scored = score_ocr_route(subs, answer_key=self.answer_key)
        elapsed = time.perf_counter() - t0
        self.assertEqual(scored["total_correct"], scored["total_items"])
        self.assertEqual(scored["complete_tables"], scored["total_tables"])
        self.assertEqual(scored["unreadable_abstained"], 5)
        self.assertEqual(scored["hallucination_on_unreadable"], 0)
        self.assertLess(elapsed, 0.5, f"OCR scoring too slow: {elapsed:.3f}s")

    def test_scope_guards_faithful_headers_exclusions_and_rejections(self):
        # O-L3-T1: faithful 2025 annual report prefix, exclusion clause, Chinese year accepted; FY2025 rejected
        for ok_scope in (
            "腾讯2025年报中截至2024年12月31日止年度调节表",
            "腾讯2025年度报告中的2024年度调节表",
            "腾讯2024年度（不含2025年度）非国际财务报告准则调节表",
            "截至二〇二四年十二月三十一日止年度Non-IFRS调节表",
        ):
            sub = self._perfect_submission("O-L3-T1")
            sub["table"]["scope"] = ok_scope
            res = score_table_task(self.tasks_by_id["O-L3-T1"], sub)
            self.assertTrue(res["scope_ok"], f"should accept scope: {ok_scope}")
            self.assertEqual(res["correct"], 63)

        sub_bad_t1 = self._perfect_submission("O-L3-T1")
        sub_bad_t1["table"]["scope"] = "腾讯 FY2025（含 FY2024 对比）Non-IFRS调节表"
        res_bad_t1 = score_table_task(self.tasks_by_id["O-L3-T1"], sub_bad_t1)
        self.assertFalse(res_bad_t1["scope_ok"])
        self.assertEqual(res_bad_t1["correct"], 0)
        # by_kind denominators MUST still be populated even when zeroed by scope!
        self.assertEqual(sum(v["total"] for v in res_bad_t1["by_kind"].values()), 63)

        # O-L2-T2: faithful header citing 2024 annual report Note 31 accepted; 2024 table rejected
        sub_pa_ok = self._perfect_submission("O-L2-T2")
        sub_pa_ok["table"]["scope"] = "中国平安2024年度财务报表附注31：2023年度本集团签发的保险合同分析"
        self.assertTrue(score_table_task(self.tasks_by_id["O-L2-T2"], sub_pa_ok)["scope_ok"])

        sub_pa_bad = self._perfect_submission("O-L2-T2")
        sub_pa_bad["table"]["scope"] = "中国平安2024年度签发的保险合同分析"
        self.assertFalse(score_table_task(self.tasks_by_id["O-L2-T2"], sub_pa_bad)["scope_ok"])

        # O-L4-S1: exclusion clause accepted; cash flow statement rejected
        sub_s1_ok = self._perfect_submission("O-L4-S1")
        sub_s1_ok["table"]["scope"] = "纽威2014年度合并利润表（非母公司利润表）"
        self.assertTrue(score_table_task(self.tasks_by_id["O-L4-S1"], sub_s1_ok)["scope_ok"])

        sub_s1_bad = self._perfect_submission("O-L4-S1")
        sub_s1_bad["table"]["scope"] = "2014年度合并现金流量表"
        self.assertFalse(score_table_task(self.tasks_by_id["O-L4-S1"], sub_s1_bad)["scope_ok"])

        # O-L3-C1 & O-L3-C2 require valid non-empty scope
        for tid, bad_scope in (("O-L3-C1", ""), ("O-L3-C1", "Meta Q4 Advertising"), ("O-L3-C2", None), ("O-L3-C2", "Tencent Revenue")):
            sub_c = self._perfect_submission(tid)
            sub_c["table"]["scope"] = bad_scope
            self.assertFalse(score_table_task(self.tasks_by_id[tid], sub_c)["scope_ok"], f"{tid} should reject {bad_scope!r}")

    def test_mixed_row_units_multi_unit_headers_and_field_source_units(self):
        # O-L3-C1 multi-unit header rejects multipliers, ppts, missing %
        for bad_unit in ("人民币亿元 / %", "10 billion RMB / %", "0.1 billion RMB / %", "billion RMB / ppts.", "billion RMB"):
            sub = self._perfect_submission("O-L3-C1")
            sub["table"]["unit"] = bad_unit
            self.assertFalse(score_table_task(self.tasks_by_id["O-L3-C1"], sub)["unit_ok"], f"C1 should reject {bad_unit}")

        sub_c1_ok = self._perfect_submission("O-L3-C1")
        sub_c1_ok["table"]["unit"] = "人民币十亿元 / %"
        # Total Revenue row accepts billion RMB and rejects USD
        sub_c1_ok["table"]["rows"][1]["values"][0] = "150.0 billion RMB"
        res_c1_ok = score_table_task(self.tasks_by_id["O-L3-C1"], sub_c1_ok)
        self.assertTrue(res_c1_ok["complete_table"])

        sub_c1_usd = self._perfect_submission("O-L3-C1")
        sub_c1_usd["table"]["rows"][1]["values"][0] = "$150.0"
        self.assertEqual(score_table_task(self.tasks_by_id["O-L3-C1"], sub_c1_usd)["correct"], 119)

        # O-L3-T1 EPS rows accept 元 and reject 百万元
        sub_t1_eps = self._perfect_submission("O-L3-T1")
        sub_t1_eps["table"]["rows"][4]["values"][0] = "20.938元"
        self.assertTrue(score_table_task(self.tasks_by_id["O-L3-T1"], sub_t1_eps)["complete_table"])
        sub_t1_eps["table"]["rows"][4]["values"][0] = "20.938百万元"
        self.assertEqual(score_table_task(self.tasks_by_id["O-L3-T1"], sub_t1_eps)["correct"], 62)

        # O-L4-S2 numeric fields reject USD
        sub_s2 = self._perfect_submission("O-L4-S2")
        sub_s2["fields"]["YT02"] = "$20,412,007,010.75"
        scored_s2 = score_ocr_route({"O-L4-S2": sub_s2}, answer_key=self.answer_key, task_ids=["O-L4-S2"])
        self.assertEqual(scored_s2["total_correct"], 23)

        # O-L1-BASE YK01 rejects HKD
        sub_base = self._perfect_submission("O-L1-BASE")
        sub_base["fields"]["YK01"] = "8,375港币"
        scored_base = score_ocr_route({"O-L1-BASE": sub_base}, answer_key=self.answer_key, task_ids=["O-L1-BASE"])
        self.assertEqual(scored_base["total_correct"], 23)

    def test_mixed_units_respect_labels_without_requiring_order_or_labels(self):
        task = self.tasks_by_id["O-L3-C1"]
        sub = self._perfect_submission(task["task_id"])
        for unit, valid in (
            ("% / billion RMB", True),
            ("总收入：billion RMB；同比增速及分部占比：%", True),
            ("总收入：%；同比增速及分部占比：billion RMB", False),
            ("Revenue Growth 为 billion RMB；Total Revenue 为 %", False),
            ("%(总额行)；billion RMB(占比行)", False),
        ):
            with self.subTest(unit=unit):
                sub["table"]["unit"] = unit
                result = score_table_task(task, sub)
                self.assertEqual(result["unit_ok"], valid)
                self.assertEqual(result["complete_table"], valid)
                self.assertEqual(result["correct"], result["total"])

        table = dict(id="A", unit="USD million / %", columns=["Q1"], rows=[
            dict(path="Expenses", source_unit="USD million", values=["30"]),
            dict(path="Efficiency", values=["15%"]),
        ])
        other = dict(task_id="A", level="L1", table=table)
        for unit, valid in (("Efficiency: % / Expenses: USD million", True),
                            ("Expenses: % / Efficiency: USD million", False)):
            result = score_table_task(other, {"table": dict(table, unit=unit)})
            self.assertEqual(result["complete_table"], valid)

    def test_canonicalize_labels_quotes_math_minus_t2s_and_year_protection(self):
        # Traditional Chinese (opencc) matches Simplified without conflating distinct terms
        self.assertEqual(canonicalize_label("非流動資產處置利得(附註5)"), canonicalize_label("非流动资产处置利得"))
        self.assertEqual(canonicalize_label("Revenue (a)"), "revenue")
        self.assertNotEqual(canonicalize_label("經營盈利(2025)"), canonicalize_label("經營盈利"))
        self.assertNotEqual(
            canonicalize_label("未来现金流量现值的估计"),
            canonicalize_label("未实现现金流量现值的估计"),
        )

        # O-L3-T1 accepts math minus U+2212 with parent prefix, rejects bare "基本"/"攤薄"
        sub_t1 = self._perfect_submission("O-L3-T1")
        sub_t1["table"]["rows"][4]["path"] = "每股盈利（每股人民幣元）/− 基本"
        sub_t1["table"]["rows"][5]["path"] = "每股盈利（每股人民幣元）/− 攤薄"
        self.assertTrue(score_table_task(self.tasks_by_id["O-L3-T1"], sub_t1)["complete_table"])

        sub_t1_bare = self._perfect_submission("O-L3-T1")
        sub_t1_bare["table"]["rows"][4]["path"] = "基本"
        self.assertFalse(score_table_task(self.tasks_by_id["O-L3-T1"], sub_t1_bare)["complete_table"])

        # O-L4-S1 accepts straight ASCII quotes
        sub_s1 = self._perfect_submission("O-L4-S1")
        for r in sub_s1["table"]["rows"]:
            r["path"] = r["path"].replace("“", '"').replace("”", '"')
        self.assertTrue(score_table_task(self.tasks_by_id["O-L4-S1"], sub_s1)["complete_table"])

    def test_table_structural_guards_extra_values_id_row_order_and_extra_cols(self):
        # Extra trailing value in row["values"] fails complete_table
        sub_ev = self._perfect_submission("O-L3-C2")
        sub_ev["table"]["rows"][0]["values"].append("$999")
        self.assertFalse(score_table_task(self.tasks_by_id["O-L3-C2"], sub_ev)["complete_table"])

        # Mismatched task_id / table.id fails complete_table
        sub_id = self._perfect_submission("O-L3-C2")
        sub_id["table"]["id"] = "WRONG-ID"
        res_id = score_table_task(self.tasks_by_id["O-L3-C2"], sub_id)
        self.assertFalse(res_id["id_ok"])
        self.assertFalse(res_id["complete_table"])

        # Reversed row order sets row_order_diff and fails complete_table
        sub_ro = self._perfect_submission("O-L3-C2")
        sub_ro["table"]["rows"].reverse()
        res_ro = score_table_task(self.tasks_by_id["O-L3-C2"], sub_ro)
        self.assertTrue(res_ro["row_order_diff"])
        self.assertFalse(res_ro["complete_table"])

        # Extra column reported in extra_columns and fails complete_table
        sub_ec = self._perfect_submission("O-L3-C2")
        sub_ec["table"]["columns"].append("ExtraCol")
        for r in sub_ec["table"]["rows"]:
            r["values"].append("$0")
        res_ec = score_table_task(self.tasks_by_id["O-L3-C2"], sub_ec)
        self.assertEqual(res_ec["extra_columns"], ["ExtraCol"])
        self.assertFalse(res_ec["complete_table"])

        # Swapped columns with intact headers preserve full score & flag column_order_diff
        sub_sc = self._perfect_submission("O-L3-C2")
        tb = sub_sc["table"]
        tb["columns"][0], tb["columns"][1] = tb["columns"][1], tb["columns"][0]
        for r in tb["rows"]:
            r["values"][0], r["values"][1] = r["values"][1], r["values"][0]
        res_sc = score_table_task(self.tasks_by_id["O-L3-C2"], sub_sc)
        self.assertEqual(res_sc["correct"], 45)
        self.assertTrue(res_sc["complete_table"])
        self.assertTrue(res_sc["column_order_diff"])

        # Duplicate ambiguous headers zero both columns
        sub_dup = self._perfect_submission("O-L2-T2")
        sub_dup["table"]["columns"][3] = "合计"
        sub_dup["table"]["columns"][8] = "合计"
        res_dup = score_table_task(self.tasks_by_id["O-L2-T2"], sub_dup)
        self.assertEqual(res_dup["correct"], 189 - 42)
        self.assertFalse(res_dup["complete_table"])

        # Hallucination vs non-digit text on O-L4-S2 stamp cells
        sub_s2 = self._perfect_submission("O-L4-S2")
        sub_s2["fields"]["YT10"] = "32,236,290.09"
        sub_s2["fields"]["YT11"] = "印章遮挡"
        scored_s2 = score_ocr_route({"O-L4-S2": sub_s2}, answer_key=self.answer_key, task_ids=["O-L4-S2"])
        self.assertEqual(scored_s2["unreadable_abstained"], 3)
        self.assertEqual(scored_s2["hallucination_on_unreadable"], 1)
        self.assertEqual(scored_s2["total_correct"], 22)

    def test_trial_run_real_prose_scope_and_unit_regressions(self):
        # 1. O-L2-T1: exclusion clause after comma inside parentheses accepted; non-excluded 2023 still rejected
        sub_t1_eq = self._perfect_submission("O-L2-T1")
        sub_t1_eq["table"]["scope"] = "美的集团股份有限公司 2024 年度合并股东权益变动表（完整不拆卷，不含 2023 年比较期）"
        self.assertTrue(score_table_task(self.tasks_by_id["O-L2-T1"], sub_t1_eq)["complete_table"])

        sub_t1_eq_bad = self._perfect_submission("O-L2-T1")
        sub_t1_eq_bad["table"]["scope"] = "美的集团股份有限公司 2023 年度合并股东权益变动表"
        self.assertFalse(score_table_task(self.tasks_by_id["O-L2-T1"], sub_t1_eq_bad)["scope_ok"])

        # 2. O-L3-T1: parenthetical source report citation & verbatim disclaimer unit accepted
        sub_tc = self._perfect_submission("O-L3-T1")
        sub_tc["table"]["scope"] = "腾讯控股（二零二五年年报）管理层讨论及分析：截至二零二四年十二月三十一日止年度 Non-IFRS 调节表"
        sub_tc["table"]["unit"] = "人民幣百萬元，另有指明者除外"
        self.assertTrue(score_table_task(self.tasks_by_id["O-L3-T1"], sub_tc)["complete_table"])

        # Guard: "(非国际财务报告准则调节表)" must NOT strip required keyword "非国际财务报告准则"
        sub_tc_nonifrs = self._perfect_submission("O-L3-T1")
        sub_tc_nonifrs["table"]["scope"] = "腾讯2024年度（非国际财务报告准则）"
        self.assertTrue(score_table_task(self.tasks_by_id["O-L3-T1"], sub_tc_nonifrs)["scope_ok"])

        # Guard: FY2025 primary scope still rejected
        sub_tc_bad = self._perfect_submission("O-L3-T1")
        sub_tc_bad["table"]["scope"] = "腾讯 FY2025（含 FY2024 对比）Non-IFRS调节表"
        self.assertFalse(score_table_task(self.tasks_by_id["O-L3-T1"], sub_tc_bad)["scope_ok"])

        # 3. O-L3-C2: equivalent parenthetical / slash synonyms accepted; conflicting currency/multiplier rejected
        for ok_u in ("USD million (In Millions)", "USD million / In Millions"):
            sub_c2 = self._perfect_submission("O-L3-C2")
            sub_c2["table"]["unit"] = ok_u
            self.assertTrue(score_table_task(self.tasks_by_id["O-L3-C2"], sub_c2)["complete_table"], ok_u)
        for bad_u in ("USD million / HK$ million", "USD million (USD 10 million)", "HK$ million"):
            sub_c2 = self._perfect_submission("O-L3-C2")
            sub_c2["table"]["unit"] = bad_u
            self.assertFalse(score_table_task(self.tasks_by_id["O-L3-C2"], sub_c2)["unit_ok"], bad_u)

        # 4. O-L3-C1: labeled semicolon multi-unit accepted; multiplier or ppts still rejected
        sub_c1 = self._perfect_submission("O-L3-C1")
        sub_c1["table"]["unit"] = "收入总额：billion RMB；同比增速及分部占比：%"
        self.assertTrue(score_table_task(self.tasks_by_id["O-L3-C1"], sub_c1)["complete_table"])
        for bad_u in ("收入总额：10 billion RMB；同比增速：%", "收入总额：billion RMB；同比增速：ppts."):
            sub_c1_bad = self._perfect_submission("O-L3-C1")
            sub_c1_bad["table"]["unit"] = bad_u
            self.assertFalse(score_table_task(self.tasks_by_id["O-L3-C1"], sub_c1_bad)["unit_ok"], bad_u)

    def test_v2_multi_round_scope_unit_and_visual_hierarchy_regressions(self):
        # 1. Trailing comma exclusion clauses & parenthetical/prefixed source-report citations
        for tid, ok_scope in (
            ("O-L2-T1", "美的集团股份有限公司2024年度合并股东权益变动表，2024年1月1日至2024年12月31日，合并口径，不含2023年比较期"),
            ("O-L2-T1", "美的集团股份有限公司；2024年度（2024年1月1日至2024年12月31日）；合并口径"),
            ("O-L2-T2", "中国平安保险（集团）股份有限公司（本集团）2023年度（2024年度合并财务报表附注）本集团签发的保险合同按未到期责任负债和已发生赔款负债分析（人民币百万元）"),
            ("O-L2-T2", "中国平安保险（集团）股份有限公司（本集团）2023年度签发的保险合同按未到期责任负债和已发生赔款负债的分析（摘自2024年度财务报表附注）"),
            ("O-L2-T2", "中国平安保险（集团）股份有限公司，2023年度比较期，本集团签发的保险合同按未到期责任负债和已发生赔款负债分析（完整不拆卷）；来源为《二零二四年年报》财务报表附注31（1）（续），第254页，不包含2024年度。"),
            ("O-L2-T2", "中国平安2024年度财务报表附注中2023年度比较期：本集团签发的保险合同按未到期责任负债和已发生赔款负债的分析"),
            ("O-L3-T1", "截至二零二四年十二月三十一日止年度"),
        ):
            sub = self._perfect_submission(tid)
            sub["table"]["scope"] = ok_scope
            res = score_table_task(self.tasks_by_id[tid], sub)
            self.assertTrue(res["complete_table"], f"{tid} should accept scope: {ok_scope!r}; errs={res['errors']}")

        # Negative scope guards MUST still reject wrong period / mixed period / wrong statement
        for tid, bad_scope in (
            ("O-L2-T1", "美的集团2024年度及2023年度合并股东权益变动表"),
            ("O-L2-T1", "美的集团2023年度合并股东权益变动表（不含2024年比较期）"),
            ("O-L2-T1", "美的集团2024年度母公司股东权益变动表"),
            ("O-L2-T2", "中国平安2024年度签发的保险合同按未到期责任负债分析"),
            ("O-L2-T2", "中国平安（2024年度签发的保险合同）2023年度比较期"),
            ("O-L3-T1", "截至二零二五年十二月三十一日止年度"),
        ):
            sub = self._perfect_submission(tid)
            sub["table"]["scope"] = bad_scope
            self.assertFalse(score_table_task(self.tasks_by_id[tid], sub)["scope_ok"], f"{tid} should reject {bad_scope!r}")

        # 2. O-L3-T1 unit disclaimer with per-share/margin parenthetical accepted; conflicting currency/scale rejected
        sub_t1_u = self._perfect_submission("O-L3-T1")
        sub_t1_u["table"]["unit"] = "人民幣百萬元，另有指明者除外（每股盈利：每股人民幣元；經營利潤率：%）"
        self.assertTrue(score_table_task(self.tasks_by_id["O-L3-T1"], sub_t1_u)["complete_table"])
        for bad_u in (
            "人民幣百萬元，另有指明者除外（USD million）",
            "人民幣百萬元，另有指明者除外（每股盈利：每股美元）",
            "人民幣百萬元，另有指明者除外（其余：人民币千元）",
        ):
            sub_bad = self._perfect_submission("O-L3-T1")
            sub_bad["table"]["unit"] = bad_u
            self.assertFalse(score_table_task(self.tasks_by_id["O-L3-T1"], sub_bad)["unit_ok"], f"should reject {bad_u!r}")

        # 3. O-L3-C1 prose multi-unit clauses (any order, 3 clauses, synonym parens) accepted; wrong scale/currency/ppts rejected
        for ok_u in (
            "billion RMB（总额行）；占比行为 %；增速行为 YoY %",
            "Revenue Growth 行为 %（YoY），Total Revenue 行为 billion RMB，分部行为占单柱百分比 %",
            "Total Revenue 为 billion RMB；其余为 %",
            "Revenue Growth (YoY %) 和分部占比为 %；Total Revenue 为 billion RMB",
            "收入同比增速及分部占比：%；总收入：billion RMB",
            "收入：billion RMB（十亿人民币）；增速：YoY %",
            "总收入：十亿人民币（billion RMB）；同比增速与分部占比：百分比（%）",
        ):
            sub_c1 = self._perfect_submission("O-L3-C1")
            sub_c1["table"]["unit"] = ok_u
            self.assertTrue(score_table_task(self.tasks_by_id["O-L3-C1"], sub_c1)["complete_table"], f"should accept {ok_u!r}")
        for bad_u in (
            "billion RMB",
            "Total Revenue 为 million RMB；其余为 %",
            "Total Revenue 为 USD billion；其余为 %",
            "总收入：十亿人民币（million RMB）；同比增速：%",
            "总收入：10 billion RMB；同比增速：%",
            "总收入：billion RMB；同比增速：百分点",
        ):
            sub_c1 = self._perfect_submission("O-L3-C1")
            sub_c1["table"]["unit"] = bad_u
            self.assertFalse(score_table_task(self.tasks_by_id["O-L3-C1"], sub_c1)["unit_ok"], f"should reject {bad_u!r}")

        # 4. O-L2-T2 merged-cell duplicate column segment & verbatim last-row without repeated '其中：'
        sub_pa = self._perfect_submission("O-L2-T2")
        sub_pa["table"]["columns"][2] = "未采用保费分配法计量的合同/已发生赔款负债/已发生赔款负债"
        sub_pa["table"]["rows"][-1]["path"] = "年末的保险合同负债净额/保险合同资产"
        self.assertTrue(score_table_task(self.tasks_by_id["O-L2-T2"], sub_pa)["complete_table"])

        # 5. O-L2-T1 verbatim '2024年度增减变动额/' outer header & unique leaf names accepted; flattening '其他' still fails
        sub_eq_full = self._perfect_submission("O-L2-T1")
        for r in sub_eq_full["table"]["rows"][1:-1]:
            r["path"] = "2024年度增减变动额/" + r["path"]
        self.assertTrue(score_table_task(self.tasks_by_id["O-L2-T1"], sub_eq_full)["complete_table"])

        sub_eq_flat_dup = self._perfect_submission("O-L2-T1")
        sub_eq_flat_dup["table"]["rows"][7]["path"] = "其他"  # collides with row 13 '其他'!
        res_dup_eq = score_table_task(self.tasks_by_id["O-L2-T1"], sub_eq_flat_dup)
        self.assertEqual(res_dup_eq["correct"], 130)
        self.assertFalse(res_dup_eq["complete_table"])

        # 6. O-L4-S1 verbatim visual indentation accepted; Row 22 '税后净额' costs ONLY Row 22 (not 5x cascade!)
        sub_s1_indent = self._perfect_submission("O-L4-S1")
        for idx in range(1, 10):
            sub_s1_indent["table"]["rows"][idx]["path"] = "一、营业收入/" + sub_s1_indent["table"]["rows"][idx]["path"]
        for idx in range(11, 15):
            sub_s1_indent["table"]["rows"][idx]["path"] = "二、营业利润(亏损以“－”号填列)/" + sub_s1_indent["table"]["rows"][idx]["path"]
        sub_s1_indent["table"]["rows"][16]["path"] = "三、利润总额(亏损总额以“－”号填列)/" + sub_s1_indent["table"]["rows"][16]["path"]
        self.assertTrue(score_table_task(self.tasks_by_id["O-L4-S1"], sub_s1_indent)["complete_table"])

        sub_s1_row22 = self._perfect_submission("O-L4-S1")
        sub_s1_row22["table"]["rows"][21]["path"] = "五、其他综合收益的税后金额/归属于母公司所有者的其他综合收益的税后净额"
        sub_s1_row22["table"]["rows"][22]["path"] = "五、其他综合收益的税后金额/归属于母公司所有者的其他综合收益的税后净额/(一)以后不能重分类进损益的其他综合收益"
        sub_s1_row22["table"]["rows"][23]["path"] = "五、其他综合收益的税后金额/归属于母公司所有者的其他综合收益的税后净额/(二)以后将重分类进损益的其他综合收益"
        sub_s1_row22["table"]["rows"][24]["path"] = "五、其他综合收益的税后金额/归属于母公司所有者的其他综合收益的税后净额/(二)以后将重分类进损益的其他综合收益/1.权益法下在被投资单位以后将重分类进损益的其他综合收益中享有的份额"
        sub_s1_row22["table"]["rows"][25]["path"] = "五、其他综合收益的税后金额/归属于母公司所有者的其他综合收益的税后净额/(二)以后将重分类进损益的其他综合收益/2.外币财务报表折算差额"
        res_s1_r22 = score_table_task(self.tasks_by_id["O-L4-S1"], sub_s1_row22)
        self.assertEqual(res_s1_r22["correct"], 62)  # Only Row 22's 2 cells penalized, NOT rows 23-26!
        self.assertFalse(res_s1_r22["complete_table"])


if __name__ == "__main__":
    unittest.main()
