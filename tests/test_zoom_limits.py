"""智学白板 SmartBoard —— 画布缩放软边界单元测试。

运行：QT_QPA_PLATFORM=offscreen python3.11 tests/test_zoom_limits.py

背景：滚轮 / Ctrl+± 的缩放入口若无约束，放大过头会让视图变换矩阵数值失稳、
      缩小过头会让板书变成一个看不见的点。本改进用纯函数 clamp_zoom_factor
      把单次缩放限制在 [10%, 800%]，常规缩放逐位零回归。
"""

import os
import sys
import math
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication  # noqa: E402

from smartboard.view import (  # noqa: E402
    clamp_zoom_factor,
    clamp_zoom_factor as czf,   # 简写别名，便于表格驱动
    MIN_ZOOM_SCALE,
    MAX_ZOOM_SCALE,
    WhiteboardView,
)

# 与其它测试文件一致的模块级 QApplication 初始化（offscreen 下构造场景需要）
_APP = QApplication.instance() or QApplication([])

import atexit  # noqa: E402
import gc  # noqa: E402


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


class ClampZoomFactorTest(unittest.TestCase):
    """纯函数 clamp_zoom_factor 的零侵入 / 边界 / 非法入参验证。"""

    def test_constants_are_sane(self):
        self.assertLess(MIN_ZOOM_SCALE, 1.0)
        self.assertGreater(MAX_ZOOM_SCALE, 1.0)
        self.assertLess(MIN_ZOOM_SCALE, MAX_ZOOM_SCALE)

    def test_normal_zoom_unchanged(self):
        """目标落在 [MIN, MAX] 内时逐位返回原倍率（零回归）。"""
        cases = [
            (1.0, 1.1), (1.0, 2.0), (1.0, 0.5),
            (2.0, 1.25), (0.5, 2.0), (0.2, 1.5), (4.0, 0.75),
        ]
        for cur, f in cases:
            self.assertEqual(clamp_zoom_factor(cur, f), f,
                             "(%s, %s) 应零侵入" % (cur, f))

    def test_target_at_boundary_unchanged(self):
        """目标恰好等于边界时不触发收紧（== 边界视为合法）。"""
        self.assertEqual(clamp_zoom_factor(1.0, MAX_ZOOM_SCALE), MAX_ZOOM_SCALE)
        self.assertEqual(clamp_zoom_factor(1.0, MIN_ZOOM_SCALE), MIN_ZOOM_SCALE)

    def test_zoom_in_clamped_to_max(self):
        """放大越过上限：等效倍率被夹到恰达 MAX。"""
        eff = clamp_zoom_factor(1.0, 100.0)
        self.assertLess(eff, 100.0)
        self.assertAlmostEqual(1.0 * eff, MAX_ZOOM_SCALE, places=9)

    def test_zoom_out_clamped_to_min(self):
        """缩小越过下限：等效倍率被夹到恰达 MIN。"""
        eff = clamp_zoom_factor(1.0, 0.0001)
        self.assertGreater(eff, 0.0001)
        self.assertAlmostEqual(1.0 * eff, MIN_ZOOM_SCALE, places=9)

    def test_already_over_max_can_still_zoom_in_scenario(self):
        """外部已把 scale 设到越界值时，函数仍能给出有效等效倍率、不抛异常。"""
        eff = clamp_zoom_factor(100.0, 0.5)   # 目标 50 仍越界 -> 夹到 MAX
        self.assertAlmostEqual(100.0 * eff, MAX_ZOOM_SCALE, places=6)
        eff2 = clamp_zoom_factor(100.0, 1.2)  # 目标 120 越界 -> 夹到 MAX
        self.assertAlmostEqual(100.0 * eff2, MAX_ZOOM_SCALE, places=6)

    def test_result_always_within_bounds(self):
        """任意正倍率作用后，结果缩放恒落在 [MIN, MAX]。"""
        for cur in (0.05, 0.5, 1.0, 3.0, 50.0):
            for f in (0.001, 0.1, 1.0, 2.0, 1000.0):
                target = cur * clamp_zoom_factor(cur, f)
                self.assertGreaterEqual(target, MIN_ZOOM_SCALE - 1e-9)
                self.assertLessEqual(target, MAX_ZOOM_SCALE + 1e-9)

    def test_custom_bounds(self):
        """自定义边界生效。"""
        eff = clamp_zoom_factor(1.0, 10.0, min_scale=0.5, max_scale=2.0)
        self.assertAlmostEqual(eff, 2.0, places=9)

    def test_invalid_inputs_return_factor_unchanged(self):
        """非法倍率原样返回 factor，绝不抛异常。"""
        # 非数值 / 非正 / 无穷：断言恒等返回入参
        for bad in (None, "x", 0.0, -1.0, float("inf")):
            self.assertEqual(clamp_zoom_factor(1.0, bad), bad)
        # NaN 原样返回（用 isnan 判定，因 nan != nan）
        self.assertTrue(math.isnan(clamp_zoom_factor(1.0, float("nan"))))
        # 当前缩放非法 -> 回退 cur=1.0 计算，仍给有限有效值
        for bad_cur in (None, "x", 0.0, -3.0, float("nan"), float("inf")):
            eff = clamp_zoom_factor(bad_cur, 1000.0)
            self.assertTrue(math.isfinite(eff))
            self.assertGreater(eff, 0.0)

    def test_invalid_bounds_fall_back_to_defaults(self):
        """非法边界回退到模块默认常量，行为与默认一致。"""
        for lo, hi in ((0.0, 8.0), (5.0, 2.0), (float("nan"), 8.0),
                       (0.1, float("inf")), (None, 8.0)):
            eff = czf(1.0, 1000.0, min_scale=lo, max_scale=hi)
            self.assertAlmostEqual(1.0 * eff, MAX_ZOOM_SCALE, places=9)


