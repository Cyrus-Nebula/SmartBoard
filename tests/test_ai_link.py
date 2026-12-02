"""智学白板 SmartBoard —— AI 教学联动单元测试（纯逻辑 + offscreen 集成）。

运行：QT_QPA_PLATFORM=offscreen python3 tests/test_ai_link.py
"""

import math
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QPointF  # noqa: E402
from PySide6.QtGui import QColor  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from smartboard.whiteboard import WhiteboardScene, Stroke  # noqa: E402
from smartboard.ai_link import (  # noqa: E402
    AITeacher, board_dict_to_text, analyze_board, shape_stroke_length,
)

_QAPP = QApplication.instance() or QApplication([])

# 退出前有序拆除 Qt 对象，规避 PySide6 终析阶段的 bool_dealloc 崩溃。
import atexit
import gc


def _cleanup_qt():
    app = QApplication.instance()
    if app is not None:
        for w in app.topLevelWidgets():
            try:
                w.close()
            except Exception:
                pass
        app.processEvents()
        app.quit()
    gc.collect()


atexit.register(_cleanup_qt)


class TestBoardToText(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(board_dict_to_text({}), "(空白白板)")
        self.assertEqual(board_dict_to_text({"strokes": []}), "(空白白板)")
        self.assertEqual(board_dict_to_text("not a dict"), "(空白白板)")

    def test_strokes_text(self):
        board = {
            "version": 1,
            "strokes": [
                {"color": "#1A1A1A", "width": 4, "eraser": False,
                 "points": [[0, 0], [10, 10], [20, 5]]},
                {"color": "#E53935", "width": 6, "eraser": True,
                 "points": [[1, 1], [9, 9]]},
            ],
        }
        txt = board_dict_to_text(board)
        self.assertIn("第1条笔迹", txt)
        self.assertIn("第2条橡皮擦", txt)
        self.assertIn("#1A1A1A", txt)
        self.assertIn("(0,0)", txt)

    def test_long_stroke_truncated(self):
        board = {"strokes": [{
            "color": "#000", "width": 4, "points": [[i, i] for i in range(20)]}]}
        txt = board_dict_to_text(board)
        self.assertIn("...", txt)  # 长笔迹应被采样截断


class TestAITeacher(unittest.TestCase):
    def test_empty_question(self):
        self.assertEqual(AITeacher().ask("   "), "请先提出一个教学问题。")
        self.assertEqual(AITeacher().ask(""), "请先提出一个教学问题。")

    def test_local_mock_has_question_and_count(self):
        ai = AITeacher()
        board = {"strokes": [
            {"color": "#000", "width": 4, "points": [[0, 0]]},
            {"color": "#111", "width": 4, "points": [[1, 1]]},
        ]}
        ctx = board_dict_to_text(board)
        ans = ai.ask("什么是函数？", ctx)
        self.assertIn("什么是函数？", ans)
        self.assertIn("2", ans)  # 当前白板共 2 条内容

    def test_remote_endpoint_no_network(self):
        # 配置 endpoint 但不可达：应优雅降级到本地答疑，而非崩溃或返回旧桩文案
        ai = AITeacher(endpoint="http://example.invalid/api", api_key="x")
        ans = ai.ask("直角三角形边长关系？", "第1条笔迹")
        self.assertIn("已回退本地答疑", ans)            # 不可达时优雅降级
        self.assertIn("直角三角形边长关系？", ans)      # 仍含原问题
        self.assertNotIn("[远程模式已配置但未启用网络请求]", ans)


class TestAISceneIntegration(unittest.TestCase):
    def test_context_from_real_scene(self):
        scene = WhiteboardScene()
        scene.add_stroke(Stroke(QColor("#1E88E5"), 8, [QPointF(1, 1), QPointF(9, 9)]))
        scene.add_stroke(Stroke(QColor("#43A047"), 3,
                                [QPointF(2, 2), QPointF(8, 2)], eraser=True))
        ctx = board_dict_to_text(scene.to_dict())
        self.assertIn("第1条笔迹", ctx)
        self.assertIn("第2条橡皮擦", ctx)
        self.assertIn("#1e88e5", ctx)
        ans = AITeacher().ask("讲解这道题", ctx)
        self.assertIn("2", ans)


class TestRemoteBackend(unittest.TestCase):
    """验证远程后端已从 no-op 桩升级为真实 HTTP 调用（标准库 urllib）。

    用 monkeypatch 替换底层 _http_post_json，避免真实网络依赖，确定性验证：
    成功响应（JSON / 纯文本 / OpenAI 风格）能正确解析；网络失败能优雅降级。
    """

    def _ai(self, endpoint="https://api.example/ai", api_key="k"):
        return AITeacher(endpoint=endpoint, api_key=api_key)

    def test_remote_success_json_answer(self):
        from unittest import mock
        ai = self._ai()
        with mock.patch("smartboard.ai_link._http_post_json",
                        return_value='{"answer": "勾股定理：a²+b²=c²"}'):
            ans = ai.ask("直角三角形边长关系？", "第1条笔迹")
        self.assertIn("[远程 AI 答疑]", ans)
        self.assertIn("勾股定理", ans)

    def test_remote_success_plain_text(self):
        from unittest import mock
        ai = self._ai()
        with mock.patch("smartboard.ai_link._http_post_json",
                        return_value="这是纯文本答复"):
            ans = ai.ask("什么是函数？", "")
        self.assertIn("[远程 AI 答疑]", ans)
        self.assertIn("这是纯文本答复", ans)

    def test_remote_success_openai_style(self):
        from unittest import mock
        import json as _json
        payload = _json.dumps(
            {"choices": [{"message": {"content": "面积=底×高÷2"}}]})
        ai = self._ai()
        with mock.patch("smartboard.ai_link._http_post_json",
                        return_value=payload):
            ans = ai.ask("三角形面积公式？", "")
        self.assertIn("[远程 AI 答疑]", ans)
        self.assertIn("面积=底×高÷2", ans)

    def test_remote_empty_reply_falls_back(self):
        from unittest import mock
        ai = self._ai()
        with mock.patch("smartboard.ai_link._http_post_json",
                        return_value="   "):
            ans = ai.ask("题目？", "")
        self.assertIn("未返回有效答复", ans)
        self.assertIn("已回退本地答疑", ans)

    def test_remote_failure_falls_back(self):
        from unittest import mock
        ai = self._ai()
        with mock.patch("smartboard.ai_link._http_post_json",
                        side_effect=Exception("network down")):
            ans = ai.ask("题目？", "")
        self.assertIn("已回退本地答疑", ans)
        self.assertIn("network down", ans)
        self.assertIn("题目？", ans)


class TestAnalyzeBoard(unittest.TestCase):
    """验证新增的结构化白板统计（无 GUI 依赖、确定性）。"""

    def test_empty(self):
        s = analyze_board({})
        self.assertTrue(s["empty"])
        self.assertEqual(s["total"], 0)
        self.assertEqual(s["dominant_color"], None)

    def test_counts_normal_and_eraser(self):
        board = {"strokes": [
            {"color": "#1A1A1A", "width": 4, "points": [[0, 0]]},
            {"color": "#E53935", "width": 6, "eraser": False, "points": [[1, 1]]},
            {"color": "#1A1A1A", "width": 2, "eraser": True, "points": [[2, 2]]},
        ]}
        s = analyze_board(board)
        self.assertEqual(s["total"], 3)
        self.assertEqual(s["normal"], 2)
        self.assertEqual(s["eraser"], 1)
        # 仅普通笔迹计入配色：第 3 条是橡皮擦，其颜色不进入 colors
        self.assertEqual(s["colors"].get("#1a1a1a"), 1)
        self.assertEqual(s["colors"].get("#e53935"), 1)
        self.assertEqual(s["dominant_color"], "#1a1a1a")

    def test_three_digit_color_expanded(self):
        board = {"strokes": [{"color": "#FFF", "width": 4, "points": [[0, 0]]}]}
        s = analyze_board(board)
        self.assertEqual(s["colors"].get("#ffffff"), 1)

    def test_invalid_stroke_skipped(self):
        board = {"strokes": ["not a dict",
                             {"color": "#000", "width": 4, "points": [[0, 0]]}]}
        s = analyze_board(board)
        self.assertEqual(s["total"], 1)
        self.assertEqual(s["normal"], 1)


class TestAnalyzeBoardMetrics(unittest.TestCase):
    """验证新增的量化指标：书写量(ink_length) / 版面包围盒(bbox) / 荧光笔数(highlighted)。

    这些都是确定性、纯标准库、无 GUI 依赖的计算，便于单元覆盖。
    """

    def test_ink_length_and_bbox(self):
        # 一条 L 形折线：(0,0)->(3,0)->(3,4)，折线总长 3+4=7，包围盒 3×4
        board = {"strokes": [{
            "color": "#1A1A1A", "width": 4,
            "points": [[0, 0], [3, 0], [3, 4]],
        }]}
        s = analyze_board(board)
        self.assertAlmostEqual(s["ink_length"], 7.0, places=4)
        self.assertEqual(s["bbox"], {"x": 0.0, "y": 0.0, "w": 3.0, "h": 4.0})
        self.assertEqual(s["normal"], 1)
        self.assertEqual(s["highlighted"], 0)
        self.assertEqual(s["eraser"], 0)

    def test_eraser_excluded_from_ink_and_bbox(self):
        # 橡皮擦笔迹不计入板书量与版面（仅普通笔迹计入）
        board = {"strokes": [
            {"color": "#000", "width": 4, "points": [[0, 0], [10, 0]]},
            {"color": "#FFF", "width": 4, "eraser": True,
             "points": [[0, 50], [10, 50]]},
        ]}
        s = analyze_board(board)
        self.assertAlmostEqual(s["ink_length"], 10.0, places=4)
        self.assertEqual(s["bbox"], {"x": 0.0, "y": 0.0, "w": 10.0, "h": 0.0})
        self.assertEqual(s["eraser"], 1)
        self.assertEqual(s["normal"], 1)

    def test_highlighted_counted(self):
        board = {"strokes": [
            {"color": "#000", "width": 4, "points": [[0, 0], [10, 0]]},
            {"color": "#FB8C00", "width": 8, "highlighter": True,
             "points": [[0, 5], [10, 5]]},
        ]}
        s = analyze_board(board)
        self.assertEqual(s["highlighted"], 1)
        self.assertEqual(s["normal"], 2)

    def test_empty_board_no_bbox(self):
        s = analyze_board({"strokes": []})
        self.assertIsNone(s["bbox"])
        self.assertEqual(s["ink_length"], 0.0)


class TestEnrichedLocal(unittest.TestCase):
    """验证本地答疑升级为「板面感知」：依据真实统计给出有针对性的提示。"""

    def test_board_aware_local_answer(self):
        ai = AITeacher()
        board = {"strokes": [
            {"color": "#1A1A1A", "width": 4, "points": [[0, 0]]},
            {"color": "#E53935", "width": 6, "points": [[1, 1]]},
        ]}
        ans = ai.ask("什么是函数？", board_dict_to_text(board), board=board)
        self.assertIn("什么是函数？", ans)
        self.assertIn("2", ans)               # 总条数
        self.assertIn("#1a1a1a", ans)         # 配色被纳入答复
        self.assertIn("#e53935", ans)

    def test_empty_board_local_hint(self):
        ai = AITeacher()
        ans = ai.ask("讲什么？", "(空白白板)", board={"strokes": []})
        self.assertIn("为空", ans)
        self.assertIn("讲什么？", ans)

    def test_eraser_and_colors_in_answer(self):
        ai = AITeacher()
        board = {"strokes": [
            {"color": "#1A1A1A", "width": 4, "points": [[0, 0]]},
            {"color": "#E53935", "width": 6, "points": [[1, 1]]},
            {"color": "#1A1A1A", "width": 2, "eraser": True, "points": [[2, 2]]},
        ]}
        ans = ai.ask("这题怎么讲", board_dict_to_text(board), board=board)
        self.assertIn("橡皮修正", ans)         # 含 1 处橡皮修正
        self.assertIn("2 种颜色", ans)          # 使用 2 种颜色分层标注


class TestRemoteStats(unittest.TestCase):
    """验证远程请求在传入 board 时携带结构化 stats 上下文。"""

    def test_remote_payload_includes_stats(self):
        from unittest import mock

        captured = {}

        def fake_post(url, payload, api_key=None, timeout=8.0):
            captured["payload"] = payload
            return '{"answer": "ok"}'

        ai = AITeacher(endpoint="https://api.example/ai", api_key="k")
        board = {"strokes": [{"color": "#000", "width": 4, "points": [[0, 0]]}]}
        with mock.patch("smartboard.ai_link._http_post_json", side_effect=fake_post):
            ai.ask("q?", board_dict_to_text(board), board=board)
        self.assertIn("stats", captured["payload"])
        self.assertEqual(captured["payload"]["stats"]["total"], 1)
        self.assertEqual(captured["payload"]["stats"]["normal"], 1)


class TestBoardSuggestions(unittest.TestCase):
    """验证本地答疑新增的「板面感知教学建议」：基于量化指标给出可执行下一步动作。"""

    def _ask(self, board):
        ai = AITeacher()
        return ai.ask("这道题怎么讲？", board_dict_to_text(board), board=board)

    def test_sparse_board_suggests_more_content(self):
        # 仅一两条极短笔迹（板书量远低于阈值）→ 建议补充内容
        board = {"strokes": [{"color": "#000", "width": 4,
                              "points": [[0, 0], [10, 0]]}]}
        ans = self._ask(board)
        self.assertIn("板面内容偏少", ans)
        self.assertIn("这道题怎么讲？", ans)

    def test_rich_board_without_highlight_suggests_highlighter(self):
        # 已有 3+ 条内容但未用荧光笔 → 建议用荧光笔突出重点
        board = {"strokes": [
            {"color": "#1A1A1A", "width": 4,
             "points": [[i, 0] for i in range(8)]},
            {"color": "#E53935", "width": 4,
             "points": [[0, i] for i in range(8)]},
            {"color": "#1E88E5", "width": 4,
             "points": [[i, i] for i in range(8)]},
        ]}
        ans = self._ask(board)
        self.assertIn("尚未使用荧光笔", ans)

    def test_board_with_highlight_suggests_focus(self):
        # 已用荧光笔 → 引导聚焦高亮区域
        board = {"strokes": [
            {"color": "#1A1A1A", "width": 4,
             "points": [[i, 0] for i in range(8)]},
            {"color": "#FB8C00", "width": 8, "highlighter": True,
             "points": [[0, i] for i in range(8)]},
        ]}
        ans = self._ask(board)
        self.assertIn("已用荧光笔突出重点", ans)

    def test_eraser_suggests_common_mistake(self):
        # 含橡皮修正 → 提示顺势讲解易错点（建议与基础答复里的计数互补）
        board = {"strokes": [
            {"color": "#1A1A1A", "width": 4, "points": [[0, 0], [10, 0]]},
            {"color": "#FFF", "width": 4, "eraser": True,
             "points": [[0, 5], [10, 5]]},
        ]}
        ans = self._ask(board)
        self.assertIn("橡皮修正", ans)
        self.assertIn("易错点", ans)


class TestShapeBoardStats(unittest.TestCase):
    """几何形状笔迹的板书量统计与快照表达（AI 联动 × 形状工具交叉修复）。

    形状笔迹只存两个对角点，旧实现按折线算长度、快照不提 shape 字段，
    导致画满示意图的板书被 AI 误判为「内容偏少」。本组用例纯标准库逻辑，
    无需 GUI 交互即可验证修复效果与旧行为零回归。
    """

    def test_shape_length_rect(self):
        self.assertAlmostEqual(
            shape_stroke_length("rect", [[0, 0], [100, 100]]), 400.0)
        self.assertAlmostEqual(
            shape_stroke_length("rect", [[5, 5], [35, 45]]), 140.0)
        # 退化：压扁为竖线，闭合轮廓来回约 2×长边
        self.assertAlmostEqual(
            shape_stroke_length("rect", [[0, 0], [0, 100]]), 200.0)

    def test_shape_length_ellipse(self):
        # 正圆：Ramanujan 近似精确退化为 2πr（直径 100 → 100π）
        self.assertAlmostEqual(
            shape_stroke_length("ellipse", [[0, 0], [100, 100]]),
            100.0 * math.pi, places=4)
        ellipse = shape_stroke_length("ellipse", [[0, 0], [30, 40]])
        self.assertGreater(ellipse, 50.0)   # 大于对角点折线长度
        self.assertLess(ellipse, 140.0)     # 小于外接矩形周长

    def test_shape_length_invalid_falls_back(self):
        # 非法 shape / 点数不足：回退旧折线口径，与 analyze_board 原行为一致
        pts = [[0, 0], [3, 0], [3, 4]]
        self.assertAlmostEqual(shape_stroke_length("triangle", pts), 7.0)
        self.assertAlmostEqual(shape_stroke_length("rect", [[1, 2]]), 0.0)
        self.assertAlmostEqual(shape_stroke_length("rect", []), 0.0)

    def test_analyze_board_counts_shapes_and_perimeter(self):
        board = {"strokes": [
            {"color": "#1A1A1A", "width": 4, "shape": "rect",
             "points": [[0, 0], [100, 100]]},
            {"color": "#1E88E5", "width": 4, "shape": "ellipse",
             "points": [[200, 0], [300, 100]]},
        ]}
        s = analyze_board(board)
        self.assertEqual(s["shapes"], 2)
        self.assertEqual(s["shape_breakdown"], {"rect": 1, "ellipse": 1})
        # 400 + 100π ≈ 714.16，而非两条对角线之和 ≈ 282.84
        self.assertAlmostEqual(s["ink_length"], 400.0 + 100.0 * math.pi, places=4)
        # bbox 仍由对角点给出，覆盖两个图形
        self.assertEqual(s["bbox"], {"x": 0.0, "y": 0.0, "w": 300.0, "h": 100.0})
        self.assertEqual(s["normal"], 2)

    def test_eraser_shape_not_counted(self):
        board = {"strokes": [
            {"color": "#000", "shape": "rect", "eraser": True,
             "points": [[0, 0], [100, 100]]},
        ]}
        s = analyze_board(board)
        self.assertEqual(s["shapes"], 0)
        self.assertEqual(s["ink_length"], 0.0)

    def test_snapshot_describes_shape(self):
        board = {"strokes": [
            {"color": "#1A1A1A", "width": 4, "shape": "rect",
             "points": [[0, 0], [100, 100]]},
        ]}
        txt = board_dict_to_text(board)
        self.assertIn("几何图形 1 个", txt)
        self.assertIn("第1条矩形", txt)
        self.assertIn("对角点", txt)

    def test_no_shape_snapshot_unchanged(self):
        # 无 shape 字段时文本快照格式与旧版逐字一致（零回归）
        board = {"strokes": [
            {"color": "#1A1A1A", "width": 4, "points": [[0, 0], [10, 10]]},
        ]}
        txt = board_dict_to_text(board)
        self.assertIn("第1条笔迹 颜色#1A1A1A 线宽4 采样点: (0,0), (10,10)", txt)
        self.assertNotIn("几何图形", txt)

    def test_shape_board_no_longer_suggests_more_content(self):
        ai = AITeacher()
        board = {"strokes": [
            {"color": "#1A1A1A", "width": 4, "shape": "rect",
             "points": [[0, 0], [200, 150]]},  # 周长 700 > 600 阈值
        ]}
        ans = ai.ask("讲解这个图形？", board_dict_to_text(board), board=board)
        self.assertNotIn("板面内容偏少", ans)
        self.assertIn("几何图形", ans)

    def test_real_scene_shape_end_to_end(self):
        scene = WhiteboardScene()
        scene.add_stroke(Stroke(
            QColor("#1E88E5"), 4,
            [QPointF(0, 0), QPointF(120, 90)], shape="rect"))
        board = scene.to_dict()
        s = analyze_board(board)
        self.assertEqual(s["shapes"], 1)
        self.assertAlmostEqual(s["ink_length"], 420.0, places=4)
        txt = board_dict_to_text(board)
        self.assertIn("矩形", txt)
        ans = AITeacher().ask("讲讲这个矩形？", txt, board=board)
        self.assertIn("几何图形", ans)
        self.assertIn("讲讲这个矩形？", ans)


if __name__ == "__main__":
    prog = unittest.main(verbosity=2, exit=False)
    _cleanup_qt()
    os._exit(0 if prog.result.wasSuccessful() else 1)
