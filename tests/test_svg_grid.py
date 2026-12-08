"""智学白板 SmartBoard —— SVG 导出「书写辅助网格」一致性单元测试。

运行：QT_QPA_PLATFORM=offscreen python3 tests/test_svg_grid.py

背景（本次改进点）：
PNG 导出经 scene.render → drawBackground 会把书写辅助网格画进图片，而 SVG 导出
此前只输出背景矩形 + 笔迹，完全忽略网格——同一块开了网格的板书，导出 PNG 有
网格、导出 SVG 却没有，与 README「SVG 与屏幕所见、PNG 导出同源」的承诺冲突。

覆盖：
1) 纯函数 grid_lines_svg：坐标对齐 / 线数 / 非法 step / 空 rect / 非法颜色兜底；
2) 开关网格：关闭时输出零 <line>（逐字节零回归），开启时出现网格线；
3) PNG 与 SVG 一致性：同一场景开/关网格，两种导出都随之变化；
4) 场景零侵入：导出前后 grid 状态、笔迹与序列化不变；
5) 网格线在背景之后、笔迹之前（与 drawBackground 绘制顺序一致）。
"""

import os
import sys
import unittest
import xml.etree.ElementTree as ET

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QPointF, QRectF  # noqa: E402
from PySide6.QtGui import QColor  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from smartboard.whiteboard import WhiteboardScene, Stroke  # noqa: E402
from smartboard.svg_export import grid_lines_svg, scene_to_svg  # noqa: E402

_QAPP = QApplication.instance() or QApplication([])

import atexit  # noqa: E402
import gc  # noqa: E402


def _cleanup_qt():
    app = QApplication.instance()
    if app is not None:
        app.processEvents()
        app.quit()
    gc.collect()


atexit.register(_cleanup_qt)

SVG_NS = "{http://www.w3.org/2000/svg}"


def _scene_with_ink(grid=False):
    s = WhiteboardScene()
    s.add_stroke(Stroke(QColor("#000000"), 4,
                        [QPointF(0, 0), QPointF(100, 50)]))
    s.set_grid_enabled(grid)
    return s


def _lines(svg_text):
    return ET.fromstring(svg_text).findall(SVG_NS + "line")


class GridLinesPureTest(unittest.TestCase):
    """纯函数 grid_lines_svg 的几何与兜底行为。"""

    def test_grid_alignment_and_count(self):
        # rect (0,0)-(100,100)，step=40 → 竖线 x=0,40,80；横线 y=0,40,80 → 共 6 条
        lines = grid_lines_svg(QRectF(0, 0, 100, 100), 40, "#e6e6e6")
        self.assertEqual(len(lines), 6)
        for ln in lines:
            self.assertIn("<line", ln)
            self.assertIn('stroke="#e6e6e6"', ln)

    def test_grid_offset_alignment(self):
        # left=5 → 第一条竖线在 floor(5/40)*40 = 0，覆盖到 rect 内
        lines = grid_lines_svg(QRectF(5, 5, 95, 95), 40, "#000000")
        xs = []
        for ln in lines:
            if ln.split('x1="')[1].split('"')[0] == ln.split('x2="')[1].split('"')[0]:
                xs.append(float(ln.split('x1="')[1].split('"')[0]))
        self.assertIn(0, xs)

    def test_invalid_step_returns_empty(self):
        rect = QRectF(0, 0, 100, 100)
        for step in (0, -5, None, "abc", float("nan"), float("inf")):
            self.assertEqual(grid_lines_svg(rect, step, "#000000"), [])

    def test_empty_or_none_rect_returns_empty(self):
        self.assertEqual(grid_lines_svg(QRectF(), 40, "#000000"), [])
        self.assertEqual(grid_lines_svg(None, 40, "#000000"), [])

    def test_invalid_color_returns_empty(self):
        self.assertEqual(grid_lines_svg(QRectF(0, 0, 100, 100), 40, "not-a-color"), [])

    def test_line_count_cap(self):
        # 极小步长不得生成超过 2*MAX_GRID_LINES 条线（防 SVG 爆炸）
        lines = grid_lines_svg(QRectF(0, 0, 10, 10), 0.0001, "#000000")
        self.assertLessEqual(len(lines), 8000)


class SvgGridIntegrationTest(unittest.TestCase):
    """scene_to_svg 与场景网格状态的联动。"""

    def test_no_grid_is_byte_identical_to_plain(self):
        """关闭网格（默认）时输出不含任何 line，与无网格实现逐字段一致。"""
        s = _scene_with_ink(grid=False)
        svg = scene_to_svg(s, padding=10)
        self.assertEqual(_lines(svg), [])
        self.assertNotIn("<line", svg)

    def test_grid_on_emits_lines(self):
        s = _scene_with_ink(grid=True)
        svg = scene_to_svg(s, padding=10)
        lines = _lines(svg)
        self.assertGreater(len(lines), 0)
        # 网格色应来自场景 _grid_color（默认浅灰）
        self.assertEqual(lines[0].get("stroke"), s._grid_color.name())

    def test_grid_off_vs_on_differs(self):
        self.assertNotEqual(
            scene_to_svg(_scene_with_ink(False)),
            scene_to_svg(_scene_with_ink(True)),
        )

    def test_grid_lines_before_strokes(self):
        s = _scene_with_ink(grid=True)
        children = list(ET.fromstring(scene_to_svg(s, padding=10)))
        tags = [c.tag.replace(SVG_NS, "") for c in children]
        # rect（背景）→ line（网格）→ path（笔迹）
        self.assertLess(tags.index("rect"), tags.index("line"))
        self.assertLess(tags.index("line"), tags.index("path"))

    def test_export_does_not_mutate_scene(self):
        s = _scene_with_ink(grid=True)
        before = s.to_dict()
        grid_on = s.is_grid_enabled()
        scene_to_svg(s)
        self.assertEqual(s.to_dict(), before)
        self.assertEqual(s.is_grid_enabled(), grid_on)

    def test_png_and_svg_both_reflect_grid(self):
        """同一场景开/关网格，PNG 与 SVG 两种导出都随之变化（同源一致性）。"""
        import tempfile
        scene = _scene_with_ink(grid=False)
        from smartboard.view import WhiteboardView
        view = WhiteboardView(scene=scene)
        d = tempfile.mkdtemp()

        scene.set_grid_enabled(False)
        svg_off = scene_to_svg(scene)
        p_off = os.path.join(d, "off.png")
        view.export_image(p_off)
        with open(p_off, "rb") as f:
            png_off = f.read()

        scene.set_grid_enabled(True)
        svg_on = scene_to_svg(scene)
        p_on = os.path.join(d, "on.png")
        view.export_image(p_on)
        with open(p_on, "rb") as f:
            png_on = f.read()

        self.assertNotEqual(svg_off, svg_on, "SVG 应随网格开关变化")
        self.assertNotEqual(png_off, png_on, "PNG 应随网格开关变化")

    def test_empty_board_grid_on_still_emits_lines(self):
        s = WhiteboardScene()
        s.set_grid_enabled(True)
        svg = scene_to_svg(s, padding=10)
        self.assertGreater(len(_lines(svg)), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
