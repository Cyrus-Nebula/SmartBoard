"""智学白板 SmartBoard —— 白板保存/载入扩展名口径统一测试。

运行：QT_QPA_PLATFORM=offscreen python3 -m pytest tests/test_board_file_extension.py -q

背景：QFileDialog 默认 defaultSuffix 为空，手动「保存」若输入不带后缀的文件名
（如「第三章板书」），会落盘为无扩展名文件，随后「载入」对话框的 *.json 过滤器
找不到它；而 PNG / SVG 导出早已在写盘前补齐后缀。本测试覆盖两层：
1) 纯函数 ensure_board_extension（正常/已带后缀/大小写/非法入参/确定性/无副作用）；
2) headless 集成：无后缀保存自动补 .json 且可经载入对话框恢复、已带后缀零回归、
   连续保存覆盖同一文件、载入过滤器包含「所有文件」以兼容历史无后缀板书、
   取消/保存失败不污染路径记忆与草稿。
"""

import atexit
import gc
import json
import os
import shutil
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault(
    "SMARTBOARD_DRAFT_DIR", tempfile.mkdtemp(prefix="smartboard_ext_test_")
)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QPointF  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox  # noqa: E402

from smartboard.main_window import (  # noqa: E402
    MainWindow,
    BOARD_EXTENSION,
    BOARD_FILE_FILTER,
    DIALOG_ROLE_BOARD,
    ensure_board_extension,
)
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


class BoardExtensionLogicTest(unittest.TestCase):
    """纯标准库逻辑：无 Qt / GUI 依赖，兼容 Python 3.7。"""

    def test_missing_extension_gets_appended(self):
        self.assertEqual(ensure_board_extension("lesson"), "lesson.json")
        self.assertEqual(
            ensure_board_extension("/tmp/class3/第三章板书"),
            "/tmp/class3/第三章板书.json",
        )
        self.assertEqual(ensure_board_extension(".hidden"), ".hidden.json")

    def test_existing_extension_is_unchanged(self):
        for path in ("lesson.json", "/tmp/a.json", "lesson.JSON", "a.b.json"):
            self.assertEqual(ensure_board_extension(path), path)

    def test_custom_extension_and_invalid_extension_fallback(self):
        self.assertEqual(ensure_board_extension("note", ".board"), "note.board")
        self.assertEqual(ensure_board_extension("note", ".BOARD"), "note.BOARD")
        for bad in (None, "", ".", "json", 123, [], {}):
            self.assertEqual(ensure_board_extension("note", bad), "note.json")

    def test_invalid_path_is_returned_unchanged(self):
        for bad in (None, "", "   ", 123, [], {}):
            self.assertEqual(ensure_board_extension(bad), bad)

    def test_pure_deterministic_and_no_side_effect(self):
        path = "/tmp/板书"
        snapshot = str(path)
        a = ensure_board_extension(path)
        b = ensure_board_extension(path)
        self.assertEqual(a, b)
        self.assertEqual(path, snapshot)
        self.assertEqual(BOARD_EXTENSION, ".json")
        self.assertIn("*.json", BOARD_FILE_FILTER)
        self.assertIn("所有文件", BOARD_FILE_FILTER)


