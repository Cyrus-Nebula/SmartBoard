"""AI 答疑弹窗长快照自适应折叠专项测试（headless，QT_QPA_PLATFORM=offscreen）。

覆盖：
- compact_context_for_display 纯函数：短快照逐字零回归、行数/字符上限、
  自定义上限、超长单行、非法阈值兜底、确定性；
- 端到端：少量笔迹弹窗与旧版逐字一致、大量笔迹弹窗折叠但 AI 收到完整
  context、同步兜底路径同样折叠、场景与序列化零污染。

兼容：Python 3.7 / PySide6 6.2.4（仅标准库 + Qt 公共 API）。
"""

import math
import os
import sys
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault(
    "SMARTBOARD_DRAFT_DIR", tempfile.mkdtemp(prefix="smartboard_ai_display_draft_")
)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QPointF, QThreadPool  # noqa: E402
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox  # noqa: E402
try:
    from unittest.mock import patch
except ImportError:  # Python 3.7 应具备，保留显式兜底
    from mock import patch

from smartboard.ai_link import AITeacher, board_dict_to_text  # noqa: E402
from smartboard.main_window import (  # noqa: E402
    MainWindow,
    MAX_SNAPSHOT_CHARS,
    MAX_SNAPSHOT_LINES,
    SNAPSHOT_HEAD_LINES,
    compact_context_for_display,
)
from smartboard.whiteboard import Stroke  # noqa: E402

_APP = QApplication.instance() or QApplication([])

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


