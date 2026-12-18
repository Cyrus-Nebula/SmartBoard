"""智学白板 SmartBoard —— 白板核心模块。

兼容目标：Python 3.7 / PySide6 6.2.4。
本模块只依赖 PySide6 公共 API（6.2.4 已具备），不触碰任何新版独有特性。
"""

import json
import math

from PySide6.QtCore import Qt, QPointF, QRectF, Signal
from PySide6.QtGui import QColor, QPen, QBrush, QPainter, QPainterPath
from PySide6.QtWidgets import QGraphicsScene, QGraphicsPathItem


# ---------------------------------------------------------------------------
# 路径构造：折线 vs 二次贝塞尔平滑
# ---------------------------------------------------------------------------

def build_polyline(points):
    """构造未经平滑的折线路径（用于对照与序列化回放）。"""
    path = QPainterPath()
    if not points:
        return path
    path.moveTo(points[0])
    for p in points[1:]:
        path.lineTo(p)
    return path


# 提交笔迹时抽稀的默认容差（像素）。RDP 会保留所有偏离首尾连线超过该值的顶点，
# 视觉上与原笔迹几乎无差别，但能显著减少存储点数与渲染/载入开销。
SIMPLIFY_EPSILON = 1.5

# PNG 导出的最长边上限（像素）。整板高清导出（2×/3×）时，若板书内容范围很大，
# 按原始尺寸分配 QPixmap 可达上百 MB，低配教学一体机上易 OOM 崩溃。超过该上限
# 时按统一比例缩小到最长边 = 上限，保证课堂总能拿到一张完整图片；常规尺寸
# （远小于上限）完全不受影响，逐像素零回归。
MAX_EXPORT_DIMENSION = 8192


def clamp_export_size(width, height, max_dimension=MAX_EXPORT_DIMENSION):
    """把导出像素尺寸按「最长边」等比限制在 max_dimension 内（纯函数）。

    - 常规尺寸（两边都不超过上限）原样返回，与旧行为逐像素一致（零回归）；
    - 超限时按统一比例缩小，保持宽高比，最长边恰为上限，避免 OOM；
    - 宽高至少为 1；非法入参（None / 非数值 / NaN / inf / 非正数）安全兜底为
      (1, 1)，非法 max_dimension 回退到默认常量；
    - 仅用标准库 math，兼容 Python 3.7，便于独立单测。
    """
    try:
        w = float(width)
        h = float(height)
    except (TypeError, ValueError):
        return (1, 1)
    if (w <= 0.0 or h <= 0.0 or math.isnan(w) or math.isnan(h)
            or math.isinf(w) or math.isinf(h)):
        return (1, 1)
    try:
        m = float(max_dimension)
    except (TypeError, ValueError):
        m = float(MAX_EXPORT_DIMENSION)
    if m <= 0.0 or math.isnan(m) or math.isinf(m):
        m = float(MAX_EXPORT_DIMENSION)

    scale = 1.0
    longest = max(w, h)
    if longest > m:
        scale = m / longest
    out_w = max(1, int(math.floor(w * scale)))
    out_h = max(1, int(math.floor(h * scale)))
    # floor 结果理论上不会超过上限，这里再夹一次以防浮点边界误差
    if out_w > int(m):
        out_w = int(m)
    if out_h > int(m):
        out_h = int(m)
    return (out_w, out_h)

# 荧光笔（高亮笔）的渲染不透明度：半透明叠加，强调关键内容而不遮挡其下文字。
# 取值 0~1，越小越透明。仅作用于荧光笔笔迹，对普通笔迹/橡皮擦/序列化零侵入。
HL_ALPHA = 0.4


# ---------------------------------------------------------------------------
# 背景主题：白板 / 黑板 / 护眼绿（教学常用），一键切换并随白板文件持久化。
# 橡皮擦以「背景色覆盖」方式擦除，故背景变化时须同步重着色已提交的橡皮笔迹，
# 否则旧橡皮区域会在新背景上留下明显色块。默认白色主题不写入 background 字段，
# 老白板文件与既有序列化/导出行为完全不变。
# ---------------------------------------------------------------------------

DEFAULT_BACKGROUND = "#ffffff"

# (显示名, 背景色 hex, 该背景上按钮/墨迹的建议色)
BACKGROUND_THEMES = [
    ("白板", "#FFFFFF", "#1A1A1A"),
    ("黑板", "#1E1E1E", "#FFFFFF"),
    ("护眼绿", "#E3F0E3", "#1A1A1A"),
]


def _grid_color_for(background):
    """依据背景明暗给出极淡的网格线色：深色底提亮、浅色底略压暗。"""
    c = QColor(background)
    if not c.isValid():
        return QColor("#E6E6E6")
    return c.lighter(180) if c.lightness() < 128 else c.lighter(94)


def _perp_distance(point, a, b):
    """点 point 到线段 a→b 的垂直距离；a==b（零长线段）时退化为到点的距离。

    纯 Python 实现，不依赖 numpy，兼容 Python 3.7。
    """
    dx = b.x() - a.x()
    dy = b.y() - a.y()
    norm = (dx * dx + dy * dy) ** 0.5
    if norm == 0.0:
        return ((point.x() - a.x()) ** 2 + (point.y() - a.y()) ** 2) ** 0.5
    # 点到直线距离公式（线段端点已知，标准 RDP 假设点落在线段投影范围内）
    return abs(dy * point.x() - dx * point.y() + b.x() * a.y() - b.y() * a.x()) / norm


