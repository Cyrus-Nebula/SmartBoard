"""智学白板 SmartBoard —— RDP 点到线段距离修正单元测试。

运行：QT_QPA_PLATFORM=offscreen python3.11 tests/test_rdp_segment_distance.py

背景：标准 Douglas–Peucker 度量的是采样点到「线段」的距离。旧实现
      `_perp_distance` 度量的是点到「无限长直线」的垂距，在折返 / 回锋
      笔迹中（垂足落在线段之外）会低估偏差，误删本应保留的转折关键点，
      把笔迹抹平。本改进新增纯函数 `point_to_segment_distance`（投影参数
      钳制到 [0,1]），仅让 RDP 抽稀内部改用它；垂足在线段内时与旧函数
      逐点一致，正常笔迹零回归。
"""

import os
import sys
import math
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QPointF  # noqa: E402

from smartboard.whiteboard import (  # noqa: E402
    _perp_distance,
    point_to_segment_distance,
    simplify_points,
    simplify_with_meta,
)


def _ref_segment_distance(p, a, b):
    """独立于实现的参考算法：解析几何求点到线段最短距离，用于交叉验证。"""
    dx, dy = b.x() - a.x(), b.y() - a.y()
    seg2 = dx * dx + dy * dy
    if seg2 == 0.0:
        return math.hypot(p.x() - a.x(), p.y() - a.y())
    t = ((p.x() - a.x()) * dx + (p.y() - a.y()) * dy) / seg2
    t = max(0.0, min(1.0, t))
    cx, cy = a.x() + t * dx, a.y() + t * dy
    return math.hypot(p.x() - cx, p.y() - cy)


class PointToSegmentDistanceTest(unittest.TestCase):
    """纯函数 `point_to_segment_distance` 的正确性与边界。"""

    def test_inside_projection_matches_perp_distance(self):
        """垂足落在线段内：与旧的点到直线距离逐点一致（零回归区间）。"""
        a, b = QPointF(0.0, 0.0), QPointF(100.0, 0.0)
        for px, py in [(0.0, 0.0), (50.0, 3.0), (50.0, -7.5), (99.0, 2.0),
                       (23.0, 11.0), (77.0, -4.0)]:
            p = QPointF(px, py)
            self.assertAlmostEqual(
                point_to_segment_distance(p, a, b),
                _perp_distance(p, a, b),
                places=9,
            )

    def test_outside_projection_uses_endpoint_not_infinite_line(self):
        """垂足落在线段外：用端点距离，严格大于旧直线垂距（bug 修复点）。"""
        a, b = QPointF(0.0, 0.0), QPointF(100.0, 0.0)
        # p 在 a 外侧：直线垂距仅 1（被旧实现低估），实际最近点是 a → ~50.01
        p_left = QPointF(-50.0, 1.0)
        self.assertAlmostEqual(
            point_to_segment_distance(p_left, a, b),
            math.hypot(p_left.x() - a.x(), p_left.y() - a.y()), places=9)
        self.assertGreater(
            point_to_segment_distance(p_left, a, b),
            _perp_distance(p_left, a, b),
        )
        # p 在 b 外侧：直线垂距 2，实际最近点是 b → ~25.08
        p_right = QPointF(125.0, 2.0)
        self.assertAlmostEqual(
            point_to_segment_distance(p_right, a, b),
            math.hypot(p_right.x() - b.x(), p_right.y() - b.y()), places=9)
        self.assertGreater(
            point_to_segment_distance(p_right, a, b),
            _perp_distance(p_right, a, b),
        )

    def test_matches_reference_algorithm(self):
        """与独立参考算法在任意方向上交叉验证（含斜线与四象限）。"""
        cases = [
            ((0.0, 0.0), (10.0, 10.0), (5.0, 6.0)),
            ((0.0, 0.0), (10.0, 10.0), (-3.0, 4.0)),
            ((0.0, 0.0), (10.0, 10.0), (15.0, 2.0)),
            ((-20.0, 30.0), (40.0, -10.0), (60.0, -40.0)),
            ((3.0, 4.0), (3.0, 4.0), (10.0, 11.0)),  # 零长线段
        ]
        for at, bt, pt in cases:
            a, b, p = QPointF(*at), QPointF(*bt), QPointF(*pt)
            self.assertAlmostEqual(
                point_to_segment_distance(p, a, b),
                _ref_segment_distance(p, a, b),
                places=9,
            )

    def test_zero_length_segment(self):
        """零长线段退化为点到该点的欧氏距离。"""
        a = QPointF(5.0, 5.0)
        p = QPointF(8.0, 9.0)
        self.assertAlmostEqual(
            point_to_segment_distance(p, a, a), 5.0, places=9)

    def test_symmetry(self):
        """线段端点互换结果不变（方向无关）。"""
        a, b = QPointF(0.0, 0.0), QPointF(10.0, 0.0)
        for p in [QPointF(-5.0, 2.0), QPointF(5.0, 3.0), QPointF(20.0, -1.0)]:
            self.assertAlmostEqual(
                point_to_segment_distance(p, a, b),
                point_to_segment_distance(p, b, a), places=9)


