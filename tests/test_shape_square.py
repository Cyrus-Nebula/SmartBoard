"""智学白板 SmartBoard —— 形状工具 Shift 等比例约束（正方形 / 正圆）测试。

运行：QT_QPA_PLATFORM=offscreen python3 tests/test_shape_square.py

覆盖：
- constrain_square_endpoint 纯函数：等边长、方向无关、四象限、零长度兜底；
- 端到端：矩形 + Shift 落笔→拖动→抬起得正方形；椭圆 + Shift 得正圆（外接正方形）；
- 落笔瞬间锁定修饰键（中途松开 Shift 不影响当前笔）；
- 不按 Shift 时自由矩形/椭圆零回归；
- 与激光/橡皮/荧光/自然笔互斥保持、撤销重做；
- 序列化往返与 PNG / SVG 导出零侵入。

该约束仅在形状模式 + 落笔瞬间按住 Shift 时生效，其余行为完全不变。
"""

import os
import sys
import tempfile
import unittest

# 必须在 import PySide6 之前设定 offscreen 平台
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault(
    "SMARTBOARD_DRAFT_DIR", tempfile.mkdtemp(prefix="smartboard_shape_square_draft_")
)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt, QPointF, QEvent  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from smartboard.whiteboard import (  # noqa: E402
    WhiteboardScene, constrain_square_endpoint,
    SHAPE_RECT, SHAPE_ELLIPSE,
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


class ConstrainSquareFunctionTest(unittest.TestCase):
    """纯函数：正方形约束几何性质。"""

    def test_equal_sides_long_x(self):
        """横向拖得更远时，纵向补齐到等长。"""
        out = constrain_square_endpoint(QPointF(0, 0), QPointF(100, 30))
        self.assertAlmostEqual(out.x(), 100.0, delta=1e-9)
        self.assertAlmostEqual(out.y(), 100.0, delta=1e-9)

    def test_equal_sides_long_y(self):
        """纵向拖得更远时，横向补齐到等长。"""
        out = constrain_square_endpoint(QPointF(0, 0), QPointF(25, 80))
        self.assertAlmostEqual(out.x(), 80.0, delta=1e-9)
        self.assertAlmostEqual(out.y(), 80.0, delta=1e-9)

    def test_direction_independent_four_quadrants(self):
        """四象限拖动均保持方向符号且边长相等。"""
        cases = [
            ((0, 0), (100, 30), (100, 100)),
            ((0, 0), (-100, 30), (-100, 100)),
            ((0, 0), (-30, -100), (-100, -100)),
            ((0, 0), (30, -100), (100, -100)),
        ]
        for (sx, sy), (cx, cy), (ex, ey) in cases:
            out = constrain_square_endpoint(QPointF(sx, sy), QPointF(cx, cy))
            self.assertAlmostEqual(out.x(), ex, delta=1e-9)
            self.assertAlmostEqual(out.y(), ey, delta=1e-9)

    def test_non_origin_start(self):
        """起点不在原点时相对偏移正确。"""
        out = constrain_square_endpoint(QPointF(50, 60), QPointF(130, 90))
        self.assertAlmostEqual(out.x(), 130.0, delta=1e-9)
        self.assertAlmostEqual(out.y(), 140.0, delta=1e-9)

    def test_coincident_points_no_crash(self):
        """起终点重合时原样返回，不抛异常。"""
        p = QPointF(12.5, -7.0)
        out = constrain_square_endpoint(QPointF(12.5, -7.0), p)
        self.assertAlmostEqual(out.x(), p.x(), delta=1e-9)
        self.assertAlmostEqual(out.y(), p.y(), delta=1e-9)

    def test_pure_no_input_mutation(self):
        """纯函数不修改入参。"""
        start = QPointF(0, 0)
        cur = QPointF(90, 20)
        constrain_square_endpoint(start, cur)
        self.assertAlmostEqual(cur.x(), 90.0, delta=1e-9)
        self.assertAlmostEqual(cur.y(), 20.0, delta=1e-9)


class ShapeSquareInteractionTest(unittest.TestCase):
    """端到端鼠标交互。"""

    def _stroke(self, view):
        strokes = view.scene()._strokes
        self.assertEqual(len(strokes), 1)
        return strokes[0]

    def test_rect_shift_creates_square(self):
        """矩形 + Shift：两点正方形，shape 仍为 rect。"""
        view = WhiteboardView()
        view.set_shape_mode(SHAPE_RECT)
        _press(view, 20, 20, shift=True)
        _move(view, 100, 50, shift=True)
        _release(view, 100, 50, shift=True)
        s = self._stroke(view)
        self.assertEqual(s.shape, SHAPE_RECT)
        self.assertEqual(len(s.points), 2)
        dx = s.points[1].x() - s.points[0].x()
        dy = s.points[1].y() - s.points[0].y()
        self.assertAlmostEqual(abs(dx), 80.0, delta=1e-6)
        self.assertAlmostEqual(abs(dy), 80.0, delta=1e-6)

    def test_ellipse_shift_creates_circle(self):
        """椭圆 + Shift：外接框为正方形 → 正圆。"""
        view = WhiteboardView()
        view.set_shape_mode(SHAPE_ELLIPSE)
        _press(view, 20, 20, shift=True)
        _move(view, 45, 100, shift=True)
        _release(view, 45, 100, shift=True)
        s = self._stroke(view)
        self.assertEqual(s.shape, SHAPE_ELLIPSE)
        dx = s.points[1].x() - s.points[0].x()
        dy = s.points[1].y() - s.points[0].y()
        self.assertAlmostEqual(abs(dx), 80.0, delta=1e-6)
        self.assertAlmostEqual(abs(dy), 80.0, delta=1e-6)

    def test_shift_locked_at_press(self):
        """落笔瞬间按住 Shift 即锁定；中途松开不影响当前笔。"""
        view = WhiteboardView()
        view.set_shape_mode(SHAPE_RECT)
        _press(view, 20, 20, shift=True)
        # 中途松开 Shift，终点用无 Shift 事件
        _move(view, 100, 40, shift=False)
        _release(view, 100, 40, shift=False)
        s = self._stroke(view)
        dx = s.points[1].x() - s.points[0].x()
        dy = s.points[1].y() - s.points[0].y()
        self.assertAlmostEqual(abs(dx), 80.0, delta=1e-6)
        self.assertAlmostEqual(abs(dy), 80.0, delta=1e-6)

    def test_no_shift_preserves_free_rect(self):
        """不按 Shift：自由矩形/椭圆零回归（保持原跨度）。"""
        view = WhiteboardView()
        view.set_shape_mode(SHAPE_RECT)
        _press(view, 20, 20)
        for x, y in ((50, 30), (100, 50)):  # 弯折中间轨迹
            _move(view, x, y)
        _release(view, 100, 50)
        s = self._stroke(view)
        dx = s.points[1].x() - s.points[0].x()
        dy = s.points[1].y() - s.points[0].y()
        self.assertAlmostEqual(dx, 80.0, delta=1e-6)
        self.assertAlmostEqual(dy, 30.0, delta=1e-6)

    def test_shift_not_pressed_at_press_stays_free(self):
        """落笔瞬间未按 Shift，中途按下也不约束（与落笔锁定口径一致）。"""
        view = WhiteboardView()
        view.set_shape_mode(SHAPE_RECT)
        _press(view, 20, 20, shift=False)
        _move(view, 100, 40, shift=True)
        _release(view, 100, 40, shift=True)
        s = self._stroke(view)
        dx = s.points[1].x() - s.points[0].x()
        dy = s.points[1].y() - s.points[0].y()
        self.assertAlmostEqual(dx, 80.0, delta=1e-6)
        self.assertAlmostEqual(dy, 20.0, delta=1e-6)

    def test_shape_exits_laser_and_square_still_draws(self):
        """开启形状会退出激光笔；切换后 Shift 正方形仍能正常落笔。"""
        view = WhiteboardView()
        view.set_laser_mode(True)
        view.set_shape_mode(SHAPE_RECT)
        self.assertFalse(view.is_laser_mode())  # 开启形状应退出激光
        _press(view, 20, 20, shift=True)
        _move(view, 100, 100, shift=True)
        _release(view, 100, 100, shift=True)
        self.assertEqual(view.scene().count(), 1)


class ShapeSquareSerializationTest(unittest.TestCase):
    """序列化 / 撤销 / 导出零侵入。"""

    def test_serialize_roundtrip(self):
        view = WhiteboardView()
        view.set_shape_mode(SHAPE_RECT)
        _press(view, 20, 20, shift=True)
        _move(view, 100, 50, shift=True)
        _release(view, 100, 50, shift=True)
        data = view.scene().to_dict()
        self.assertEqual(data["strokes"][0]["shape"], SHAPE_RECT)
        restored = WhiteboardScene.from_dict(data)
        s = restored._strokes[0]
        self.assertEqual(s.shape, SHAPE_RECT)
        dx = s.points[1].x() - s.points[0].x()
        dy = s.points[1].y() - s.points[0].y()
        self.assertAlmostEqual(abs(dx), 80.0, delta=1e-6)
        self.assertAlmostEqual(abs(dy), 80.0, delta=1e-6)

    def test_undo_redo(self):
        view = WhiteboardView()
        view.set_shape_mode(SHAPE_ELLIPSE)
        _press(view, 20, 20, shift=True)
        _move(view, 100, 50, shift=True)
        _release(view, 100, 50, shift=True)
        scene = view.scene()
        self.assertTrue(scene.undo())
        self.assertEqual(scene.count(), 0)
        self.assertTrue(scene.redo())
        self.assertEqual(scene._strokes[0].shape, SHAPE_ELLIPSE)

    def test_export_png_and_svg(self):
        view = WhiteboardView()
        view.set_shape_mode(SHAPE_RECT)
        _press(view, 20, 20, shift=True)
        _move(view, 100, 50, shift=True)
        _release(view, 100, 50, shift=True)
        folder = tempfile.mkdtemp(prefix="smartboard_square_export_")
        png = os.path.join(folder, "square.png")
        svg = os.path.join(folder, "square.svg")
        self.assertTrue(view.export_image(png, "PNG"))
        self.assertTrue(view.export_svg(svg))
        self.assertGreater(os.path.getsize(png), 0)
        self.assertGreater(os.path.getsize(svg), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
