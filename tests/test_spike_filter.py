"""智学白板 SmartBoard —— 书写尖刺过滤（jitter spike 去除）测试。

运行：QT_QPA_PLATFORM=offscreen python3 tests/test_spike_filter.py

覆盖：
- 纯函数 remove_spikes / remove_spikes_with_meta 的核心判定与零回归：
  干净笔迹逐点不变、孤立尖刺剔除、首尾点保留、急转弯/快笔/Z 字不误删、
  短笔迹与非法参数兜底、不修改入参、meta 一一对应；
- 端到端提交路径：构造带尖刺的 Stroke 提交后尖刺不再进入场景/序列化；
  自然笔模式下 点—时间戳—半宽 仍严格一一对应；
- 鼠标交互全链路：合成 QMouseEvent 落笔→移动（含一次大幅抖动）→抬笔，
  尖刺被过滤、干净笔迹零回归；PNG/SVG 导出不因尖刺过滤而崩溃。

本特性默认开启但只对「孤立单点尖刺」生效，干净笔迹与既有书写逐点一致。
"""

import os
import sys
import tempfile
import unittest

# 必须在 import PySide6 之前设定 offscreen 平台
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt, QPointF, QEvent  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from smartboard.whiteboard import (  # noqa: E402
    Stroke,
    WhiteboardScene,
    remove_spikes,
    remove_spikes_with_meta,
    simplify_points,
)
from smartboard.view import WhiteboardView  # noqa: E402

# 全局唯一 QApplication（与 smoke / natural_pen 一致）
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


def P(pairs):
    """[(x,y), ...] -> [QPointF, ...]。"""
    return [QPointF(x, y) for x, y in pairs]


def xy(points):
    """[QPointF, ...] -> [(x,y), ...]（便于比较）。"""
    return [(p.x(), p.y()) for p in points]


# 一条沿 x 轴的干净笔迹（步长 5px）
CLEAN = [(0, 0), (5, 0), (10, 0), (15, 0), (20, 0), (25, 0), (30, 0)]
# 在索引 3 处插入一个「飞到 y=120 又立刻回来」的孤立尖刺
SPIKED = [(0, 0), (5, 0), (10, 0), (15, 120), (20, 0), (25, 0), (30, 0)]


class RemoveSpikesPureTest(unittest.TestCase):
    """纯函数判定：无需 GUI 即可覆盖的确定性逻辑。"""

    def test_clean_stroke_unchanged(self):
        """核心零回归：干净笔迹逐点、同序原样返回。"""
        pts = P(CLEAN)
        out = remove_spikes(pts)
        self.assertEqual(xy(out), CLEAN)
        self.assertEqual(len(out), len(pts))

    def test_isolated_spike_removed(self):
        """孤立尖刺（飞出又折返）被剔除，前后邻点保留。"""
        out = remove_spikes(P(SPIKED))
        self.assertEqual(xy(out), [(0, 0), (5, 0), (10, 0),
                                   (20, 0), (25, 0), (30, 0)])
        self.assertEqual(len(out), len(SPIKED) - 1)

    def test_rdp_keeps_spike_but_we_remove_it(self):
        """说明价值：RDP 抽稀会把尖刺当关键点保留，本过滤器补上这一缺口。"""
        rdp = simplify_points(P(SPIKED), 1.5)
        self.assertTrue(any(abs(p.y()) > 100 for p in rdp),
                        "RDP 应保留尖刺（ demonstrating the gap ）")
        filtered = remove_spikes(P(SPIKED))
        self.assertFalse(any(abs(p.y()) > 100 for p in filtered))

    def test_endpoints_never_removed(self):
        """首尾点是笔迹锚点，即使「看起来像尖刺」也永不剔除。"""
        pts = P([(0, 0), (5, 0), (10, 0), (15, 0), (20, 0), (400, 400)])
        out = remove_spikes(pts)
        self.assertEqual(xy(out)[0], (0, 0))
        self.assertEqual(xy(out)[-1], (400, 400))

    def test_interior_edge_spike_removed(self):
        """尖刺出现在索引 1 与倒数第二点（仍是内部点）时也应剔除。"""
        first = P([(0, 0), (5, 200), (10, 0), (15, 0), (20, 0), (25, 0)])
        self.assertEqual(len(remove_spikes(first)), 5)
        last = P([(0, 0), (5, 0), (10, 0), (15, 0), (20, 200), (25, 0)])
        self.assertEqual(len(remove_spikes(last)), 5)

    def test_sharp_corner_preserved(self):
        """真实急转弯（L 形）：两邻边张开、非孤立尖刺，必须完整保留。"""
        corner = [(0, 0), (10, 0), (20, 0), (30, 0),
                  (30, 10), (30, 20), (30, 30)]
        self.assertEqual(xy(remove_spikes(P(corner))), corner)

    def test_single_fast_long_step_preserved(self):
        """快速长笔只有一个长跳，相邻另一边仍短，不应被误删。"""
        pts = [(0, 0), (5, 0), (100, 0), (105, 0), (110, 0), (115, 0)]
        self.assertEqual(xy(remove_spikes(P(pts))), pts)

    def test_zigzag_preserved(self):
        """锯齿/W 形书写：每个拐点两邻点都远，保留。"""
        zig = [(0, 0), (10, 30), (20, 0), (30, 30), (40, 0), (50, 30)]
        self.assertEqual(xy(remove_spikes(P(zig))), zig)

    def test_short_strokes_unchanged(self):
        """0/1/2 点无内部点，原样返回副本。"""
        for pairs in ([], [(0, 0)], [(0, 0), (5, 5)]):
            pts = P(pairs)
            out = remove_spikes(pts)
            self.assertEqual(xy(out), pairs)
            self.assertIsNot(out, pts)

    def test_stationary_points_unchanged(self):
        """重复点（原地停留）步长为 0，不触发过滤。"""
        pts = P([(5, 5)] * 8)
        self.assertEqual(xy(remove_spikes(pts)), [(5, 5)] * 8)

    def test_input_not_mutated(self):
        """纯函数：不修改传入的 QPointF 列表。"""
        pts = P(SPIKED)
        before = xy(pts)
        remove_spikes(pts)
        self.assertEqual(xy(pts), before)

    def test_small_jitter_below_floor_preserved(self):
        """小于绝对下限（8px）的微小抖动保留，避免抹掉细节。"""
        pts = P([(0, 0), (5, 0), (10, 5), (15, 0), (20, 0), (25, 0)])
        self.assertEqual(xy(remove_spikes(pts)), [(0, 0), (5, 0), (10, 5),
                                                 (15, 0), (20, 0), (25, 0)])

    def test_invalid_params_fall_back(self):
        """非法参数（None / 0 / 负）回退默认值，不抛异常且仍能剔除尖刺。"""
        for f, r, m in ((None, None, None), (0, -1, -5), ("bad", "bad", "bad")):
            out = remove_spikes(P(SPIKED), f, r, m)
            self.assertEqual(xy(out), [(0, 0), (5, 0), (10, 0),
                                       (20, 0), (25, 0), (30, 0)])


