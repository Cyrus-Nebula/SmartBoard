"""智学白板 SmartBoard —— 背景改变后笔色可见性同步专项测试。

覆盖：工具栏切换背景 / 载入白板文件 / 草稿恢复改变背景时，
当前画笔色自动保证与新背景可辨，且不改动当前工具、已有笔迹、序列化与导出。

运行：QT_QPA_PLATFORM=offscreen python3 tests/test_pen_visibility_on_background.py
"""

import atexit
import gc
import os
import sys
import tempfile
import unittest

# 必须在 import PySide6 之前设定 offscreen 平台
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault(
    "SMARTBOARD_DRAFT_DIR", tempfile.mkdtemp(prefix="smartboard_penvis_draft_")
)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication  # noqa: E402

from smartboard.main_window import MainWindow, _PALETTE  # noqa: E402
from smartboard.view import WhiteboardView  # noqa: E402
from smartboard.whiteboard import DEFAULT_BACKGROUND, WhiteboardScene  # noqa: E402

_QAPP = QApplication.instance() or QApplication([])


def _cleanup_qt():
    gc.collect()


atexit.register(_cleanup_qt)


def _board(background=None, strokes=None):
    d = {"version": 1, "strokes": strokes if strokes is not None else []}
    if background is not None:
        d["background"] = background
    return d


def _stroke_dict(color="#1A1A1A", width=4):
    return {
        "color": color,
        "width": width,
        "eraser": False,
        "points": [[0.0, 0.0], [50.0, 50.0]],
    }


class VisiblePenColorTest(unittest.TestCase):
    def test_helper_contrast_rules(self):
        self.assertEqual(MainWindow._visible_pen_color("#1E1E1E", "#1A1A1A"), "#FFFFFF")
        self.assertEqual(MainWindow._visible_pen_color("#FFFFFF", "#FFFFFF"), "#1A1A1A")
        # 彩色墨迹在黑底/白底对比均充足，保持原色
        self.assertEqual(MainWindow._visible_pen_color("#1E1E1E", "#E53935"), "#E53935")
        self.assertEqual(MainWindow._visible_pen_color("#FFFFFF", "#1E88E5"), "#1E88E5")

    def test_helper_invalid_color_safe(self):
        self.assertEqual(MainWindow._visible_pen_color("not-a-color", "#1A1A1A"), "#1A1A1A")
        self.assertEqual(MainWindow._visible_pen_color("#FFFFFF", "not-a-color"), "not-a-color")


class SetPenColorKeepToolTest(unittest.TestCase):
    def test_default_still_exits_eraser(self):
        v = WhiteboardView(WhiteboardScene())
        v.set_eraser(True)
        v.set_pen_color("#E53935")
        self.assertFalse(v.eraser)
        self.assertEqual(v.pen_color.name().upper(), "#E53935")

    def test_keep_tool_preserves_eraser_and_syncs_cursor(self):
        v = WhiteboardView(WhiteboardScene())
        v.set_eraser(True)
        v.set_pen_color("#E53935", keep_tool=True)
        self.assertTrue(v.eraser)
        self.assertTrue(v.pen_cursor.is_eraser_style())
        self.assertEqual(v.pen_color.name().upper(), "#E53935")
        self.assertEqual(v.pen_cursor.pen_color().name().upper(), "#E53935")

    def test_keep_tool_preserves_highlighter_and_shape(self):
        v = WhiteboardView(WhiteboardScene())
        v.set_highlighter(True)
        v.set_pen_color("#FFFFFF", keep_tool=True)
        self.assertTrue(v.highlighter)
        v.set_shape_mode("rect")
        v.set_pen_color("#1A1A1A", keep_tool=True)
        self.assertEqual(v.shape_mode, "rect")


