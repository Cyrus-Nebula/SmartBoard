"""智学白板 SmartBoard —— 缩放数值稳定性单元测试。

运行：QT_QPA_PLATFORM=offscreen python3 tests/test_zoom_stability.py

背景：代码体检发现视图缩放链路存在数值失稳风险：
  1) wheelEvent 直接计算 1.0015 ** (-delta)，异常巨大的滚轮增量会
     OverflowError 或下溢为 0（缩放完全无响应）；
  2) zoomBy 未校验倍率是否为有限正数，NaN/inf 倍率会写进 QTransform，
     使视图矩阵永久变为 NaN，连带光标环直径与状态栏「缩放 N%」抛
     ValueError（cannot convert float NaN to integer）连环失效。
本改进以纯函数 wheel_zoom_factor 收敛滚轮增量，并在 zoomBy / 光标环 /
采样阈值 / 状态栏四处统一守护有限性；常规滚轮与缩放逐位零回归。
"""

import atexit
import gc
import math
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QTransform, QWheelEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from smartboard.main_window import MainWindow  # noqa: E402
from smartboard.view import (  # noqa: E402
    MAX_WHEEL_DELTA,
    MAX_ZOOM_SCALE,
    MIN_ZOOM_SCALE,
    WHEEL_ZOOM_BASE,
    WhiteboardView,
    wheel_zoom_factor,
)
from smartboard.whiteboard import Stroke  # noqa: E402

_APP = QApplication.instance() or QApplication([])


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


def _wheel(delta, pos=(100.0, 100.0)):
    """构造一个垂直滚轮事件（QPoint 增量签名兼容 PySide6 6.2.4 与 6.12）。"""
    p = QPointF(pos[0], pos[1])
    return QWheelEvent(
        p, p, QPoint(0, 0), QPoint(0, int(delta)),
        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False,
    )


class WheelZoomFactorTest(unittest.TestCase):
    """纯函数 wheel_zoom_factor 的零回归 / 收敛 / 非法入参验证。"""

    def test_constants_are_sane(self):
        self.assertGreater(WHEEL_ZOOM_BASE, 1.0)
        self.assertGreater(MAX_WHEEL_DELTA, 0.0)

    def test_normal_delta_zero_regression(self):
        """常规滚轮增量与旧表达式 1.0015 ** (-delta) 逐位一致。"""
        for delta in (0, 1, -1, 30, -30, 120, -120, 240, -360, 600, -600):
            self.assertEqual(
                wheel_zoom_factor(delta), WHEEL_ZOOM_BASE ** (-delta),
                "delta=%s 应逐位零回归" % delta,
            )

    def test_extreme_delta_clamped_without_overflow(self):
        """极端增量被夹到边界，绝不 OverflowError / 下溢为 0。"""
        for delta in (10 ** 6, -10 ** 6, 10 ** 12, -10 ** 12):
            f = wheel_zoom_factor(delta)
            self.assertTrue(math.isfinite(f))
            self.assertGreater(f, 0.0)
            expected = WHEEL_ZOOM_BASE ** (-MAX_WHEEL_DELTA
                                          if delta > 0 else MAX_WHEEL_DELTA)
            self.assertAlmostEqual(f, expected, places=12)

    def test_custom_max_delta(self):
        """自定义增量上限生效。"""
        self.assertAlmostEqual(
            wheel_zoom_factor(1000, max_delta=120),
            WHEEL_ZOOM_BASE ** (-120), places=12,
        )

    def test_invalid_inputs_fall_back_to_neutral(self):
        """非法入参一律返回 1.0（不缩放），绝不抛异常。"""
        for bad in (None, "x", float("nan"), float("inf"), float("-inf"), 10 ** 400):
            self.assertEqual(wheel_zoom_factor(bad), 1.0)
        for kw in ({"base": 0}, {"base": -1}, {"base": float("nan")},
                   {"base": float("inf")}, {"max_delta": 0},
                   {"max_delta": -10}, {"max_delta": float("nan")},
                   {"max_delta": float("inf")}):
            self.assertEqual(wheel_zoom_factor(120, **kw), 1.0)

    def test_result_always_finite_positive(self):
        """任意增量下结果恒为有限正数。"""
        for delta in (-10 ** 9, -100000, -120, 0, 120, 100000, 10 ** 9):
            f = wheel_zoom_factor(delta)
            self.assertTrue(math.isfinite(f))
            self.assertGreater(f, 0.0)


