"""智学白板 SmartBoard —— AI 答疑「板书完整性自查」单元测试（纯逻辑，无 GUI 依赖）。

覆盖：
- completeness_check：已具备/待补充清单、空板与非 dict 兜底、非法字段容错、
  NaN 容错、不修改 stats、确定性、可读性提醒；
- classify_question：completeness 关键词命中、既有意图零回归、general 兜底零回归；
- answer_for_intent：完整性针对性回答、空板/非法 stats 兜底、既有意图不受影响；
- AITeacher.ask 端到端：针对性回答追加、通用问题逐字零回归、stats 结构零污染。

运行：QT_QPA_PLATFORM=offscreen python3 tests/test_completeness_intent.py
"""

import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from smartboard.ai_link import (  # noqa: E402
    AITeacher, analyze_board, classify_question, answer_for_intent,
    completeness_check,
)


# 要素较齐全的板书：主体 + 图形 + 高亮 + 多色 + 橡皮纠错（默认白板、无低对比）
_FULL_BOARD = {"strokes": [
    {"color": "#1a1a1a", "width": 4, "points": [[0, 0], [120, 0], [120, 80]]},
    {"color": "#e53935", "width": 4, "points": [[10, 10], [90, 90]]},
    {"color": "#1e88e5", "width": 6, "points": [[20, 40], [100, 40]],
     "highlighter": True},
    {"color": "#000000", "width": 4, "points": [[30, 30], [130, 130]],
     "shape": "rect"},
    {"color": "#ffffff", "width": 8, "points": [[40, 40], [80, 80]],
     "eraser": True},
]}

# 只有一条短笔迹的板书：缺图形 / 高亮 / 多色
_SPARSE_BOARD = {"strokes": [
    {"color": "#1a1a1a", "width": 4, "points": [[0, 0], [50, 0]]},
]}

# 黑板背景 + 深色旧笔迹：存在低对比，应附可读性提醒
_LOWCONTRAST_BOARD = {"background": "#1e1e1e", "strokes": [
    {"color": "#1a1a1a", "width": 4, "points": [[0, 0], [100, 0]]},
]}


class TestCompletenessCheck(unittest.TestCase):
    """纯函数：教学要素自查清单。"""

    def test_full_board_all_elements_present(self):
        ans = completeness_check(analyze_board(_FULL_BOARD))
        self.assertIn("板书主体", ans)
        self.assertIn("几何图示", ans)
        self.assertIn("重点高亮", ans)
        self.assertIn("多色分层", ans)
        self.assertIn("易错点标注", ans)
        self.assertIn("各教学要素较齐全", ans)
        self.assertNotIn("建议补充", ans)

    def test_sparse_board_suggests_missing(self):
        ans = completeness_check(analyze_board(_SPARSE_BOARD))
        self.assertIn("已具备板书主体", ans)
        self.assertIn("建议补充", ans)
        self.assertIn("几何图示", ans)
        self.assertIn("重点高亮", ans)
        self.assertIn("多色分层", ans)

    def test_low_contrast_appends_reminder(self):
        ans = completeness_check(analyze_board(_LOWCONTRAST_BOARD))
        self.assertIn("对比度偏低", ans)
        self.assertIn("投影前", ans)

    def test_no_low_contrast_no_reminder(self):
        ans = completeness_check(analyze_board(_FULL_BOARD))
        self.assertNotIn("对比度偏低", ans)

    def test_empty_and_invalid_stats(self):
        for stats in (None, {"empty": True}, "bad", 42):
            ans = completeness_check(stats)
            self.assertIn("为空", ans)

    def test_bare_dict_safe_fallback(self):
        # 无 empty 字段的空 dict 属边缘输入：走"尚未形成主体"兜底，不抛异常
        ans = completeness_check({})
        self.assertIn("尚未形成可辨认的板书主体", ans)

    def test_invalid_fields_safe_fallback(self):
        # 关键字段为非数值字符串：不抛异常，返回兜底句
        bad = {"empty": False, "normal": "x", "ink_length": 10}
        ans = completeness_check(bad)
        self.assertIn("暂无可做完整性自查", ans)

    def test_nan_values_treated_as_missing(self):
        stats = {
            "empty": False, "normal": 1, "ink_length": float("nan"),
            "shapes": 0, "highlighted": 0, "eraser": 0, "colors": {},
            "low_contrast": float("nan"),
        }
        ans = completeness_check(stats)
        self.assertIn("建议补充板书主体内容", ans)
        self.assertNotIn("对比度偏低", ans)

    def test_inf_ink_treated_as_missing(self):
        # 非有限墨迹长度（±inf）与 NaN 同口径：不能误判为"板书主体已具备"，
        # 否则脏数据会让教师以为已有完整讲解主体而漏掉提示。
        for bad_ink in (float("inf"), float("-inf")):
            stats = {
                "empty": False, "normal": 1, "ink_length": bad_ink,
                "shapes": 0, "highlighted": 0, "eraser": 0, "colors": {},
                "low_contrast": 0,
            }
            ans = completeness_check(stats)
            self.assertIn("建议补充板书主体内容", ans, "ink=%r" % bad_ink)
            self.assertNotIn("已具备板书主体", ans, "ink=%r" % bad_ink)

    def test_infinite_low_contrast_safe(self):
        # low_contrast 为 inf 时 int() 抛 OverflowError，已按 0 兜底，不误报提醒
        stats = {
            "empty": False, "normal": 1, "ink_length": 100.0,
            "shapes": 1, "highlighted": 1, "eraser": 0,
            "colors": {"#aabbcc": 1, "#ddeeff": 1},
            "low_contrast": float("inf"),
        }
        ans = completeness_check(stats)
        self.assertNotIn("对比度偏低", ans)

    def test_does_not_mutate_stats(self):
        stats = analyze_board(_FULL_BOARD)
        snapshot = dict(stats)
        completeness_check(stats)
        self.assertEqual(stats, snapshot)

    def test_deterministic(self):
        stats = analyze_board(_FULL_BOARD)
        self.assertEqual(completeness_check(stats), completeness_check(stats))


