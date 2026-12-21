"""智学白板 SmartBoard —— AI 答疑「投影就绪度」意图单元测试（纯逻辑，无 GUI 依赖）。

覆盖：
- projection_readiness：背景主题翻译 / 低对比优先播报 / 版面横纵提醒 / 配色过多
  提醒 / 空板与非 dict / 非法字段与 NaN·inf 兜底 / 不修改入参 / 确定性；
- classify_question：投影场景关键词命中、与 contrast 等既有意图的优先级零回归；
- answer_for_intent：投影意图针对性回答、空板兜底；
- AITeacher.ask 端到端：针对性回答追加、通用问题与既有意图逐字零回归、stats 不被污染。

运行：QT_QPA_PLATFORM=offscreen python3 tests/test_projection_intent.py
"""

import os
import sys
import math
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from smartboard.ai_link import (  # noqa: E402
    AITeacher, analyze_board, classify_question, answer_for_intent,
    projection_readiness,
)


# 默认白板（无 background 字段，老文件口径），一条正常深色笔迹
_WHITE_BOARD = {"strokes": [
    {"color": "#1a1a1a", "width": 4, "points": [[0, 0], [100, 0]]},
]}

# 黑板 + 深色旧笔迹（低对比）
_BLACK_BOARD = {"background": "#1e1e1e", "strokes": [
    {"color": "#1a1a1a", "width": 4, "points": [[0, 0], [100, 0]]},
]}

# 护眼绿 + 正常深色笔迹
_GREEN_BOARD = {"background": "#e3f0e3", "strokes": [
    {"color": "#1a1a1a", "width": 4, "points": [[0, 0], [100, 0]]},
]}


def _stats(board):
    return analyze_board(board)


class TestProjectionReadiness(unittest.TestCase):
    """projection_readiness 纯函数的鲁棒性与内容验证。"""

    def test_empty_and_invalid(self):
        for bad in (None, {}, {"empty": True}, 123, "x", []):
            ans = projection_readiness(bad)
            self.assertIn("白板为空", ans)

    def test_white_board_normal(self):
        ans = projection_readiness(_stats(_WHITE_BOARD))
        self.assertIn("投影就绪度", ans)
        self.assertIn("白板背景", ans)
        self.assertIn("清晰辨认", ans)
        self.assertNotIn("对比度偏低", ans)

    def test_black_board_low_contrast_priority(self):
        ans = projection_readiness(_stats(_BLACK_BOARD))
        self.assertIn("黑板背景", ans)
        self.assertIn("对比度偏低", ans)
        self.assertIn("后排", ans)

    def test_green_board(self):
        ans = projection_readiness(_stats(_GREEN_BOARD))
        self.assertIn("护眼绿背景", ans)

    def test_custom_background(self):
        board = {"background": "#ffe4b5", "strokes": _WHITE_BOARD["strokes"]}
        ans = projection_readiness(_stats(board))
        # 自定义背景描述只出现一次 hex，且不在末尾冗余拼「背景」二字
        self.assertIn("自定义背景 #ffe4b5", ans)
        self.assertEqual(ans.count("#ffe4b5"), 1)

    def test_wide_layout_hint(self):
        st = _stats({"strokes": [{
            "color": "#1a1a1a", "width": 4,
            "points": [[0, 0], [400, 10], [800, 0]],
        }]})
        self.assertIn("横向铺开", projection_readiness(st))

    def test_tall_layout_hint(self):
        st = _stats({"strokes": [{
            "color": "#1a1a1a", "width": 4,
            "points": [[0, 0], [10, 400], [0, 800]],
        }]})
        self.assertIn("纵向铺开", projection_readiness(st))

    def test_balanced_layout_no_hint(self):
        st = _stats({"strokes": [{
            "color": "#1a1a1a", "width": 4,
            "points": [[0, 0], [100, 100]],
        }]})
        ans = projection_readiness(st)
        self.assertNotIn("横向铺开", ans)
        self.assertNotIn("纵向铺开", ans)

    def test_too_many_colors_hint(self):
        colors = ["#1a1a1a", "#e53935", "#1e88e5", "#43a047", "#fb8c00"]
        strokes = [
            {"color": c, "width": 4, "points": [[i * 10, 0], [i * 10 + 5, 5]]}
            for i, c in enumerate(colors)
        ]
        ans = projection_readiness(_stats({"strokes": strokes}))
        self.assertIn("5 种颜色", ans)
        self.assertIn("后排", ans)

    def test_four_colors_no_hint(self):
        colors = ["#1a1a1a", "#e53935", "#1e88e5", "#43a047"]
        strokes = [
            {"color": c, "width": 4, "points": [[i * 10, 0], [i * 10 + 5, 5]]}
            for i, c in enumerate(colors)
        ]
        self.assertNotIn("种颜色", projection_readiness(_stats({"strokes": strokes})))

    def test_invalid_numeric_fields_safe(self):
        base = {"empty": False, "background": "#ffffff", "low_contrast": 0,
                "bbox": {"w": 10, "h": 10}}
        for bad in (float("nan"), float("inf"), -3, "x", None, {}):
            st = dict(base, low_contrast=bad)
            ans = projection_readiness(st)
            self.assertIn("投影就绪度", ans)
            self.assertFalse("nan" in ans or "inf" in ans)
        for bad in (float("nan"), float("inf"), -1, "x", None, []):
            st = dict(base, bbox=bad)
            self.assertIn("投影就绪度", projection_readiness(st))

    def test_nonfinite_bbox_skips_layout_hint(self):
        base = {"empty": False, "background": "#ffffff", "low_contrast": 0}
        for w, h in ((float("nan"), 10), (float("inf"), 10), (100, float("nan"))):
            st = dict(base, bbox={"x": 0, "y": 0, "w": w, "h": h})
            ans = projection_readiness(st)
            self.assertNotIn("铺开", ans)

    def test_invalid_colors_skipped(self):
        st = {"empty": False, "background": "#ffffff", "low_contrast": 0,
              "colors": "not-a-dict", "bbox": {"w": 10, "h": 10}}
        self.assertIn("投影就绪度", projection_readiness(st))

    def test_does_not_mutate_stats(self):
        st = _stats(_BLACK_BOARD)
        before = repr(st)
        projection_readiness(st)
        self.assertEqual(repr(st), before)

    def test_deterministic(self):
        st = _stats(_BLACK_BOARD)
        self.assertEqual(projection_readiness(st), projection_readiness(st))


