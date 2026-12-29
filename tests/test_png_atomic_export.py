"""智学白板 SmartBoard —— 二进制原子落盘与 PNG 导出防护 headless 测试。

运行：QT_QPA_PLATFORM=offscreen /usr/bin/python3.12 -m pytest tests/test_png_atomic_export.py -q

代码体检发现：手动保存、SVG 导出与草稿自动保存已统一走 atomic_write_text
（临时文件 + fsync + os.replace），唯独 PNG 导出仍直接 pixmap.save(path, fmt)
覆盖目标文件；磁盘满/断电/进程被杀会把教师上次导出的板书图片截断成损坏文件。
本测试覆盖两层：
1) atomic_write_bytes 纯函数：新建/覆盖往返、二进制保真、嵌套目录、非法入参、
   替换失败与不支持 fsync 时旧文件逐字节完好且无临时文件残留；
2) WhiteboardView.export_image / MainWindow._export_with_scale 集成：PNG 图像
   内容零回归、覆盖成功/失败的原子性与提示。
"""

import os
import sys
import atexit
import gc
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault(
    "SMARTBOARD_DRAFT_DIR", tempfile.mkdtemp(prefix="smartboard_png_atomic_")
)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QPointF  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import smartboard.autosave as autosave_mod  # noqa: E402
from smartboard.autosave import atomic_write_bytes, atomic_write_text  # noqa: E402
from smartboard.main_window import MainWindow  # noqa: E402
from smartboard.view import WhiteboardView  # noqa: E402
from smartboard.whiteboard import Stroke  # noqa: E402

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


class AtomicWriteBytesTest(unittest.TestCase):
    """纯标准库 atomic_write_bytes：无 Qt / GUI 依赖。"""

    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix="sb_bytes_")
        self.path = os.path.join(self.directory, "export.png")

    def tearDown(self):
        for name in os.listdir(self.directory):
            try:
                os.remove(os.path.join(self.directory, name))
            except OSError:
                pass
        try:
            os.rmdir(self.directory)
        except OSError:
            pass

    def test_create_and_binary_roundtrip(self):
        payload = b"\x89PNG\r\n\x1a\n\x00\xff\xfe" + bytes(range(256)) + b"\x00"
        self.assertTrue(atomic_write_bytes(self.path, payload))
        with open(self.path, "rb") as fh:
            self.assertEqual(fh.read(), payload)
        self.assertFalse(os.path.exists(self.path + ".tmp"))

    def test_bytearray_accepted_and_overwrite_exact(self):
        self.assertTrue(atomic_write_bytes(self.path, b"old image"))
        self.assertTrue(atomic_write_bytes(self.path, bytearray(b"new image")))
        with open(self.path, "rb") as fh:
            self.assertEqual(fh.read(), b"new image")
        self.assertFalse(os.path.exists(self.path + ".tmp"))

    def test_nested_directory_created(self):
        nested = os.path.join(self.directory, "a", "b", "out.png")
        self.assertTrue(atomic_write_bytes(nested, b"png"))
        with open(nested, "rb") as fh:
            self.assertEqual(fh.read(), b"png")

    def test_invalid_inputs_return_false(self):
        self.assertFalse(atomic_write_bytes(None, b"x"))
        self.assertFalse(atomic_write_bytes("", b"x"))
        self.assertFalse(atomic_write_bytes(123, b"x"))
        self.assertFalse(atomic_write_bytes(self.path, None))
        self.assertFalse(atomic_write_bytes(self.path, "text not bytes"))
        self.assertFalse(atomic_write_bytes(self.path, 42))
        self.assertFalse(os.path.exists(self.path))

    def test_replace_failure_preserves_old_file_and_cleans_temp(self):
        old = b"\x89PNG old lesson board"
        with open(self.path, "wb") as fh:
            fh.write(old)
        orig = autosave_mod.os.replace

        def boom(src, dst):
            raise OSError("simulated disk full")

        autosave_mod.os.replace = boom
        try:
            self.assertFalse(atomic_write_bytes(self.path, b"half-written"))
        finally:
            autosave_mod.os.replace = orig
        with open(self.path, "rb") as fh:
            self.assertEqual(fh.read(), old)
        self.assertFalse(os.path.exists(self.path + ".tmp"))

    def test_fsync_unsupported_still_succeeds(self):
        orig = autosave_mod.os.fsync

        def no_fsync(fd):
            raise OSError("fsync not supported")

        autosave_mod.os.fsync = no_fsync
        try:
            self.assertTrue(atomic_write_bytes(self.path, b"ok"))
        finally:
            autosave_mod.os.fsync = orig
        with open(self.path, "rb") as fh:
            self.assertEqual(fh.read(), b"ok")

    def test_atomic_write_text_still_utf8_zero_regression(self):
        text = "中文板书 ± ∞"
        self.assertTrue(atomic_write_text(self.path, text))
        with open(self.path, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), text)


