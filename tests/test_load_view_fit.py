"""智学白板 SmartBoard —— 载入 / 草稿恢复后视图自动总览 headless 测试。

运行：QT_QPA_PLATFORM=offscreen python3 -m pytest tests/test_load_view_fit.py -q

背景：视图的缩放/平移是纯粹的视图状态，此前 _load 与 restore_draft 只替换场景
数据，从不复位视图。教师在放大细节（如 400%）并平移后按 Ctrl+O 载入下一节课
的板书，或崩溃重启后恢复草稿时，新板书可能完全落在当前视口之外——状态栏显示
「笔迹 N 条」却看不到任何墨迹，课堂上极易误判为「载入失败 / 板书丢失」。

本用例覆盖：载入/恢复后自动总览到可见视口、遵守缩放软边界、空板复位、失败路径
不扰动视图、场景数据与撤销栈零侵入、状态栏缩放比例同步。
"""

import atexit
import gc
import json
import os
import sys
import tempfile
import unittest

# 必须在 import PySide6 之前设定 offscreen 平台
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault(
    "SMARTBOARD_DRAFT_DIR", tempfile.mkdtemp(prefix="smartboard_load_view_fit_")
)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QPointF  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox  # noqa: E402

from smartboard.main_window import MainWindow  # noqa: E402
from smartboard.view import MIN_ZOOM_SCALE, MAX_ZOOM_SCALE  # noqa: E402
from smartboard.whiteboard import Stroke, WhiteboardScene  # noqa: E402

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


def _board_with_strokes(x=400.0, y=300.0):
    """构造一块内容位于 (x, y) 附近的白板 dict（远离默认原点）。"""
    stroke = Stroke(
        "#1E88E5", 8,
        [QPointF(x, y), QPointF(x + 80, y), QPointF(x + 120, y + 60)],
    )
    return {
        "version": 1,
        "strokes": [s.to_dict() for s in (stroke,)],
    }


def _write_board(path, board):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(board, fh, ensure_ascii=False)
    return path


def _zoom_away(view, factor=4.0):
    """把视图放大并平移到远离内容的位置，使后续载入的板书落在视口之外。"""
    view.reset_view()
    view.zoomBy(factor)
    view.horizontalScrollBar().setValue(0)
    view.verticalScrollBar().setValue(0)
    return view.transform().m11()


def _content_center_visible(view):
    rect = view.scene().content_bounding_rect()
    if rect.isNull() or rect.isEmpty():
        return False
    return view.viewport().rect().contains(view.mapFromScene(rect.center()))