def point_to_segment_distance(point, a, b):
    """点 point 到线段 a→b 的**最短距离**（真正的点到线段距离，纯函数）。

    与 `_perp_distance`（点到**无限长直线**的垂距）的区别：本函数把垂足的投影
    参数 ``t = dot(point-a, b-a) / |b-a|^2`` 钳制到 [0, 1]。

    - 当 t 落在 (0, 1) 内（垂足在线段上）时，结果与 `_perp_distance` **完全一致**；
    - 当 t <= 0 或 t >= 1（垂足落在线段之外，即点位于某一端点的「外侧」）时，
      改用点到较近端点的欧氏距离，避免用无限直线垂距低估偏差。

    为什么 RDP 抽稀需要它：标准 Douglas–Peucker 度量的是点到「线段」的距离。
    旧实现用无限直线垂距，会低估「折返 / 回锋」类笔迹中垂足落在线段外的采样点
    偏差，使本应保留的转折关键点被误判为近共线而删除，笔迹被抹平失真（如横画
    收笔回勾、画圈闭合处）。改用点到线段距离后，这类关键点被正确保留；而对
    垂足在线段内的绝大多数正常笔迹，与旧结果逐点一致（零回归）。

    - a == b（零长线段）时退化为点到该点的欧氏距离；
    - 仅用标准库算术 + QPointF，无 numpy / GUI 依赖，兼容 Python 3.7；
    - 不修改任何入参，确定性，便于独立单元验证。
    """
    dx = b.x() - a.x()
    dy = b.y() - a.y()
    norm2 = dx * dx + dy * dy
    px = point.x() - a.x()
    py = point.y() - a.y()
    if norm2 <= 0.0:
        # a 与 b 重合：线段退化为一个点
        return (px * px + py * py) ** 0.5
    t = (px * dx + py * dy) / norm2
    if t <= 0.0:
        return (px * px + py * py) ** 0.5          # 垂足在 a 外侧，最近点是 a
    if t >= 1.0:
        ex = point.x() - b.x()
        ey = point.y() - b.y()
        return (ex * ex + ey * ey) ** 0.5          # 垂足在 b 外侧，最近点是 b
    # 垂足落在线段内：点到直线垂距，与 _perp_distance 同一表达式（零回归区间）
    return abs(dy * point.x() - dx * point.y() + b.x() * a.y() - b.y() * a.x()) / (norm2 ** 0.5)


def simplify_points(points, epsilon=SIMPLIFY_EPSILON):
    """用 Ramer–Douglas–Peucker 算法对采样点做抽稀，保留轮廓关键顶点。

    - 端点必然保留，保证笔迹首尾位置不变。
    - 递归拆分的迭代实现，避免深曲线导致 Python 递归深度超限。
    - 点数 <= 2 或 epsilon <= 0 时直接返回副本（不抽稀），保证安全与确定性。
    返回新的 QPointF 列表，不修改入参。
    """
    if epsilon <= 0 or len(points) <= 2:
        return [QPointF(p) for p in points]

    pts = [QPointF(p) for p in points]
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        start, end = stack.pop()
        a, b = pts[start], pts[end]
        dmax, index = 0.0, -1
        for i in range(start + 1, end):
            # 用「点到线段」距离而非「点到直线」距离：折返/回锋笔迹中垂足落在
            # 线段之外时不再低估偏差，保留本应保留的转折关键点（书写保真度）。
            d = point_to_segment_distance(pts[i], a, b)
            if d > dmax:
                dmax, index = d, i
        if dmax > epsilon and index != -1:
            keep[index] = True
            stack.append((start, index))
            stack.append((index, end))
    return [p for i, p in enumerate(pts) if keep[i]]


# ---------------------------------------------------------------------------
# 书写尖刺过滤（isolated spike / jitter 去除）
#
# 课堂一体机 / 触屏在电磁干扰、手抖或拖动瞬间，偶尔会产生「单个采样点突然
# 飞出去又立刻回来」的孤立尖刺（jitter spike）。这类点与前后邻点都相距很远，
# 而前后邻点彼此很近——RDP 抽稀按「点到线段距离」衡量，恰恰把这种点当作最大
# 偏差的「关键点」保留下来，于是尖刺会被写进板书、序列化并出现在导出图片里。
#
# 本过滤器只剔除这类「孤立单点尖刺」：用笔迹自身步长的中位数作为自适应基线
# （无需外部阈值，缩放/快慢书写都适用），并要求「该点到前后邻点都远超基线」
# 且「前后邻点彼此很近」两个条件同时成立。真实的急转弯 / 快速长笔不会被误删：
#   - 急转弯：两条邻边都可能是正常步长，或两邻点彼此很远（夹角张开）；
#   - 快速长笔：只有一个长跳，与该点相邻的另一条边仍是正常步长。
# 由于判定用 min(两条邻边)，任一邻边正常即不触发，天然避免连锁误删相邻点。
#
# 纯函数、仅用标准库 + QPointF（Python 3.7 / PySide6 6.2.4 兼容），可独立单测；
# 对干净笔迹逐点原样返回（零回归），对形状笔（2 点）/ Shift 直线（2 点）不生效。
# ---------------------------------------------------------------------------

# 尖刺判定默认参数（均可由调用方覆盖，便于针对不同硬件调参）
SPIKE_FACTOR = 4.0    # 两条邻边都须 > 该倍数 × 本地中位步长
SPIKE_SKIP_RATIO = 0.5  # 前后邻点间距须 <= 该比例 × 较小邻边
SPIKE_MIN_PX = 8.0    # 绝对下限：小于该像素的特征永不剔除（防误删细节）


