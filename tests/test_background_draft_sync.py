"""智学白板 SmartBoard —— 背景主题变更与草稿自动保存联动 headless 测试。

运行：QT_QPA_PLATFORM=offscreen python3 -m pytest tests/test_background_draft_sync.py -q

背景：背景主题经 scene.to_dict() 的 background 字段随草稿持久化，README 也承诺
「草稿恢复与 PNG / SVG 导出同源还原背景」。此前脏标记只挂 strokesChanged，
仅切换背景（工具栏 / B 键 / 载入 / 草稿恢复）而不落笔时不会触发草稿落盘：
教师写完板书、自动保存后再切到黑板投影，若未再落笔就崩溃/断电，重启恢复出的
仍是旧背景。本用例覆盖各种背景变化入口的脏标记、落盘与恢复往返。
"""

import atexit
import gc
import os
import sys
import tempfile
import unittest

# 必须在 import PySide6 之前设定 offscreen 平台
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault(
    "SMARTBOARD_DRAFT_DIR", tempfile.mkdtemp(prefix="smartboard_bg_draft_sync_")
)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QPointF  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from smartboard.main_window import MainWindow  # noqa: E402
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


def _sample_stroke(eraser=False):
    return Stroke(
        "#1A1A1A", 8, [QPointF(10, 10), QPointF(40, 10), QPointF(60, 30)],
        eraser=eraser,
    )


