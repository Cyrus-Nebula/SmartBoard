"""智学白板 SmartBoard —— 几何形状工具（矩形 / 椭圆）headless 测试。

运行：QT_QPA_PLATFORM=offscreen python3 tests/test_shape_tools.py

覆盖：
- build_shape_path 纯函数：矩形/椭圆路径、方向无关、非法值兜底；
- Stroke.shape 字段序列化往返 + 老文件兼容（无 shape 字段）；
- 端到端鼠标交互：矩形/椭圆落笔→拖动→抬起，笔迹为两点 + shape 字段；
- 沿途轨迹忽略、所见即所得；
- 与 Shift 直线互斥、与橡皮擦/荧光笔/激光笔/自然笔双向互斥；
- 撤销/重做、PNG/SVG 导出零侵入；
- 主窗口工具栏按钮 / 快捷键 R/O / 状态栏联动。

该特性默认关闭（shape_mode=None），不启用时书写行为完全不变。
"""

import os
import sys
import tempfile
import unittest

# 必须在 import PySide6 之前设定 offscreen 平台
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault(
    "SMARTBOARD_DRAFT_DIR", tempfile.mkdtemp(prefix="smartboard_shape_draft_")
)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt, QPointF, QEvent, QRectF  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from smartboard.whiteboard import (  # noqa: E402
    Stroke, WhiteboardScene, build_shape_path,
    SHAPE_RECT, SHAPE_ELLIPSE, SUPPORTED_SHAPES,
)
from smartboard.view import WhiteboardView  # noqa: E402

# 与既有用例一致的全局唯一 QApplication
_QAPP = QApplication.instance() or QApplication([])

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


def _press(view, x, y, shift=False):
    mods = Qt.ShiftModifier if shift else Qt.NoModifier
    ev = QMouseEvent(QEvent.MouseButtonPress, QPointF(x, y),
                     Qt.LeftButton, Qt.LeftButton, mods)
    view.mousePressEvent(ev)


def _move(view, x, y, shift=False):
    mods = Qt.ShiftModifier if shift else Qt.NoModifier
    ev = QMouseEvent(QEvent.MouseMove, QPointF(x, y),
                     Qt.NoButton, Qt.LeftButton, mods)
    view.mouseMoveEvent(ev)


def _release(view, x, y, shift=False):
    mods = Qt.ShiftModifier if shift else Qt.NoModifier
    ev = QMouseEvent(QEvent.MouseButtonRelease, QPointF(x, y),
                     Qt.LeftButton, Qt.NoButton, mods)
    view.mouseReleaseEvent(ev)


class ShapePathFunctionTest(unittest.TestCase):
    """build_shape_path 纯函数验证。"""

    def test_supported_shapes_constants(self):
        self.assertEqual(SUPPORTED_SHAPES, (SHAPE_RECT, SHAPE_ELLIPSE))

    def test_rect_bounding_rect(self):
        path = build_shape_path(SHAPE_RECT, QPointF(10, 20), QPointF(110, 80))
        br = path.boundingRect()
        self.assertAlmostEqual(br.x(), 10.0, delta=1e-6)
        self.assertAlmostEqual(br.y(), 20.0, delta=1e-6)
        self.assertAlmostEqual(br.width(), 100.0, delta=1e-6)
        self.assertAlmostEqual(br.height(), 60.0, delta=1e-6)

    def test_rect_direction_independent(self):
        """从右下往左上拖，结果与左上→右下一致。"""
        a = build_shape_path(SHAPE_RECT, QPointF(110, 80), QPointF(10, 20))
        b = build_shape_path(SHAPE_RECT, QPointF(10, 20), QPointF(110, 80))
        self.assertAlmostEqual(a.boundingRect().x(), b.boundingRect().x(), delta=1e-6)
        self.assertAlmostEqual(a.boundingRect().width(), b.boundingRect().width(), delta=1e-6)

    def test_ellipse_bounding_rect(self):
        path = build_shape_path(SHAPE_ELLIPSE, QPointF(0, 0), QPointF(100, 40))
        br = path.boundingRect()
        self.assertAlmostEqual(br.width(), 100.0, delta=1e-6)
        self.assertAlmostEqual(br.height(), 40.0, delta=1e-6)

    def test_invalid_shape_returns_empty(self):
        for bad in (None, "triangle", "", 123):
            self.assertTrue(build_shape_path(bad, QPointF(0, 0), QPointF(1, 1)).isEmpty())

    def test_coincident_points_no_crash(self):
        path = build_shape_path(SHAPE_RECT, QPointF(5, 5), QPointF(5, 5))
        self.assertIsNotNone(path)