class BoardExtensionIntegrationTest(unittest.TestCase):
    """headless 端到端：保存 → 落盘 → 载入 → 路径记忆。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sb_ext_int_")
        self.window = MainWindow()
        self.window.board.scene().add_stroke(
            Stroke("#1A1A1A", 4, [QPointF(10.0, 10.0), QPointF(80.0, 60.0)])
        )
        self.calls = []
        self._orig_save = QFileDialog.getSaveFileName
        self._orig_open = QFileDialog.getOpenFileName
        self._orig_warn = QMessageBox.warning
        self._warnings = []

        def fake_save(*args, **kwargs):
            self.calls.append(("save", args, kwargs))
            return self._next_save

        def fake_open(*args, **kwargs):
            self.calls.append(("open", args, kwargs))
            return self._next_open

        def fake_warn(*args, **kwargs):
            self._warnings.append(args)

        QFileDialog.getSaveFileName = staticmethod(fake_save)
        QFileDialog.getOpenFileName = staticmethod(fake_open)
        QMessageBox.warning = staticmethod(fake_warn)
        self._next_save = ("", "")
        self._next_open = ("", "")

    def tearDown(self):
        QFileDialog.getSaveFileName = self._orig_save
        QFileDialog.getOpenFileName = self._orig_open
        QMessageBox.warning = self._orig_warn
        self.window.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _path(self, name):
        return os.path.join(self.tmp, name)

    def test_save_without_extension_creates_json_file_and_can_load(self):
        raw = self._path("第三章板书")
        self._next_save = (raw, "白板文件 (*.json)")
        self.window._save()
        expected = raw + ".json"
        self.assertFalse(os.path.exists(raw))
        self.assertTrue(os.path.isfile(expected))
        with open(expected, "r", encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), self.window.board.scene().to_dict())
        self.assertEqual(
            self.window._dialog_paths.get(DIALOG_ROLE_BOARD),
            os.path.abspath(expected),
        )
        # 通过载入对话框恢复，且不污染草稿
        self.window.board.scene().clear_all()
        self.window._draft_dirty = True
        self._next_open = (expected, "白板文件 (*.json)")
        self.window._load()
        self.assertEqual(self.window.board.scene().count(), 1)
        self.assertFalse(self.window._draft_dirty)
        self.assertFalse(os.path.exists(expected + ".tmp"))

    def test_save_with_json_extension_is_byte_identical_to_legacy(self):
        path = self._path("lesson.json")
        self._next_save = (path, "白板文件 (*.json)")
        self.window._save()
        with open(path, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), self.window.board.scene().to_json())
        self.assertFalse(os.path.exists(path + ".json"))
        # 保存对话框过滤器未被改动
        self.assertEqual(self.calls[0][1][3], "白板文件 (*.json)")

    def test_repeated_save_without_extension_overwrites_same_file(self):
        raw = self._path("lesson")
        self._next_save = (raw, "")
        self.window._save()
        self.assertTrue(os.path.isfile(raw + ".json"))
        self.window.board.scene().add_stroke(
            Stroke("#E53935", 3, [QPointF(5.0, 5.0), QPointF(50.0, 20.0)])
        )
        # 记忆的是补齐后缀后的路径，下一轮 Ctrl+S 直接预填同一文件
        self._next_save = (self.window._dialog_paths.start_path(DIALOG_ROLE_BOARD), "")
        self.window._save()
        self.assertEqual(self.calls[1][1][2], os.path.abspath(raw + ".json"))
        with open(raw + ".json", "r", encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), self.window.board.scene().to_dict())
        self.assertEqual(self.window.board.scene().count(), 2)

    def test_load_filter_includes_all_files_for_legacy_boards(self):
        legacy = self._path("旧版板书")
        with open(legacy, "w", encoding="utf-8") as fh:
            fh.write(self.window.board.scene().to_json())
        self.window.board.scene().clear_all()
        self._next_open = (legacy, "所有文件 (*)")
        self.window._load()
        self.assertEqual(self.calls[0][1][3], BOARD_FILE_FILTER)
        self.assertEqual(self.window.board.scene().count(), 1)

    def test_cancel_and_failed_save_do_not_pollute_memory_or_drafts(self):
        self._next_save = ("", "")
        self.window._save()
        self.assertIsNone(self.window._dialog_paths.get(DIALOG_ROLE_BOARD))
        self.assertEqual(self._warnings, [])

        blocker = self._path("blocker")
        with open(blocker, "w", encoding="utf-8") as fh:
            fh.write("x")
        self._next_save = (os.path.join(blocker, "board"), "")
        self.window._save()
        self.assertIsNone(self.window._dialog_paths.get(DIALOG_ROLE_BOARD))
        self.assertEqual(len(self._warnings), 1)
        self.assertTrue(self.window._draft_dirty)
        self.assertFalse(os.path.exists(self._path("blocker.json")))

    def test_uppercase_json_extension_is_not_double_suffixed(self):
        path = self._path("lesson.JSON")
        self._next_save = (path, "白板文件 (*.json)")
        self.window._save()
        self.assertTrue(os.path.isfile(path))
        self.assertFalse(os.path.exists(path + ".json"))


if __name__ == "__main__":
    unittest.main()
