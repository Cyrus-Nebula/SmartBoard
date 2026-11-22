"""智学白板 SmartBoard —— 背景主题切换 headless 测试（白板/黑板/护眼绿）。

运行：QT_QPA_PLATFORM=offscreen python3 tests/test_background_theme.py
"""

import atexit
import gc
import os
import sys
import tempfile
import unittest

# 必须在 import PySide6 之前设定 offscreen 平台
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# 自动保存草稿隔离到临时目录，避免测试污染用户 home
os.environ.setdefault(
    "SMARTBOARD_DRAFT_DIR", tempfile.mkdtemp(prefix="smartboard_bg_draft_")
)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt, QPointF  # noqa: E402
from PySide6.QtGui import QColor, QImage, QShortcut  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from smartboard.whiteboard import (  # noqa: E402
    BACKGROUND_THEMES,
    DEFAULT_BACKGROUND,
    Stroke,
    WhiteboardScene,
)
from smartboard.view import WhiteboardView  # noqa: E402
from smartboard.main_window import MainWindow  # noqa: E402
from smartboard.svg_export import scene_to_svg  # noqa: E402

# 整个测试过程保持唯一 QApplication（offscreen 下构造场景前必须有实例）
_QAPP = QApplication.instance() or QApplication([])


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


def _line_stroke(color="#1A1A1A", eraser=False, half_widths=None):
    pts = [QPointF(0, 0), QPointF(10, 0), QPointF(20, 5)]
    return Stroke(color, 8, pts, eraser=eraser, half_widths=half_widths)


class BackgroundSceneTest(unittest.TestCase):
    def test_default_white_is_zero_regression(self):
        s = WhiteboardScene()
        self.assertEqual(s.background_color(), DEFAULT_BACKGROUND)
        self.assertNotIn("background", s.to_dict())
        self.assertEqual(s._grid_color.name().lower(), "#e6e6e6")

    def test_set_background_updates_brush_and_is_idempotent(self):
        s = WhiteboardScene()
        self.assertTrue(s.set_background("#1E1E1E"))
        self.assertEqual(s.backgroundBrush().color().name(), "#1e1e1e")
        self.assertEqual(s.background_color(), "#1e1e1e")
        # 同色 / 非法色不改变背景
        self.assertFalse(s.set_background("#1e1e1e"))
        self.assertFalse(s.set_background("not-a-color"))
        self.assertEqual(s.background_color(), "#1e1e1e")

    def test_eraser_items_recolor_on_background_change(self):
        s = WhiteboardScene()
        normal = s.add_stroke(_line_stroke())
        eraser = s.add_stroke(_line_stroke(eraser=True))
        self.assertEqual(s._items[eraser].pen().color().name(), "#ffffff")

        s.set_background("#1E1E1E")
        # 橡皮笔迹同步为新背景色；普通笔迹颜色不受影响
        self.assertEqual(s._items[eraser].pen().color().name(), "#1e1e1e")
        self.assertEqual(s._items[normal].pen().color().name(), "#1a1a1a")

    def test_variable_width_eraser_brush_recolor(self):
        s = WhiteboardScene()
        eraser = s.add_stroke(
            _line_stroke(eraser=True, half_widths=[4.0, 4.0, 4.0])
        )
        self.assertTrue(eraser.uses_variable_width())
        self.assertEqual(s._items[eraser].brush().color().name(), "#ffffff")
        s.set_background("#1E1E1E")
        self.assertEqual(s._items[eraser].brush().color().name(), "#1e1e1e")
        self.assertEqual(s._items[eraser].pen().style(), Qt.NoPen)

    def test_grid_color_adapts_to_dark_background(self):
        s = WhiteboardScene()
        s.set_background("#1E1E1E")
        # 黑板上的网格应比背景略亮，仍保持"极淡"对比
        self.assertGreater(s._grid_color.lightness(), QColor("#1E1E1E").lightness())
        self.assertLess(s._grid_color.lightness(), 120)

    def test_background_changed_signal(self):
        s = WhiteboardScene()
        seen = []
        s.backgroundChanged.connect(seen.append)
        s.set_background("#1E1E1E")
        s.set_background("#1e1e1e")  # 同色，不应再次发信号
        self.assertEqual(seen, ["#1e1e1e"])

    def test_serialization_roundtrip(self):
        s = WhiteboardScene()
        s.add_stroke(_line_stroke())
        eraser = s.add_stroke(_line_stroke(eraser=True))
        s.set_background("#1E1E1E")
        data = s.to_dict()
        self.assertEqual(data["background"], "#1e1e1e")
        self.assertEqual(len(data["strokes"]), 2)

        restored = WhiteboardScene.from_dict(data)
        self.assertEqual(restored.background_color(), "#1e1e1e")
        self.assertEqual(restored.count(), 2)
        # 按绘制顺序找到橡皮笔迹，其底色必须随文件还原
        r_eraser = restored._strokes[1]
        self.assertTrue(r_eraser.eraser)
        self.assertEqual(restored._items[r_eraser].pen().color().name(), "#1e1e1e")

    def test_white_roundtrip_keeps_old_file_shape(self):
        s = WhiteboardScene()
        s.add_stroke(_line_stroke())
        data = s.to_dict()
        self.assertNotIn("background", data)
        restored = WhiteboardScene.from_dict(data)
        self.assertEqual(restored.background_color(), DEFAULT_BACKGROUND)

    def test_invalid_background_is_atomic(self):
        s = WhiteboardScene()
        s.add_stroke(_line_stroke())
        before = s.to_json()
        with self.assertRaises(ValueError):
            s.load_dict({
                "version": 1,
                "background": "not-a-color",
                "strokes": [_line_stroke().to_dict()],
            })
        # 非法背景整体失败，当前白板与背景均不受影响
        self.assertEqual(s.to_json(), before)
        self.assertEqual(s.background_color(), DEFAULT_BACKGROUND)

        # 非字符串背景（QColor 会抛 TypeError）同样归一为 ValueError，保持原子性
        with self.assertRaises(ValueError):
            s.load_dict({"version": 1, "background": ["#1E1E1E"], "strokes": []})
        self.assertEqual(s.to_json(), before)

    def test_set_background_tolerates_malformed_input(self):
        s = WhiteboardScene()
        self.assertFalse(s.set_background(["#1E1E1E"]))
        self.assertFalse(s.set_background(None))
        self.assertEqual(s.background_color(), DEFAULT_BACKGROUND)

    def test_explicit_background_overrides_file(self):
        s = WhiteboardScene(background="#FFFFFF")
        s.load_dict({"version": 1, "background": "#1E1E1E", "strokes": []})
        self.assertEqual(s.background_color(), DEFAULT_BACKGROUND)


