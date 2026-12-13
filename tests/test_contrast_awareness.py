"""智学白板 SmartBoard —— AI 答疑「笔迹/背景对比度（可读性）感知」单元测试。

纯逻辑，无 GUI 依赖（ai_link 模块不导入 Qt）。覆盖：
- WCAG 对比度公式：黑白=21、同色=1、对称、非法颜色=None；
- background_color_of：缺省/非法回退白板、hex 归一；
- count_low_contrast_strokes：黑板深色笔命中、白板零回归、排除橡皮/荧光笔、
  非法阈值兜底、颜色分布；
- analyze_board：新增 background / low_contrast / low_contrast_colors 字段，
  老文件（无 background）零回归；
- classify_question：contrast 意图命中、通用问题零回归；
- answer_for_intent：contrast 回答（有/无低对比）、空板兜底；
- board_dict_to_text：默认白板零回归（不出现对比度提示）、黑板追加提示；
- AITeacher.ask：端到端可读性提醒。

运行：QT_QPA_PLATFORM=offscreen python3 tests/test_contrast_awareness.py
"""

import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from smartboard.ai_link import (  # noqa: E402
    AITeacher, analyze_board, classify_question, answer_for_intent,
    board_dict_to_text, contrast_ratio, relative_luminance,
    background_color_of, count_low_contrast_strokes,
    DEFAULT_BACKGROUND, LOW_CONTRAST_RATIO,
)


class TestContrastRatio(unittest.TestCase):
    """WCAG 相对亮度与对比度比值（纯函数）。"""

    def test_black_white_is_21(self):
        self.assertAlmostEqual(contrast_ratio("#000000", "#ffffff"), 21.0, places=1)

    def test_same_color_is_1(self):
        self.assertAlmostEqual(contrast_ratio("#123456", "#123456"), 1.0, places=6)

    def test_symmetric(self):
        a, b = "#e53935", "#1e1e1e"
        self.assertAlmostEqual(contrast_ratio(a, b), contrast_ratio(b, a), places=9)

    def test_short_hex_and_case(self):
        # #FFF 等价于 #ffffff
        self.assertAlmostEqual(contrast_ratio("#fff", "#000"), 21.0, places=1)

    def test_invalid_returns_none(self):
        for c in (None, "", "oops", "# GG", 123, [], "#12345"):
            self.assertIsNone(contrast_ratio(c, "#ffffff"), "输入：%r" % (c,))

    def test_luminance_range_and_invalid(self):
        self.assertAlmostEqual(relative_luminance("#000000"), 0.0, places=6)
        self.assertAlmostEqual(relative_luminance("#ffffff"), 1.0, places=6)
        # 注意 "bad" 是合法 3 位 hex（展开为 #bbaadd），须用真正非法串
        self.assertIsNone(relative_luminance("xyz"))


class TestBackgroundColor(unittest.TestCase):
    """背景色解析：缺省/非法回退白板，合法值归一。"""

    def test_default_white(self):
        self.assertEqual(background_color_of({}), DEFAULT_BACKGROUND)
        self.assertEqual(background_color_of({"strokes": []}), DEFAULT_BACKGROUND)
        self.assertEqual(background_color_of(None), DEFAULT_BACKGROUND)

    def test_normalize(self):
        self.assertEqual(background_color_of({"background": "#1E1E1E"}), "#1e1e1e")
        self.assertEqual(background_color_of({"background": "#FFF"}), "#ffffff")

    def test_invalid_falls_back(self):
        self.assertEqual(background_color_of({"background": "not-a-color"}),
                         DEFAULT_BACKGROUND)


class TestLowContrastCount(unittest.TestCase):
    """低对比笔迹统计（核心：黑板深色旧笔迹看不清）。"""

    def setUp(self):
        # 黑板背景 + 深色旧笔迹（约 1.1:1，明显看不清）
        self.board = {"background": "#1E1E1E", "strokes": [
            {"color": "#1A1A1A", "width": 4, "points": [[0, 0], [10, 10]]},
            {"color": "#EEEEEE", "width": 4, "points": [[20, 0], [30, 10]]},  # 浅色，可辨
        ]}

    def test_dark_board_hits_dark_ink(self):
        count, colors = count_low_contrast_strokes(self.board)
        self.assertEqual(count, 1)
        self.assertEqual(colors, {"#1a1a1a": 1})

    def test_same_ink_on_white_board_is_safe(self):
        # 同一条深色笔迹放到白板上对比度约 18:1，不触发（零回归关键）
        dark_only = {"background": "#1E1E1E", "strokes": [self.board["strokes"][0]]}
        count, colors = count_low_contrast_strokes(
            dark_only, background="#ffffff")
        self.assertEqual(count, 0)
        self.assertEqual(colors, {})

    def test_light_ink_on_white_board_is_detected(self):
        # 反向场景：浅色笔迹在白板上同样看不清，也应被识别
        light_only = {"background": "#ffffff", "strokes": [self.board["strokes"][1]]}
        self.assertEqual(count_low_contrast_strokes(light_only)[0], 1)

    def test_excludes_eraser_and_highlighter(self):
        board = {"background": "#1E1E1E", "strokes": [
            {"color": "#1A1A1A", "eraser": True, "points": [[0, 0], [1, 1]]},
            {"color": "#1A1A1A", "highlighter": True, "points": [[0, 0], [1, 1]]},
        ]}
        self.assertEqual(count_low_contrast_strokes(board)[0], 0)

    def test_skips_invalid_colors(self):
        board = {"background": "#1E1E1E", "strokes": [
            {"color": "bad", "points": [[0, 0], [1, 1]]},
            {"color": None, "points": [[0, 0], [1, 1]]},
        ]}
        self.assertEqual(count_low_contrast_strokes(board)[0], 0)

    def test_invalid_threshold_falls_back(self):
        for th in (None, 0, -1, float("nan"), float("inf"), "bad"):
            count, _ = count_low_contrast_strokes(self.board, threshold=th)
            self.assertEqual(count, 1, "阈值：%r" % (th,))

    def test_configurable_threshold(self):
        # 阈值升到 21 时任何非纯黑白组合都会被标记
        count, _ = count_low_contrast_strokes(self.board, threshold=21.0)
        self.assertEqual(count, 2)

    def test_default_white_board_palette_zero_regression(self):
        # 默认白板 + 全部调色板颜色：最低橙色约 2.4 > 2.0，不应误报
        palette = ["#1A1A1A", "#E53935", "#1E88E5", "#43A047", "#FB8C00", "#8E24AA"]
        board = {"strokes": [
            {"color": c, "points": [[0, 0], [1, 1]]} for c in palette]}
        self.assertEqual(count_low_contrast_strokes(board)[0], 0)