def _pump_until(condition, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        _APP.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    _APP.processEvents()
    return condition()


def _sample_board(count=1):
    board = []
    for i in range(count):
        board.append(Stroke("#1A1A1A", 4, [
            QPointF(10 + i * 5, 10), QPointF(60 + i * 5, 10), QPointF(60 + i * 5, 60),
        ]))
    return board


class TestCompactContextForDisplay(unittest.TestCase):
    def test_short_context_is_byte_identical(self):
        # 真实 board_dict_to_text 输出（1 条笔迹）与空板均逐字不变
        board = {"strokes": [
            {"color": "#1a1a1a", "width": 4, "eraser": False,
             "points": [[10, 10], [60, 10], [60, 60]]},
        ]}
        text = board_dict_to_text(board)
        self.assertEqual(compact_context_for_display(text), text)
        empty = board_dict_to_text({"strokes": []})
        self.assertEqual(compact_context_for_display(empty), empty)
        self.assertEqual(compact_context_for_display(""), "")

    def test_exact_boundaries_stay_unchanged(self):
        lines = ["第%d条" % i for i in range(MAX_SNAPSHOT_LINES)]
        text = "\n".join(lines)
        self.assertEqual(len(lines), MAX_SNAPSHOT_LINES)
        self.assertLessEqual(len(text), MAX_SNAPSHOT_CHARS)
        self.assertEqual(compact_context_for_display(text), text)

    def test_line_limit_keeps_head_and_notice(self):
        total = 120
        lines = ["白板概览"] + ["第%d条笔迹 颜色#1a1a1a 线宽4" % i for i in range(1, total)]
        text = "\n".join(lines)
        out = compact_context_for_display(text)
        out_lines = out.splitlines()
        self.assertLessEqual(len(out_lines), MAX_SNAPSHOT_LINES)
        self.assertEqual(out_lines[0], lines[0])
        self.assertEqual(out_lines[-2], lines[SNAPSHOT_HEAD_LINES - 1])
        self.assertIn("共 %d 行" % total, out_lines[-1])
        self.assertIn("仅展示前 %d 行" % SNAPSHOT_HEAD_LINES, out_lines[-1])
        self.assertIn("完整快照已用于 AI 分析", out_lines[-1])
        # 后半段笔迹不出现在展示文本中
        self.assertNotIn("第%d条笔迹" % total, out)
        self.assertLessEqual(len(out), MAX_SNAPSHOT_CHARS)
        self.assertEqual(out, compact_context_for_display(text))  # 确定性

    def test_char_limit_truncates_without_splitting_lines(self):
        lines = ["第%d条 颜色#1a1a1a 线宽4 采样点: (10,10), (60,10), (60,60)" % i
                 for i in range(1, 12)]
        text = "\n".join(lines)
        out = compact_context_for_display(text, max_lines=100, max_chars=200)
        self.assertLessEqual(len(out), 200)
        self.assertIn("共 %d 行" % len(lines), out)
        self.assertTrue(out.endswith("完整快照已用于 AI 分析）"))
        self.assertIn(lines[0], out)
        self.assertNotIn(lines[-1], out)

    def test_custom_limits_are_respected(self):
        lines = ["第%d条" % i for i in range(1, 21)]
        text = "\n".join(lines)
        out = compact_context_for_display(text, max_lines=5, max_chars=60)
        self.assertLessEqual(len(out.splitlines()), 5)
        self.assertLessEqual(len(out), 60)
        self.assertIn("共 20 行", out)

    def test_single_oversized_line(self):
        text = "X" * 500
        out = compact_context_for_display(text, max_lines=10, max_chars=100)
        self.assertLessEqual(len(out), 100)
        self.assertTrue(out.startswith("X"))
        self.assertIn("…", out)
        self.assertIn("共 1 行", out)

    def test_invalid_arguments_are_safe(self):
        short = "概览\n第1条"
        self.assertEqual(compact_context_for_display(None), "")
        self.assertEqual(compact_context_for_display(123), "")
        self.assertEqual(compact_context_for_display(["a", "b"]), "")
        for bad in (None, 0, -3, "abc", float("nan"), float("inf")):
            self.assertEqual(compact_context_for_display(short, max_lines=bad), short)
            self.assertEqual(compact_context_for_display(short, max_chars=bad), short)
        long_text = "\n".join("第%d条" % i for i in range(100))
        out = compact_context_for_display(long_text, max_lines=float("nan"),
                                          max_chars=float("inf"))
        self.assertIn("完整快照已用于 AI 分析", out)
        self.assertLessEqual(len(out.splitlines()), MAX_SNAPSHOT_LINES)
        self.assertTrue(math.isfinite(len(out)))


class TestAIAnswerDisplayIntegration(unittest.TestCase):
    def setUp(self):
        self._windows = []

    def tearDown(self):
        for win in self._windows:
            try:
                win.close()
            except Exception:
                pass
        _APP.processEvents()
        gc.collect()

    def _make_window(self):
        win = MainWindow()
        win._ai = AITeacher(endpoint=None)
        self._windows.append(win)
        return win

    def test_small_board_matches_legacy_dialog_text(self):
        win = self._make_window()
        strokes = _sample_board(2)
        for s in strokes:
            win.board.scene().add_stroke(s)
        board = win.board.scene().to_dict()
        expected = AITeacher().ask("总结", board_dict_to_text(board), board=board)

        dialogs = []
        with patch.object(QInputDialog, "getText", return_value=("总结", True)), \
                patch.object(QMessageBox, "information",
                             side_effect=lambda parent, title, text: dialogs.append(text)):
            win._ask_ai()
            self.assertTrue(_pump_until(lambda: win._ai_pending is None))
            _APP.processEvents()
        self.assertEqual(len(dialogs), 1)
        self.assertEqual(
            dialogs[0],
            expected + "\n\n--- 白板快照 ---\n" + board_dict_to_text(board),
        )

    def test_large_board_folds_display_but_ai_gets_full_context(self):
        win = self._make_window()
        strokes = _sample_board(120)
        for s in strokes:
            win.board.scene().add_stroke(s)
        board_before = win.board.scene().to_dict()
        full_context = board_dict_to_text(board_before)
        self.assertGreater(len(full_context.splitlines()), MAX_SNAPSHOT_LINES)

        seen = {}
        original_ask = win._ai.ask

        def recording_ask(question, context="", board=None):
            seen["context"] = context
            seen["board"] = board
            return original_ask(question, context, board=board)

        dialogs = []
        with patch.object(QInputDialog, "getText", return_value=("总结", True)), \
                patch.object(QMessageBox, "information",
                             side_effect=lambda parent, title, text: dialogs.append(text)), \
                patch.object(win._ai, "ask", side_effect=recording_ask):
            win._ask_ai()
            self.assertTrue(_pump_until(lambda: win._ai_pending is None))
            _APP.processEvents()

        self.assertEqual(len(dialogs), 1)
        text = dialogs[0]
        self.assertIn("[本地教学助手]", text)
        self.assertIn("--- 白板快照 ---", text)
        self.assertIn("完整快照已用于 AI 分析", text)
        self.assertLessEqual(len(text.split("--- 白板快照 ---\n")[1].splitlines()),
                             MAX_SNAPSHOT_LINES)
        # AI 仍基于完整上下文与结构化白板作答
        self.assertEqual(seen["context"], full_context)
        self.assertEqual(seen["board"], board_before)
        # 场景与序列化零污染
        self.assertEqual(win.board.scene().count(), 120)
        self.assertEqual(win.board.scene().to_dict(), board_before)
        self.assertTrue(win._ai_act.isEnabled())
        self.assertEqual(win.statusBar().currentMessage(), "")

    def test_sync_fallback_also_folds_display(self):
        win = self._make_window()
        strokes = _sample_board(100)
        for s in strokes:
            win.board.scene().add_stroke(s)

        class BrokenPool(object):
            def start(self, task):
                raise RuntimeError("pool unavailable")

        dialogs = []
        with patch.object(QInputDialog, "getText", return_value=("总结", True)), \
                patch.object(QMessageBox, "information",
                             side_effect=lambda parent, title, text: dialogs.append(text)), \
                patch.object(QThreadPool, "globalInstance", return_value=BrokenPool()):
            win._ask_ai()
            _APP.processEvents()

        self.assertEqual(len(dialogs), 1)
        self.assertIn("完整快照已用于 AI 分析", dialogs[0])
        self.assertTrue(win._ai_act.isEnabled())


if __name__ == "__main__":
    unittest.main()
