"""智学白板 SmartBoard —— 文件对话框路径记忆单元测试。

运行：QT_QPA_PLATFORM=offscreen python3 -m pytest tests/test_dialog_path_memory.py -q

覆盖两层：
1) 纯逻辑：default_dialog_dir / resolve_dialog_path / DialogPathMemory
   （默认目录、有效路径预填文件名、目录失效自愈、非法入参兜底、角色隔离、确定性）；
2) headless 集成：MainWindow 保存/载入/PNG/高清导出/SVG 导出记住各自最近一次
   成功路径，下一轮对话框以该路径为起点；取消/失败不污染记忆；首次调用零回归。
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
    "SMARTBOARD_DRAFT_DIR", tempfile.mkdtemp(prefix="smartboard_dialog_test_")
)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QPointF  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox  # noqa: E402

import smartboard.main_window as mw_mod  # noqa: E402
from smartboard.main_window import (  # noqa: E402
    MainWindow,
    DialogPathMemory,
    DIALOG_ROLE_BOARD,
    DIALOG_ROLE_PNG,
    DIALOG_ROLE_SVG,
    default_dialog_dir,
    resolve_dialog_path,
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


class DialogPathLogicTest(unittest.TestCase):
    """纯标准库逻辑：无 Qt 事件循环依赖，确定性验证。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sb_dialog_logic_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_default_dialog_dir_is_existing_dir(self):
        d = default_dialog_dir()
        self.assertIsInstance(d, str)
        self.assertTrue(d)
        self.assertTrue(os.path.isdir(d))

    def test_resolve_valid_path_preserves_filename_and_normalizes(self):
        target = os.path.join(self.tmp, "lesson.json")
        self.assertEqual(resolve_dialog_path(target), target)
        # 相对路径归一为绝对路径
        rel = os.path.relpath(target, os.getcwd())
        self.assertEqual(resolve_dialog_path(rel), target)
        # ~ 展开
        self.assertEqual(resolve_dialog_path("~/board.json"),
                         os.path.abspath(os.path.expanduser("~/board.json")))

    def test_resolve_falls_back_when_directory_missing(self):
        gone = os.path.join(self.tmp, "removed", "board.json")
        self.assertEqual(resolve_dialog_path(gone), default_dialog_dir())

    def test_resolve_falls_back_when_last_path_is_directory(self):
        self.assertEqual(resolve_dialog_path(self.tmp), default_dialog_dir())

    def test_resolve_invalid_inputs_safe(self):
        for bad in (None, "", "   ", 123, [], {}, object()):
            self.assertEqual(resolve_dialog_path(bad), default_dialog_dir())

    def test_resolve_custom_fallback_used(self):
        gone = os.path.join(self.tmp, "removed", "board.json")
        self.assertEqual(resolve_dialog_path(gone, fallback=self.tmp),
                         os.path.abspath(self.tmp))
        self.assertEqual(resolve_dialog_path(None, fallback=gone),
                         default_dialog_dir())

    def test_memory_roles_isolated_and_roundtrip(self):
        mem = DialogPathMemory()
        self.assertIsNone(mem.get("board"))
        self.assertEqual(mem.start_path("board"), default_dialog_dir())
        paths = {
            DIALOG_ROLE_BOARD: os.path.join(self.tmp, "a.json"),
            DIALOG_ROLE_PNG: os.path.join(self.tmp, "b.png"),
            DIALOG_ROLE_SVG: os.path.join(self.tmp, "c.svg"),
        }
        for role, path in paths.items():
            self.assertTrue(mem.remember(role, path))
            self.assertEqual(mem.get(role), path)
            self.assertEqual(mem.start_path(role), path)
        # 角色之间互不干扰
        for role, path in paths.items():
            self.assertEqual(mem.get(role), path)

    def test_memory_invalid_role_or_path_ignored(self):
        mem = DialogPathMemory()
        self.assertFalse(mem.remember(None, os.path.join(self.tmp, "a.json")))
        self.assertFalse(mem.remember("", os.path.join(self.tmp, "a.json")))
        self.assertFalse(mem.remember(123, os.path.join(self.tmp, "a.json")))
        self.assertFalse(mem.remember("board", None))
        self.assertFalse(mem.remember("board", "  "))
        self.assertFalse(mem.remember("board", 42))
        self.assertIsNone(mem.get(None))
        self.assertIsNone(mem.get(123))
        self.assertEqual(mem.start_path(None), default_dialog_dir())

    def test_memory_self_heals_deleted_directory(self):
        sub = os.path.join(self.tmp, "usb")
        os.makedirs(sub)
        path = os.path.join(sub, "board.json")
        mem = DialogPathMemory()
        mem.remember(DIALOG_ROLE_BOARD, path)
        self.assertEqual(mem.start_path(DIALOG_ROLE_BOARD), path)
        shutil.rmtree(sub)
        self.assertEqual(mem.start_path(DIALOG_ROLE_BOARD), default_dialog_dir())
        # 目录回来后无需重新保存即可恢复预填
        os.makedirs(sub)
        self.assertEqual(mem.start_path(DIALOG_ROLE_BOARD), path)

    def test_memory_clear_and_determinism(self):
        mem = DialogPathMemory()
        path = os.path.join(self.tmp, "x.json")
        mem.remember(DIALOG_ROLE_BOARD, path)
        self.assertEqual(mem.start_path(DIALOG_ROLE_BOARD), path)
        self.assertEqual(mem.start_path(DIALOG_ROLE_BOARD), path)
        mem.clear()
        self.assertIsNone(mem.get(DIALOG_ROLE_BOARD))
        self.assertEqual(mem.start_path(DIALOG_ROLE_BOARD), default_dialog_dir())