class RemoveSpikesWithMetaTest(unittest.TestCase):
    """带并行 meta（时间戳）的同步过滤。"""

    def test_meta_aligned_after_removal(self):
        pts = P(SPIKED)
        meta = [0, 10, 20, 30, 40, 50, 60]
        op, om = remove_spikes_with_meta(pts, meta)
        self.assertEqual(len(op), len(om))
        self.assertEqual(om, [0, 10, 20, 40, 50, 60])
        self.assertEqual(xy(op), [(0, 0), (5, 0), (10, 0),
                                  (20, 0), (25, 0), (30, 0)])

    def test_meta_none_returns_none(self):
        op, om = remove_spikes_with_meta(P(SPIKED), None)
        self.assertIsNone(om)
        self.assertEqual(len(op), len(SPIKED) - 1)

    def test_meta_length_mismatch_no_removal(self):
        """meta 与点长度不一致时不做任何剔除，保证一一对应。"""
        pts = P(SPIKED)
        op, om = remove_spikes_with_meta(pts, [1, 2, 3])
        self.assertEqual(xy(op), SPIKED)
        self.assertEqual(om, [1, 2, 3])

    def test_clean_stroke_meta_unchanged(self):
        pts = P(CLEAN)
        meta = list(range(len(CLEAN)))
        op, om = remove_spikes_with_meta(pts, meta)
        self.assertEqual(xy(op), CLEAN)
        self.assertEqual(om, meta)


