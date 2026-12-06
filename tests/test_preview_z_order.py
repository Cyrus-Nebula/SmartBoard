"""智学白板 SmartBoard —— 落笔预览置顶（z-order）headless 回归测试。

运行：QT_QPA_PLATFORM=offscreen python3 tests/test_preview_z_order.py

背景 / 缺陷复盘
---------------
旧实现 _start_preview 把预览图元固定设为 z=1，而已提交笔迹的 z 从 0 开始
单调递增。当板上已有 3 条以上笔迹时，正在书写的预览会被后画的墨迹遮住
（橡皮擦预览尤其明显：擦除区域看不到任何即时反馈），直到抬笔提交才突然
“跳”到最上层。本测试锁定修复：预览始终位于所有已提交笔迹之上。

覆盖：
- 场景 next_z() 恒为「当前最高 z + 1」（含撤销/重做/清空/载入后）；
- 画笔 / 橡皮擦 / 荧光笔预览均置顶；
- 端到端鼠标书写过程中预览置顶，抬笔提交后最终层叠顺序正确；
- 序列化不含 z 字段，老文件格式零改变（零侵入）。
"""

import os
import sys
import tempfile
import unittest

# 必须在 import PySide6 之前设定 offscreen 平台
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault(
    "SMARTBOARD_DRAFT_DIR", tempfile.mkdtemp(prefix="smartboard_preview_z_draft_")
)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt, QPointF, QEvent  # noqa: E402
from PySide6.QtGui import QColor, QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from smartboard.whiteboard import Stroke, WhiteboardScene  # noqa: E402
from smartboard.view import WhiteboardView  # noqa: E402

# 与既有用例一致：全局唯一 QApplication，规避 offscreen 下构造 QGraphicsScene 段错误
_QAPP = QApplication.instance() or QApplication([])

import atexit
import gc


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


def _add_n_strokes(scene, n):
    for i in range(n):
        scene.add_stroke(Stroke(
            QColor("#1A1A1A"), 4,
            [QPointF(i * 12.0, 0.0), QPointF(i * 12.0 + 6.0, 6.0)],
        ))


def _committed_z(scene):
    return [item.zValue() for item in scene._items.values()]


class SceneNextZTest(unittest.TestCase):
    """next_z() 的正确性：恒高于所有已提交笔迹，随场景状态同步。"""

    def test_next_z_is_above_all_committed(self):
        scene = WhiteboardScene()
        self.assertEqual(scene.next_z(), 0.0)
        _add_n_strokes(scene, 5)
        self.assertEqual(scene.next_z(), 5.0)
        self.assertGreater(scene.next_z(), max(_committed_z(scene)))

    def test_next_z_after_undo_redo(self):
        """逐条撤销不回退计数器：重做按原 z 挂回，预览仍须在其之上。"""
        scene = WhiteboardScene()
        _add_n_strokes(scene, 4)
        self.assertTrue(scene.undo())
        self.assertEqual(scene.next_z(), 4.0)
        self.assertTrue(scene.redo())
        self.assertEqual(scene.next_z(), 4.0)
        self.assertGreater(scene.next_z(), max(_committed_z(scene)))

    def test_next_z_after_clear_and_restore(self):
        """清空快照保留 z 计数器；撤销清空整批恢复后预览仍置顶。"""
        scene = WhiteboardScene()
        _add_n_strokes(scene, 4)
        scene.clear_all()
        self.assertEqual(scene.next_z(), 0.0)
        self.assertTrue(scene.undo())  # 整批恢复
        self.assertEqual(scene.next_z(), 4.0)
        self.assertGreater(scene.next_z(), max(_committed_z(scene)))

    def test_next_z_after_load(self):
        """载入覆盖后计数器与笔迹数一致（老文件无 z 字段，零侵入）。"""
        data = {"version": 1, "strokes": [
            {"color": "#1a1a1a", "width": 4,
             "points": [[0, 0], [10, 10]]},
            {"color": "#e53935", "width": 4,
             "points": [[20, 0], [30, 10]]},
            {"color": "#1e88e5", "width": 4,
             "points": [[40, 0], [50, 10]]},
        ]}
        scene = WhiteboardScene.from_dict(data)
        self.assertEqual(scene.next_z(), 3.0)
        self.assertGreater(scene.next_z(), max(_committed_z(scene)))


