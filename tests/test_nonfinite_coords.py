"""智学白板 SmartBoard —— AI 板面统计「脏坐标免疫」单元测试（纯逻辑，无 GUI 依赖）。

背景：Python 的 json.load 默认接受 NaN / Infinity / -Infinity 非标准字面量，
外部生成或轻微损坏的白板文件可能带入非有限坐标。若不在解析源头拦下，这些值
会经 float() 混入点序列，把 bbox / 墨迹长度污染成 nan，令 AI 答疑输出
「nan 场景像素」等荒谬结果，误导师生。

覆盖：
- _finite_point：脏点（NaN/inf/非法类型）一律返回 None，正常有限点保留；
- analyze_board / shape_stroke_length / _polyline_length：含脏点的笔迹、形状、
  橡皮，bbox 与墨迹长度仍为有限值；
- answer_for_intent / board_dict_to_text / AITeacher.ask：脏坐标板面下，回答与
  快照文本均不含 nan/inf 字样；
- 零回归：正常有限坐标的统计与快照保持原值。

运行：QT_QPA_PLATFORM=offscreen python3 tests/test_nonfinite_coords.py
"""

import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from smartboard.ai_link import (  # noqa: E402
    AITeacher, board_dict_to_text, analyze_board, shape_stroke_length,
    answer_for_intent, _finite_point, _polyline_length,
)


# 正常有限坐标板面：一条 0→30→60 的水平线
_CLEAN_BOARD = {"strokes": [
    {"color": "#1a1a1a", "width": 4, "points": [[0, 0], [30, 0], [60, 0]]},
]}

# 脏坐标板面：混入 NaN / inf 的笔迹与矩形形状
_DIRTY_BOARD = {"strokes": [
    {"color": "#1a1a1a", "width": 4,
     "points": [[0, 0], [float("nan"), 10], [60, 40]]},
    {"color": "#e53935", "width": 4, "shape": "rect",
     "points": [[0, 0], [float("inf"), 0], [50, 50]]},
]}


class TestFinitePoint(unittest.TestCase):
    """纯函数：脏点一律 None，有限点原样保留。"""

    def test_finite_points_preserved(self):
        self.assertEqual(_finite_point([1, 2]), (1.0, 2.0))
        self.assertEqual(_finite_point((3.5, -4)), (3.5, -4.0))

    def test_nonfinite_rejected(self):
        nan, inf = float("nan"), float("inf")
        for p in ([nan, 0], [0, inf], [-inf, 1], [nan, inf]):
            self.assertIsNone(_finite_point(p))

    def test_malformed_rejected(self):
        for p in (None, 42, [1], ["x", 0], "bad"):
            self.assertIsNone(_finite_point(p))


class TestStatsImmuneToNonFinite(unittest.TestCase):
    """源头加固：脏坐标不污染 bbox / 墨迹长度 / 形状周长。"""

    def test_bbox_and_ink_finite(self):
        stats = analyze_board(_DIRTY_BOARD)
        self.assertTrue(math_isfinite(stats["ink_length"]))
        bbox = stats["bbox"]
        self.assertIsNotNone(bbox)
        for k in ("x", "y", "w", "h"):
            self.assertTrue(math_isfinite(bbox[k]), k)

    def test_polyline_skips_dirty(self):
        self.assertEqual(_polyline_length([[0, 0], [float("nan"), 5], [10, 0]]), 10.0)
        self.assertEqual(_polyline_length([[float("inf"), 0], [1, 1]]), 0.0)

    def test_shape_perimeter_finite(self):
        # 脏点被忽略后首尾对角点为 (0,0) 与 (0,80)，矩形周长 = 2×(0+80) = 160
        pts = [[0, 0], [float("nan"), 50], [0, 80]]
        self.assertAlmostEqual(shape_stroke_length("rect", pts), 160.0)

    def test_mixed_board_with_eraser_finite(self):
        board = {"background": "#1e1e1e", "strokes": [
            {"color": "#1a1a1a", "width": 4,
             "points": [[0, 0], [float("nan"), 10], [50, 0]]},
            {"color": "#e53935", "width": 4, "shape": "ellipse",
             "points": [[0, 0], [float("inf"), 10], [40, 30]]},
            {"color": "#ffffff", "width": 8, "eraser": True,
             "points": [[float("nan"), 0], [20, 20]]},
        ]}
        stats = analyze_board(board)
        self.assertTrue(math_isfinite(stats["ink_length"]))
        for k in ("x", "y", "w", "h"):
            self.assertTrue(math_isfinite(stats["bbox"][k]), k)


class TestAnswersNoNaN(unittest.TestCase):
    """端到端：脏坐标板面下，快照与各意图回答不含 nan/inf 字样。"""

    def test_snapshot_clean(self):
        txt = board_dict_to_text(_DIRTY_BOARD)
        self.assertNotIn("nan", txt)
        self.assertNotIn("inf", txt)

    def test_all_intents_clean(self):
        stats = analyze_board(_DIRTY_BOARD)
        for intent in ("amount", "layout", "summary", "count", "shape",
                       "completeness", "pen", "color"):
            ans = answer_for_intent(intent, stats)
            if ans:
                self.assertNotIn("nan", ans, intent)
                self.assertNotIn("inf", ans, intent)

    def test_teacher_ask_clean(self):
        teacher = AITeacher()
        for q in ("写了多少板书", "版面布局怎么样", "总结一下", "完整吗"):
            ans = teacher.ask(q, board=_DIRTY_BOARD)
            self.assertNotIn("nan", ans, q)
            self.assertNotIn("inf", ans, q)


class TestNoRegression(unittest.TestCase):
    """零回归：正常有限坐标的统计与快照保持原值。"""

    def test_clean_board_stats_unchanged(self):
        stats = analyze_board(_CLEAN_BOARD)
        self.assertAlmostEqual(stats["ink_length"], 60.0)
        self.assertEqual(stats["bbox"], {"x": 0.0, "y": 0.0, "w": 60.0, "h": 0.0})
        self.assertEqual(stats["total"], 1)
        self.assertEqual(stats["colors"], {"#1a1a1a": 1})

    def test_clean_snapshot_unchanged(self):
        txt = board_dict_to_text(_CLEAN_BOARD)
        self.assertIn("第1条笔迹", txt)
        self.assertIn("(0,0)", txt)
        self.assertIn("(60,0)", txt)


def math_isfinite(v):
    """用标准库 math.isfinite 判定（Python 3.2+，兼容 3.7）。"""
    import math
    return math.isfinite(v)


if __name__ == "__main__":
    unittest.main(verbosity=2)
