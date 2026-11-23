"""智学白板 SmartBoard —— Shift 直线约束 headless 测试。

运行：QT_QPA_PLATFORM=offscreen python3 tests/test_shift_line.py

覆盖：
- _snap_straight_endpoint 纯几何吸附（水平/垂直/45°/长度保持/零长度兜底/关闭吸附）；
- 端到端鼠标交互：Shift 落笔 → 整笔为「起点 + 吸附终点」两点直线；
- 沿途鼠标轨迹被忽略（所见即所得，预览与提交同源）；
- 不按 Shift 时自由书写点数 > 2（零回归）；
- 与自然笔 / 荧光笔 / 橡皮组合不崩溃且语义正确；
- Shift 直线可撤销 / 重做 / 序列化往返；
- 激光笔模式下按 Shift 不落笔。

该特性仅在落笔瞬间持有 Shift 时生效，默认书写行为完全不变。
"""

import os
import sys
import tempfile
import unittest

# 必须在 import PySide6 之前设定 offscreen 平台
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault(
    "SMARTBOARD_DRAFT_DIR", tempfile.mkdtemp(prefix="smartboard_shift_draft_")
)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt, QPointF, QEvent  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from smartboard.whiteboard import Stroke, WhiteboardScene  # noqa: E402
from smartboard.view import WhiteboardView, SHIFT_SNAP_DEG  # noqa: E402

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


def _mods(shift):
    return Qt.ShiftModifier if shift else Qt.NoModifier


class SnapGeometryTest(unittest.TestCase):
    """纯几何吸附函数的单元验证（无需 GUI 逻辑，仅需 QApplication 构造 QPointF）。"""

    def test_horizontal_snap(self):
        start = QPointF(0, 0)
        end = WhiteboardView._snap_straight_endpoint(start, QPointF(100, 4))
        # 近水平 → 完全水平：y 归零，x 保持原长度（约 100.08）
        self.assertAlmostEqual(end.y(), 0.0, delta=1e-6)
        self.assertGreater(end.x(), 99.0)

    def test_vertical_snap(self):
        start = QPointF(0, 0)
        end = WhiteboardView._snap_straight_endpoint(start, QPointF(3, 100))
        # 近垂直 → 完全垂直：x 归零，y 保持原长度（约 100.04）
        self.assertAlmostEqual(end.x(), 0.0, delta=1e-6)
        self.assertGreater(end.y(), 99.0)

    def test_diagonal_snap(self):
        start = QPointF(0, 0)
        end = WhiteboardView._snap_straight_endpoint(start, QPointF(100, 92))
        # 近 45° → 吸附到正斜线：|dx| == |dy|
        self.assertAlmostEqual(abs(end.x()), abs(end.y()), delta=1e-6)

    def test_length_preserved(self):
        """吸附只改方向、不改长度，避免线条长短跳变。"""
        import math
        start = QPointF(10, 20)
        current = QPointF(110, 24)
        original = math.hypot(current.x() - start.x(), current.y() - start.y())
        end = WhiteboardView._snap_straight_endpoint(start, current)
        actual = math.hypot(end.x() - start.x(), end.y() - start.y())
        self.assertAlmostEqual(actual, original, delta=1e-6)

    def test_zero_length_no_crash(self):
        start = QPointF(5, 5)
        end = WhiteboardView._snap_straight_endpoint(start, QPointF(5, 5))
        self.assertAlmostEqual(end.x(), 5.0, delta=1e-6)
        self.assertAlmostEqual(end.y(), 5.0, delta=1e-6)

    def test_disable_snap_returns_current(self):
        end = WhiteboardView._snap_straight_endpoint(
            QPointF(0, 0), QPointF(100, 4), snap_deg=0)
        self.assertAlmostEqual(end.x(), 100.0, delta=1e-6)
        self.assertAlmostEqual(end.y(), 4.0, delta=1e-6)

    def test_snap_deg_is_45(self):
        self.assertEqual(SHIFT_SNAP_DEG, 45.0)