class TestAnalyzeBoardContrast(unittest.TestCase):
    """analyze_board 新增字段且既有字段零回归。"""

    def test_new_fields_present(self):
        st = analyze_board({"strokes": []})
        self.assertEqual(st["background"], DEFAULT_BACKGROUND)
        self.assertEqual(st["low_contrast"], 0)
        self.assertEqual(st["low_contrast_colors"], {})

    def test_existing_fields_unchanged_on_old_file(self):
        board = {"strokes": [
            {"color": "#1A1A1A", "width": 4, "points": [[0, 0], [100, 0]]},
            {"color": "#E53935", "width": 6, "eraser": True, "points": [[0, 0], [5, 5]]},
        ]}
        st = analyze_board(board)
        self.assertEqual(st["total"], 2)
        self.assertEqual(st["normal"], 1)
        self.assertEqual(st["eraser"], 1)
        self.assertEqual(st["low_contrast"], 0)  # 白板深色笔：零回归

    def test_dark_board_stats(self):
        board = {"background": "#1E1E1E", "strokes": [
            {"color": "#1A1A1A", "width": 4, "points": [[0, 0], [10, 10]]},
        ]}
        st = analyze_board(board)
        self.assertEqual(st["background"], "#1e1e1e")
        self.assertEqual(st["low_contrast"], 1)
        self.assertEqual(st["low_contrast_colors"], {"#1a1a1a": 1})


class TestContrastIntent(unittest.TestCase):
    """contrast 意图分类与针对性回答。"""

    def test_classify(self):
        for q in ("投影看不清怎么办", "这些字太淡了", "对比度够吗",
                  "可可读性差", "看不清楚", "辨识度如何"):
            self.assertEqual(classify_question(q), "contrast", "问题：%s" % q)

    def test_general_zero_regression(self):
        for q in ("什么是函数", "讲解这道题", "总结", "用了几种颜色"):
            self.assertNotEqual(classify_question(q), "contrast", "问题：%s" % q)

    def test_answer_with_low_contrast(self):
        st = analyze_board({"background": "#1E1E1E", "strokes": [
            {"color": "#1A1A1A", "width": 4, "points": [[0, 0], [10, 10]]},
        ]})
        ans = answer_for_intent("contrast", st)
        self.assertIn("对比度偏低", ans)
        self.assertIn("看不清", ans)
        self.assertIn("#1e1e1e", ans)

    def test_answer_without_low_contrast(self):
        st = analyze_board({"strokes": [
            {"color": "#1A1A1A", "width": 4, "points": [[0, 0], [10, 10]]},
        ]})
        ans = answer_for_intent("contrast", st)
        self.assertIn("未检测到明显低对比", ans)

    def test_empty_board_returns_none(self):
        self.assertIsNone(answer_for_intent("contrast", analyze_board({})))


class TestTextSnapshot(unittest.TestCase):
    """board_dict_to_text 零回归与可读性概览。"""

    def test_default_board_zero_regression(self):
        board = {"strokes": [
            {"color": "#1A1A1A", "width": 4, "points": [[0, 0], [10, 10]]},
        ]}
        txt = board_dict_to_text(board)
        self.assertNotIn("对比度偏低", txt)
        self.assertNotIn("背景色", txt)

    def test_dark_board_hint(self):
        board = {"background": "#1E1E1E", "strokes": [
            {"color": "#1A1A1A", "width": 4, "points": [[0, 0], [10, 10]]},
        ]}
        txt = board_dict_to_text(board)
        self.assertIn("背景色 #1e1e1e", txt)
        self.assertIn("对比度偏低", txt)


class TestEndToEnd(unittest.TestCase):
    """AITeacher.ask 端到端可读性提醒。"""

    def test_ask_contrast_question(self):
        board = {"background": "#1E1E1E", "strokes": [
            {"color": "#1A1A1A", "width": 4, "points": [[0, 0], [10, 10]]},
            {"color": "#1A1A1A", "width": 4, "points": [[20, 0], [30, 10]]},
        ]}
        ans = AITeacher().ask("投影看不清", board_dict_to_text(board), board=board)
        self.assertIn("针对你的问题", ans)
        self.assertIn("对比度偏低", ans)

    def test_board_suggestion_present(self):
        board = {"background": "#1E1E1E", "strokes": [
            {"color": "#1A1A1A", "width": 4, "points": [[0, 0], [10, 10]]},
        ]}
        ans = AITeacher().ask("这道题怎么讲", board_dict_to_text(board), board=board)
        self.assertIn("投影可能看不清", ans)


if __name__ == "__main__":
    unittest.main(verbosity=2)
