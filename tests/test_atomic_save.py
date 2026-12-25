"""智学白板 SmartBoard —— 用户文件原子落盘（手动保存 / SVG 导出）headless 测试。

运行：QT_QPA_PLATFORM=offscreen python3.12 -m pytest tests/test_atomic_save.py -q

覆盖两层：
1) atomic_write_text 纯函数：新建/覆盖往返、Unicode、无临时残留、非法入参、
   写入/替换失败时旧文件逐字节完好、fsync 不支持时安全兜底、嵌套目录自动创建；
2) MainWindow._save / WhiteboardView.export_svg 集成：内容逐字零回归、草稿清理、
   覆盖失败不误清草稿、弹窗取消无副作用。
"""

import os
import sys
import json
import atexit
import gc
import tempfile
import unittest

# 必须在 import PySide6 之前设定 offscreen 平台
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault(
    "SMARTBOARD_DRAFT_DIR", tempfile.mkdtemp(prefix="smartboard_atomic_test_")
)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QPointF  # noqa: E402
from PySide6.QtGui import QColor  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from smartboard.autosave import atomic_write_text  # noqa: E402
from smartboard.main_window import MainWindow  # noqa: E402
from smartboard.whiteboard import Stroke  # noqa: E402
from smartboard.view import WhiteboardView  # noqa: E402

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


class AtomicWriteTextTest(unittest.TestCase):
    """纯函数 atomic_write_text：无 Qt / GUI 依赖，确定性验证。"""

    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix="sb_atomic_")
        self.path = os.path.join(self.directory, "board.json")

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

    def test_create_and_roundtrip_unicode(self):
        text = '{"version": 1, "note": "中文板书 ± ∞ 乡音"}'
        self.assertTrue(atomic_write_text(self.path, text))
        with open(self.path, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), text)
        self.assertFalse(os.path.exists(self.path + ".tmp"))

    def test_overwrite_is_exact(self):
        self.assertTrue(atomic_write_text(self.path, "old content"))
        self.assertTrue(atomic_write_text(self.path, "new content"))
        with open(self.path, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "new content")
        self.assertFalse(os.path.exists(self.path + ".tmp"))

    def test_nested_directory_created(self):
        nested = os.path.join(self.directory, "a", "b", "draft.json")
        self.assertTrue(atomic_write_text(nested, "{}"))
        with open(nested, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "{}")

    def test_invalid_inputs_return_false(self):
        self.assertFalse(atomic_write_text(None, "x"))
        self.assertFalse(atomic_write_text("", "x"))
        self.assertFalse(atomic_write_text(123, "x"))
        self.assertFalse(atomic_write_text(self.path, None))
        self.assertFalse(atomic_write_text(self.path, b"bytes"))
        self.assertFalse(os.path.exists(self.path))

    def test_replace_failure_preserves_old_file_and_cleans_temp(self):
        """模拟 os.replace 中途失败：旧文件必须逐字节完好，临时文件被清理。"""
        old = '{"version": 1, "strokes": "宝贵的旧板书"}'
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(old)
        import smartboard.autosave as autosave_mod
        orig = autosave_mod.os.replace

        def boom(src, dst):
            raise OSError("simulated power failure")

        autosave_mod.os.replace = boom
        try:
            self.assertFalse(atomic_write_text(self.path, "half-written new content"))
        finally:
            autosave_mod.os.replace = orig
        with open(self.path, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), old)
        self.assertFalse(os.path.exists(self.path + ".tmp"))

    def test_unwritable_parent_preserves_old_file(self):
        """目标目录变成只读/不可写时，返回 False 且旧文件内容不变。"""
        old = "untouched"
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(old)
        blocker = os.path.join(self.directory, "blocker")
        # 在 path+"tmp" 的位置创建一个目录，使 open(tmp_path, "w") 抛 IsADirectoryError
        os.mkdir(self.path + ".tmp")
        try:
            self.assertFalse(atomic_write_text(self.path, "new"))
        finally:
            try:
                os.rmdir(self.path + ".tmp")
            except OSError:
                pass
        self.assertFalse(os.path.exists(blocker))
        with open(self.path, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), old)

    def test_fsync_unsupported_still_succeeds(self):
        """老/特殊文件系统不支持 fsync 时安全忽略，仍完成原子写入。"""
        import smartboard.autosave as autosave_mod
        orig = autosave_mod.os.fsync

        def no_fsync(fd):
            raise OSError("fsync not supported")

        autosave_mod.os.fsync = no_fsync
        try:
            self.assertTrue(atomic_write_text(self.path, "ok"))
        finally:
            autosave_mod.os.fsync = orig
        with open(self.path, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "ok")