class BackgroundDraftSyncTest(unittest.TestCase):
    """背景变化 -> 草稿脏标记 -> 原子落盘 -> 崩溃恢复 的完整链路。"""

    def setUp(self):
        self.win = MainWindow()
        self.win._drafts.path = os.path.join(
            tempfile.mkdtemp(prefix="sb_bg_sync_draft_"), "draft.json"
        )

    def tearDown(self):
        self.win.close()

    def _add_stroke_and_autosave(self, eraser=False):
        self.win.board.scene().add_stroke(_sample_stroke(eraser=eraser))
        self.win._autosave_draft()
        self.assertFalse(self.win._draft_dirty)

    def test_background_change_marks_draft_dirty(self):
        self.assertFalse(self.win._draft_dirty)
        self.win._pick_background("#1E1E1E")
        self.assertTrue(self.win._draft_dirty,
                        "backgroundChanged 应自动把草稿标记为脏")

    def test_same_or_invalid_background_does_not_mark_dirty(self):
        self.win._pick_background("#1E1E1E")
        self.win._autosave_draft()
        self.assertFalse(self.win._draft_dirty)
        self.win._pick_background("#1e1e1e")  # 同色幂等
        self.win.board.scene().set_background("not-a-color")  # 非法色
        self.assertFalse(self.win._draft_dirty,
                         "未真正改变背景时不应产生无谓草稿写入")

    def test_autosave_persists_background_after_toolbar_switch(self):
        self._add_stroke_and_autosave()
        self.assertIsNone(self.win._drafts.load().get("background"))
        self.win._pick_background("#1E1E1E")
        self.win._autosave_draft()
        board = self.win._drafts.load()
        self.assertEqual(board.get("background"), "#1e1e1e")
        self.assertEqual(len(board["strokes"]), 1)
        self.assertFalse(self.win._draft_dirty)

    def test_restore_draft_recovers_background_theme(self):
        """回归用例：切黑板后无落笔就崩溃，恢复必须还原黑板背景。"""
        self._add_stroke_and_autosave()
        self.win._pick_background("#1E1E1E")
        self.win._autosave_draft()
        draft_path = self.win._drafts.path
        self.win.close()

        fresh = MainWindow()
        fresh._drafts.path = draft_path
        try:
            self.assertEqual(fresh.board.scene().background_color(), "#ffffff")
            self.assertTrue(fresh.restore_draft())
            self.assertEqual(fresh.board.scene().background_color(), "#1e1e1e")
            self.assertEqual(fresh.board.scene().count(), 1)
            self.assertEqual(fresh._active_bg, "#1e1e1e")
            self.assertFalse(fresh._draft_dirty)
        finally:
            fresh.close()

    def test_cycle_background_shortcut_marks_dirty_and_persists(self):
        self._add_stroke_and_autosave()
        self.win._cycle_background()  # 白板 -> 黑板
        self.assertTrue(self.win._draft_dirty)
        self.win._autosave_draft()
        self.assertEqual(self.win._drafts.load().get("background"), "#1e1e1e")
        self.win._cycle_background()  # 黑板 -> 护眼绿
        self.win._autosave_draft()
        self.assertEqual(self.win._drafts.load().get("background"), "#e3f0e3")

    def test_load_dict_background_change_marks_dirty(self):
        """载入/草稿恢复等直接走 scene.load_dict 的路径同样被覆盖。"""
        self._add_stroke_and_autosave()
        self.win.board.scene().load_dict({
            "version": 1,
            "background": "#E3F0E3",
            "strokes": [
                {"color": "#1A1A1A", "width": 4,
                 "points": [[0, 0], [20, 20]]}
            ],
        })
        self.assertTrue(self.win._draft_dirty)
        self.win._autosave_draft()
        self.assertEqual(self.win._drafts.load().get("background"), "#e3f0e3")

    def test_close_event_saves_pending_background_change(self):
        """退出前未到定时器触发的背景切换也应被 closeEvent 落盘。"""
        self._add_stroke_and_autosave()
        self.win._pick_background("#1E1E1E")
        self.assertTrue(self.win._draft_dirty)
        self.win.close()
        self.assertEqual(self.win._drafts.load().get("background"), "#1e1e1e")

    def test_eraser_strokes_and_background_restore_consistently(self):
        """橡皮笔迹与背景同源恢复：恢复后橡皮渲染色应与背景一致。"""
        scene = self.win.board.scene()
        scene.add_stroke(_sample_stroke())
        scene.add_stroke(_sample_stroke(eraser=True))
        self.win._autosave_draft()
        self.win._pick_background("#1E1E1E")
        self.win._autosave_draft()
        draft_path = self.win._drafts.path
        self.win.close()

        fresh = MainWindow()
        fresh._drafts.path = draft_path
        try:
            self.assertTrue(fresh.restore_draft())
            scene2 = fresh.board.scene()
            self.assertEqual(scene2.background_color(), "#1e1e1e")
            eraser_items = [
                item for stroke, item in scene2._items.items() if stroke.eraser
            ]
            self.assertEqual(len(eraser_items), 1)
            self.assertEqual(eraser_items[0].pen().color().name(), "#1e1e1e")
        finally:
            fresh.close()

    def test_empty_board_background_switch_does_not_create_draft(self):
        """空板切背景不产生无意义的空草稿（与既有空板清草稿口径一致）。"""
        self.win._pick_background("#1E1E1E")
        self.win._autosave_draft()
        self.assertIsNone(self.win._drafts.load())
        self.assertTrue(self.win._drafts.has_draft() is False)

    def test_restore_draft_clears_dirty_flag(self):
        """恢复草稿时 load_dict 会触发背景信号，但恢复完成后不应残留脏标记。"""
        self._add_stroke_and_autosave()
        self.win._pick_background("#E3F0E3")
        self.win._autosave_draft()
        draft_path = self.win._drafts.path
        self.win.close()

        fresh = MainWindow()
        fresh._drafts.path = draft_path
        try:
            self.assertTrue(fresh.restore_draft())
            self.assertFalse(fresh._draft_dirty)
            fresh._autosave_draft()
            self.assertIsNone(fresh._drafts.load())
        finally:
            fresh.close()


if __name__ == "__main__":
    prog = unittest.main(verbosity=2, exit=False)
    _cleanup_qt()
    os._exit(0 if prog.result.wasSuccessful() else 1)
