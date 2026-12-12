"""智学白板 SmartBoard —— AI 答疑「笔触/线宽感知」单元测试（纯逻辑，无 GUI 依赖）。

覆盖：
- _normalize_width：线宽归一的容错（int/float/字符串/非法值）；
- analyze_board：widths 线宽分布 + natural_count 自然笔计数（仅非橡皮、老文件零回归）；
- classify_question：pen 意图关键词命中与优先级、通用问题零回归；
- answer_for_intent：pen 回答（有/无线宽、有/无自然笔）、空板兜底；
- AITeacher.ask：端到端针对性回答，通用问题逐字不变。

运行：QT_QPA_PLATFORM=offscreen python3 tests/test_pen_intent.py
"""

import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from smartboard.ai_link import (  # noqa: E402
    AITeacher, analyze_board, classify_question, answer_for_intent, _normalize_width,
)


# 一块含 2 种线宽、1 条自然笔、1 条橡皮的板书
_BOARD = {"strokes": [
    {"color": "#1A1A1A", "width": 4, "points": [[0, 0], [100, 0], [100, 80]]},
    {"color": "#E53935", "width": 8, "points": [[0, 0], [0, 80]],
     "half_widths": [2.0, 2.0]},
    {"color": "#1A1A1A", "width": 4, "points": [[5, 5], [15, 5]]},
    {"color": "#1A1A1A", "width": 2, "eraser": True, "points": [[5, 5], [15, 5]]},
]}


class TestNormalizeWidth(unittest.TestCase):
    """线宽归一：合法值转正整数，非法值返回 None。"""

    def test_valid(self):
        self.assertEqual(_normalize_width(4), 4)
        self.assertEqual(_normalize_width(6.0), 6)
        self.assertEqual(_normalize_width("8"), 8)
        self.assertEqual(_normalize_width("3.7"), 4)  # round

    def test_invalid(self):
        for v in (None, 0, -1, -3.5, "", "abc", True, False,
                  float("nan"), float("inf"), [], {}):
            self.assertIsNone(_normalize_width(v), "输入：%r" % (v,))


class TestAnalyzeBoardPenStats(unittest.TestCase):
    """analyze_board 的线宽分布与自然笔统计：口径为「仅非橡皮笔迹」。"""

    def test_widths_and_natural(self):
        stats = analyze_board(_BOARD)
        # 橡皮 width=2 被排除；4px 两条、8px 一条
        self.assertEqual(stats["widths"], {4: 2, 8: 1})
        self.assertEqual(stats["natural_count"], 1)

    def test_old_board_zero_regression(self):
        # 老白板所有笔迹无 half_widths、有 width —— natural_count 应为 0，
        # 且既有字段（total/normal/eraser/colors）完全不受影响。
        old = {"strokes": [
            {"color": "#000", "width": 4, "points": [[0, 0], [10, 10]]},
            {"color": "#f00", "width": 4, "points": [[1, 1], [9, 9]]},
        ]}
        stats = analyze_board(old)
        self.assertEqual(stats["natural_count"], 0)
        self.assertEqual(stats["widths"], {4: 2})
        self.assertEqual(stats["total"], 2)
        self.assertEqual(stats["normal"], 2)
        self.assertEqual(len(stats["colors"]), 2)

    def test_missing_and_bad_width_skipped(self):
        board = {"strokes": [
            {"color": "#000", "points": [[0, 0], [1, 1]]},        # 无 width
            {"color": "#000", "width": "bad", "points": [[0, 0]]},  # 非法 width
            {"color": "#000", "width": 5, "points": [[0, 0]]},
        ]}
        self.assertEqual(analyze_board(board)["widths"], {5: 1})

    def test_empty_board(self):
        stats = analyze_board({"strokes": []})
        self.assertEqual(stats["widths"], {})
        self.assertEqual(stats["natural_count"], 0)
        self.assertTrue(stats["empty"])


class TestClassifyPen(unittest.TestCase):
    """pen 意图关键词命中、优先级，以及通用问题逐字不变。"""

    def test_pen_keywords(self):
        cases = ("用了多粗的笔？", "线宽是多少", "笔画粗细", "笔触如何",
                 "自然笔用了几处？", "这笔有没有变宽")
        for q in cases:
            self.assertEqual(classify_question(q), "pen", "问题：%s" % q)

    def test_no_conflict_with_other_intents(self):
        # 更具体/更靠前的意图不受影响
        self.assertEqual(classify_question("用了什么颜色？"), "color")
        self.assertEqual(classify_question("这个图形是什么？"), "shape")
        self.assertEqual(classify_question("版面布局如何？"), "layout")
        self.assertEqual(classify_question("擦除过几次？"), "eraser")
        self.assertEqual(classify_question("这里多少条笔迹？"), "count")

    def test_general_unchanged(self):
        for q in ("什么是函数？", "这道题怎么讲？", "", "   ", None, 123):
            self.assertEqual(classify_question(q), "general")


class TestAnswerPen(unittest.TestCase):
    """pen 意图回答：有/无线宽、有/无自然笔、空板兜底。"""

    def setUp(self):
        self.stats = analyze_board(_BOARD)

    def test_pen_with_natural(self):
        ans = answer_for_intent("pen", self.stats)
        self.assertIn("2 种线宽", ans)
        self.assertIn("4px", ans)
        self.assertIn("8px", ans)
        self.assertIn("最常用 4px", ans)
        self.assertIn("1 条为自然笔", ans)

    def test_pen_without_natural(self):
        board = {"strokes": [{"color": "#000", "width": 6,
                              "points": [[0, 0], [1, 1]]}]}
        ans = answer_for_intent("pen", analyze_board(board))
        self.assertIn("1 种线宽", ans)
        self.assertIn("6px", ans)
        self.assertNotIn("自然笔", ans)

    def test_pen_no_width_info(self):
        # stats 缺失 widths 字段（如旧 context-only 路径）时安全兜底
        ans = answer_for_intent("pen", {"empty": False, "total": 1})
        self.assertIn("尚未记录笔画线宽", ans)

    def test_empty_board(self):
        self.assertIsNone(answer_for_intent("pen", analyze_board({"strokes": []})))
        self.assertIsNone(answer_for_intent("pen", None))


class TestAskIntegration(unittest.TestCase):
    """端到端：ask() 对线宽问题给出针对性回答，通用问题逐字不变。"""

    def test_pen_question_targeted(self):
        ans = AITeacher().ask("用了多粗的笔？", "", board=_BOARD)
        self.assertIn("针对你的问题", ans)
        self.assertIn("2 种线宽", ans)
        self.assertIn("1 条为自然笔", ans)

    def test_general_question_no_targeted(self):
        ans = AITeacher().ask("什么是函数？", "第1条笔迹", board=_BOARD)
        self.assertNotIn("针对你的问题", ans)
        self.assertIn("什么是函数？", ans)
        self.assertIn("共 4 条内容", ans)  # 既有板面统计仍在

    def test_empty_board_hint_unchanged(self):
        ans = AITeacher().ask("用了多粗的笔？", "(空白白板)", board={"strokes": []})
        self.assertIn("为空", ans)
        self.assertNotIn("针对你的问题", ans)


if __name__ == "__main__":
    unittest.main(verbosity=2)