class PngExportAtomicIntegrationTest(unittest.TestCase):
    """WhiteboardView.export_image 与 MainWindow 导出路径的原子性集成。"""

    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix="sb_png_ui_")
        self.path = os.path.join(self.directory, "lesson.png")
        self.scene = WhiteboardView().scene()
        self.scene.add_stroke(Stroke(
            QColor("#E53935"), 4,
            [QPointF(0, 0), QPointF(60, 40), QPointF(120, 10)],
        ))
        self.view = WhiteboardView(self.scene)

    def tearDown(self):
        for name in os.listdir(self.directory):
            try:
                os.remove(os.path.join(self.directory, name))
            except OSError:
                pass
        try:
            os.rmdir(self.directory)
        except OSError:
            pass

    def _patch_replace_fail(self):
        orig = autosave_mod.os.replace

        def boom(src, dst):
            raise OSError("simulated power failure")

        autosave_mod.os.replace = boom
        return orig

    def test_export_writes_valid_png_and_no_temp_left(self):
        self.assertTrue(self.view.export_image(self.path, "PNG"))
        with open(self.path, "rb") as fh:
            raw = fh.read()
        self.assertTrue(raw.startswith(b"\x89PNG\r\n\x1a\n"))
        image = QImage.fromData(raw, "PNG")
        self.assertFalse(image.isNull())
        self.assertGreater(image.width(), 0)
        self.assertGreater(image.height(), 0)
        self.assertFalse(os.path.exists(self.path + ".tmp"))

    def test_export_bytes_identical_to_direct_pixmap_save(self):
        """原子导出与旧 pixmap.save(path, fmt) 编码逐字节一致（零回归）。"""
        from PySide6.QtGui import QPainter, QPixmap
        from PySide6.QtCore import QRectF, Qt as QtCoreQt
        import math

        rect = self.view.content_rect()
        width = max(1, int(math.ceil(rect.width())))
        height = max(1, int(math.ceil(rect.height())))
        pixmap = QPixmap(width, height)
        pixmap.fill(self.scene.backgroundBrush().color())
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        self.scene.render(
            painter, QRectF(0.0, 0.0, float(width), float(height)),
            rect, QtCoreQt.IgnoreAspectRatio,
        )
        painter.end()
        direct_path = os.path.join(self.directory, "direct.png")
        self.assertTrue(pixmap.save(direct_path, "PNG"))
        self.assertTrue(self.view.export_image(self.path, "PNG"))
        with open(direct_path, "rb") as f1, open(self.path, "rb") as f2:
            self.assertEqual(f2.read(), f1.read())

    def test_overwrite_success_replaces_old_image(self):
        old = b"\x89PNG old export kept until replace"
        with open(self.path, "wb") as fh:
            fh.write(old)
        self.assertTrue(self.view.export_image(self.path, "PNG"))
        with open(self.path, "rb") as fh:
            raw = fh.read()
        self.assertNotEqual(raw, old)
        self.assertTrue(raw.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertFalse(os.path.exists(self.path + ".tmp"))

    def test_overwrite_failure_preserves_old_png_byte_for_byte(self):
        old = b"\x89PNG previous lesson export - must not be truncated"
        with open(self.path, "wb") as fh:
            fh.write(old)
        orig = self._patch_replace_fail()
        try:
            self.assertFalse(self.view.export_image(self.path, "PNG"))
        finally:
            autosave_mod.os.replace = orig
        with open(self.path, "rb") as fh:
            self.assertEqual(fh.read(), old)
        self.assertFalse(os.path.exists(self.path + ".tmp"))

    def test_main_window_export_failure_warns_and_does_not_remember_path(self):
        window = MainWindow()
        try:
            window.board.scene().add_stroke(Stroke(
                QColor("#1A1A1A"), 4, [QPointF(0, 0), QPointF(80, 20)]
            ))
            old = b"\x89PNG previous export"
            with open(self.path, "wb") as fh:
                fh.write(old)
            import smartboard.main_window as mw_mod
            orig_dialog = mw_mod.QFileDialog.getSaveFileName
            orig_warn = mw_mod.QMessageBox.warning
            warnings = []
            mw_mod.QFileDialog.getSaveFileName = staticmethod(
                lambda *args, **kwargs: (self.path, "")
            )
            mw_mod.QMessageBox.warning = staticmethod(
                lambda *args, **kwargs: warnings.append(args)
            )
            orig = self._patch_replace_fail()
            try:
                window._export()
            finally:
                autosave_mod.os.replace = orig
                mw_mod.QFileDialog.getSaveFileName = orig_dialog
                mw_mod.QMessageBox.warning = orig_warn
            with open(self.path, "rb") as fh:
                self.assertEqual(fh.read(), old)
            self.assertFalse(os.path.exists(self.path + ".tmp"))
            self.assertTrue(warnings)
            self.assertIsNone(window._dialog_paths.get("png"))
        finally:
            window.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