def _median(values):
    """返回数值列表的中位数；空列表返回 0.0（仅标准库，Python 3.7 兼容）。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def remove_spikes(points, spike_factor=SPIKE_FACTOR,
                  skip_ratio=SPIKE_SKIP_RATIO, min_spike_px=SPIKE_MIN_PX):
    """剔除孤立单点尖刺，返回新的 QPointF 列表（不修改入参）。

    判定（对每个内部点 i，首尾点永不剔除）：
    - d_prev = |p[i] - p[i-1]|，d_next = |p[i] - p[i+1]|，d_skip = |p[i-1] - p[i+1]|；
    - 令 base = 中位步长（对相邻点距离取中位数，抗离群），
      limit = max(spike_factor * base, min_spike_px)；
    - 当 min(d_prev, d_next) > limit 且 d_skip <= skip_ratio * min(d_prev, d_next)
      时，认为 p[i] 是一次「飞出又折返」的孤立尖刺，剔除。

    参数非法（<=0 / 非数值）时回退到模块默认常量，绝不抛异常。
    点数 <= 2、base<=0 且无绝对下限时直接返回副本，行为确定可测。
    """
    n = len(points)
    if n <= 2:
        return [QPointF(p) for p in points]
    # 参数稳健化：非法值回退默认常量
    try:
        factor = float(spike_factor)
        ratio = float(skip_ratio)
        floor = float(min_spike_px)
    except (TypeError, ValueError):
        factor, ratio, floor = SPIKE_FACTOR, SPIKE_SKIP_RATIO, SPIKE_MIN_PX
    if factor <= 0.0 or ratio < 0.0 or floor < 0.0:
        factor, ratio, floor = SPIKE_FACTOR, SPIKE_SKIP_RATIO, SPIKE_MIN_PX

    pts = [QPointF(p) for p in points]
    steps = []
    for i in range(1, n):
        dx = pts[i].x() - pts[i - 1].x()
        dy = pts[i].y() - pts[i - 1].y()
        steps.append((dx * dx + dy * dy) ** 0.5)
    base = _median(steps)
    limit = max(factor * base, floor)

    keep = [True] * n
    for i in range(1, n - 1):
        dx_prev = pts[i].x() - pts[i - 1].x()
        dy_prev = pts[i].y() - pts[i - 1].y()
        d_prev = (dx_prev * dx_prev + dy_prev * dy_prev) ** 0.5
        dx_next = pts[i + 1].x() - pts[i].x()
        dy_next = pts[i + 1].y() - pts[i].y()
        d_next = (dx_next * dx_next + dy_next * dy_next) ** 0.5
        d_pair = min(d_prev, d_next)
        if d_pair <= limit:
            continue
        dx_skip = pts[i + 1].x() - pts[i - 1].x()
        dy_skip = pts[i + 1].y() - pts[i - 1].y()
        d_skip = (dx_skip * dx_skip + dy_skip * dy_skip) ** 0.5
        if d_skip <= ratio * d_pair:
            keep[i] = False
    return [p for i, p in enumerate(pts) if keep[i]]


def remove_spikes_with_meta(points, meta, spike_factor=SPIKE_FACTOR,
                            skip_ratio=SPIKE_SKIP_RATIO, min_spike_px=SPIKE_MIN_PX):
    """与 remove_spikes 判定完全一致，但同步剔除并行的 meta（如时间戳）。

    返回 (保留点列表, 保留 meta 列表或 None)。meta 为 None 时原样返回 None；
    meta 长度与 points 不一致时不剔除任何点（退化为副本），保证「点—meta」
    始终一一对应。用于自然笔提交时让尖刺过滤与半宽计算共享同一组点。
    """
    n = len(points)
    if meta is not None and len(meta) != n:
        return [QPointF(p) for p in points], list(meta)
    if n <= 2:
        return ([QPointF(p) for p in points],
                (list(meta) if meta is not None else None))

    # 复用同一判定逻辑：先算出保留掩码，再按掩码同时过滤点与 meta。
    try:
        factor = float(spike_factor)
        ratio = float(skip_ratio)
        floor = float(min_spike_px)
    except (TypeError, ValueError):
        factor, ratio, floor = SPIKE_FACTOR, SPIKE_SKIP_RATIO, SPIKE_MIN_PX
    if factor <= 0.0 or ratio < 0.0 or floor < 0.0:
        factor, ratio, floor = SPIKE_FACTOR, SPIKE_SKIP_RATIO, SPIKE_MIN_PX

    pts = [QPointF(p) for p in points]
    steps = []
    for i in range(1, n):
        dx = pts[i].x() - pts[i - 1].x()
        dy = pts[i].y() - pts[i - 1].y()
        steps.append((dx * dx + dy * dy) ** 0.5)
    limit = max(factor * _median(steps), floor)

    keep = [True] * n
    for i in range(1, n - 1):
        dx_prev = pts[i].x() - pts[i - 1].x()
        dy_prev = pts[i].y() - pts[i - 1].y()
        d_prev = (dx_prev * dx_prev + dy_prev * dy_prev) ** 0.5
        dx_next = pts[i + 1].x() - pts[i].x()
        dy_next = pts[i + 1].y() - pts[i].y()
        d_next = (dx_next * dx_next + dy_next * dy_next) ** 0.5
        d_pair = min(d_prev, d_next)
        if d_pair <= limit:
            continue
        dx_skip = pts[i + 1].x() - pts[i - 1].x()
        dy_skip = pts[i + 1].y() - pts[i - 1].y()
        d_skip = (dx_skip * dx_skip + dy_skip * dy_skip) ** 0.5
        if d_skip <= ratio * d_pair:
            keep[i] = False
    kept_pts = [p for i, p in enumerate(pts) if keep[i]]
    kept_meta = ([m for i, m in enumerate(meta) if keep[i]]
                 if meta is not None else None)
    return kept_pts, kept_meta


def build_smooth_path(points):
    """用「中点 + 二次贝塞尔」对采样点做平滑，得到自然的书写笔迹。

    算法：以相邻两点的中点为段终点、以原采样点为控制点，逐段 quadTo。
    这样曲线会逼近每个采样点但圆滑拐角，避免手写时的锯齿感。
    单点绘制成一个小圆点；两点直接连线。
    """
    path = QPainterPath()
    if not points:
        return path
    if len(points) == 1:
        # 单击落点：画一个极短线段，配合 RoundCap 呈现为圆点
        p = points[0]
        path.moveTo(p)
        path.lineTo(p.x() + 0.01, p.y() + 0.01)
        return path
    if len(points) == 2:
        path.moveTo(points[0])
        path.lineTo(points[1])
        return path
    path.moveTo(points[0])
    for i in range(1, len(points) - 1):
        ctrl = points[i]
        end = (points[i] + points[i + 1]) / 2.0
        path.quadTo(ctrl, end)
    path.lineTo(points[-1])
    return path


# ---------------------------------------------------------------------------
# 几何形状工具（矩形 / 椭圆）：教学板书中常用的规整图形，用「起点 + 终点」
# 两点即可确定，绘制时实时预览、所见即所得。纯函数构造路径，仅用 PySide6
# 6.2.4 已具备的 QPainterPath.addRect/addEllipse 公共 API，可独立单测。
# 作为 Stroke 的可选字段（默认 None），老白板文件无 shape 字段时行为不变，
# 对既有书写、Shift 直线、橡皮擦、序列化与 PNG/SVG 导出零侵入。
# ---------------------------------------------------------------------------

SHAPE_RECT = "rect"
SHAPE_ELLIPSE = "ellipse"
SUPPORTED_SHAPES = (SHAPE_RECT, SHAPE_ELLIPSE)


def build_shape_path(shape, p0, p1):
    """由起点 p0 / 终点 p1 构造规整几何形状的 QPainterPath。

    - shape 必须是 SUPPORTED_SHAPES 之一，否则返回空路径（安全兜底，绝不抛异常）；
    - 矩形 / 椭圆均以 p0、p1 为对角顶点，自动取 min/max 兼容任意拖动方向；
    - 起终点重合（单击未拖动）时 addRect/addEllipse 自然退化为一个点，配合
      RoundCap 呈现为小圆点，行为可预期。
    - 纯函数、无副作用，便于单元验证「两种形状 + 方向无关 + 非法值兜底」。
    """
    path = QPainterPath()
    if shape not in SUPPORTED_SHAPES:
        return path
    x0, y0 = p0.x(), p0.y()
    x1, y1 = p1.x(), p1.y()
    rect = QRectF(min(x0, x1), min(y0, y1), abs(x1 - x0), abs(y1 - y0))
    if shape == SHAPE_RECT:
        path.addRect(rect)
    else:
        path.addEllipse(rect)
    return path


def constrain_square_endpoint(start, current):
    """把 current 约束为「以 start 为一角、边长取拖动较大分量」的正方形对角点。

    用途：矩形 / 椭圆工具配合 Shift 时，画正方形 / 正圆（等比例图形刚需）。
    - 令 dx=current.x-start.x、dy=current.y-start.y，取 side=max(|dx|,|dy|)；
    - 返回 start + (sign(dx)*side, sign(dy)*side)，保持拖动方向（哪个方向拖得远
      就以它为边长，另一分量补齐到等长），故任意拖动方向都得到规整正方形；
    - 起终点重合（side==0）时原样返回 current，避免方向符号不确定；
    - 纯函数、无副作用，仅标准库数学运算 + QPointF（PySide6 6.2.4 / Python 3.7 兼容），
      便于单元验证「等边、方向无关、四象限、零长度兜底」。

    注意本函数只调整「终点坐标」，不涉及 shape 字段（仍是 rect/ellipse），
    因此对序列化、撤销、PNG/SVG 导出完全零侵入；仅在视图层按 Shift 拖拽时调用。
    """
    dx = current.x() - start.x()
    dy = current.y() - start.y()
    side = max(abs(dx), abs(dy))
    if side <= 0.0:
        return QPointF(current)
    sign_x = 1.0 if dx >= 0 else -1.0
    sign_y = 1.0 if dy >= 0 else -1.0
    return QPointF(start.x() + sign_x * side, start.y() + sign_y * side)


# ---------------------------------------------------------------------------
# 自然笔（速度感知变宽）：让笔迹随书写速度变化粗细，模拟真实钢笔/毛笔手感。
# 设计要点（兼容 Python 3.7 / PySide6 6.2.4，纯标准库 + Qt 公共 API）：
# - 速度→宽度映射是纯函数，不依赖 GUI，可单元覆盖、确定可复现；
# - 变宽笔迹用「中心线偏移成闭合轮廓 + 填充」渲染（而非恒定宽度的 QPen），
#   这是变宽描边的标准做法，对既有固定宽度笔迹、橡皮擦、序列化、导出零侵入；
# - 该特性默认关闭（工具栏「自然笔」开关），因此不改写任何既有默认行为，
#   老白板文件（无 half_widths）载入后仍是原来的固定宽度笔迹。
# ---------------------------------------------------------------------------

def compute_half_widths(points, times, base_width, min_factor=0.45,
                        max_factor=1.0, soft=1.2, smooth_widths=True):
    """根据采样点的时间戳估算每一点的半宽（场景坐标，px），实现"慢笔粗、快笔细"。

    - points：QPointF 采样点（场景坐标）；
    - times：与 points 等长的时间戳（毫秒，如 QInputEvent.timestamp()）；
    - base_width：画笔基准线宽（场景坐标，px）；
    - 速度 speed = 相邻点距离 / 时间间隔（px/ms），越慢 speed 越小；
    - 因子 factor = max_factor - (max_factor - min_factor) * speed/(speed+soft)：
      静止(speed=0)→factor=max_factor（最粗）；极快→factor→min_factor（最细）；
      soft 为半饱和常数（px/ms），决定"多快开始变细"。
    - 返回与 points 等长的半宽列表（= base_width*factor/2），可直接送入轮廓构造。
    纯函数、无副作用，便于单元验证「慢→更粗、快→更细」的单调性。
    """
    n = len(points)
    if n == 0:
        return []
    hw = [0.0] * n
    prev_speed = 0.0
    for i in range(n):
        if i == 0:
            speed = 0.0
        else:
            dt = times[i] - times[i - 1]   # 毫秒
            if dt <= 0:
                speed = prev_speed          # 时间为 0/负：沿用上一速度，避免除零
            else:
                dx = points[i].x() - points[i - 1].x()
                dy = points[i].y() - points[i - 1].y()
                dist = (dx * dx + dy * dy) ** 0.5
                speed = dist / dt           # px/ms
        prev_speed = speed
        factor = max_factor - (max_factor - min_factor) * (speed / (speed + soft))
        hw[i] = (float(base_width) * factor) / 2.0
    if smooth_widths and n >= 3:
        hw = _moving_avg(hw, 1)
    return hw


def _moving_avg(values, radius):
    """对列表做半径为 radius 的滑动平均（端点夹到边界），平滑宽度抖动。"""
    n = len(values)
    out = [0.0] * n
    for i in range(n):
        lo = max(0, i - radius)
        hi = min(n - 1, i + radius)
        total = 0.0
        count = 0
        for j in range(lo, hi + 1):
            total += values[j]
            count += 1
        out[i] = total / count
    return out


def build_variable_width_path(center, half_widths):
    """把「中心线 + 逐点半宽」构造为可填充的闭合轮廓路径（变宽描边）。

    对每个顶点沿其局部切线法线方向左右各偏移半宽，得到 left/right 两条边，
    首尾连成闭合多边形后用画刷填充，即得随速度变化粗细的笔迹。
    - 单点：退化为一个填充圆点（落笔点）；
    - 两点及以上：左右偏移轮廓；
    - half_widths 与 center 长度不一致或为空时安全退化为折线，绝不抛异常。
    """
    path = QPainterPath()
    n = len(center)
    if n == 0:
        return path
    if len(half_widths) != n:
        return build_polyline(center)
    if n == 1:
        r = max(0.1, half_widths[0])
        c = center[0]
        path.addEllipse(c.x() - r, c.y() - r, 2.0 * r, 2.0 * r)
        return path
    left = []
    right = []
    for i in range(n):
        if i == 0:
            t = center[1] - center[0]
        elif i == n - 1:
            t = center[n - 1] - center[n - 2]
        else:
            t = center[i + 1] - center[i - 1]
        tx, ty = t.x(), t.y()
        length = (tx * tx + ty * ty) ** 0.5
        if length == 0.0:
            nx, ny = 1.0, 0.0
        else:
            nx, ny = -ty / length, tx / length
        hw = max(0.0, half_widths[i])
        left.append(QPointF(center[i].x() + nx * hw, center[i].y() + ny * hw))
        right.append(QPointF(center[i].x() - nx * hw, center[i].y() - ny * hw))
    path.moveTo(left[0])
    for p in left[1:]:
        path.lineTo(p)
    for p in reversed(right):
        path.lineTo(p)
    path.closeSubpath()
    return path


def simplify_with_meta(points, meta, epsilon=SIMPLIFY_EPSILON):
    """与 simplify_points 等价的 RDP 抽稀，但同步保留并抽掉并行的 meta（如时间戳）。

    返回 (保留点列表, 保留 meta 列表)。点数 <= 2 或 epsilon <= 0 时原样返回副本，
    保证确定性；用于变宽笔迹提交时让「点」与「时间戳」保持一一对应。
    """
    if epsilon <= 0 or len(points) <= 2:
        return [QPointF(p) for p in points], (list(meta) if meta is not None else None)
    pts = [QPointF(p) for p in points]
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    meta_kept = (list(meta) if meta is not None else None)
    stack = [(0, len(pts) - 1)]
    while stack:
        start, end = stack.pop()
        a, b = pts[start], pts[end]
        dmax, index = 0.0, -1
        for i in range(start + 1, end):
            # 用「点到线段」距离而非「点到直线」距离：折返/回锋笔迹中垂足落在
            # 线段之外时不再低估偏差，保留本应保留的转折关键点（书写保真度）。
            d = point_to_segment_distance(pts[i], a, b)
            if d > dmax:
                dmax, index = d, i
        if dmax > epsilon and index != -1:
            keep[index] = True
            stack.append((start, index))
            stack.append((index, end))
    kept_pts = [p for i, p in enumerate(pts) if keep[i]]
    kept_meta = [meta_kept[i] for i in range(len(pts)) if keep[i]] if meta_kept is not None else None
    return kept_pts, kept_meta


# ---------------------------------------------------------------------------
# 载入数值校验：非有限坐标（NaN / ±inf）免疫
#
# Python 的 json.load 默认接受 NaN / Infinity 字面量，外部生成或轻微损坏的
# 白板文件可能带入非有限坐标。若这些坐标直接进入 Stroke → QGraphicsPathItem，
# Qt 在计算路径包围盒时会**段错误崩溃（exit 139）**，整块板书连同未保存内容
# 一起丢失——比「载入失败」严重得多。既有的 load_dict 原子性保护只校验结构
# （点是否为二元组），不校验数值，挡不住这一类脏数据。
#
# 这里在「构造 Stroke / 挂载场景之前」统一解析校验所有数值，非有限值抛
# ValueError，由 load_dict 的原子性保护捕获：整批拒绝、当前白板毫发无损，
# 主窗口 _load / restore_draft 已捕获 ValueError 并给出友好提示。
#
# 纯标准库实现、不修改入参、兼容 Python 3.7；对正常有限坐标逐值原样保留
# （int 仍是 int、float 仍是 float），序列化逐字节零回归。
# ---------------------------------------------------------------------------

def _finite_number(value, label="数值"):
    """把 value 归一为有限数值（int 保留 int，其余转 float）；非法抛 ValueError。"""
    if isinstance(value, bool):
        raise ValueError("%s不是有效数值" % label)
    if isinstance(value, int):
        return value  # Python int 恒为有限值，原样保留（保证序列化零回归）
    try:
        f = float(value)
    except (TypeError, ValueError):
        raise ValueError("%s不是有效数值" % label)
    if math.isnan(f) or math.isinf(f):
        raise ValueError("%s不是有限数值" % label)
    return f


def validate_stroke_dict(d):
    """校验并规范化一条笔迹 dict；任何非有限数值抛 ValueError。

    校验项：points 的二元组结构及 x/y、width、half_widths（若存在）全部有限。
    返回规范化后的新 dict（points / half_widths 为有限数值列表），不修改入参。
    长度不匹配的 half_widths 按旧行为忽略（退化为固定宽度），但其中的非有限值
    仍会被拒绝，杜绝任何非有限数流入场景。纯标准库，兼容 Python 3.7。
    """
    if not isinstance(d, dict):
        raise ValueError("笔迹不是 JSON 对象")
    raw_points = d.get("points", [])
    if not isinstance(raw_points, (list, tuple)):
        raise ValueError("points 应为数组")
    points = []
    for i, p in enumerate(raw_points):
        if not isinstance(p, (list, tuple)) or len(p) != 2:
            raise ValueError("第 %d 个点不是二元组" % (i + 1))
        points.append([
            _finite_number(p[0], "第 %d 个点的 x 坐标" % (i + 1)),
            _finite_number(p[1], "第 %d 个点的 y 坐标" % (i + 1)),
        ])
    width = int(_finite_number(d.get("width", 4), "线宽"))
    result = {
        "color": d.get("color", "#000000"),
        "width": width,
        "eraser": d.get("eraser", False),
        "points": points,
        "highlighter": d.get("highlighter", False),
        "shape": d.get("shape"),
    }
    raw_hw = d.get("half_widths")
    if raw_hw is not None:
        if not isinstance(raw_hw, (list, tuple)):
            raise ValueError("half_widths 应为数组")
        half_widths = [
            _finite_number(h, "第 %d 个半宽" % (i + 1))
            for i, h in enumerate(raw_hw)
        ]
        if len(half_widths) == len(points):
            result["half_widths"] = half_widths
    return result


# ---------------------------------------------------------------------------
# 笔迹数据模型
# ---------------------------------------------------------------------------

class Stroke:
    """一条笔迹：颜色、线宽、采样点序列、是否为橡皮擦、是否为荧光笔。

    可选 half_widths：与 points 等长的逐点半宽列表（场景坐标，px），用于「自然笔」
    速度感知变宽。为 None 时退化为固定宽度（与旧行为一致），保证老文件向后兼容。
    highlighter：荧光笔标志，开启时笔迹以 HL_ALPHA 半透明度渲染（叠加高亮），
    其余语义与普通笔迹完全一致，对橡皮擦/序列化/导出零侵入。
    """

    def __init__(self, color, width, points, eraser=False, half_widths=None,
                 highlighter=False, shape=None):
        # type: (QColor, int, list, bool, list, bool, str) -> None
        self.color = QColor(color)
        self.width = int(width)
        self.points = [QPointF(p) for p in points]
        self.eraser = bool(eraser)
        self.highlighter = bool(highlighter)
        # 几何形状类型（rect / ellipse）；None 表示自由笔迹（默认，兼容旧行为）。
        # 非法值一律归一为 None，避免脏数据进入渲染/序列化。
        self.shape = shape if shape in SUPPORTED_SHAPES else None
        # 仅当长度匹配 points 时才视为有效变宽笔迹，避免脏数据导致渲染异常
        if half_widths is not None and len(half_widths) == len(self.points):
            self._half_widths = [float(h) for h in half_widths]
        else:
            self._half_widths = None

    def uses_variable_width(self):
        """是否为速度感知变宽笔迹（决定用填充轮廓渲染还是恒定宽度 QPen）。"""
        return (
            self._half_widths is not None
            and len(self._half_widths) == len(self.points)
            and len(self.points) > 0
        )

    def to_path(self, smooth=True):
        # 几何形状优先：用首尾两点构造规整形状路径（所见即所得），
        # 与屏幕预览、PNG/SVG 导出同源；shape 为 None 时走原有自由笔迹分支。
        if self.shape is not None and len(self.points) >= 2:
            return build_shape_path(self.shape, self.points[0], self.points[-1])
        if self.uses_variable_width():
            return build_variable_width_path(self.points, self._half_widths)
        if smooth:
            return build_smooth_path(self.points)
        return build_polyline(self.points)

    def to_dict(self):
        d = {
            "color": self.color.name(),  # 形如 "#1a1a1a"
            "width": self.width,
            "eraser": self.eraser,
            "points": [[round(p.x(), 3), round(p.y(), 3)] for p in self.points],
        }
        # 变宽笔迹序列化逐点半宽（场景坐标，3 位小数）；固定宽度笔迹省略以兼容旧文件
        if self._half_widths is not None:
            d["half_widths"] = [round(h, 3) for h in self._half_widths]
        # 荧光笔标志仅在开启时写入，默认（关闭）省略以兼容旧文件
        if self.highlighter:
            d["highlighter"] = True
        # 几何形状类型仅在设置时写入，自由笔迹（默认）省略以兼容旧文件
        if self.shape is not None:
            d["shape"] = self.shape
        return d

    @classmethod
    def from_dict(cls, d):
        # 统一数值校验：NaN / ±inf 等非有限坐标在这里被拒绝（ValueError），
        # 由 load_dict 的原子性保护捕获为「载入失败」，避免脏坐标进入 Qt 路径
        # 触发段错误崩溃。正常有限坐标逐值原样保留，零回归。
        d = validate_stroke_dict(d)
        pts = [QPointF(x, y) for x, y in d["points"]]
        hw = d.get("half_widths")
        return cls(
            d["color"],
            d["width"],
            pts,
            d["eraser"],
            half_widths=hw,
            highlighter=d["highlighter"],
            shape=d["shape"],
        )


# ---------------------------------------------------------------------------
# 白板场景：管理笔迹、撤销/重做、序列化
# ---------------------------------------------------------------------------

class WhiteboardScene(QGraphicsScene):
    """以 QGraphicsScene 承载笔迹，每条 Stroke 对应一个 QGraphicsPathItem。"""

    # 笔迹集合发生变化（增/删/清空/载入）时发出，供界面联动刷新按钮可用态
    strokesChanged = Signal()
    # 背景色变化时发出（新 hex），供工具栏勾选态与状态栏同步（含载入/草稿恢复）
    backgroundChanged = Signal(str)

    def __init__(self, background=None):
        super(WhiteboardScene, self).__init__()
        self._bg = QColor(background) if background is not None else QColor(DEFAULT_BACKGROUND)
        if not self._bg.isValid():
            self._bg = QColor(DEFAULT_BACKGROUND)
        # 构造时显式指定背景的调用方（测试/嵌入场景）优先于文件内的 background，
        # 保持 WhiteboardScene.from_dict(data, background=...) 既有语义不变。
        self._background_explicit = background is not None
        self.setBackgroundBrush(QBrush(self._bg))
        self._strokes = []                 # 已提交笔迹（绘制顺序）
        self._items = {}                   # Stroke -> QGraphicsPathItem
        self._stroke_of = {}               # QGraphicsPathItem -> Stroke（反向索引）
        self._redo = []                    # 撤销栈
        self._z_counter = 0                # 单调递增 z 计数器（决定层叠顺序）

        # 清空/载入覆盖前的笔迹快照，用于「撤销清空 / 撤销载入」整批恢复，
        # 杜绝 Ctrl+L 误清或误载后板书无法恢复的数据丢失风险（与既有逐条撤销互补）。
        self._cleared = []                 # 被清空/覆盖的笔迹（绘制顺序）
        self._cleared_z = 0                # 清空/覆盖前的 z 计数器，恢复后继续递增

        # 书写辅助网格（默认关闭，对既有书写/橡皮擦/序列化/导出零侵入）
        self._grid_enabled = False
        self._grid_size = 40.0             # 网格间距（场景坐标，px）
        self._grid_color = QColor("#E6E6E6")  # 极淡灰，投影下不喧宾夺主

    # -- 背景主题 --
    def background_color(self):
        """返回当前背景色（小写 6 位 hex，如 '#ffffff'）。"""
        return self._bg.name()

    def set_background(self, color):
        """切换背景主题，并同步重着色已提交的橡皮擦笔迹。

        橡皮擦以背景色覆盖方式擦除（见 _attach / SVG / PNG 导出），背景改变后
        旧橡皮笔迹若仍用旧背景色，会在新背景上留下明显色块。这里按每条橡皮笔迹
        原有的渲染方式（变宽填充 or 固定宽度画笔）仅替换颜色，不改路径、层叠
        顺序、撤销栈与序列化结构。返回是否发生了实际改变；非法色/同色返回 False，
        保证幂等。
        """
        try:
            c = QColor(color)
        except (TypeError, ValueError):
            return False
        if not c.isValid() or c.name() == self._bg.name():
            return False
        self._bg = c
        self.setBackgroundBrush(QBrush(c))
        for stroke, item in self._items.items():
            if not stroke.eraser:
                continue
            if stroke.uses_variable_width():
                item.setBrush(QBrush(c))
                item.setPen(Qt.NoPen)
            else:
                item.setPen(QPen(c, stroke.width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        # 网格画在背景层，随明暗调整对比度；默认白板保持原色，零回归
        self._grid_color = (
            QColor("#E6E6E6") if c.name() == DEFAULT_BACKGROUND
            else _grid_color_for(c)
        )
        self.update()
        self.backgroundChanged.emit(self._bg.name())
        return True

    # -- 公开访问器（便于测试与外部读取）--
    def count(self):
        return len(self._strokes)

    def next_z(self):
        """返回「下一条笔迹 / 落笔实时预览」应使用的 z 值（高于所有已提交笔迹）。

        已提交笔迹的 z 由 _z_counter 单调递增分配；逐条撤销不回退计数器，
        撤销「清空 / 载入覆盖」时把计数器还原到快照时的 z（同样是当时最高 z + 1），
        因此 _z_counter 恒为「当前最高 z + 1」。预览据此置顶，保证在已有板书上
        叠加书写 / 擦除时，正在画的笔始终可见、不被后画的墨迹遮住。

        纯读取、无副作用，兼容 Python 3.7 / PySide6 6.2.4。
        """
        return float(self._z_counter)

    def content_bounding_rect(self):
        """返回「可见板书」的场景包围盒：聚合所有非橡皮笔迹图元的边界。

        橡皮擦以背景色覆盖方式擦除，本身不产生任何可见墨迹；把它计入内容边界
        会让「适应内容 / 导出图片」把教师随手在空白处擦出的区域也框进来，
        导致板书被挤到画面角落、导出图片凭空多出大片留白。这里只统计真实板书。

        实现细节：
        - 复用每条笔迹已挂载图元的 sceneBoundingRect()，与 itemsBoundingRect()
          使用同一套 Qt 边界计算，故不含橡皮擦时结果与旧实现完全一致（零侵入）；
        - 图元若无有效父项/变换，sceneBoundingRect() == 场景坐标边界，安全；
        - 无可见笔迹时返回空 QRectF（isNull()/isEmpty() 为真），供调用方回退默认画布。
        """
        rect = QRectF()
        for stroke, item in self._items.items():
            if stroke.eraser:
                continue
            rect = rect.united(item.sceneBoundingRect())
        return rect

    def can_undo(self):
        # 有笔迹可逐条撤销，或刚被清空/载入覆盖的板面可整批恢复（Ctrl+Z 防误清）
        return len(self._strokes) > 0 or len(self._cleared) > 0

    def can_redo(self):
        return len(self._redo) > 0

    # -- 内部：把一条 Stroke 渲染并挂到场景 --
    def _attach(self, stroke):
        item = QGraphicsPathItem()
        item.setPath(stroke.to_path(smooth=True))
        if stroke.uses_variable_width():
            # 变宽笔迹：用「填充轮廓」渲染（画刷着色、无描边），
            # 橡皮擦模式则用背景色填充以"擦除"其下方笔迹。
            color = self._bg if stroke.eraser else stroke.color
            item.setBrush(QBrush(color))
            item.setPen(Qt.NoPen)
        else:
            pen_color = self._bg if stroke.eraser else stroke.color
            pen = QPen(pen_color, stroke.width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            item.setPen(pen)
        # 荧光笔：半透明叠加渲染（HL_ALPHA），强调关键内容而不遮挡其下文字。
        # 与橡皮擦互斥（橡皮以背景色覆盖，必须不透明），故仅在「非橡皮」时生效。
        if stroke.highlighter and not stroke.eraser:
            item.setOpacity(HL_ALPHA)
        # 按「绘制顺序」分配单调递增 z：橡皮擦与普通笔迹一视同仁。
        # 这样橡皮只遮住它“之前”绘制的笔迹，而不会压住“之后”新画的笔迹，
        # 修复旧实现固定 eraser z=2 导致后画笔迹被橡皮区域遮挡的缺陷。
        if getattr(stroke, "_z", None) is None:
            stroke._z = self._z_counter
            self._z_counter += 1
        item.setZValue(stroke._z)
        self.addItem(item)
        self._strokes.append(stroke)
        self._items[stroke] = item
        self._stroke_of[item] = stroke
        return stroke

    def _detach(self, stroke):
        """把一条 Stroke 的图元从场景摘下，并清理双向索引。"""
        item = self._items.pop(stroke, None)
        if item is not None:
            self._stroke_of.pop(item, None)
            self.removeItem(item)

    def add_stroke(self, stroke):
        """提交一条新笔迹；任何新操作都会清空重做栈。"""
        self._attach(stroke)
        self._redo = []
        self.strokesChanged.emit()
        return stroke

    def undo(self):
        if self._strokes:
            # 逐条撤销：取最近一笔，摘下并放入重做栈
            s = self._strokes.pop()
            self._detach(s)
            self._redo.append(s)
            self.strokesChanged.emit()
            return True
        if self._cleared:
            # 撤销「清空 / 载入覆盖」：整批恢复被清掉的笔迹（保留各自 z），
            # 先清掉场景里现有的图元（含载入/新画内容），再以原 z 挂回。
            self.clear()
            restored = self._cleared
            z = self._cleared_z
            self._cleared = []
            self._strokes = []
            self._items = {}
            self._stroke_of = {}
            self._z_counter = z
            for s in restored:
                self._attach(s)   # 已提交笔迹必有 _z，不会重新分配
            self.strokesChanged.emit()
            return True
        return False

    def remove_stroke(self, stroke):
        """删除指定笔迹（整条移除），可用于右键精确擦除。

        被删笔迹进入重做栈，因此可用 Ctrl+Shift+Z / Ctrl+Y 恢复，
        契合「书写纠错」场景。新绘制会像往常一样清空重做栈。
        """
        if stroke not in self._strokes:
            return False
        self._strokes.remove(stroke)
        self._detach(stroke)
        self._redo.append(stroke)
        self.strokesChanged.emit()
        return True

    def redo(self):
        if not self._redo:
            return False
        s = self._redo.pop()
        self._attach(s)
        self.strokesChanged.emit()
        return True

    def clear_all(self):
        if not self._strokes:
            return
        # 快照当前笔迹，使「清空」可被 Ctrl+Z 整批撤销（防误清数据丢失）。
        # 载入覆盖（load_dict）也会走到这里，因此误载同样可一键还原。
        self._cleared = self._strokes[:]
        self._cleared_z = self._z_counter
        self.clear()
        self._strokes = []
        self._items = {}
        self._stroke_of = {}
        self._redo = []
        self._z_counter = 0
        self.strokesChanged.emit()

    # -- 书写辅助网格 --
    def set_grid_enabled(self, on):
        """开关淡淡的书写辅助网格：帮助对齐与保持书写水平。

        网格画在场景背景层，因此视图与 PNG 导出均「所见即所得」地包含它；
        但默认关闭，对既有书写、橡皮擦、序列化与导出逻辑零侵入。
        """
        self._grid_enabled = bool(on)
        self.update()  # 触发背景重绘（含网格），无网格时仅是一次空重绘

    def is_grid_enabled(self):
        return self._grid_enabled

    def set_grid_size(self, size):
        """设置网格间距（场景坐标，单位 px）；过小的间距会被夹到 4px 以避免过密。"""
        self._grid_size = max(4.0, float(size))
        if self._grid_enabled:
            self.update()

    def grid_size(self):
        return self._grid_size

    def drawBackground(self, painter, rect):
        # 先绘制纯色背景（保留默认行为，保证橡皮/导出底色一致），再叠加可选网格
        super(WhiteboardScene, self).drawBackground(painter, rect)
        if not self._grid_enabled:
            return
        step = self._grid_size
        if step <= 0:
            return
        pen = QPen(self._grid_color)
        # 网格线宽以「屏幕像素」计（cosmetic），任意缩放下保持纤细一致
        pen.setCosmetic(True)
        painter.save()
        painter.setPen(pen)
        x = math.floor(rect.left() / step) * step
        while x <= rect.right():
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            x += step
        y = math.floor(rect.top() / step) * step
        while y <= rect.bottom():
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            y += step
        painter.restore()

    # -- 序列化 --
    def to_dict(self):
        d = {"version": 1, "strokes": [s.to_dict() for s in self._strokes]}
        # 默认白色主题不写入 background，保持老文件结构逐字节一致；
        # 非默认主题随文件持久化，载入后橡皮擦与导出底色能正确还原。
        if self._bg.name() != DEFAULT_BACKGROUND:
            d["background"] = self._bg.name()
        return d

    def to_json(self):
        return json.dumps(self.to_dict(), ensure_ascii=False)

    def load_dict(self, data):
        """用 dict 覆盖当前内容（用于载入文件）。

        原子性保证：先完整解析并校验所有笔迹，只有全部成功后才替换场景内容。
        任何一条笔迹格式非法都会整体失败并抛出 ValueError，且**不会清空**当前白板——
        避免「载入损坏文件导致正在编辑的内容被抹掉且无法恢复」的数据丢失风险。
        仅当全部解析通过，才执行 clear + attach，与旧行为一致。
        """
        if not isinstance(data, dict):
            raise ValueError("白板文件格式无效：根节点应为 JSON 对象")
        # 与笔迹一样，背景色也在「替换场景之前」解析校验，保持载入原子性：
        # 非法背景色整体失败且不触碰当前白板。显式背景的场景忽略文件字段。
        bg = None
        if not self._background_explicit and data.get("background") is not None:
            try:
                bg = QColor(data.get("background"))
            except (TypeError, ValueError):
                raise ValueError("白板文件格式无效：背景色非法")
            if not bg.isValid():
                raise ValueError("白板文件格式无效：背景色非法")
        raw = data.get("strokes", []) or []
        parsed = []
        for idx, sd in enumerate(raw):
            if not isinstance(sd, dict):
                raise ValueError(
                    "白板文件格式无效：第 %d 条笔迹不是 JSON 对象" % (idx + 1)
                )
            try:
                parsed.append(Stroke.from_dict(sd))
            except (ValueError, TypeError, KeyError, AttributeError) as exc:
                raise ValueError(
                    "白板文件格式无效：第 %d 条笔迹解析失败（%s）" % (idx + 1, exc)
                )
        # 全部解析成功后再替换场景内容，确保「半途失败不丢当前白板」
        self.clear_all()
        # 应用文件背景：此时场景已清空，无需逐条重着色橡皮笔迹；
        # 兼容旧文件（无 background 字段）时保持原背景不变。
        if bg is not None:
            self.set_background(bg)
        for s in parsed:
            self._attach(s)
        # 载入是「显式替换」操作（损坏文件已被原子性保护拦截），不把它变成
        # 两步撤销（先删载入内容、再还原旧板面），故清空「可撤销清空」快照，
        # 让载入成为干净的基线；撤销仍按逐条作用于载入的笔迹。
        self._cleared = []
        self._cleared_z = 0
        # clear_all 已置空并发射过一次，这里在所有笔迹挂上后再发一次，
        # 保证界面在「载入」操作后拿到最终正确状态。
        self.strokesChanged.emit()
        return self

    @classmethod
    def from_dict(cls, data, background=None):
        scene = cls(background)
        scene.load_dict(data)
        return scene
