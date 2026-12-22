"""智学白板 SmartBoard —— 「适应内容」遵守缩放软边界的单元测试。

运行：QT_QPA_PLATFORM=offscreen python3.12 tests/test_fit_to_content_bounds.py

背景：画布缩放软边界 [10%, 800%] 原先只约束滚轮 / Ctrl+± 的 zoomBy 入口，
      而「适应内容」（Ctrl+F）直接调用 fitInView，一次性按内容尺寸确定缩放，
      极小板书可被放大到几十倍（变换矩阵数值膨胀、失真），巨幅板书可被缩到
      10% 以下（板书缩成看不见的点）。本改进用纯函数 clamp_view_scale 收口，
      常规范围逐位零回归，仅越界时夹到边界并居中显示。
"""

import os
import sys
import math
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt, QPointF, QRectF  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from smartboard.view import (  # noqa: E402
    clamp_view_scale,
    MIN_ZOOM_SCALE,
    MAX_ZOOM_SCALE,
    WhiteboardView,
)
from smartboard.whiteboard import Stroke, WhiteboardScene  # noqa: E402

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


class ClampViewScaleTest(unittest.TestCase):
    """纯函数 clamp_view_scale 的零侵入 / 边界 / 非法入参验证。"""

    def test_normal_scale_unchanged(self):
        """目标落在 [MIN, MAX] 内时逐位返回原值（零回归）。"""
        for s in (0.1, 0.5, 1.0, 2.0, 7.999, 8.0):
            self.assertEqual(clamp_view_scale(s), s)

    def test_boundary_values_exact(self):
        self.assertEqual(clamp_view_scale(MIN_ZOOM_SCALE), MIN_ZOOM_SCALE)
        self.assertEqual(clamp_view_scale(MAX_ZOOM_SCALE), MAX_ZOOM_SCALE)

    def test_too_large_clamped_to_max(self):
        self.assertEqual(clamp_view_scale(100.0), MAX_ZOOM_SCALE)
        self.assertEqual(clamp_view_scale(8.2619), MAX_ZOOM_SCALE)

    def test_too_small_clamped_to_min(self):
        self.assertEqual(clamp_view_scale(0.0001), MIN_ZOOM_SCALE)
        self.assertEqual(clamp_view_scale(0.05), MIN_ZOOM_SCALE)

    def test_invalid_scale_falls_back_to_one(self):
        for bad in (None, "x", [], 0.0, -1.0, float("inf"), float("-inf"), float("nan")):
            self.assertEqual(clamp_view_scale(bad), 1.0)

    def test_invalid_bounds_fall_back_to_defaults(self):
        for lo, hi in ((0.0, 8.0), (5.0, 2.0), (float("nan"), 8.0),
                       (0.1, float("inf")), (None, 8.0)):
            self.assertEqual(clamp_view_scale(1000.0, lo, hi), MAX_ZOOM_SCALE)
            self.assertEqual(clamp_view_scale(0.001, lo, hi), MIN_ZOOM_SCALE)

    def test_custom_bounds(self):
        self.assertEqual(clamp_view_scale(10.0, 0.5, 2.0), 2.0)
        self.assertEqual(clamp_view_scale(0.1, 0.5, 2.0), 0.5)

    def test_deterministic_and_pure(self):
        args = [12.34, 0.2, 8.0]
        first = clamp_view_scale(*args)
        self.assertEqual(args, [12.34, 0.2, 8.0])
        self.assertEqual(first, clamp_view_scale(*args))