class ShiftLineInteractionTest(unittest.TestCase):
    """端到端鼠标交互：合成 QMouseEvent 走完整落笔→移动→抬笔流程。"""

    @staticmethod
    def _press(view, pos, shift=True):
        ev = QMouseEvent(QEvent.MouseButtonPress, QPointF(pos, pos),
                         Qt.LeftButton, Qt.LeftButton, _mods(shift))
        view.mousePressEvent(ev)

    @staticmethod
    def _move(view, pos, shift=True):
        ev = QMouseEvent(QEvent.MouseMove, QPointF(pos, pos),
                         Qt.NoButton, Qt.LeftButton, _mods(shift))
        view.mouseMoveEvent(ev)

    @staticmethod
    def _release(view, pos, shift=True):
        ev = QMouseEvent(QEvent.MouseButtonRelease, QPointF(pos, pos),
                         Qt.LeftButton, Qt.NoButton, _mods(shift))
        view.mouseReleaseEvent(ev)

    def _stroke(self, view):
        strokes = view.scene()._strokes
        self.assertEqual(len(strokes), 1)
        return strokes[0]

    def test_shift_line_is_two_points(self):
        """Shift 落笔 → 无论沿途多少移动，提交笔迹只有起点 + 终点两点。"""
        view = WhiteboardView()
        self._press(view, 20.0)
        for p in (30.0, 45.0, 60.0, 80.0):
            self._move(view, p)  # 沿水平方向移动（y==x），无吸附偏差
        self._release(view, 80.0)
        s = self._stroke(view)
        self.assertEqual(len(s.points), 2)

    def test_shift_line_ignores_middle_trajectory(self):
        """Shift 直线忽略中间弯折轨迹：终点只由落笔点 + 最后位置决定。"""
        view = WhiteboardView()
        self._press(view, 10.0)
        self._move(view, 50.0)   # 先移到远处
        self._move(view, 12.0)   # 再折返到接近起点
        self._release(view, 12.0)
        s = self._stroke(view)
        self.assertEqual(len(s.points), 2)
        # 终点应靠近最后一次位置，而不是中间最远处
        self.assertLess(s.points[1].x() - s.points[0].x(), 5.0)

    def test_shift_line_snaps_horizontal(self):
        """Shift 直线近水平方向被吸附为完全水平（起点 y == 终点 y）。"""
        view = WhiteboardView()
        self._press(view, 20.0)
        # 构造近水平：x 增大明显、y 只增大一点（屏幕坐标 y 向下）
        ev = QMouseEvent(QEvent.MouseMove, QPointF(120.0, 23.0),
                         Qt.NoButton, Qt.LeftButton, Qt.ShiftModifier)
        view.mouseMoveEvent(ev)
        self._release(view, 120.0, shift=False)
        s = self._stroke(view)
        self.assertEqual(len(s.points), 2)
        self.assertAlmostEqual(s.points[0].y(), s.points[1].y(), delta=1e-6)

    def test_no_shift_preserves_freehand(self):
        """不按 Shift 时自由书写按轨迹采样（零回归）。

        用折线路径（非共线）避免提交时 RDP 把共线点抽掉，直接断言落笔过程中
        的采样点数保留——这才是「未启用 Shift 约束」的直接证据。
        """
        view = WhiteboardView()
        self._press(view, 10.0, shift=False)
        # 交替 x/y 走折线，确保经过多个采样阈值
        for x, y in ((20, 12), (24, 22), (36, 25), (40, 38), (55, 40)):
            ev = QMouseEvent(QEvent.MouseMove, QPointF(x, y),
                             Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
            view.mouseMoveEvent(ev)
        sampled = len(view._current.points)
        self.assertGreater(sampled, 2)
        self._release(view, 55.0, shift=False)
        s = self._stroke(view)
        self.assertGreaterEqual(len(s.points), 2)

    def test_shift_with_highlighter(self):
        """荧光笔 + Shift：规整直线且保持半透明高亮标志。"""
        view = WhiteboardView()
        view.set_highlighter(True)
        self._press(view, 10.0)
        self._move(view, 70.0)
        self._release(view, 70.0)
        s = self._stroke(view)
        self.assertEqual(len(s.points), 2)
        self.assertTrue(s.highlighter)

    def test_shift_with_eraser(self):
        """橡皮擦 + Shift：规整直线且保持 eraser 标志。"""
        view = WhiteboardView()
        view.set_eraser(True)
        self._press(view, 10.0)
        self._move(view, 70.0)
        self._release(view, 70.0)
        s = self._stroke(view)
        self.assertEqual(len(s.points), 2)
        self.assertTrue(s.eraser)

    def test_shift_with_natural_pen(self):
        """自然笔 + Shift：直线两点且半宽一一对应，不崩溃。"""
        view = WhiteboardView()
        view.set_variable_width(True)
        self._press(view, 10.0)
        self._move(view, 70.0)
        self._release(view, 70.0)
        s = self._stroke(view)
        self.assertEqual(len(s.points), 2)
        self.assertTrue(s.uses_variable_width())
        self.assertEqual(len(s._half_widths), 2)

    def test_undo_redo_and_serialize(self):
        """Shift 直线可撤销 / 重做，并经序列化往返后仍为两点直线。"""
        view = WhiteboardView()
        self._press(view, 20.0)
        self._move(view, 80.0)
        self._release(view, 80.0)
        scene = view.scene()
        self.assertEqual(scene.count(), 1)
        # 序列化往返
        data = scene.to_dict()
        restored = WhiteboardScene.from_dict(data)
        self.assertEqual(restored.count(), 1)
        self.assertEqual(len(restored._strokes[0].points), 2)
        # 撤销 / 重做
        self.assertTrue(scene.undo())
        self.assertEqual(scene.count(), 0)
        self.assertTrue(scene.redo())
        self.assertEqual(scene.count(), 1)
        self.assertEqual(len(scene._strokes[0].points), 2)

    def test_laser_mode_with_shift_creates_no_stroke(self):
        """激光笔模式下即使持有 Shift，左键也只作指示、不落笔。"""
        view = WhiteboardView()
        view.set_laser_mode(True)
        self._press(view, 20.0)
        self._move(view, 80.0)
        self._release(view, 80.0)
        self.assertEqual(view.scene().count(), 0)


if __name__ == "__main__":
    unittest.main()