class RdpFidelityTest(unittest.TestCase):
    """RDP 抽稀保真度：折返关键点保留 + 正常笔迹零回归。"""

    def test_reversal_point_preserved(self):
        """回锋笔迹：垂足在线段外的折返点不应被当作近共线误删。"""
        # 起点(0,0) → 折返点(-40,1) → 终点(100,0)。折返点在起终点连线的
        # a 外侧：直线垂距仅约 1，旧实现会误删；线段距离约 40 必须保留。
        pts = [QPointF(0.0, 0.0), QPointF(-40.0, 1.0), QPointF(100.0, 0.0)]
        result = simplify_points(pts, epsilon=2.0)
        self.assertEqual(len(result), 3, "回锋折返点被误删")
        self.assertTrue(any(abs(p.x() + 40.0) < 1e-9 for p in result))

    def test_normal_strokes_zero_regression(self):
        """正常笔迹（共线/对角/正弦）仍可抽稀，端点保留，偏差受控。"""
        # 共线长线 → 2 端点
        line = [QPointF(float(x), 0.0) for x in range(300)]
        s = simplify_points(line, 1.0)
        self.assertEqual(len(s), 2)
        # 对角线 → 2 端点
        diag = [QPointF(float(x), float(x)) for x in range(200)]
        self.assertEqual(len(simplify_points(diag, 1.0)), 2)
        # 正弦曲线：点数明显减少，端点保留
        sine = [QPointF(float(i), 50.0 * math.sin(i / 5.0)) for i in range(200)]
        s2 = simplify_points(sine, 2.0)
        self.assertLess(len(s2), len(sine))
        self.assertAlmostEqual(s2[0].x(), sine[0].x(), places=6)
        self.assertAlmostEqual(s2[-1].x(), sine[-1].x(), places=6)

    def test_simplify_with_meta_stays_aligned(self):
        """变宽笔迹抽稀：点与时间戳同步保留，一一对应。"""
        pts = [QPointF(0.0, 0.0), QPointF(50.0, 2.0),
               QPointF(100.0, 0.0), QPointF(150.0, -1.0)]
        times = [0, 10, 20, 30]
        p2, t2 = simplify_with_meta(pts, times, epsilon=1.0)
        self.assertEqual(len(p2), len(t2))
        self.assertEqual(t2[0], 0)
        self.assertEqual(t2[-1], 30)
        # 每个保留时间戳都能在原始序列里按同一索引找到对应点
        for p, t in zip(p2, t2):
            self.assertIn(p, [pts[i] for i, tv in enumerate(times) if tv == t])


if __name__ == "__main__":
    unittest.main()
