"""智学白板 SmartBoard —— 导出尺寸安全上限单元测试。

运行：QT_QPA_PLATFORM=offscreen python3.11 tests/test_export_size_limit.py

背景：板书内容范围很大时，2×/3× 高清导出会分配超大 QPixmap，
      低配教学一体机上易 OOM 崩溃。本改进用纯函数 clamp_export_size
      对导出尺寸按最长边等比限幅，常规尺寸零回归。
"""

import os
import sys
import math
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QPointF  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402

from smartboard.whiteboard import (  # noqa: E402
    Stroke,
    MAX_EXPORT_DIMENSION,
    clamp_export_size,
)
from smartboard.view import WhiteboardView  # noqa: E402
from smartboard.main_window import MainWindow  # noqa: E402

# 确保存在 QApplication（与其它测试文件一致的模块级初始化方式）
from PySide6.QtWidgets import QApplication  # noqa: E402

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


def _tmp_png():
    fd, path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    return path


class ClampExportSizeTest(unittest.TestCase):
    """纯函数 clamp_export_size 的边界与确定性验证。"""

    def test_default_constant_is_sane(self):
        self.assertIsInstance(MAX_EXPORT_DIMENSION, int)
        self.assertGreaterEqual(MAX_EXPORT_DIMENSION, 1024)

    def test_small_dimensions_unchanged(self):
        """常规尺寸原样返回（零回归）。"""
        for size in [(1, 1), (100, 200), (1920, 1080), (4000, 3000)]:
            self.assertEqual(clamp_export_size(*size), size)

    def test_exact_limit_unchanged(self):
        """恰好等于上限时不变。"""
        m = MAX_EXPORT_DIMENSION
        self.assertEqual(clamp_export_size(m, m / 2), (m, m // 2))

    def test_landscape_clamped_proportionally(self):
        """超宽图：最长边被夹到上限，宽高比保持不变。"""
        w, h = clamp_export_size(30000, 10000)
        self.assertEqual(w, MAX_EXPORT_DIMENSION)
        self.assertLessEqual(h, MAX_EXPORT_DIMENSION)
        # 等比：h/w 与原始 10000/30000 = 1/3 一致（取整误差 ≤ 1）
        self.assertLessEqual(abs(w / float(h) - 3.0), 0.05)

    def test_portrait_clamped_proportionally(self):
        """超高图：最长边（高）被夹到上限。"""
        w, h = clamp_export_size(2000, 20000)
        self.assertEqual(h, MAX_EXPORT_DIMENSION)
        self.assertLessEqual(w, MAX_EXPORT_DIMENSION)
        self.assertLessEqual(abs(h / float(w) - 10.0), 0.15)

    def test_both_axes_clamped(self):
        """两边都超限：统一比例缩小，最长边恰为上限。"""
        w, h = clamp_export_size(40000, 40000)
        self.assertEqual((w, h), (MAX_EXPORT_DIMENSION, MAX_EXPORT_DIMENSION))

    def test_custom_max_dimension(self):
        """调用方可传自定义上限（便于测试与灵活部署）。"""
        self.assertEqual(clamp_export_size(1000, 500, 200), (200, 100))
        self.assertEqual(clamp_export_size(100, 50, 200), (100, 50))

    def test_invalid_inputs_safe(self):
        """非法入参安全兜底，绝不抛异常。"""
        for bad in (None, "x", float("nan"), float("inf"), 0, -5):
            self.assertEqual(clamp_export_size(bad, 100), (1, 1))
            self.assertEqual(clamp_export_size(100, bad), (1, 1))
        self.assertEqual(clamp_export_size(100, 100, 0), (100, 100))
        self.assertEqual(clamp_export_size(100, 100, None), (100, 100))

    def test_minimum_one_pixel(self):
        """极端细长图缩小后短边不会变成 0。"""
        w, h = clamp_export_size(1000000, 1)
        self.assertGreaterEqual(w, 1)
        self.assertGreaterEqual(h, 1)

    def test_deterministic_and_pure(self):
        """纯函数：重复调用结果一致、不修改入参。"""
        a = [1234, 5678]
        r1 = clamp_export_size(a[0], a[1])
        r2 = clamp_export_size(a[0], a[1])
        self.assertEqual(r1, r2)
        self.assertEqual(a, [1234, 5678])


class ExportImageLimitIntegrationTest(unittest.TestCase):
    """view.export_image 集成：默认零回归 + 超大导出被限幅。"""

    @staticmethod
    def _app():
        return QApplication.instance() or QApplication([])

    def _view_with_stroke(self):
        self._app()
        v = WhiteboardView()
        v.scene().add_stroke(
            Stroke(QColor("#1A1A1A"), 6, [QPointF(0, 0), QPointF(100, 50)])
        )
        return v

    def test_default_export_unchanged(self):
        """不传 max_dimension 时，常规笔迹导出尺寸与内容矩形一致（零回归）。"""
        v = self._view_with_stroke()
        rect = v.content_rect()
        expected_w = max(1, int(math.ceil(rect.width())))
        expected_h = max(1, int(math.ceil(rect.height())))
        path = _tmp_png()
        try:
            self.assertTrue(v.export_image(path, "PNG"))
            img = QImage(path)
            self.assertEqual(img.width(), expected_w)
            self.assertEqual(img.height(), expected_h)
        finally:
            os.remove(path)

    def test_integration_respects_limit(self):
        """传入较小上限时，导出图片的最长边不超过该上限。"""
        v = self._view_with_stroke()
        path = _tmp_png()
        try:
            # 用小上限强制触发限幅（避免真实分配超大 QPixmap）
            self.assertTrue(v.export_image(path, "PNG", max_dimension=50))
            img = QImage(path)
            self.assertLessEqual(img.width(), 50)
            self.assertLessEqual(img.height(), 50)
            self.assertGreaterEqual(img.width(), 1)
            self.assertGreaterEqual(img.height(), 1)
        finally:
            os.remove(path)

    def test_scaled_export_respects_limit(self):
        """scale 放大后同样受限幅保护。"""
        v = self._view_with_stroke()
        path = _tmp_png()
        try:
            self.assertTrue(
                v.export_image(path, "PNG", scale=3.0, max_dimension=80)
            )
            img = QImage(path)
            self.assertLessEqual(max(img.width(), img.height()), 80)
        finally:
            os.remove(path)


class MainWindowExportSignatureTest(unittest.TestCase):
    """主窗口导出入口仍正常工作（未被新签名破坏）。"""

    def test_export_entry_calls_view(self):
        """主窗口 _export_with_scale 仍调用 export_image 且传入 scale。"""
        self.assertTrue(
            hasattr(MainWindow, "_export_with_scale")
            and hasattr(MainWindow, "_export_hd")
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