class TestClassifyProjectionIntent(unittest.TestCase):
    """投影意图关键词命中与既有意图零回归。"""

    def test_projection_keywords(self):
        for q in ("这块板书适合投影吗？", "投影效果怎么样？", "后排能看清吗？",
                  "学生看得清吗？", "适合投屏到大屏吗？", "教室后排看得到吗？",
                  "能投吗", "投影前需要调整吗"):
            self.assertEqual(classify_question(q), "projection", "问题：%s" % q)

    def test_contrast_takes_priority(self):
        # 「投影看不清怎么办」应被 contrast 的「看不清」先命中（contrast 在表中靠前）
        self.assertEqual(classify_question("投影看不清怎么办"), "contrast")
        self.assertEqual(classify_question("投影看不清楚"), "contrast")

    def test_existing_intents_unchanged(self):
        cases = {
            "总结一下": "summary",
            "这块板书完整吗？": "completeness",
            "板上有几种颜色": "color",
            "用了多粗的笔": "pen",
            "有几个矩形？": "shape",
            "版面布局怎么样": "layout",
            "擦除过几次？": "eraser",
            "这里多少条笔迹？": "count",
            "背景是什么颜色": "background",
            "板书量有多大": "amount",
            "荧光笔用在哪了": "highlight",
        }
        for q, expected in cases.items():
            self.assertEqual(classify_question(q), expected, "问题：%s" % q)

    def test_general_fallback_unchanged(self):
        for q in ("什么是函数", "讲解这道题", "", None, 123):
            self.assertNotEqual(classify_question(q), "projection", "问题：%r" % q)

    def test_case_and_whitespace_insensitive(self):
        self.assertEqual(classify_question("  投影效果  "), "projection")


class TestProjectionAnswer(unittest.TestCase):
    """answer_for_intent 分支与 AITeacher.ask 端到端。"""

    def test_answer_for_intent(self):
        ans = answer_for_intent("projection", _stats(_BLACK_BOARD))
        self.assertIn("投影就绪度", ans)
        self.assertIn("后排", ans)

    def test_answer_empty_stats(self):
        self.assertIsNone(answer_for_intent("projection", {"empty": True}))

    def test_ask_appends_targeted_answer(self):
        answer = AITeacher().ask(
            "这块板书适合投影吗？", "白板上下文", board=_BLACK_BOARD)
        self.assertIn("针对你的问题", answer)
        self.assertIn("投影就绪度", answer)

    def test_ask_general_question_unchanged(self):
        # 无法识别的问题不追加「针对你的问题」段落，逐字保持既有行为
        answer = AITeacher().ask("什么是函数？", "白板上下文", board=_WHITE_BOARD)
        self.assertNotIn("针对你的问题", answer)

    def test_ask_existing_intent_unchanged(self):
        answer = AITeacher().ask("用了几种颜色？", "上下文", board=_WHITE_BOARD)
        self.assertIn("种颜色", answer)
        self.assertNotIn("投影就绪度", answer)

    def test_stats_not_polluted(self):
        board = {"strokes": [dict(s) for s in _BLACK_BOARD["strokes"]]}
        before = repr(board)
        AITeacher().ask("能投影吗？", "", board=board)
        self.assertEqual(repr(board), before)


if __name__ == "__main__":
    unittest.main()