class FitToContentBoundsTest(unittest.TestCase):
    """headless 端到端：fit_to_content 常规格局零回归、越界被夹住。"""

    def setUp(self):
        self.scene = WhiteboardScene()
        self.view = WhiteboardView(self.scene)
        self.view.resize(1000, 700)
        self.view.show()
        _APP.processEvents()

    def tearDown(self):
        self.view.close()
        _APP.processEvents()

    def _add_line(self, x0, y0, x1, y1):
        self.scene.add_stroke(
            Stroke("#1A1A1A", 4, [QPointF(x0, y0), QPointF(x1, y1)])
        )

    def test_tiny_content_clamped_to_max_zoom(self):
        """极小板书（10px 短线）一键总览不再突破 800% 上限。"""
        self._add_line(0, 0, 10, 0)
        self.view.fit_to_content()
        self.assertLessEqual(self.view.transform().m11(), MAX_ZOOM_SCALE + 1e-6)
        self.assertAlmostEqual(self.view.transform().m11(), MAX_ZOOM_SCALE, places=6)
        # 内容中心应居于视口中心附近（居中展示，而非跑偏）
        vp_center = self.view.viewport().rect().center()
        scene_center = self.view.mapFromScene(QPointF(5, 0))
        self.assertAlmostEqual(scene_center.x(), vp_center.x(), delta=2.0)
        self.assertAlmostEqual(scene_center.y(), vp_center.y(), delta=2.0)

    def test_single_point_content_clamped_to_max_zoom(self):
        """单个落笔点（零宽高内容）总览也不突破上限。"""
        self.scene.add_stroke(Stroke("#1A1A1A", 4, [QPointF(0, 0)]))
        self.view.fit_to_content()
        self.assertGreater(self.view.transform().m11(), 0.0)
        self.assertLessEqual(self.view.transform().m11(), MAX_ZOOM_SCALE + 1e-6)

    def test_huge_content_clamped_to_min_zoom(self):
        """巨幅板书一键总览不再被缩到 10% 以下。"""
        self._add_line(-25000, -15000, 25000, 15000)
        self.view.fit_to_content()
        self.assertGreaterEqual(self.view.transform().m11(), MIN_ZOOM_SCALE - 1e-6)
        self.assertAlmostEqual(self.view.transform().m11(), MIN_ZOOM_SCALE, places=6)

    def test_normal_content_matches_original_fitInView(self):
        """常规板书（目标缩放落在软边界内）与旧 fitInView 逐位一致（零回归）。"""
        self._add_line(0, 0, 400, 300)
        rect = self.view.content_rect(40.0)
        self.view.fitInView(rect, Qt.KeepAspectRatio)
        expected = self.view.transform().m11()
        self.assertGreater(expected, MIN_ZOOM_SCALE)
        self.assertLess(expected, MAX_ZOOM_SCALE)
        # 复位后走新 fit_to_content，应逐位得到相同缩放
        self.view.reset_view()
        self.view.fit_to_content()
        self.assertAlmostEqual(self.view.transform().m11(), expected, places=9)

    def test_empty_board_falls_back_to_reset(self):
        """空板总览退化为复位（缩放归 1）。"""
        self.view.zoomBy(3.0)
        self.view.fit_to_content()
        self.assertAlmostEqual(self.view.transform().m11(), 1.0, places=9)

    def test_repeated_fit_is_idempotent_and_bounded(self):
        """连续多次总览幂等，且之后滚轮缩放仍受边界约束。"""
        self._add_line(0, 0, 10, 0)
        self.view.fit_to_content()
        first = self.view.transform().m11()
        self.view.fit_to_content()
        self.assertAlmostEqual(self.view.transform().m11(), first, places=9)
        for _ in range(20):
            self.view.zoomBy(2.0)
        self.assertLessEqual(self.view.transform().m11(), MAX_ZOOM_SCALE + 1e-6)

    def test_view_only_no_scene_mutation(self):
        """限位只作用于视图变换，不改动场景笔迹与序列化。"""
        self._add_line(0, 0, 10, 0)
        before = self.scene.to_json()
        self.view.fit_to_content()
        self.assertEqual(self.scene.to_json(), before)
        # 光标环直径随缩放同步（10px 短线 → 8x → 4*8=32）
        self.assertAlmostEqual(self.view.pen_cursor.diameter(), 32.0, places=6)

    def test_cursor_ring_synced_for_huge_content(self):
        """巨幅板书夹到 0.1 后预览环同步（4*0.1=0.4，受控件 1px 下限保护）。"""
        self._add_line(-25000, -15000, 25000, 15000)
        self.view.fit_to_content()
        self.assertAlmostEqual(self.view.pen_cursor.diameter(), 1.0, places=6)


if __name__ == "__main__":
    unittest.main()