class ManualSaveIntegrationTest(unittest.TestCase):
    """MainWindow._save 与 WhiteboardView.export_svg 的原子落盘集成。"""

    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix="sb_save_ui_")
        self.path = os.path.join(self.directory, "lesson.json")
        self.window = MainWindow()
        self.window.board.scene().add_stroke(Stroke(
            QColor("#E53935"), 4,
            [QPointF(0, 0), QPointF(50, 30), QPointF(100, 10)],
        ))

    def tearDown(self):
        self.window.close()
        for name in os.listdir(self.directory):
            try:
                os.remove(os.path.join(self.directory, name))
            except OSError:
                pass
        try:
            os.rmdir(self.directory)
        except OSError:
            pass

    def _patch_dialog(self, result):
        import smartboard.main_window as mw_mod
        orig = mw_mod.QFileDialog.getSaveFileName
        mw_mod.QFileDialog.getSaveFileName = staticmethod(
            lambda *args, **kwargs: (result, "")
        )
        return orig

    def _restore_dialog(self, orig):
        import smartboard.main_window as mw_mod
        mw_mod.QFileDialog.getSaveFileName = orig

    def test_save_writes_exact_json_and_clears_draft(self):
        orig = self._patch_dialog(self.path)
        try:
            self.window._save()
        finally:
            self._restore_dialog(orig)
        expected = self.window.board.scene().to_json()
        with open(self.path, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), expected)
        self.assertFalse(os.path.exists(self.path + ".tmp"))
        self.assertFalse(self.window._draft_dirty)
        self.assertFalse(self.window._drafts.has_draft())
        # 保存的 JSON 可无损载入
        loaded = json.loads(expected)
        self.assertEqual(loaded["strokes"][0]["color"].lower(), "#e53935")

    def test_save_overwrite_failure_keeps_old_file_and_draft(self):
        old = '{"version": 1, "strokes": "上节课的板书"}'
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(old)
        self.window._draft_dirty = True
        self.window._drafts.save(self.window.board.scene().to_dict())
        orig = self._patch_dialog(self.path)
        import smartboard.autosave as autosave_mod
        orig_replace = autosave_mod.os.replace

        def boom(src, dst):
            raise OSError("disk full")

        autosave_mod.os.replace = boom
        warnings = []
        import smartboard.main_window as mw_mod
        orig_warn = mw_mod.QMessageBox.warning
        mw_mod.QMessageBox.warning = staticmethod(
            lambda *args, **kwargs: warnings.append(args)
        )
        try:
            self.window._save()
        finally:
            autosave_mod.os.replace = orig_replace
            mw_mod.QMessageBox.warning = orig_warn
            self._restore_dialog(orig)
        with open(self.path, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), old)
        self.assertFalse(os.path.exists(self.path + ".tmp"))
        # 保存失败时草稿必须保留，避免板书彻底丢失
        self.assertTrue(self.window._draft_dirty)
        self.assertTrue(self.window._drafts.has_draft())
        self.assertTrue(warnings)

    def test_save_cancel_leaves_files_alone(self):
        orig = self._patch_dialog("")
        self.window._draft_dirty = True
        try:
            self.window._save()
        finally:
            self._restore_dialog(orig)
        self.assertFalse(os.path.exists(self.path))
        self.assertTrue(self.window._draft_dirty)

    def test_export_svg_atomic_overwrite_failure(self):
        svg_path = os.path.join(self.directory, "lesson.svg")
        old = "<svg>旧图</svg>"
        with open(svg_path, "w", encoding="utf-8") as fh:
            fh.write(old)
        import smartboard.autosave as autosave_mod
        orig_replace = autosave_mod.os.replace

        def boom(src, dst):
            raise OSError("simulated failure")

        autosave_mod.os.replace = boom
        try:
            self.assertFalse(WhiteboardView().export_svg(svg_path))
        finally:
            autosave_mod.os.replace = orig_replace
        with open(svg_path, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), old)
        self.assertFalse(os.path.exists(svg_path + ".tmp"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