class BackgroundExportTest(unittest.TestCase):
    def test_png_export_uses_current_background(self):
        s = WhiteboardScene()
        s.add_stroke(_line_stroke("#E53935"))
        s.set_background("#1E1E1E")
        view = WhiteboardView(s)
        path = os.path.join(tempfile.mkdtemp(prefix="smartboard_bg_png_"), "board.png")
        self.assertTrue(view.export_image(path))
        img = QImage(path)
        self.assertFalse(img.isNull())
        # 内容区四角均为背景色（笔迹只占中间一小段）
        self.assertEqual(img.pixelColor(1, 1).name(), "#1e1e1e")

    def test_svg_export_uses_current_background(self):
        s = WhiteboardScene()
        s.add_stroke(_line_stroke())
        s.set_background("#E3F0E3")
        svg = scene_to_svg(s)
        self.assertIn('fill="#e3f0e3"', svg)


class BackgroundMainWindowTest(unittest.TestCase):
    def test_toolbar_buttons_and_status(self):
        win = MainWindow()
        self.assertEqual(len(win._bg_buttons), len(BACKGROUND_THEMES))
        btn = win._bg_buttons["#1E1E1E"]
        btn.click()
        self.assertEqual(win.board.scene().background_color(), "#1e1e1e")
        self.assertEqual(win._active_bg, "#1e1e1e")
        self.assertIn("背景 黑板", win._status_label.text())

    def test_switch_to_blackboard_lightens_dark_pen(self):
        win = MainWindow()
        self.assertEqual(win._active_color.lower(), "#1a1a1a")
        win._bg_buttons["#1E1E1E"].click()
        # 黑底上默认深色墨迹不可见，自动切为白色；已有笔迹不受影响
        self.assertEqual(win._active_color, "#FFFFFF")
        self.assertEqual(win.board.pen_color.name(), "#ffffff")

    def test_visible_pen_color_helper(self):
        self.assertEqual(MainWindow._visible_pen_color("#1E1E1E", "#1A1A1A"), "#FFFFFF")
        self.assertEqual(MainWindow._visible_pen_color("#FFFFFF", "#FFFFFF"), "#1A1A1A")
        # 彩色墨迹在黑底上对比充足，保持原色
        self.assertEqual(MainWindow._visible_pen_color("#1E1E1E", "#E53935"), "#E53935")

    def test_cycle_background_shortcut(self):
        win = MainWindow()
        keys = [sc.key().toString() for sc in win.findChildren(QShortcut)]
        self.assertIn("B", keys)
        win._cycle_background()  # 白板 -> 黑板
        self.assertEqual(win.board.scene().background_color(), "#1e1e1e")
        win._cycle_background()  # 黑板 -> 护眼绿
        self.assertEqual(win.board.scene().background_color(), "#e3f0e3")
        win._cycle_background()  # 护眼绿 -> 白板
        self.assertEqual(win.board.scene().background_color(), DEFAULT_BACKGROUND)

    def test_background_restored_on_load(self):
        win = MainWindow()
        win.board.scene().load_dict({
            "version": 1,
            "background": "#1E1E1E",
            "strokes": [_line_stroke().to_dict()],
        })
        # 场景背景变化经 backgroundChanged 同步到工具栏与状态栏
        self.assertEqual(win.board.scene().background_color(), "#1e1e1e")
        self.assertEqual(win._active_bg, "#1e1e1e")
        self.assertIn("背景 黑板", win._status_label.text())
        # 黑板按钮被高亮（激活边框），其余按钮不高亮
        self.assertIn("#FFD54F", win._bg_buttons["#1E1E1E"].styleSheet())
        self.assertNotIn("#FFD54F", win._bg_buttons["#FFFFFF"].styleSheet())


if __name__ == "__main__":
    unittest.main(verbosity=2)
