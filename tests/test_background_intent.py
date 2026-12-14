"""智学白板 SmartBoard —— AI 答疑「背景主题感知」单元测试（纯逻辑，无 GUI 依赖）。

覆盖：
- background_label：三种教学主题名翻译 / 自定义背景 / 非法入参兜底；
- classify_question：背景意图关键词命中、优先于 color 意图、对既有意图零回归；
- answer_for_intent：按主题名作答、结合低对比统计给出建议、空板/非法 stats 兜底；
- AITeacher.ask 端到端：针对性回答追加、通用问题逐字零回归、stats 结构不被污染。

运行：QT_QPA_PLATFORM=offscreen python3 tests/test_background_intent.py
"""

import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from smartboard.ai_link import (  # noqa: E402
    AITeacher, analyze_board, classify_question, answer_for_intent,
    background_label,
)


# 默认白板（无 background 字段，老文件口径）
_WHITE_BOARD = {"strokes": [
    {"color": "#1a1a1a", "width": 4, "points": [[0, 0], [100, 0]]},
]}

# 黑板背景 + 一条深色旧笔迹（约 1.1:1，明显低对比）+ 一条白色笔迹
_BLACK_BOARD = {"background": "#1e1e1e", "strokes": [
    {"color": "#1a1a1a", "width": 4, "points": [[0, 0], [100, 0]]},
    {"color": "#ffffff", "width": 4, "points": [[0, 10], [100, 10]]},
]}

# 护眼绿背景
_GREEN_BOARD = {"background": "#e3f0e3", "strokes": [
    {"color": "#1a1a1a", "width": 4, "points": [[0, 0], [100, 0]]},
]}

# 非主题的自定义背景色
_CUSTOM_BOARD = {"background": "#ffe4b5", "strokes": [
    {"color": "#1a1a1a", "width": 4, "points": [[0, 0], [100, 0]]},
]}


class TestBackgroundLabel(unittest.TestCase):
    """背景色 → 主题名翻译：确定性、容错、与三种教学主题一致。"""

    def test_three_themes(self):
        self.assertEqual(background_label("#ffffff"), "白板")
        self.assertEqual(background_label("#1e1e1e"), "黑板")
        self.assertEqual(background_label("#e3f0e3"), "护眼绿")

    def test_color_normalization(self):
        # 与 _normalize_color 同口径：大写 / 简写 / 带引号均归一后再查表
        self.assertEqual(background_label("#FFF"), "白板")
        self.assertEqual(background_label("#1E1E1E"), "黑板")
        self.assertEqual(background_label(" #e3f0e3 "), "护眼绿")

    def test_custom_and_invalid(self):
        self.assertEqual(background_label("#ffe4b5"), "自定义背景 #ffe4b5")
        for bad in (None, "", "not-a-color", 123, {}, "#zzzzzz"):
            self.assertEqual(background_label(bad), "白板", "入参：%r" % (bad,))

    def test_deterministic(self):
        self.assertEqual(background_label("#1e1e1e"), background_label("#1E1E1E"))


class TestClassifyBackgroundIntent(unittest.TestCase):
    """背景提问命中 background；既有意图与通用问题零回归。"""

    def test_background_keywords(self):
        cases = (
            "背景是什么颜色？",
            "当前用的什么底色",
            "这是黑板还是白板？",
            "切到护眼绿了吗",
            "板面背景色是什么",
        )
        for q in cases:
            self.assertEqual(classify_question(q), "background", "问题：%s" % q)

    def test_priority_over_color(self):
        # 「背景是什么颜色」含「颜色」，必须归 background 而非 color
        self.assertEqual(classify_question("背景是什么颜色？"), "background")
        # 纯配色提问仍归 color（零回归）
        self.assertEqual(classify_question("用了几种颜色？"), "color")

    def test_existing_intents_unchanged(self):
        cases = {
            "看不清怎么办？": "contrast",
            "这里多少条笔迹？": "count",
            "帮我总结一下": "summary",
            "用了什么线宽？": "pen",
            "版面布局怎么样？": "layout",
            "有几个矩形？": "shape",
        }
        for q, intent in cases.items():
            self.assertEqual(classify_question(q), intent, "问题：%s" % q)

    def test_general_fallback(self):
        for q in ("什么是函数？", "这道题怎么讲？", "", None, 123):
            self.assertEqual(classify_question(q), "general")


class TestAnswerForBackgroundIntent(unittest.TestCase):
    """按主题名作答，结合低对比统计给出建议；空板/非法输入安全兜底。"""

    def test_default_white(self):
        ans = answer_for_intent("background", analyze_board(_WHITE_BOARD))
        self.assertIn("白板（#ffffff）", ans)
        self.assertIn("未检测到明显低对比", ans)

    def test_blackboard_with_low_contrast(self):
        ans = answer_for_intent("background", analyze_board(_BLACK_BOARD))
        self.assertIn("黑板（#1e1e1e）", ans)
        self.assertIn("对比度偏低", ans)
        self.assertIn("建议切换背景主题", ans)

    def test_green_theme(self):
        ans = answer_for_intent("background", analyze_board(_GREEN_BOARD))
        self.assertIn("护眼绿（#e3f0e3）", ans)

    def test_custom_background_no_duplicated_hex(self):
        ans = answer_for_intent("background", analyze_board(_CUSTOM_BOARD))
        self.assertIn("自定义背景 #ffe4b5", ans)
        self.assertEqual(ans.count("#ffe4b5"), 1)

    def test_empty_and_invalid_stats(self):
        self.assertIsNone(answer_for_intent("background", analyze_board({"strokes": []})))
        self.assertIsNone(answer_for_intent("background", None))
        self.assertIsNone(answer_for_intent("background", "not a dict"))


class TestAskIntegration(unittest.TestCase):
    """端到端：ask() 追加针对性回答；通用问题与 stats 结构零回归。"""

    def setUp(self):
        self.ai = AITeacher()

    def test_targeted_answer_appended(self):
        ans = self.ai.ask("背景是什么颜色？", "", board=_BLACK_BOARD)
        self.assertIn("针对你的问题", ans)
        self.assertIn("黑板（#1e1e1e）", ans)
        self.assertIn("对比度偏低", ans)

    def test_general_question_no_targeted_section(self):
        ans = self.ai.ask("什么是函数？", "", board=_WHITE_BOARD)
        self.assertNotIn("针对你的问题", ans)
        self.assertIn("什么是函数？", ans)

    def test_empty_board_hint_unchanged(self):
        ans = self.ai.ask("背景是什么颜色？", "(空白白板)", board={"strokes": []})
        self.assertIn("为空", ans)
        self.assertNotIn("针对你的问题", ans)

    def test_stats_structure_unchanged(self):
        # 新意图只消费既有 background / low_contrast 字段，不新增、不改 stats 结构
        stats = analyze_board(_BLACK_BOARD)
        self.assertEqual(stats["background"], "#1e1e1e")
        self.assertEqual(stats["low_contrast"], 1)
        self.assertNotIn("background_label", stats)


if __name__ == "__main__":
    unittest.main(verbosity=2)