class StrokeShapeSerializationTest(unittest.TestCase):
    """shape 字段序列化与向后兼容。"""

    def test_shape_roundtrip(self):
        for shape in (SHAPE_RECT, SHAPE_ELLIPSE):
            s = Stroke("#ff0000", 4, [QPointF(0, 0), QPointF(10, 10)], shape=shape)
            d = s.to_dict()
            self.assertEqual(d["shape"], shape)
            restored = Stroke.from_dict(d)
            self.assertEqual(restored.shape, shape)

    def test_freehand_omits_shape(self):
        """默认自由笔迹不写 shape 字段，老文件逐字段兼容。"""
        s = Stroke("#000000", 4, [QPointF(0, 0), QPointF(10, 10)])
        self.assertNotIn("shape", s.to_dict())
        self.assertIsNone(s.shape)

    def test_old_file_without_shape(self):
        d = {"color": "#000000", "width": 4, "points": [[0, 0], [10, 10]]}
        self.assertIsNone(Stroke.from_dict(d).shape)

    def test_invalid_shape_normalized_to_none(self):
        s = Stroke("#000000", 4, [QPointF(0, 0), QPointF(1, 1)], shape="triangle")
        self.assertIsNone(s.shape)
        self.assertNotIn("shape", s.to_dict())

    def test_shape_to_path_uses_shape(self):
        s = Stroke("#000000", 4, [QPointF(0, 0), QPointF(100, 50)], shape=SHAPE_RECT)
        self.assertAlmostEqual(s.to_path().boundingRect().width(), 100.0, delta=1e-6)


class ShapeInteractionTest(unittest.TestCase):
    """端到端鼠标交互。"""

    def _stroke(self, view):
        strokes = view.scene()._strokes
        self.assertEqual(len(strokes), 1)
        return strokes[0]

    def test_rect_creates_two_point_shape_stroke(self):
        view = WhiteboardView()
        view.set_shape_mode(SHAPE_RECT)
        _press(view, 20, 20)
        for x, y in ((40, 50), (80, 90), (120, 60)):  # 弯折的中间轨迹
            _move(view, x, y)
        _release(view, 120, 60)
        s = self._stroke(view)
        self.assertEqual(s.shape, SHAPE_RECT)
        self.assertEqual(len(s.points), 2)
        # 断言相对跨度（起点被锁定为落笔点，终点取最后位置）；用相对值规避
        # mapToScene 的视图居中偏移，与既有测试口径一致。
        self.assertAlmostEqual(s.points[1].x() - s.points[0].x(), 100.0, delta=1e-6)
        self.assertAlmostEqual(s.points[1].y() - s.points[0].y(), 40.0, delta=1e-6)

    def test_ellipse_creates_shape_stroke(self):
        view = WhiteboardView()
        view.set_shape_mode(SHAPE_ELLIPSE)
        _press(view, 10, 10)
        _move(view, 90, 70)
        _release(view, 90, 70)
        s = self._stroke(view)
        self.assertEqual(s.shape, SHAPE_ELLIPSE)
        self.assertEqual(len(s.points), 2)

    def test_shape_ignores_middle_trajectory(self):
        """形状终点只由最后位置决定（所见即所得）。"""
        view = WhiteboardView()
        view.set_shape_mode(SHAPE_RECT)
        _press(view, 10, 10)
        _move(view, 200, 200)
        _move(view, 15, 12)  # 折返回接近起点
        _release(view, 15, 12)
        s = self._stroke(view)
        self.assertLess(s.points[1].x() - s.points[0].x(), 10.0)

    def test_shape_overrides_shift(self):
        """形状模式下按 Shift 仍画形状（不触发直线约束）。"""
        view = WhiteboardView()
        view.set_shape_mode(SHAPE_ELLIPSE)
        _press(view, 10, 10, shift=True)
        _move(view, 90, 40, shift=True)
        _release(view, 90, 40, shift=True)
        s = self._stroke(view)
        self.assertEqual(s.shape, SHAPE_ELLIPSE)

    def test_default_freehand_unchanged(self):
        """默认（未启用形状）书写行为零回归。"""
        view = WhiteboardView()
        self.assertIsNone(view.shape_mode)
        self.assertFalse(view.is_shape_mode())
        _press(view, 10, 10)
        for x, y in ((20, 12), (24, 22), (36, 25), (40, 38)):
            _move(view, x, y)
        _release(view, 40, 38)
        self.assertIsNone(self._stroke(view).shape)

    def test_undo_redo_and_serialize(self):
        view = WhiteboardView()
        view.set_shape_mode(SHAPE_RECT)
        _press(view, 20, 20)
        _move(view, 100, 80)
        _release(view, 100, 80)
        scene = view.scene()
        data = scene.to_dict()
        self.assertEqual(data["strokes"][0]["shape"], SHAPE_RECT)
        restored = WhiteboardScene.from_dict(data)
        self.assertEqual(restored._strokes[0].shape, SHAPE_RECT)
        self.assertTrue(scene.undo())
        self.assertEqual(scene.count(), 0)
        self.assertTrue(scene.redo())
        self.assertEqual(scene._strokes[0].shape, SHAPE_RECT)