class DialogPathIntegrationTest(unittest.TestCase):
    """MainWindow 文件对话框集成（headless，桩替 QFileDialog / QMessageBox）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sb_dialog_int_")
        self.window = MainWindow()
        # 写入一条笔迹，保证保存/导出有可见内容
        self.window.board.scene().add_stroke(
            Stroke("#1A1A1A", 4, [QPointF(10.0, 10.0), QPointF(80.0, 60.0)])
        )
        self.calls = []
        self._orig_save = QFileDialog.getSaveFileName
        self._orig_open = QFileDialog.getOpenFileName
        self._orig_warn = QMessageBox.warning

        def fake_save(*args, **kwargs):
            result = self._next_save
            self.calls.append(("save", args, kwargs))
            return result

        def fake_open(*args, **kwargs):
            result = self._next_open
            self.calls.append(("open", args, kwargs))
            return result

        QFileDialog.getSaveFileName = staticmethod(fake_save)
        QFileDialog.getOpenFileName = staticmethod(fake_open)
        QMessageBox.warning = staticmethod(lambda *a, **k: None)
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

    def test_first_save_uses_home_then_remembers_path(self):
        path = self._path("lesson.json")
        self._next_save = (path, "白板文件 (*.json)")
        self.window._save()
        self.assertEqual(self.calls[0][1][2], default_dialog_dir())
        self.assertEqual(self.window._dialog_paths.get(DIALOG_ROLE_BOARD),
                         os.path.abspath(path))
        with open(path, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), self.window.board.scene().to_json())

    def test_second_save_prefills_same_filename_and_overwrites(self):
        path = self._path("lesson.json")
        self._next_save = (path, "")
        self.window._save()
        # 新增笔迹后再次 Ctrl+S，对话框直接预填上次完整路径
        self.window.board.scene().add_stroke(
            Stroke("#E53935", 3, [QPointF(5.0, 5.0), QPointF(50.0, 20.0)])
        )
        self.window._save()
        self.assertEqual(self.calls[1][1][2], os.path.abspath(path))
        with open(path, "r", encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), self.window.board.scene().to_dict())
        self.assertFalse(os.path.exists(path + ".tmp"))

    def test_cancel_and_failed_save_do_not_pollute_memory(self):
        path = self._path("lesson.json")
        self._next_save = (path, "")
        self.window._save()
        # 取消
        self._next_save = ("", "")
        self.window._save()
        self.assertEqual(self.window._dialog_paths.get(DIALOG_ROLE_BOARD),
                         os.path.abspath(path))
        # 保存失败（父路径是文件而非目录，无法落盘）不污染记忆
        blocker = self._path("blocker")
        with open(blocker, "w", encoding="utf-8") as fh:
            fh.write("x")
        self._next_save = (os.path.join(blocker, "other.json"), "")
        self.window._save()
        self.assertEqual(self.window._dialog_paths.get(DIALOG_ROLE_BOARD),
                         os.path.abspath(path))

    def test_load_prefills_and_remember_saved_board_path(self):
        path = self._path("lesson.json")
        self._next_save = (path, "")
        self.window._save()
        self.window.board.scene().clear_all()
        self._next_open = (path, "")
        self.window._load()
        self.assertEqual(self.calls[1][1][2], os.path.abspath(path))
        self.assertEqual(self.window.board.scene().count(), 1)
        self.assertEqual(self.window._dialog_paths.get(DIALOG_ROLE_BOARD),
                         os.path.abspath(path))
        # 再次载入复用路径
        self.window._load()
        self.assertEqual(self.calls[2][1][2], os.path.abspath(path))

    def test_failed_load_does_not_change_memory_or_scene(self):
        good = self._path("good.json")
        bad = self._path("bad.json")
        with open(good, "w", encoding="utf-8") as fh:
            fh.write(self.window.board.scene().to_json())
        with open(bad, "w", encoding="utf-8") as fh:
            fh.write("{not valid json")
        self._next_save = (good, "")
        self.window._save()
        before = self.window.board.scene().to_json()
        self._next_open = (bad, "")
        self.window._load()
        self.assertEqual(self.window.board.scene().to_json(), before)
        self.assertEqual(self.window._dialog_paths.get(DIALOG_ROLE_BOARD),
                         os.path.abspath(good))

    def test_png_and_hd_export_share_path_memory(self):
        p1 = self._path("board.png")
        p2 = self._path("board_hd.png")
        self._next_save = (p1, "")
        self.window._export()
        self.assertEqual(self.calls[0][1][2], default_dialog_dir())
        self.assertEqual(self.window._dialog_paths.get(DIALOG_ROLE_PNG),
                         os.path.abspath(p1))
        self._next_save = (p2, "")
        self.window._export_hd()
        self.assertEqual(self.calls[1][1][2], os.path.abspath(p1))
        self.assertEqual(self.window._dialog_paths.get(DIALOG_ROLE_PNG),
                         os.path.abspath(p2))
        self.assertTrue(os.path.isfile(p1))
        self.assertTrue(os.path.isfile(p2))
        # 不同用途角色互不干扰
        self.assertEqual(self.window._dialog_paths.get(DIALOG_ROLE_BOARD), None)
        self.assertEqual(self.window._dialog_paths.get(DIALOG_ROLE_SVG), None)

    def test_svg_export_remembers_path(self):
        s1 = self._path("board.svg")
        s2 = self._path("board2.svg")
        self._next_save = (s1, "")
        self.window._export_svg()
        self.assertEqual(self.calls[0][1][2], default_dialog_dir())
        self._next_save = (s2, "")
        self.window._export_svg()
        self.assertEqual(self.calls[1][1][2], os.path.abspath(s1))
        self.assertEqual(self.window._dialog_paths.get(DIALOG_ROLE_SVG),
                         os.path.abspath(s2))
        with open(s1, "r", encoding="utf-8") as fh:
            self.assertIn("<svg", fh.read())

    def test_failed_export_does_not_change_memory(self):
        s1 = self._path("board.svg")
        self._next_save = (s1, "")
        self.window._export_svg()
        blocker = self._path("blocker")
        with open(blocker, "w", encoding="utf-8") as fh:
            fh.write("x")
        self._next_save = (os.path.join(blocker, "other.svg"), "")
        self.window._export_svg()
        self.assertEqual(self.window._dialog_paths.get(DIALOG_ROLE_SVG),
                         os.path.abspath(s1))


if __name__ == "__main__":
    unittest.main()