class TestClassifyCompleteness(unittest.TestCase):
    """意图分类：命中新意图，既有意图与 general 零回归。"""

    def test_completeness_keywords(self):
        for q in ("这块板书完整吗？", "要素齐全吗", "帮我自查一下板书",
                  "教学要素还缺什么", "讲解到位吗", "板书全不全"):
            self.assertEqual(classify_question(q), "completeness", "问题：%s" % q)

    def test_existing_intents_unchanged(self):
        cases = {
            "这里一共多少条笔迹？": "count",
            "用了什么颜色？": "color",
            "这个图形是什么？": "shape",
            "帮我总结一下": "summary",
            "板书量够不够？": "amount",
            "擦除过几次？": "eraser",
            "看不清怎么办": "contrast",
            "版面布局怎么样": "layout",
            "用了多粗的笔": "pen",
            "背景是什么颜色": "background",
            "哪里做了高亮标注": "highlight",
        }
        for q, intent in cases.items():
            self.assertEqual(classify_question(q), intent, "问题：%s" % q)

    def test_general_fallback_unchanged(self):
        for q in ("什么是函数？", "这道题怎么讲？", "直角三角形边长关系？",
                  "", "   ", None, 123):
            self.assertEqual(classify_question(q), "general")

    def test_case_and_whitespace_insensitive(self):
        self.assertEqual(classify_question("  完整性自查  "), "completeness")


class TestAnswerForIntentCompleteness(unittest.TestCase):
    """按意图回答：完整性回答正确，其它意图不受影响。"""

    def test_completeness_answer(self):
        ans = answer_for_intent("completeness", analyze_board(_SPARSE_BOARD))
        self.assertIn("完整性自查", ans)
        self.assertIn("建议补充", ans)

    def test_empty_stats_returns_none(self):
        self.assertIsNone(answer_for_intent("completeness", {"empty": True}))
        self.assertIsNone(answer_for_intent("completeness", None))


class TestAskEndToEnd(unittest.TestCase):
    """端到端：AITeacher.ask 追加针对性回答，通用问题零回归，stats 零污染。"""

    def setUp(self):
        self.teacher = AITeacher()

    def test_targeted_answer_appended(self):
        ans = self.teacher.ask("这块板书完整吗？", board=_SPARSE_BOARD)
        self.assertIn("针对你的问题：", ans)
        self.assertIn("完整性自查", ans)
        self.assertIn("建议补充", ans)

    def test_general_question_unchanged(self):
        board = _SPARSE_BOARD
        ans = self.teacher.ask("什么是函数？", board=board)
        self.assertNotIn("针对你的问题：", ans)
        self.assertIn("[本地教学助手] 收到问题：什么是函数？", ans)

    def test_stats_structure_not_polluted(self):
        stats = analyze_board(_FULL_BOARD)
        before = set(stats.keys())
        self.teacher.ask("要素齐全吗", board=_FULL_BOARD)
        self.assertEqual(set(analyze_board(_FULL_BOARD).keys()), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