class BackgroundChangedPenVisibilityTest(unittest.TestCase):
    def setUp(self):
        self.win = MainWindow()

    def tearDown(self):
        self.win.close()

    def test_load_white_board_into_blackboard_lightens_pen(self):
        """黑底白笔载入白板文件 → 自动换深色墨迹，否则落笔不可见。"""
        self.win._pick_background("#1E1E1E")
        self.assertEqual(self.win._active_color, "#FFFFFF")
        self.win.board.scene().load_dict(_board(DEFAULT_BACKGROUND, [_stroke_dict()]))
        self.assertEqual(self.win.board.scene().background_color(), "#ffffff")
        self.assertEqual(self.win._active_color, "#1A1A1A")
        self.assertEqual(self.win.board.pen_color.name().upper(), "#1A1A1A")
        self.assertEqual(self.win.board.pen_cursor.pen_color().name().upper(), "#1A1A1A")
        self.assertIn("#1A1A1A", self.win._color_buttons["#1A1A1A"].styleSheet().upper())
        self.assertIn("3PX SOLID #FFD54F", self.win._color_buttons["#1A1A1A"].styleSheet().upper())
        self.assertIn("颜色 #1A1A1A", self.win._status_label.text())

    def test_load_black_board_into_whiteboard_darkens_pen(self):
        """白底深笔载入黑板文件 → 自动换白色墨迹。"""
        self.assertEqual(self.win._active_color, _PALETTE[0])
        self.win.board.scene().load_dict(_board("#1E1E1E", [_stroke_dict()]))
        self.assertEqual(self.win.board.scene().background_color(), "#1e1e1e")
        self.assertEqual(self.win._active_color, "#FFFFFF")
        self.assertEqual(self.win.board.pen_color.name().upper(), "#FFFFFF")
        self.assertIn("颜色 #FFFFFF", self.win._status_label.text())

    def test_load_same_background_keeps_pen_unchanged(self):
        """背景未变（白板→白板）时笔色逐字不变，零回归。"""
        self.win._pick_color("#E53935")
        self.win.board.scene().load_dict(_board(DEFAULT_BACKGROUND, [_stroke_dict()]))
        self.assertEqual(self.win._active_color, "#E53935")
        self.assertEqual(self.win.board.pen_color.name().upper(), "#E53935")

    def test_load_contrast_color_keeps_pen_unchanged(self):
        """新背景上对比充足的彩色笔保持原色。"""
        self.win._pick_color("#E53935")
        self.win.board.scene().load_dict(_board("#1E1E1E", []))
        self.assertEqual(self.win._active_color, "#E53935")

    def test_existing_strokes_and_serialization_unchanged(self):
        """自动同步只影响之后的书写，已有笔迹颜色与序列化逐字节不变。"""
        self.win._pick_background("#1E1E1E")
        orig = _stroke_dict("#FFFFFF")
        self.win.board.scene().load_dict(_board(DEFAULT_BACKGROUND, [orig]))
        expected = dict(orig, color="#ffffff")  # QColor.name() 归一化小写
        self.assertEqual(self.win.board.scene().count(), 1)
        self.assertEqual(self.win.board.scene().to_dict()["strokes"], [expected])
        # 默认白色主题沿用旧结构：不写入 background 字段
        self.assertNotIn("background", self.win.board.scene().to_dict())

    def test_toolbar_switch_and_signal_path_are_idempotent(self):
        """工具栏切换与 backgroundChanged 信号双重路径幂等，不来回翻转。"""
        self.win._pick_background("#1E1E1E")
        self.assertEqual(self.win._active_color, "#FFFFFF")
        # 主动模拟一次重复信号（如载入同色背景触发）
        self.win.board.scene().backgroundChanged.emit("#1e1e1e")
        self.assertEqual(self.win._active_color, "#FFFFFF")
        self.win._pick_background(DEFAULT_BACKGROUND)
        self.assertEqual(self.win._active_color, "#1A1A1A")
        self.win.board.scene().backgroundChanged.emit(DEFAULT_BACKGROUND)
        self.assertEqual(self.win._active_color, "#1A1A1A")

    def test_eraser_mode_not_exited_by_background_change(self):
        """橡皮擦模式下切背景/载入文件，自动反相笔色不应退出橡皮擦。"""
        self.win._pick_background("#1E1E1E")
        self.win._toggle_eraser(True)
        self.assertTrue(self.win.board.eraser)
        self.win.board.scene().load_dict(_board(DEFAULT_BACKGROUND, [_stroke_dict()]))
        self.assertTrue(self.win.board.eraser)
        self.assertTrue(self.win._eraser_act.isChecked())
        self.assertTrue(self.win.board.pen_cursor.is_eraser_style())
        self.assertEqual(self.win._active_color, "#1A1A1A")

    def test_highlighter_and_shape_and_laser_preserved(self):
        """荧光笔 / 形状 / 激光笔模式下背景改变均保持工具与笔色同步。"""
        self.win._toggle_highlighter(True)
        self.win.board.scene().load_dict(_board("#1E1E1E", []))
        self.assertTrue(self.win.board.highlighter)
        self.assertEqual(self.win._active_color, "#FFFFFF")

        win2 = MainWindow()
        try:
            win2._toggle_rect(True)
            win2.board.scene().load_dict(_board(DEFAULT_BACKGROUND, []))
            self.assertEqual(win2.board.shape_mode, "rect")
            self.assertEqual(win2._active_color, "#1A1A1A")
        finally:
            win2.close()

        win3 = MainWindow()
        try:
            win3._toggle_laser(True)
            win3.board.scene().load_dict(_board("#1E1E1E", []))
            self.assertTrue(win3.board.is_laser_mode())
            self.assertEqual(win3._active_color, "#FFFFFF")
        finally:
            win3.close()

    def test_restore_draft_syncs_pen_color(self):
        """草稿恢复改变背景时同样保证笔色可辨，且不改变工具。"""
        self.win._pick_background("#1E1E1E")
        self.win._toggle_eraser(True)
        draft = _board(DEFAULT_BACKGROUND, [_stroke_dict("#1A1A1A")])
        self.assertTrue(self.win._drafts.save(draft))
        self.assertTrue(self.win.restore_draft())
        self.assertEqual(self.win.board.scene().background_color(), "#ffffff")
        self.assertEqual(self.win._active_color, "#1A1A1A")
        self.assertEqual(self.win.board.pen_color.name().upper(), "#1A1A1A")
        self.assertTrue(self.win.board.eraser)
        self.assertEqual(self.win.board.scene().count(), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