class ZoomByLimitTest(unittest.TestCase):
    """headless 验证 zoomBy 实际把视图缩放限制在边界内。"""

    def setUp(self):
        self.view = WhiteboardView()

    def test_repeated_zoom_in_stops_at_max(self):
        for _ in range(50):
            self.view.zoomBy(2.0)
        scale = self.view.transform().m11()
        self.assertLessEqual(scale, MAX_ZOOM_SCALE + 1e-6)
        self.assertGreater(scale, 0.0)

    def test_repeated_zoom_out_stops_at_min(self):
        for _ in range(50):
            self.view.zoomBy(0.5)
        scale = self.view.transform().m11()
        self.assertGreaterEqual(scale, MIN_ZOOM_SCALE - 1e-6)

    def test_single_normal_zoom_matches_original(self):
        """单次常规缩放仍精确等于 factor（零回归）。"""
        self.view.zoomBy(1.25)
        self.assertAlmostEqual(self.view.transform().m11(), 1.25, places=9)

    def test_wheel_style_small_steps_reach_bound(self):
        """连续小步放大（模拟滚轮）最终稳定在上限，不越界。"""
        factor = 1.0015 ** 120
        for _ in range(200):
            self.view.zoomBy(factor)
        self.assertLessEqual(self.view.transform().m11(), MAX_ZOOM_SCALE + 1e-6)

    def test_zoom_limit_does_not_touch_scene(self):
        """限位只作用于视图变换，不改动场景数据。"""
        from smartboard.whiteboard import Stroke
        from PySide6.QtCore import QPointF

        self.view.scene().add_stroke(Stroke("#000000", 4, [QPointF(0, 0), QPointF(10, 10)]))
        before = self.view.scene().count()
        for _ in range(30):
            self.view.zoomBy(3.0)
        self.assertEqual(self.view.scene().count(), before)


if __name__ == "__main__":
    unittest.main()
