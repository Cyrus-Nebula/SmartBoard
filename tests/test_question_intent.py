"""智学白板 SmartBoard —— AI 答疑「问题意图感知」单元测试（纯逻辑，无 GUI 依赖）。

运行：QT_QPA_PLATFORM=offscreen python3 tests/test_question_intent.py
"""

import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from smartboard.ai_link import (  # noqa: E402
    AITeacher, analyze_board, classify_question, answer_for_intent,
)


# 一块「内容丰富」的板书：2 普通笔迹 + 1 荧光笔 + 1 橡皮 + 1 矩形
_BOARD = {"strokes": [
    {"color": "#1A1A1A", "width": 4, "points": [[0, 0], [100, 0], [100, 80]]},
    {"color": "#E53935", "width": 4, "points": [[0, 0], [0, 80]]},
    {"color": "#FB8C00", "width": 8, "highlighter": True,
     "points": [[10, 20], [60, 20]]},
    {"color": "#1A1A1A", "width": 2, "eraser": True,
     "points": [[5, 5], [15, 5]]},
    {"color": "#1E88E5", "width": 4, "shape": "rect",
     "points": [[200, 0], [300, 100]]},
]}


class TestClassifyQuestion(unittest.TestCase):
    """问题意图分类：关键词命中、优先级、未知问题兜底。"""

    def test_known_intents(self):
        cases = {
            "这里一共多少条笔迹？": "count",
            "画了几条线？": "count",
            "用了什么颜色？": "color",
            "板上有几种颜色": "color",
            "这个图形是什么？": "shape",
            "有几个矩形？": "shape",
            "荧光笔用在哪了？": "highlight",
            "哪里做了高亮标注": "highlight",
            "擦除过几次？": "eraser",
            "板书量够不够？": "amount",
            "帮我总结一下": "summary",
        }
        for q, intent in cases.items():
            self.assertEqual(classify_question(q), intent, "问题：%s" % q)

    def test_shape_priority_over_count(self):
        # 「多少」与「图形」同时出现时，图形意图优先（更具体）
        self.assertEqual(classify_question("这里有多少个图形？"), "shape")

    def test_general_fallback(self):
        for q in ("什么是函数？", "这道题怎么讲？", "直角三角形边长关系？",
                  "", "   ", None, 123):
            self.assertEqual(classify_question(q), "general")

    def test_case_and_whitespace_insensitive(self):
        self.assertEqual(classify_question("  多少条  "), "count")
        self.assertEqual(classify_question("  SUMMARY 总结 "), "summary")


class TestAnswerForIntent(unittest.TestCase):
    """按意图生成针对性回答：内容正确、复用真实统计、None 兜底。"""

    def setUp(self):
        self.stats = analyze_board(_BOARD)

    def test_count(self):
        ans = answer_for_intent("count", self.stats)
        self.assertIn("5 条内容", ans)
        self.assertIn("笔迹 4 条", ans)
        self.assertIn("橡皮修正 1 处", ans)
        self.assertIn("几何图形 1 个", ans)

    def test_color(self):
        ans = answer_for_intent("color", self.stats)
        self.assertIn("种颜色", ans)
        self.assertIn("#e53935", ans)
        self.assertIn("最多", ans)

    def test_shape(self):
        ans = answer_for_intent("shape", self.stats)
        self.assertIn("1 个几何图形", ans)
        self.assertIn("矩形 1 个", ans)

    def test_shape_empty(self):
        ans = answer_for_intent("shape", analyze_board({"strokes": [
            {"color": "#000", "points": [[0, 0]]}]}))
        self.assertIn("没有几何图形", ans)

    def test_highlight(self):
        ans = answer_for_intent("highlight", self.stats)
        self.assertIn("1 处荧光笔高亮", ans)
        none_ans = answer_for_intent("highlight", analyze_board({"strokes": [
            {"color": "#000", "points": [[0, 0]]}]}))
        self.assertIn("尚未使用荧光笔", none_ans)

    def test_eraser(self):
        ans = answer_for_intent("eraser", self.stats)
        self.assertIn("1 处橡皮修正", ans)
        self.assertIn("易错点", ans)

    def test_amount(self):
        ans = answer_for_intent("amount", self.stats)
        self.assertIn("墨迹总长", ans)
        self.assertIn("版面包围盒", ans)

    def test_summary(self):
        ans = answer_for_intent("summary", self.stats)
        self.assertIn("5 条内容", ans)
        self.assertIn("墨迹总长", ans)

    def test_none_fallback(self):
        self.assertIsNone(answer_for_intent("general", self.stats))
        self.assertIsNone(answer_for_intent("count", analyze_board({"strokes": []})))
        self.assertIsNone(answer_for_intent("count", None))
        self.assertIsNone(answer_for_intent("count", "not a dict"))


class TestAskIntegration(unittest.TestCase):
    """端到端：ask() 对可识别问题给出针对性回答，对通用问题逐字不变。"""

    def test_targeted_answer_appended(self):
        ai = AITeacher()
        ans = ai.ask("这里一共多少条笔迹？", "", board=_BOARD)
        self.assertIn("针对你的问题", ans)
        self.assertIn("5 条内容", ans)
        self.assertIn("笔迹 4 条", ans)

    def test_color_question_targeted(self):
        ai = AITeacher()
        ans = ai.ask("用了什么颜色？", "", board=_BOARD)
        self.assertIn("针对你的问题", ans)
        self.assertIn("种颜色", ans)
        self.assertIn("#e53935", ans)

    def test_general_question_no_targeted_section(self):
        ai = AITeacher()
        ans = ai.ask("什么是函数？", "第1条笔迹", board=_BOARD)
        self.assertNotIn("针对你的问题", ans)
        self.assertIn("什么是函数？", ans)
        self.assertIn("5 条内容", ans)  # 既有板面统计仍在

    def test_empty_board_hint_unchanged(self):
        ai = AITeacher()
        ans = ai.ask("这里多少条笔迹？", "(空白白板)", board={"strokes": []})
        self.assertIn("为空", ans)
        self.assertNotIn("针对你的问题", ans)

    def test_remote_stats_still_unchanged(self):
        """意图感知只在本地答疑文本层，不污染远程请求里的 stats 结构。"""
        stats = analyze_board(_BOARD)
        self.assertEqual(stats["total"], 5)
        self.assertEqual(stats["shapes"], 1)
        # 180(折线) + 80 + 50(高亮) + 400(矩形周长)；橡皮不计入板书量
        self.assertAlmostEqual(stats["ink_length"],
                               180.0 + 80.0 + 50.0 + 400.0, places=4)


if __name__ == "__main__":
    unittest.main(verbosity=2)