class ZoomNumericalStabilityTest(unittest.TestCase):
    """headless 验证非法倍率/极端滚轮不会污染视图变换与状态栏。"""

    def setUp(self):
        self.view = WhiteboardView()

    def test_zoomBy_rejects_invalid_factors(self):
        """NaN/inf/非正/非数值倍率被忽略，变换保持有限单位矩阵。"""
        for bad in (float("nan"), float("inf"), float("-inf"), 0.0, -2.0,
                    None, "x", 10 ** 400):
            self.view.zoomBy(bad)
            scale = self.view.transform().m11()
            self.assertTrue(math.isfinite(scale))
            self.assertAlmostEqual(scale, 1.0, places=9)
            self.assertTrue(math.isfinite(self.view.transform().m22()))

    def test_zoomBy_normal_factor_zero_regression(self):
        """常规倍率仍精确生效。"""
        self.view.zoomBy(1.25)
        self.assertAlmostEqual(self.view.transform().m11(), 1.25, places=9)

    def test_zoomBy_self_heals_poisoned_transform(self):
        """外部已污染成 NaN 的变换矩阵在下次缩放时自愈复位。"""
        self.view.setTransform(QTransform(
            float("nan"), 0.0, 0.0,
            0.0, float("nan"), 0.0,
            0.0, 0.0, 1.0,
        ))
        self.view.zoomBy(1.5)
        scale = self.view.transform().m11()
        self.assertTrue(math.isfinite(scale))
        self.assertGreater(scale, 0.0)

    def test_wheel_normal_delta_zero_regression(self):
        """常规滚轮步长与旧公式逐位一致。"""
        for delta in (120, -120):
            v = WhiteboardView()
            v.wheelEvent(_wheel(delta))
            self.assertAlmostEqual(
                v.transform().m11(), WHEEL_ZOOM_BASE ** (-delta), places=9,
            )

    def test_wheel_extreme_delta_stays_finite_and_bounded(self):
        """极端滚轮增量不抛 OverflowError，缩放保持有限且遵守软边界。"""
        for delta in (10 ** 6, -10 ** 6):
            v = WhiteboardView()
            v.wheelEvent(_wheel(delta))
            scale = v.transform().m11()
            self.assertTrue(math.isfinite(scale))
            self.assertGreaterEqual(scale, MIN_ZOOM_SCALE - 1e-6)
            self.assertLessEqual(scale, MAX_ZOOM_SCALE + 1e-6)
            expected = wheel_zoom_factor(delta)
            self.assertAlmostEqual(scale, expected, places=6)

    def test_wheel_repeated_extreme_deltas_never_corrupt(self):
        """连续极端滚轮事件后变换矩阵仍健康、可继续正常缩放。"""
        for delta in (10 ** 8, -10 ** 8, 10 ** 8, -120):
            self.view.wheelEvent(_wheel(delta))
        scale = self.view.transform().m11()
        self.assertTrue(math.isfinite(scale))
        self.assertGreaterEqual(scale, MIN_ZOOM_SCALE - 1e-6)
        self.assertLessEqual(scale, MAX_ZOOM_SCALE + 1e-6)

    def test_cursor_and_sample_threshold_guard_nonfinite_scale(self):
        """变换矩阵非有限时，光标环直径与采样阈值均安全回退为 1:1 口径。"""
        v = WhiteboardView()
        v.set_pen_width(6)
        v.setTransform(QTransform(
            float("nan"), 0.0, 0.0,
            0.0, float("nan"), 0.0,
            0.0, 0.0, 1.0,
        ))
        self.assertAlmostEqual(v.pen_cursor.diameter(), 6.0, places=6)
        self.assertAlmostEqual(v._scene_sample_threshold(), 1.0, places=6)

    def test_statusbar_guard_nonfinite_scale(self):
        """状态栏在异常变换矩阵下不抛 ValueError，安全显示 100%。"""
        w = MainWindow()
        w.board.setTransform(QTransform(
            float("nan"), 0.0, 0.0,
            0.0, float("nan"), 0.0,
            0.0, 0.0, 1.0,
        ))
        w._update_status()
        self.assertIn("缩放 100%", w._status_label.text())

    def test_extreme_wheel_does_not_touch_scene(self):
        """极端滚轮只影响视图变换，不改动场景笔迹与序列化。"""
        s = self.view.scene()
        stroke = Stroke("#000000", 4, [QPointF(0, 0), QPointF(10, 10)])
        s.add_stroke(stroke)
        before = s.to_json()
        for delta in (10 ** 8, -10 ** 8, 120):
            self.view.wheelEvent(_wheel(delta))
        self.assertEqual(s.count(), 1)
        self.assertEqual(s.to_json(), before)


if __name__ == "__main__":
    unittest.main()