class SpikeFilterIntegrationTest(unittest.TestCase):
    """提交路径与端到端交互：尖刺不进入场景/序列化，点—半宽保持对齐。"""

    @staticmethod
    def _press(view, pos):
        ev = QMouseEvent(QEvent.MouseButtonPress, QPointF(pos, pos),
                         Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        view.mousePressEvent(ev)

    @staticmethod
    def _move(view, pos):
        ev = QMouseEvent(QEvent.MouseMove, QPointF(pos, pos),
                         Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
        view.mouseMoveEvent(ev)

    @staticmethod
    def _release(view, pos):
        ev = QMouseEvent(QEvent.MouseButtonRelease, QPointF(pos, pos),
                         Qt.LeftButton, Qt.NoButton, Qt.NoModifier)
        view.mouseReleaseEvent(ev)

    def test_commit_removes_spike_from_scene_and_json(self):
        """构造带尖刺 Stroke 直接提交：尖刺不进场景、不进序列化。"""
        view = WhiteboardView()
        view.simplify_epsilon = 0.0  # 关闭 RDP，单独验证尖刺过滤
        s = Stroke(view.pen_color, view.pen_width, P(SPIKED))
        s._times = [i * 10 for i in range(len(SPIKED))]
        view._current = s
        view._commit_current()
        self.assertEqual(view.scene().count(), 1)
        committed = view.scene()._strokes[0]
        self.assertFalse(any(abs(p.y()) > 100 for p in committed.points))
        data = view.scene().to_dict()
        self.assertFalse(any(abs(pt[1]) > 100 for pt in data["strokes"][0]["points"]))

    def test_commit_clean_stroke_zero_regression(self):
        """干净笔迹经提交路径后逐点一致（无自然笔、关闭 RDP）。"""
        view = WhiteboardView()
        view.simplify_epsilon = 0.0
        s = Stroke(view.pen_color, view.pen_width, P(CLEAN))
        s._times = [i * 10 for i in range(len(CLEAN))]
        view._current = s
        view._commit_current()
        committed = view.scene()._strokes[0]
        self.assertEqual(xy(committed.points), CLEAN)

    def test_natural_pen_keeps_alignment_after_spike_removal(self):
        """自然笔：尖刺剔除后 点—时间戳—半宽 严格一一对应。"""
        view = WhiteboardView()
        view.set_variable_width(True)
        view.simplify_epsilon = 0.0
        s = Stroke(view.pen_color, view.pen_width, P(SPIKED))
        s._times = [i * 10 for i in range(len(SPIKED))]
        view._current = s
        view._commit_current()
        committed = view.scene()._strokes[0]
        self.assertTrue(committed.uses_variable_width())
        self.assertEqual(len(committed.points), len(SPIKED) - 1)
        self.assertEqual(len(committed._half_widths), len(committed.points))
        self.assertFalse(any(abs(p.y()) > 100 for p in committed.points))
        self.assertEqual(len(committed._times), len(committed.points))

    def test_mouse_drawn_spike_is_filtered(self):
        """合成鼠标全链路：书写中一次大幅抖动被过滤，落点/抬笔保留。"""
        view = WhiteboardView()
        view.simplify_epsilon = 0.0
        self._press(view, 20.0)
        for x in (30.0, 40.0, 50.0):
            self._move(view, x)
        # 一次抖动：x=55 处 y 突然跳到 300（屏幕坐标），再回到 60
        jitter = QMouseEvent(QEvent.MouseMove, QPointF(55.0, 300.0),
                             Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
        view.mouseMoveEvent(jitter)
        self._move(view, 60.0)
        self._release(view, 60.0)
        self.assertEqual(view.scene().count(), 1)
        stroke = view.scene()._strokes[0]
        # 抖动点被剔除：剩下 5 个正常点构成等距 10px 的对角线（_move 令 x=y）。
        # 用「增量」而非绝对坐标，规避未 show 的视图 mapToScene 视口偏移。
        pts = stroke.points
        self.assertEqual(len(pts), 5)
        self.assertEqual([round(pts[i + 1].x() - pts[i].x(), 1)
                          for i in range(4)], [10.0] * 4)
        self.assertEqual([round(pts[i + 1].y() - pts[i].y(), 1)
                          for i in range(4)], [10.0] * 4)

    def test_mouse_clean_stroke_zero_regression(self):
        """合成鼠标全链路：无抖动的干净笔迹点数与轨迹完整保留。"""
        view = WhiteboardView()
        view.simplify_epsilon = 0.0
        self._press(view, 20.0)
        for x in (30.0, 40.0, 50.0, 60.0, 70.0):
            self._move(view, x)
        self._release(view, 70.0)
        stroke = view.scene()._strokes[0]
        pts = stroke.points
        # 视口偏移会平移绝对坐标，但「点数 + 等距 10px 对角线」的相对结构必须保留
        self.assertEqual(len(pts), 6)
        self.assertEqual([round(pts[i + 1].x() - pts[i].x(), 1)
                          for i in range(5)], [10.0] * 5)
        self.assertEqual([round(pts[i + 1].y() - pts[i].y(), 1)
                          for i in range(5)], [10.0] * 5)

    def test_export_after_spike_filter_works(self):
        """尖刺过滤后 PNG/SVG 导出仍正常（不因点数变化崩溃）。"""
        view = WhiteboardView()
        view.simplify_epsilon = 0.0
        s = Stroke(view.pen_color, view.pen_width, P(SPIKED))
        s._times = [i * 10 for i in range(len(SPIKED))]
        view._current = s
        view._commit_current()
        with tempfile.TemporaryDirectory() as d:
            png = os.path.join(d, "s.png")
            svg = os.path.join(d, "s.svg")
            self.assertTrue(view.export_image(png))
            self.assertTrue(view.export_svg(svg))
            self.assertGreater(os.path.getsize(png), 0)
            self.assertGreater(os.path.getsize(svg), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