class PreviewOnTopTest(unittest.TestCase):
    """落笔预览置顶：覆盖画笔 / 橡皮 / 荧光笔与完整鼠标流程。"""

    def _start_preview_after_strokes(self, view, n=4, eraser=False, highlighter=False):
        scene = view.scene()
        _add_n_strokes(scene, n)
        view._current = Stroke(
            QColor("#E53935"), 6, [QPointF(0.0, 0.0)],
            eraser=eraser, highlighter=highlighter,
        )
        view._current._times = [0]
        view._start_preview()
        return scene

    def test_pen_preview_on_top(self):
        view = WhiteboardView()
        scene = self._start_preview_after_strokes(view)
        self.assertIsNotNone(view._preview)
        self.assertGreater(view._preview.zValue(), max(_committed_z(scene)))
        self.assertEqual(view._preview.zValue(), scene.next_z())
        view._finish_preview()

    def test_eraser_preview_on_top(self):
        """橡皮预览必须盖住最近笔迹，否则擦除区域看不到即时反馈。"""
        view = WhiteboardView()
        scene = self._start_preview_after_strokes(view, eraser=True)
        self.assertGreater(view._preview.zValue(), max(_committed_z(scene)))
        view._finish_preview()

    def test_highlighter_preview_on_top(self):
        view = WhiteboardView()
        scene = self._start_preview_after_strokes(view, highlighter=True)
        self.assertGreater(view._preview.zValue(), max(_committed_z(scene)))
        self.assertAlmostEqual(view._preview.opacity(), 0.4, delta=1e-6)
        view._finish_preview()

    def test_full_mouse_drawing_preview_on_top_and_commit(self):
        """端到端：已有 4 条笔迹 → 在其上书写 → 预览全程置顶 → 提交 z 正确。"""
        view = WhiteboardView()
        scene = view.scene()
        _add_n_strokes(scene, 4)

        def press(pos):
            ev = QMouseEvent(QEvent.MouseButtonPress, QPointF(pos, pos),
                             Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
            view.mousePressEvent(ev)

        def move(pos):
            ev = QMouseEvent(QEvent.MouseMove, QPointF(pos, pos),
                             Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
            view.mouseMoveEvent(ev)

        def release(pos):
            ev = QMouseEvent(QEvent.MouseButtonRelease, QPointF(pos, pos),
                             Qt.LeftButton, Qt.NoButton, Qt.NoModifier)
            view.mouseReleaseEvent(ev)

        before_max = max(_committed_z(scene))
        press(12.0)
        self.assertIsNotNone(view._preview)
        self.assertGreater(view._preview.zValue(), before_max)
        for x in (24.0, 36.0, 48.0):
            move(x)
            self.assertGreater(view._preview.zValue(), before_max)
        release(48.0)
        # 提交后预览移除，新笔迹 z 恰为最高（与预览曾用的 z 对齐）
        self.assertIsNone(view._preview)
        self.assertEqual(scene.count(), 5)
        self.assertGreater(scene._strokes[-1]._z, before_max)

    def test_serialization_has_no_z_field(self):
        """z 是纯渲染层概念：序列化格式不得出现该字段（老文件逐字兼容）。"""
        scene = WhiteboardScene()
        _add_n_strokes(scene, 3)
        data = scene.to_dict()
        self.assertNotIn("z", data)
        for s in data["strokes"]:
            self.assertNotIn("z", s)


if __name__ == "__main__":
    unittest.main(verbosity=2)
