"""智学白板 SmartBoard —— AI 答疑「版面感知 + 意图优先级修复」单元测试（纯逻辑，无 GUI 依赖）。

运行：QT_QPA_PLATFORM=offscreen python3 tests/test_layout_intent.py
"""

import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from smartboard.ai_link import (  # noqa: E402
    AITeacher, analyze_board, classify_question, answer_for_intent,
    layout_summary,
)


# 横向铺开的板书（宽远大于高）：3 条笔迹沿 x 轴展开到 400px
_WIDE_BOARD = {"strokes": [
    {"color": "#1A1A1A", "width": 4, "points": [[0, 0], [400, 0], [400, 30]]},
    {"color": "#E53935", "width": 4, "points": [[0, 30], [400, 30]]},
]}
# 纵向铺开的板书（高远大于宽）
_TALL_BOARD = {"strokes": [
    {"color": "#1A1A1A", "width": 4, "points": [[0, 0], [30, 0], [30, 400]]},
    {"color": "#E53935", "width": 4, "points": [[0, 400], [30, 400]]},
]}
# 横纵均衡的板书
_SQUARE_BOARD = {"strokes": [
    {"color": "#1A1A1A", "width": 4, "points": [[0, 0], [200, 0], [200, 200]]},
    {"color": "#E53935", "width": 4, "points": [[0, 0], [0, 200]]},
]}


class TestIntentPriorityFix(unittest.TestCase):
    """回归：问「条数」不得被「板书量」的「写了多少」抢先命中。"""

    def test_count_not_shadowed_by_amount(self):
        # 这是本次修复的核心 bug：旧实现返回 amount（答成板书长度）
        self.assertEqual(classify_question("我写了多少条笔迹？"), "count")
        self.assertEqual(classify_question("写了多少条？"), "count")
        self.assertEqual(classify_question("这里一共多少条笔迹？"), "count")

    def test_amount_keywords_still_work(self):
        # 真正问「篇幅 / 字数」的仍需归 amount，优先级调整不能误伤它们
        self.assertEqual(classify_question("板书量够不够？"), "amount")
        self.assertEqual(classify_question("写了多少字？"), "amount")
        self.assertEqual(classify_question("篇幅够吗？"), "amount")

    def test_targeted_count_answer(self):
        board = {"strokes": [
            {"color": "#000", "points": [[0, 0], [1, 1]]} for _ in range(5)
        ]}
        ans = answer_for_intent(classify_question("我写了多少条笔迹？"),
                                analyze_board(board))
        self.assertIn("5 条内容", ans)
        self.assertIn("笔迹 5 条", ans)
        self.assertNotIn("墨迹总长", ans)


class TestLayoutIntent(unittest.TestCase):
    """版面/布局意图的分类与回答。"""

    def test_classify_layout(self):
        for q in ("版面布局怎么样？", "排版合理吗？", "版式如何？",
                  "内容写在什么位置？", "板书占多大范围？"):
            self.assertEqual(classify_question(q), "layout", "问题：%s" % q)

    def test_more_specific_intents_win(self):
        # 含「图形 / 高亮」等更具体关键词时不应被 layout 抢走
        self.assertEqual(classify_question("这个图形的版面布局？"), "shape")
        self.assertEqual(classify_question("高亮标注的位置？"), "highlight")

    def test_answer_wide_board(self):
        ans = answer_for_intent("layout", analyze_board(_WIDE_BOARD))
        self.assertIn("400 × 30", ans)
        self.assertIn("偏横向铺开", ans)

    def test_answer_tall_board(self):
        ans = answer_for_intent("layout", analyze_board(_TALL_BOARD))
        self.assertIn("偏纵向铺开", ans)

    def test_answer_balanced_board(self):
        ans = answer_for_intent("layout", analyze_board(_SQUARE_BOARD))
        self.assertIn("横纵比例均衡", ans)

    def test_empty_board_returns_none(self):
        # 空板统一由空板分支处理，answer_for_intent 返回 None（零回归策略）
        self.assertIsNone(answer_for_intent("layout", analyze_board({"strokes": []})))
        self.assertIsNone(answer_for_intent("layout", None))


class TestLayoutSummaryPure(unittest.TestCase):
    """layout_summary 纯函数：空板/非法 bbox 兜底不抛异常。"""

    def test_empty_and_bad_bbox(self):
        self.assertIn("为空", layout_summary({"empty": True, "bbox": None}))
        self.assertIn("暂无", layout_summary({"empty": False, "bbox": None}))
        self.assertIn("暂无", layout_summary({"empty": False, "bbox": "bad"}))
        self.assertIn("暂无", layout_summary({"empty": False, "bbox": {
            "x": "NaN", "y": 0, "w": 10, "h": 10}}))
        self.assertIn("暂无", layout_summary(None))
        self.assertIn("暂无", layout_summary("not a dict"))

    def test_degenerate_size(self):
        ans = layout_summary({"empty": False, "bbox": {
            "x": 5, "y": 6, "w": 0, "h": 0}})
        self.assertIn("附近", ans)
        self.assertIn("尚未展开", ans)

    def test_ratio_boundaries(self):
        # 恰好 2:1 → 横向；1:2 → 纵向；1:1 → 均衡
        self.assertIn("偏横向", layout_summary({"empty": False, "bbox": {
            "x": 0, "y": 0, "w": 200, "h": 100}}))
        self.assertIn("偏纵向", layout_summary({"empty": False, "bbox": {
            "x": 0, "y": 0, "w": 100, "h": 200}}))
        self.assertIn("均衡", layout_summary({"empty": False, "bbox": {
            "x": 0, "y": 0, "w": 100, "h": 100}}))


class TestAskIntegration(unittest.TestCase):
    """端到端：ask() 对版面问题给出针对性回答，既有行为零回归。"""

    def test_layout_question_targeted(self):
        ai = AITeacher()
        ans = ai.ask("版面布局怎么样？", "", board=_WIDE_BOARD)
        self.assertIn("针对你的问题", ans)
        self.assertIn("偏横向铺开", ans)

    def test_general_question_unchanged(self):
        ai = AITeacher()
        ans = ai.ask("什么是函数？", "第1条笔迹", board=_WIDE_BOARD)
        self.assertNotIn("针对你的问题", ans)
        self.assertIn("什么是函数？", ans)

    def test_analyze_board_shape_unchanged(self):
        # 本次改动只增强本地答疑文本，不改 analyze_board / stats 结构
        stats = analyze_board(_SQUARE_BOARD)
        self.assertEqual(stats["total"], 2)
        self.assertEqual(stats["normal"], 2)
        self.assertEqual(stats["shapes"], 0)
        self.assertEqual(stats["bbox"], {"x": 0.0, "y": 0.0, "w": 200.0, "h": 200.0})


if __name__ == "__main__":
    unittest.main(verbosity=2)