class LoadViewFitTest(unittest.TestCase):
    """载入 / 草稿恢复后视图自动总览。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sb_load_view_fit_")
        self.win = MainWindow()
        self.win._drafts.path = os.path.join(self.tmp, "draft.json")
        self._orig_get_open = QFileDialog.getOpenFileName
        self._orig_warning = QMessageBox.warning
        QMessageBox.warning = lambda *a, **kw: QMessageBox.Ok

    def tearDown(self):
        QFileDialog.getOpenFileName = self._orig_get_open
        QMessageBox.warning = self._orig_warning
        self.win.close()
        gc.collect()

    def _mock_open(self, path):
        QFileDialog.getOpenFileName = lambda *a, **kw: (path, "")

    def test_load_refits_view_to_visible_content(self):
        """放大并平移后载入板书：内容自动进入视口、缩放遵守软边界。"""
        path = _write_board(os.path.join(self.tmp, "lesson.json"), _board_with_strokes())
        before = _zoom_away(self.win.board)
        self.assertGreater(before, 2.0)
        self._mock_open(path)

        self.win._load()

        self.assertEqual(self.win.board.scene().count(), 1)
        scale = self.win.board.transform().m11()
        self.assertGreaterEqual(scale, MIN_ZOOM_SCALE - 1e-6)
        self.assertLessEqual(scale, MAX_ZOOM_SCALE + 1e-6)
        self.assertNotAlmostEqual(scale, before, delta=1e-6)
        self.assertTrue(_content_center_visible(self.win.board))

    def test_load_empty_board_resets_view(self):
        """载入空板：退化为复位（缩放归 1），不残留旧缩放。"""
        path = _write_board(os.path.join(self.tmp, "empty.json"), {"version": 1, "strokes": []})
        _zoom_away(self.win.board)
        self._mock_open(path)

        self.win._load()

        self.assertAlmostEqual(self.win.board.transform().m11(), 1.0, delta=1e-6)

    def test_failed_load_keeps_view_transform(self):
        """载入损坏文件：场景与视图变换均保持不变（原子性不扩大到视图）。"""
        path = os.path.join(self.tmp, "broken.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{not valid json")
        before_transform = self.win.board.transform()
        self._mock_open(path)

        self.win._load()

        self.assertEqual(self.win.board.transform(), before_transform)

    def test_restore_draft_refits_view_to_visible_content(self):
        """崩溃恢复草稿后同样自动总览，避免恢复出的板书落在视口之外。"""
        self.win._drafts.save(_board_with_strokes())
        _zoom_away(self.win.board)
        self.assertFalse(_content_center_visible(self.win.board))

        self.assertTrue(self.win.restore_draft())

        scale = self.win.board.transform().m11()
        self.assertGreaterEqual(scale, MIN_ZOOM_SCALE - 1e-6)
        self.assertLessEqual(scale, MAX_ZOOM_SCALE + 1e-6)
        self.assertTrue(_content_center_visible(self.win.board))

    def test_invalid_draft_keeps_view_transform(self):
        """草稿损坏时恢复失败，不扰动当前视图。"""
        with open(self.win._drafts.path, "w", encoding="utf-8") as fh:
            fh.write("{broken")
        before_transform = self.win.board.transform()

        self.assertFalse(self.win.restore_draft())
        self.assertEqual(self.win.board.transform(), before_transform)

    def test_load_refit_does_not_alter_scene_data_or_undo(self):
        """视图总览只改视图变换，不污染笔迹、序列化、撤销栈与草稿标记。"""
        path = _write_board(os.path.join(self.tmp, "lesson.json"), _board_with_strokes())
        _zoom_away(self.win.board)
        self._mock_open(path)

        self.win._load()

        expected = WhiteboardScene.from_dict(_board_with_strokes()).to_dict()
        self.assertEqual(self.win.board.scene().to_dict(), expected)
        self.assertTrue(self.win.board.scene().can_undo())
        self.assertFalse(self.win.board.scene().can_redo())
        self.assertFalse(self.win._draft_dirty)
        self.assertFalse(self.win._drafts.has_draft())

    def test_statusbar_zoom_percentage_follows_load_refit(self):
        """载入后状态栏缩放百分比与视图变换同步刷新。"""
        path = _write_board(os.path.join(self.tmp, "lesson.json"), _board_with_strokes())
        _zoom_away(self.win.board)
        self._mock_open(path)

        self.win._load()

        expected = "缩放 %d%%" % int(round(self.win.board.transform().m11() * 100.0))
        self.assertIn(expected, self.win._status_label.text())


class ViewTransformStatusTest(unittest.TestCase):
    """视图自有 viewTransformChanged 信号驱动状态栏缩放百分比实时刷新。"""

    def setUp(self):
        self.win = MainWindow()

    def tearDown(self):
        self.win.close()
        gc.collect()

    def test_signal_emitted_on_zoom_reset_and_fit(self):
        """缩放 / 复位 / 适应内容均发出视图变换信号。"""
        seen = []
        self.win.board.viewTransformChanged.connect(lambda: seen.append(
            self.win.board.transform().m11()))

        self.win.board.zoomBy(2.0)
        self.win.board.reset_view()
        self.win.board.fit_to_content()

        self.assertEqual(len(seen), 3)
        self.assertAlmostEqual(seen[0], 2.0, delta=1e-6)
        self.assertAlmostEqual(seen[1], 1.0, delta=1e-6)

    def test_status_follows_zoom_without_manual_refresh(self):
        """滚轮/Ctrl+± 缩放后状态栏自动刷新，无需手工调用 _update_status。"""
        self.win.board.zoomBy(2.0)
        self.assertIn("缩放 200%", self.win._status_label.text())
        self.win.board.reset_view()
        self.assertIn("缩放 100%", self.win._status_label.text())

    def test_status_follows_shortcut_zoom_and_fit(self):
        """通过实际注册的 Ctrl+± / Ctrl+0 / Ctrl+F 快捷键同样实时刷新。"""
        from PySide6.QtGui import QShortcut
        shortcuts = {sc.key().toString(): sc for sc in self.win.findChildren(QShortcut)}
        shortcuts["Ctrl++"].activated.emit()
        self.assertIn("缩放 110%", self.win._status_label.text())
        shortcuts["Ctrl+F"].activated.emit()
        expected = "缩放 %d%%" % int(round(self.win.board.transform().m11() * 100.0))
        self.assertIn(expected, self.win._status_label.text())
        shortcuts["Ctrl+0"].activated.emit()
        self.assertIn("缩放 100%", self.win._status_label.text())


if __name__ == "__main__":
    unittest.main()
