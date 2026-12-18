"""智学白板 SmartBoard —— 载入「非有限坐标免疫」单元测试。

背景：Python 的 json.load 默认接受 NaN / Infinity 字面量。外部生成或轻微损坏的
白板文件若带入非有限坐标，进入 QGraphicsPathItem.setPath() 后 Qt 计算路径包围盒
会直接**段错误崩溃（exit 139）**，未保存板书随之丢失。既有 load_dict 原子性
保护只校验「点是否为二元组」，挡不住数值层面的脏数据。

本测试覆盖：
- validate_stroke_dict 纯函数：有限坐标/线宽/半宽原样保留（int 不转型，零回归），
  NaN / ±inf / 非数值一律抛 ValueError，不修改入参；
- 载入原子性：脏文件的 NaN/inf 坐标在解析阶段被拒，当前板书毫发无损，无半途挂入；
- 崩溃防护：脏文件不再触发 Qt 段错误，合法文件仍可正常挂载并渲染；
- 草稿恢复：含 NaN 的损坏草稿被安全忽略，当前板书保留。

运行：QT_QPA_PLATFORM=offscreen python3 tests/test_nonfinite_load.py
"""

import json
import os
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QPointF  # noqa: E402
from PySide6.QtGui import QColor, QPainter, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from smartboard.whiteboard import (  # noqa: E402
    Stroke, WhiteboardScene, validate_stroke_dict,
)
from smartboard.autosave import DRAFT_VERSION  # noqa: E402
from smartboard.main_window import MainWindow  # noqa: E402

_QAPP = QApplication.instance() or QApplication([])

NAN = float("nan")
INF = float("inf")


def _valid_stroke(points=None, **overrides):
    d = {
        "color": "#1A1A1A",
        "width": 4,
        "eraser": False,
        "points": points if points is not None else [[0, 0], [10, 10]],
    }
    d.update(overrides)
    return d


class ValidateStrokeDictTest(unittest.TestCase):
    """纯函数校验：有限值零回归、非有限值拒绝、不修改入参。"""

    def test_finite_values_preserved_exactly(self):
        d = _valid_stroke()
        out = validate_stroke_dict(d)
        self.assertEqual(out["points"], [[0, 0], [10, 10]])
        # int 保持 int（保证序列化逐字节零回归）
        self.assertIsInstance(out["points"][0][0], int)
        self.assertEqual(out["width"], 4)
        self.assertIsInstance(out["width"], int)

    def test_input_not_mutated(self):
        d = _valid_stroke()
        before = [list(p) for p in d["points"]]
        validate_stroke_dict(d)
        self.assertEqual(d["points"], before)

    def test_nan_x_rejected(self):
        with self.assertRaises(ValueError):
            validate_stroke_dict(_valid_stroke([[0, 0], [NAN, 10]]))

    def test_nan_y_rejected(self):
        with self.assertRaises(ValueError):
            validate_stroke_dict(_valid_stroke([[0, 0], [10, NAN]]))

    def test_pos_inf_rejected(self):
        with self.assertRaises(ValueError):
            validate_stroke_dict(_valid_stroke([[0, 0], [INF, 10]]))

    def test_neg_inf_rejected(self):
        with self.assertRaises(ValueError):
            validate_stroke_dict(_valid_stroke([[0, 0], [10, -INF]]))

    def test_numeric_string_nan_rejected(self):
        with self.assertRaises(ValueError):
            validate_stroke_dict(_valid_stroke([["nan", 10]]))

    def test_non_numeric_string_rejected(self):
        with self.assertRaises(ValueError):
            validate_stroke_dict(_valid_stroke([["abc", 10]]))

    def test_infinite_width_rejected(self):
        with self.assertRaises(ValueError):
            validate_stroke_dict(_valid_stroke(width=INF))

    def test_nan_width_rejected(self):
        with self.assertRaises(ValueError):
            validate_stroke_dict(_valid_stroke(width=NAN))

    def test_nan_half_width_rejected(self):
        d = _valid_stroke([[0, 0], [10, 10], [20, 20]])
        d["half_widths"] = [2.0, NAN, 2.0]
        with self.assertRaises(ValueError):
            validate_stroke_dict(d)

    def test_infinite_half_width_rejected(self):
        d = _valid_stroke([[0, 0], [10, 10]])
        d["half_widths"] = [2.0, INF]
        with self.assertRaises(ValueError):
            validate_stroke_dict(d)

    def test_finite_half_widths_preserved(self):
        d = _valid_stroke([[0, 0], [10, 10]])
        d["half_widths"] = [2.0, 3.0]
        out = validate_stroke_dict(d)
        self.assertEqual(out["half_widths"], [2.0, 3.0])

    def test_mismatched_half_widths_ignored_but_validated(self):
        d = _valid_stroke([[0, 0], [10, 10]])
        d["half_widths"] = [2.0]  # 长度不符：旧行为忽略、退化为固定宽度
        self.assertNotIn("half_widths", validate_stroke_dict(d))
        # 但其中的非有限值仍须拒绝
        d["half_widths"] = [NAN]
        with self.assertRaises(ValueError):
            validate_stroke_dict(d)

    def test_bad_structures_rejected(self):
        for bad in (None, [], "x", 3):
            with self.assertRaises(ValueError):
                validate_stroke_dict(bad)
        with self.assertRaises(ValueError):
            validate_stroke_dict(_valid_stroke("not-a-list"))
        with self.assertRaises(ValueError):
            validate_stroke_dict(_valid_stroke([[1, 2, 3]]))

    def test_numeric_strings_accepted(self):
        out = validate_stroke_dict(_valid_stroke([["1.5", "2"]]))
        self.assertEqual(out["points"], [[1.5, 2.0]])

    def test_bool_coordinate_rejected(self):
        with self.assertRaises(ValueError):
            validate_stroke_dict(_valid_stroke([[True, 0]]))