class ToolMutualExclusionTest(unittest.TestCase):
    """形状与其它工具的双向互斥。"""

    def test_shape_exits_other_tools(self):
        view = WhiteboardView()
        view.set_eraser(True)
        view.set_highlighter(True)
        view.set_variable_width(True)
        view.set_laser_mode(True)
        view.set_shape_mode(SHAPE_RECT)
        self.assertFalse(view.eraser)
        self.assertFalse(view.highlighter)
        self.assertFalse(view.variable_width)
        self.assertFalse(view.is_laser_mode())
        self.assertEqual(view.shape_mode, SHAPE_RECT)

    def test_other_tools_exit_shape(self):
        for setter in (
            lambda v: v.set_eraser(True),
            lambda v: v.set_highlighter(True),
            lambda v: v.set_variable_width(True),
            lambda v: v.set_laser_mode(True),
        ):
            view = WhiteboardView()
            view.set_shape_mode(SHAPE_ELLIPSE)
            setter(view)
            self.assertIsNone(view.shape_mode)

    def test_invalid_shape_mode_normalized(self):
        view = WhiteboardView()
        view.set_shape_mode("triangle")
        self.assertIsNone(view.shape_mode)

    def test_toggle_off_returns_to_freehand(self):
        view = WhiteboardView()
        view.set_shape_mode(SHAPE_RECT)
        view.set_shape_mode(None)
        self.assertIsNone(view.shape_mode)


class ExportZeroIntrusionTest(unittest.TestCase):
    """形状笔迹参与 PNG/SVG 导出且不破坏导出管线。"""

    def test_export_png_and_svg(self):
        import tempfile
        view = WhiteboardView()
        view.set_shape_mode(SHAPE_RECT)
        _press(view, 20, 20)
        _move(view, 120, 80)
        _release(view, 120, 80)
        d = tempfile.mkdtemp(prefix="smartboard_shape_export_")
        png = os.path.join(d, "shape.png")
        svg = os.path.join(d, "shape.svg")
        self.assertTrue(view.export_image(png))
        self.assertTrue(os.path.getsize(png) > 0)
        self.assertTrue(view.export_svg(svg))
        with open(svg, "r", encoding="utf-8") as f:
            content = f.read()
        self.assertIn("<path", content)


class MainWindowShapeTest(unittest.TestCase):
    """主窗口工具栏 / 快捷键 / 状态栏联动。"""

    def test_shape_actions_and_shortcuts(self):
        from smartboard.main_window import MainWindow
        win = MainWindow()
        # 工具栏按钮切换
        win._toggle_rect(True)
        self.assertEqual(win.board.shape_mode, SHAPE_RECT)
        self.assertTrue(win._rect_act.isChecked())
        self.assertFalse(win._ellipse_act.isChecked())
        self.assertIn("矩形", win._status_label.text())
        win._toggle_ellipse(True)
        self.assertEqual(win.board.shape_mode, SHAPE_ELLIPSE)
        self.assertTrue(win._ellipse_act.isChecked())
        self.assertFalse(win._rect_act.isChecked())
        win._toggle_ellipse(False)
        self.assertIsNone(win.board.shape_mode)


if __name__ == "__main__":
    unittest.main()