class LoadNonFiniteTest(unittest.TestCase):
    """端到端载入：脏数据不崩溃、不丢盘、不半途挂入。"""

    def _scene_with_board(self):
        scene = WhiteboardScene()
        scene.add_stroke(
            Stroke(QColor("#1A1A1A"), 4, [QPointF(0, 0), QPointF(5, 5)])
        )
        return scene

    def test_nan_point_load_rejected_and_board_preserved(self):
        scene = self._scene_with_board()
        bad = {"version": 1, "strokes": [_valid_stroke([[0, 0], [NAN, 10]])]}
        with self.assertRaises(ValueError):
            scene.load_dict(bad)
        self.assertEqual(scene.count(), 1)
        self.assertEqual(len(scene._items), 1)

    def test_inf_point_load_rejected_and_board_preserved(self):
        scene = self._scene_with_board()
        bad = {"version": 1, "strokes": [_valid_stroke([[0, 0], [10, INF]])]}
        with self.assertRaises(ValueError):
            scene.load_dict(bad)
        self.assertEqual(scene.count(), 1)

    def test_atomic_no_partial_attach_with_nan(self):
        scene = self._scene_with_board()
        bad = {"strokes": [
            _valid_stroke([[1, 1], [9, 9]]),       # 合法在前
            _valid_stroke([[0, 0], [NAN, 5]]),     # 脏数据在后
        ]}
        with self.assertRaises(ValueError):
            scene.load_dict(bad)
        # 合法的第一条也不得挂入，原板面保持原样
        self.assertEqual(scene.count(), 1)
        self.assertEqual(scene._strokes[0].points[-1], QPointF(5, 5))

    def test_nan_half_width_load_rejected(self):
        scene = self._scene_with_board()
        d = _valid_stroke([[0, 0], [10, 10], [20, 20]])
        d["half_widths"] = [2.0, NAN, 2.0]
        with self.assertRaises(ValueError):
            scene.load_dict({"strokes": [d]})
        self.assertEqual(scene.count(), 1)

    def test_valid_file_loads_and_renders(self):
        """合法文件仍可载入并渲染（回归保护：修复不得影响正常板书）。"""
        scene = WhiteboardScene.from_dict({"strokes": [
            _valid_stroke([[0, 0], [30, 0], [60, 40]])
        ]})
        self.assertEqual(scene.count(), 1)
        pixmap = QPixmap(96, 96)
        pixmap.fill(QColor("white"))
        painter = QPainter(pixmap)
        scene.render(painter)
        painter.end()
        self.assertFalse(pixmap.isNull())

    def test_round_trip_preserves_integer_coords(self):
        scene = WhiteboardScene.from_dict({"strokes": [_valid_stroke()]})
        data = scene.to_dict()
        self.assertEqual(data["strokes"][0]["points"], [[0, 0], [10, 10]])


class DraftRestoreTest(unittest.TestCase):
    """草稿恢复：脏草稿被安全忽略，当前板书保留。"""

    def _win(self):
        win = MainWindow()
        win._drafts.path = os.path.join(
            tempfile.mkdtemp(prefix="sb_nan_draft_"), "draft.json"
        )
        return win

    def test_corrupt_draft_with_nan_is_safe(self):
        win = self._win()
        try:
            win.board.scene().add_stroke(
                Stroke(QColor("#1A1A1A"), 4, [QPointF(0, 0), QPointF(7, 7)])
            )
            payload = {
                "app": "SmartBoard",
                "version": DRAFT_VERSION,
                "saved_at": "2026-01-01T00:00:00",
                "board": {"version": 1, "strokes": [
                    _valid_stroke([[0, 0], [NAN, 10]])
                ]},
            }
            with open(win._drafts.path, "w", encoding="utf-8") as f:
                json.dump(payload, f)

            self.assertFalse(win.restore_draft())
            self.assertEqual(win.board.scene().count(), 1)
            self.assertFalse(os.path.exists(win._drafts.path))  # 坏草稿自愈清理
        finally:
            win.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
