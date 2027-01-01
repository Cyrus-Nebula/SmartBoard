"""智学白板 SmartBoard —— 白板视图（鼠标交互 + 实时预览 + 图片导出）。

兼容目标：Python 3.7 / PySide6 6.2.4。
"""

import math

from PySide6.QtCore import Qt, QPoint, QPointF, QRectF, QBuffer, QIODevice, Signal
from PySide6.QtGui import QBrush, QColor, QPen, QPainter, QPixmap, QTransform
from PySide6.QtWidgets import QGraphicsView, QGraphicsPathItem

from .whiteboard import (
    Stroke,
    WhiteboardScene,
    simplify_points,
    simplify_with_meta,
    remove_spikes_with_meta,
    compute_half_widths,
    build_variable_width_path,
    constrain_square_endpoint,
    SHAPE_RECT,
    SHAPE_ELLIPSE,
    SUPPORTED_SHAPES,
    SIMPLIFY_EPSILON,
    clamp_export_size,
)
from .pen_cursor import PenCursorOverlay, ERASER_RING_COLOR
from .laser import LaserPointerOverlay


# 按住 Shift 落笔并拖动时的直线约束：除把笔迹拉直为「起点→终点」两点外，
# 还将端点方向吸附到 SHIFT_SNAP_DEG 的整数倍（水平 / 垂直 / 正斜线），
# 便于教师画坐标轴、几何图形与规整分割线。设为 0 可关闭吸附、仅保留拉直。
# 该约束只在「落笔瞬间持有 Shift」时生效，默认书写行为完全不变。
SHIFT_SNAP_DEG = 45.0

# 画布缩放的软边界（滚轮 / Ctrl+± 的缩放入口）。
# 无约束的连续缩放有两类真实课堂风险：
#   1) 放大过头——视图变换矩阵数值膨胀、坐标精度丢失，渲染异常甚至卡死；
#   2) 缩小过头——板书缩成一个看不见的点，教师找不到内容、无法恢复。
# 教学场景 10% ~ 800% 已覆盖「总览整块板书」到「看清单个笔画细节」的全部需求。
# 只在「目标缩放」越过边界时才收紧本次倍率；常规缩放逐位保持旧行为（零侵入）。
MIN_ZOOM_SCALE = 0.1
MAX_ZOOM_SCALE = 8.0

# 滚轮缩放底数与单次角度增量上限（纯增量防护，常规滚轮逐位零回归）。
# 课堂一体机/触控板偶尔会给出异常巨大的 angleDelta；旧实现直接计算
# 1.0015 ** (-delta)，极端增量会 OverflowError（正无穷）或下溢为 0
# （缩放完全无响应）。把单次增量夹到 ±600（≈ 2.46× / 0.41×，
# 仍受 [10%, 800%] 总边界约束）即可杜绝溢出，而常规滚轮步长
# （±120 及其数倍）完全不受影响。
WHEEL_ZOOM_BASE = 1.0015
MAX_WHEEL_DELTA = 600.0


def wheel_zoom_factor(delta, base=WHEEL_ZOOM_BASE, max_delta=MAX_WHEEL_DELTA):
    """把滚轮角度增量换算为安全、有限的缩放倍率（纯函数，兼容 Python 3.7）。

    - |delta| <= max_delta：严格返回 base ** (-delta)，与旧行为逐位一致（零回归）；
    - |delta| > max_delta：夹到 [-max_delta, max_delta] 后换算，避免浮点幂运算
      溢出 OverflowError 或下溢为 0，使极端滚轮仍能向边界顺畅缩放；
    - 非法入参（None / 非数值 / NaN / inf / base<=0 / max_delta<=0）安全回退 1.0，
      绝不抛异常；结果恒为有限正数。

    仅用标准库 math，无 Qt / GUI 依赖，可独立单元验证。
    """
    try:
        d = float(delta)
        b = float(base)
        m = float(max_delta)
    except (TypeError, ValueError, OverflowError):
        return 1.0
    if (math.isnan(d) or math.isinf(d)
            or math.isnan(b) or math.isinf(b) or b <= 0.0
            or math.isnan(m) or math.isinf(m) or m <= 0.0):
        return 1.0
    d = max(-m, min(m, d))
    try:
        factor = b ** (-d)
    except OverflowError:
        return 1.0
    if not math.isfinite(factor) or factor <= 0.0:
        return 1.0
    return factor


def clamp_zoom_factor(current_scale, factor,
                      min_scale=MIN_ZOOM_SCALE, max_scale=MAX_ZOOM_SCALE):
    """把一次缩放的倍率限制在合理缩放区间内（纯函数，兼容 Python 3.7）。

    给定当前视图缩放 current_scale 与期望倍率 factor，返回「等效倍率」，
    使得 ``current_scale * 返回倍率`` 落在 [min_scale, max_scale] 区间内。
    - 目标未越界：原样返回 factor，逐位零侵入（常规缩放手感完全不变）；
    - 目标越界：换算成把目标夹到边界的等效倍率，可继续朝区内缩放以恢复；
    - 非法入参（None / 非数值 / NaN / inf / factor<=0 / 非法边界）安全兜底，
      绝不抛异常；边界非法时回退到模块默认常量。

    仅用标准库 math + 基础运算，无 Qt / GUI 依赖，可独立单元验证。
    """
    # 缩放值本身非法时无法做有意义的限制，原样返回 factor（保持旧行为）。
    try:
        cur = float(current_scale)
        f = float(factor)
    except (TypeError, ValueError):
        return factor
    if f <= 0.0 or math.isnan(f) or math.isinf(f):
        return factor
    if cur <= 0.0 or math.isnan(cur) or math.isinf(cur):
        cur = 1.0
    # 边界非法时回退到模块默认常量，而不是放弃限制（更健壮）。
    try:
        lo = float(min_scale)
        hi = float(max_scale)
    except (TypeError, ValueError):
        lo, hi = MIN_ZOOM_SCALE, MAX_ZOOM_SCALE
    if (lo <= 0.0 or hi <= lo or math.isnan(lo) or math.isnan(hi)
            or math.isinf(lo) or math.isinf(hi)):
        lo, hi = MIN_ZOOM_SCALE, MAX_ZOOM_SCALE
    target = cur * f
    clamped = max(lo, min(hi, target))
    if clamped == target:
        return f  # 未越界：原样返回，零侵入
    # 越界：换算等效倍率，使 cur * effective == clamped（浮点误差再夹一次）
    effective = clamped / cur
    return max(lo / cur, min(hi / cur, effective))


def clamp_view_scale(scale, min_scale=MIN_ZOOM_SCALE, max_scale=MAX_ZOOM_SCALE):
    """把「目标绝对视图缩放」夹到 [min_scale, max_scale] 软边界内（纯函数，兼容 3.7）。

    与 clamp_zoom_factor（限制「一次缩放倍率」）互补：本函数限制「缩放后的绝对比例」，
    供 fit_to_content 这种一次性确定目标缩放的入口使用，使所有缩放入口统一受
    [10%, 800%] 约束，防止变换矩阵数值膨胀 / 板书缩成看不见的点。

    - 目标落在区间内：原样返回（逐位零回归）；
    - 越界：夹到相应边界；
    - 非法入参（None / 非数值 / NaN / inf / <=0）安全回退为 1.0；
    - 非法边界回退到模块默认常量，绝不抛异常。

    仅用标准库 math + 基础运算，无 Qt / GUI 依赖，可独立单元验证。
    """
    try:
        s = float(scale)
    except (TypeError, ValueError):
        return 1.0
    if s <= 0.0 or math.isnan(s) or math.isinf(s):
        return 1.0
    try:
        lo = float(min_scale)
        hi = float(max_scale)
    except (TypeError, ValueError):
        lo, hi = MIN_ZOOM_SCALE, MAX_ZOOM_SCALE
    if (lo <= 0.0 or hi <= lo or math.isnan(lo) or math.isnan(hi)
            or math.isinf(lo) or math.isinf(hi)):
        lo, hi = MIN_ZOOM_SCALE, MAX_ZOOM_SCALE
    return max(lo, min(hi, s))


class WhiteboardView(QGraphicsView):
    """把鼠标轨迹实时采集为 Stroke，并在抬起时提交到场景。"""

    # 视图变换（缩放 / 复位 / 适应内容）完成后发出，供主窗口刷新状态栏缩放百分比。
    # QGraphicsView 在 PySide6 6.2.4 / 6.12 中并无 transformChanged 信号：旧实现
    # 在主窗口用 try/except 连接它，AttributeError 被静默吞掉，导致状态栏百分比
    # 不再随滚轮 / Ctrl+± / 适应内容 / 复位实时更新，只在笔迹变化时被动刷新。
    # 本视图自有信号使刷新链路显式、可靠，兼容 Python 3.7 / PySide6 6.2.4。
    viewTransformChanged = Signal()

    def __init__(self, scene=None, parent=None):
        # 注意：QGraphicsView 不会取得 scene 的所有权，必须保留 Python 引用，
        # 否则构造参数离开作用域后 scene 的 C++ 对象会被回收，scene() 返回 None。
        if scene is None:
            scene = WhiteboardScene()
        self._scene = scene
        super(WhiteboardView, self).__init__(self._scene, parent)
        self.setRenderHint(QPainter.Antialiasing)
        self.setRenderHint(QPainter.SmoothPixmapTransform)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # 右键用于「精确擦除」，关闭默认右键菜单避免误弹
        self.setContextMenuPolicy(Qt.NoContextMenu)
        # 给一个足够大的画布，避免默认场景矩形过小
        self.setSceneRect(-2000, -2000, 4000, 4000)
        self.setBackgroundBrush(self.scene().backgroundBrush())

        self.pen_color = QColor("#1A1A1A")
        self.pen_width = 4
        self.eraser = False
        # 荧光笔（高亮笔）：默认关闭；开启后以半透明叠加方式渲染，强调关键内容。
        # 与橡皮擦互斥（同一时刻只能处于 画笔 / 橡皮擦 / 荧光笔 之一），对既有书写
        # 与序列化零侵入——关闭时行为与原先完全一致。
        self.highlighter = False

        # 提交笔迹时的抽稀容差（像素）；设为 0 可关闭抽稀。
        # 默认沿用手写采样 1px 量级，保证视觉一致的前提下减少存储与渲染开销。
        self.simplify_epsilon = SIMPLIFY_EPSILON

        # 自然笔（速度感知变宽）：默认关闭，工具栏「自然笔」开关启用。
        # 关闭时行为与原先完全一致（固定宽度 QPen），对既有书写/橡皮擦零侵入。
        self.variable_width = False

        self._drawing = False
        self._current = None     # 正在绘制的 Stroke
        self._preview = None     # 实时预览的 QGraphicsPathItem
        self._mouse_inside = False  # 鼠标是否位于白板视口内（控制光标环显隐）
        # Shift 直线约束：落笔瞬间若按住 Shift，则整笔被约束为一条规整直线。
        # 仅记录按下时刻的修饰键状态（中途松开/按下不改变当前笔），行为可预期。
        self._shift_line = False
        self._shift_start = None  # 直线起点（场景坐标），仅 Shift 笔使用

        # 几何形状工具（矩形 / 椭圆）：默认关闭（shape_mode=None），此时书写与
        # 既有逻辑完全一致。开启后，落笔只用「起点 + 当前点」两点，实时预览形状，
        # 抬起时提交一条带 shape 字段的 Stroke。与 Shift 直线一样只认落笔瞬间状态。
        self.shape_mode = None       # None / "rect" / "ellipse"
        self._shape_start = None     # 形状起点（场景坐标），仅形状笔使用
        self._shape_line = False     # 当前笔是否为几何形状笔（落笔瞬间锁定）
        # 形状笔的 Shift 等比例约束（正方形 / 正圆）：仅记录落笔瞬间是否按住 Shift，
        # 中途松开/按下不改变当前笔，与既有 Shift 直线约束口径一致、行为可预期。
        self._shape_square = False

        # 画布漫游：滚轮以光标为锚缩放、中键拖拽平移（教学时放大细节 / 漫游大图）。
        # 这些只作用于「视图变换」，不改动场景数据、笔迹、预览环与导出，因此
        # 对既有书写、橡皮擦、序列化与 PNG 导出管线完全零侵入。
        self._panning = False
        self._pan_last = QPoint()

        # 画笔尺寸预览环：跟随鼠标、与当前画笔在「屏幕」上等宽，帮助预判落点与笔宽。
        # 挂在 viewport 上（非场景图元），因此对导出图片零侵入。
        # 环直径需随视图缩放同步（见 _sync_cursor），否则放大/缩小时无法真实反映落笔粗细。
        self.pen_cursor = PenCursorOverlay(self.viewport())
        self._sync_cursor()

        # 激光笔（演示指示点）：默认关闭，纯视图叠加，不产生笔迹、不进场景/导出。
        # 挂 viewport 而非场景，天然排除在 PNG 导出与序列化之外。
        self._laser = LaserPointerOverlay(self.viewport())

    # -- 画布缩放与平移（仅作用于视图变换，不触碰场景数据）--
    def zoomBy(self, factor, anchor_view=None):
        """以 anchor_view（视口坐标，默认视图中心）为锚点缩放 factor 倍。

        缩放后锚点对应的场景坐标保持在原视口位置，因此滚轮缩放会“聚焦”在光标处。
        实现上先以视图中心为锚 scale（保持中心场景点不动），再通过滚动条补偿把
        锚点的场景坐标拉回原位置；所有视图变换都不影响场景中的笔迹、预览环与导出。
        """
        # 数值健康守卫：非法/非有限倍率绝不能进入 QTransform，否则缩放矩阵被
        # 污染为 NaN，光标环直径、状态栏「缩放 N%」与后续所有视图操作连环失效。
        try:
            f = float(factor)
        except (TypeError, ValueError, OverflowError):
            return
        if not math.isfinite(f) or f <= 0.0:
            return
        factor = f
        cur_scale = self.transform().m11()
        if not math.isfinite(cur_scale) or cur_scale <= 0.0:
            # 视图矩阵已被外部污染：先自愈复位到 1:1，保证后续缩放可用
            self.setTransform(QTransform())
            self.centerOn(0.0, 0.0)
            cur_scale = 1.0
        # 缩放软边界：仅在目标越过 [10%, 800%] 时收紧本次倍率，防止放大到变换
        # 矩阵失稳 / 缩小到板书变成看不见的点。常规缩放 effective == factor，
        # 下面所有计算仍使用原倍率，逐位零侵入（锚点聚焦、光标手感完全不变）。
        effective = clamp_zoom_factor(cur_scale, factor)
        if not math.isfinite(effective) or effective <= 0.0:
            return
        factor = effective
        vp = self.viewport().rect()
        if anchor_view is None:
            anchor_view = vp.center()
        # 1) 记录锚点（视口坐标）当前对应的场景坐标
        scene_at_anchor = self.mapToScene(anchor_view)
        # 2) 以视图中心为锚缩放（默认 AnchorViewCenter 保持中心场景点不动）
        self.scale(factor, factor)
        # 3) 滚动条补偿：以中心为锚缩放会把锚点相对中心的像素偏移 d 放大 factor 倍，
        #    故把内容反向平移 d*(1-factor) 像素，使“光标处内容”保持不动（聚焦光标）。
        center = vp.center()
        dx = (anchor_view.x() - center.x()) * (1.0 - factor)
        dy = (anchor_view.y() - center.y()) * (1.0 - factor)
        self.horizontalScrollBar().setValue(
            self.horizontalScrollBar().value() - int(round(dx)))
        self.verticalScrollBar().setValue(
            self.verticalScrollBar().value() - int(round(dy)))
        # 缩放改变了屏幕像素↔场景的映射，预览环直径需同步（否则不再匹配实际笔宽）
        self._sync_cursor()
        self.viewTransformChanged.emit()

    def pan(self, dx_view, dy_view):
        """按屏幕像素位移平移画布（中键拖拽调用）。dx/dy 为视口像素增量。"""
        self.horizontalScrollBar().setValue(
            self.horizontalScrollBar().value() - int(round(dx_view)))
        self.verticalScrollBar().setValue(
            self.verticalScrollBar().value() - int(round(dy_view)))

    def reset_view(self):
        """复位视图：缩放归 1 并将原点居中（缩放/平移后一键还原）。"""
        self.setTransform(QTransform())
        self.centerOn(0.0, 0.0)
        # 缩放归 1：预览环直径回到「线宽 == 屏幕像素」的原始状态
        self._sync_cursor()
        self.viewTransformChanged.emit()

    def fit_to_content(self, padding=40.0):
        """缩放并平移视图，使所有笔迹内容刚好铺满视口（教学时一键总览整块板书）。

        仅作用于「视图变换」，不改动场景数据、笔迹、预览环与导出，因此对既有
        书写、橡皮擦、序列化与 PNG 导出管线完全零侵入。无可见板书（空板，或整板
        只剩橡皮擦）或视口尺寸无效时退化为 reset_view（原点居中、缩放归 1），
        保持行为可预期。
        """
        if (self.scene().content_bounding_rect().isEmpty()
                or self.viewport().rect().isEmpty()):
            self.reset_view()
            return
        rect = self.content_rect(padding)
        if rect.isNull() or rect.isEmpty():
            self.reset_view()
            return
        # KeepAspectRatio 保证总览时不拉伸变形；fitInView 会改写变换矩阵，
        # 触发 transformChanged 信号（主窗口据此刷新状态栏缩放百分比），并同步预览环。
        self.fitInView(rect, Qt.KeepAspectRatio)
        # 缩放软边界闭环：fitInView 按内容大小一次性确定目标缩放，会绕过滚轮 /
        # Ctrl+± 的 clamp_zoom_factor——板书很小时可被放大到几十倍（变换矩阵数值
        # 膨胀、细节失真），板书极大时可被缩到 10% 以下（板书缩成看不见的点）。
        # 常规范围（[10%, 800%]）内完全沿用 fitInView 结果，逐位零回归；仅越界时
        # 把绝对缩放夹到边界并以内容中心对齐，使所有缩放入口口径一致。
        scale = self.transform().m11()
        clamped = clamp_view_scale(scale)
        if clamped != scale:
            transform = QTransform()
            transform.scale(clamped, clamped)
            self.setTransform(transform)
            self.centerOn(rect.center())
        self._sync_cursor()
        self.viewTransformChanged.emit()

    def wheelEvent(self, event):
        """滚轮缩放：以光标为锚点平滑缩放（教学时放大细节、缩小总览）。"""
        delta = event.angleDelta().y()
        if delta == 0:
            super(WhiteboardView, self).wheelEvent(event)
            return
        # 平滑缩放：每 1/8 度对应一个接近 1 的底数，惯用滚轮步长（120）≈ 放大 20%；
        # wheel_zoom_factor 对常规增量逐位零回归、对异常大增量收敛防溢出
        factor = wheel_zoom_factor(delta)
        # QWheelEvent.pos() 在 Qt 6 新版（如 PySide6 6.12）已移除，滚轮缩放会
        # 抛 AttributeError 完全失效；position() 自 Qt 5.14 / PySide6 6.2.4
        # 即已提供，与旧 pos() 同为视口局部坐标，双版本兼容。保留 pos() 兜底。
        # mapToScene 只接受 QPoint，故用 toPoint() 取整（与旧 pos() 逐位一致）
        anchor = (event.position().toPoint() if hasattr(event, "position")
                  else event.pos())
        self.zoomBy(factor, anchor)
        event.accept()

    # -- 工具属性 --
    def set_pen_color(self, color, keep_tool=False):
        self.pen_color = QColor(color)
        # 选色即退出橡皮擦（橡皮以背景色覆盖，与画笔颜色无关）；荧光笔保留——
        # 因为荧光笔本身依赖颜色，选色只改高亮色、不退出荧光笔模式。
        # keep_tool=True 供「背景改变自动保证笔色可见」这类非用户主动选色使用：
        # 只同步笔色与光标环，不擅自退出橡皮擦/其它工具，避免课堂状态被意外切换。
        if not keep_tool:
            self.eraser = False
        self._sync_cursor()

    def set_pen_width(self, width):
        self.pen_width = max(1, int(width))
        self._sync_cursor()

    def set_eraser(self, on):
        on = bool(on)
        self.eraser = on
        # 橡皮擦与荧光笔互斥：开启橡皮擦时强制退出荧光笔模式。
        # 与激光笔双向互斥：开启橡皮擦（意味着用户要真正擦除）时退出激光笔，
        # 避免出现「工具栏勾选橡皮擦、状态栏却显示激光笔、左键仍被激光拦截擦不掉」
        # 的状态歧义——对称于开启激光笔时主动退出其他工具的逻辑。
        if on:
            self.highlighter = False
            self.shape_mode = None  # 橡皮擦与几何形状互斥（双向一致）
            if self.is_laser_mode():
                self.set_laser_mode(False)
        # 同步预览环：切换样式（橡皮红虚线 / 画笔实心）、直径与显隐
        self._sync_cursor()
        self._update_cursor_visibility()

    def set_highlighter(self, on):
        """开关「荧光笔」高亮：开启后以半透明叠加渲染，强调关键内容。

        与橡皮擦互斥：开启荧光笔时强制退出橡皮擦模式。
        与激光笔双向互斥：开启荧光笔时退出激光笔，保持工具状态自洽。
        """
        on = bool(on)
        self.highlighter = on
        if on:
            self.eraser = False
            self.shape_mode = None  # 荧光笔与几何形状互斥（双向一致）
            if self.is_laser_mode():
                self.set_laser_mode(False)
        # 关键修复：从橡皮擦切到荧光笔时 eraser 被内部置 False，但光标环可能仍是
        # 橡皮的红色虚线样式（set_eraser 里设置的）。必须重新同步一次，否则关闭
        # 荧光笔回到画笔后，光标环仍显示红色虚线/橡皮直径，误导落点与笔宽预判。
        # 关闭荧光笔时也同步，使画笔实心环样式在回到画笔时即时恢复。
        self._sync_cursor()
        self._update_cursor_visibility()

    def set_variable_width(self, on):
        """开关「自然笔」速度感知变宽：开启后笔迹随书写速度变化粗细。"""
        self.variable_width = bool(on)
        if self.variable_width:
            self.shape_mode = None  # 变宽笔与几何形状互斥（形状用固定宽度描边）

    # -- 几何形状工具（矩形 / 椭圆）--
    def set_shape_mode(self, mode):
        """设置几何形状绘制模式：None（自由书写）/ "rect" / "ellipse"。

        - 与「画笔 / 橡皮擦 / 荧光笔」互斥：开启形状时退出这些自由笔工具，
          使形状始终以当前画笔颜色/线宽描边，语义清晰、所见即所得；
        - 与「激光笔」互斥：开启形状时退出激光笔，避免左键被激光拦截画不出形状；
        - 与「自然笔（变宽）」互斥：形状用固定宽度描边，关闭速度变宽；
        - 非法 mode 一律归一为 None（安全兜底）。默认 None，既有行为零变化。
        """
        self.shape_mode = mode if mode in SUPPORTED_SHAPES else None
        if self.shape_mode is not None:
            self.eraser = False
            self.highlighter = False
            self.variable_width = False
            if self.is_laser_mode():
                self.set_laser_mode(False)
        self._sync_cursor()
        self._update_cursor_visibility()

    def is_shape_mode(self):
        """当前是否处于几何形状绘制模式（供工具栏/状态栏同步）。"""
        return self.shape_mode is not None

    # -- 激光笔（演示指示点）--
    def set_laser_mode(self, on):
        """开关激光笔：开启后光点跟随鼠标指示重点，左键不再书写、不留笔迹。

        纯视图叠加——不产生 Stroke、不进场景、不参与序列化/撤销/导出，
        因此对既有书写、橡皮擦、保存载入与图片导出管线零侵入。默认关闭。
        """
        on = bool(on)
        if on:
            self.shape_mode = None  # 激光笔与几何形状互斥（双向一致）
        self._laser.set_active(on)
        self._update_cursor_visibility()

    def is_laser_mode(self):
        return self._laser.is_active()

    # -- 书写辅助网格（委托给场景，保持视图/导出一致）--
    def set_grid_enabled(self, on):
        self.scene().set_grid_enabled(on)

    def is_grid_enabled(self):
        return self.scene().is_grid_enabled()

    def _update_cursor_visibility(self):
        """按当前工具与鼠标位置决定预览环 / 激光点的显隐。

        - 激光笔模式：隐藏画笔环，仅显示跟随鼠标的激光指示点（需鼠标在视口内）；
        - 画笔模式：实心环，预判落点与笔宽；
        - 橡皮擦模式：红色虚线环，直观提示「擦除范围」（橡皮本身以背景覆盖方式工作，
          实时书写时无任何视觉反馈，环弥补这一盲区）；
        - 荧光笔隐藏——其半透明叠加渲染与实心环的视觉预期不一致，隐藏避免误导。
        """
        if self.is_laser_mode():
            self.pen_cursor.hide()
            if self._mouse_inside:
                self._laser.show()
            else:
                self._laser.hide()
            return
        # 非激光笔模式：激光点必定隐藏（hide 幂等；不用 isVisible 判断——
        # 父 viewport 未显示时子控件的 isVisible() 恒为 False，会漏隐藏）
        self._laser.hide()
        if (not self.highlighter) and self._mouse_inside:
            self.pen_cursor.show()
        else:
            self.pen_cursor.hide()

    def _sync_cursor(self):
        """让预览环直径匹配画笔/橡皮在「屏幕」上的实际宽度（= 线宽 × 当前缩放）。

        预览环挂在视口（屏幕像素空间），而笔迹线宽是场景坐标；
        屏幕上一条 width 宽的笔迹实际渲染为 width×scale 像素。
        因此必须随视图缩放同步环直径，才能真实反映下笔粗细
        （避免放大后“环比实际笔迹细”、缩小时比实际粗，破坏落点/笔宽预判）。
        橡皮擦模式下改用「红色虚线」样式并匹配橡皮宽度，提示擦除范围。
        """
        scale = self.transform().m11()
        if not math.isfinite(scale) or scale <= 0.0:
            scale = 1.0
        if self.eraser:
            # 橡皮擦：环直径 = 橡皮宽度 × 缩放；红色虚线样式突出擦除范围
            self.pen_cursor.set_pen(self.pen_width * scale, ERASER_RING_COLOR)
            self.pen_cursor.set_eraser_style(True)
        else:
            self.pen_cursor.set_pen(self.pen_width * scale, self.pen_color)
            self.pen_cursor.set_eraser_style(False)

    def _scene_sample_threshold(self):
        """鼠标采样的场景坐标间距阈值，保持「屏幕约 1px」恒定。

        原实现固定 1 场景像素：放大时相邻屏幕采样点 < 1 场景像素而被丢弃，
        笔画变锯齿；缩小时又过度密集采样。改为 1/scale（屏幕 1px 对应的场景距离），
        使任意缩放下笔迹密度与手感一致。为避免极端缩放下的病态值，夹在 [0.5, 4] 场景像素。
        """
        scale = self.transform().m11()
        if not math.isfinite(scale) or scale <= 0.0:
            scale = 1.0
        return max(0.5, min(4.0, 1.0 / scale))

    @staticmethod
    def _snap_straight_endpoint(start, current, snap_deg=SHIFT_SNAP_DEG):
        """把 current 相对 start 的方向吸附到 snap_deg 的整数倍，返回吸附后的终点。

        纯几何函数（场景坐标，QPointF），仅用标准库数学运算，便于单元验证。
        - 方向吸附到 45° 整数倍：近水平→水平、近垂直→垂直、近 45°→正斜线；
        - 长度保持 current 到 start 的原距离，避免吸附后线条长短跳变；
        - snap_deg <= 0 时原样返回 current（只拉直、不吸附）；
        - 起终点重合（零长度）时原样返回，避免 atan2 方向不确定。
        """
        dx = current.x() - start.x()
        dy = current.y() - start.y()
        length = (dx * dx + dy * dy) ** 0.5
        if length == 0.0 or snap_deg <= 0:
            return QPointF(current)
        step = math.radians(float(snap_deg))
        angle = math.atan2(dy, dx)
        snapped = round(angle / step) * step
        return QPointF(
            start.x() + length * math.cos(snapped),
            start.y() + length * math.sin(snapped),
        )

    # -- 鼠标事件 --
    def mousePressEvent(self, event):
        if event.button() == Qt.MiddleButton:
            # 中键：进入平移模式，不干扰左键书写 / 右键精确擦除
            self._panning = True
            self._pan_last = event.pos()
            self.setCursor(Qt.ClosedHandCursor)
            event.accept()
            return
        if event.button() == Qt.RightButton:
            # 右键：精确擦除光标下的整条笔迹（独立于当前画笔/橡皮工具）
            if not self._drawing:
                self._erase_stroke_at(event.pos())
            return
        if event.button() == Qt.LeftButton and self.is_laser_mode():
            # 激光笔模式：左键只作指示，不落笔、不产生任何笔迹
            event.accept()
            return
        if event.button() == Qt.LeftButton:
            self._drawing = True
            pos = self.mapToScene(event.pos())
            # 几何形状优先：若处于形状模式，锁定起点、整笔为两点规整形状。
            # 与 Shift 直线互斥（形状模式下 Shift 触发等比例约束而非直线），
            # 保证语义唯一、可预期。
            self._shape_line = self.shape_mode is not None
            self._shape_start = QPointF(pos) if self._shape_line else None
            # Shift + 形状：等比例约束（矩形→正方形，椭圆→正圆），落笔瞬间锁定。
            # 与 Shift 直线互斥（形状优先），不按 Shift 时形状行为完全不变。
            self._shape_square = (
                bool(event.modifiers() & Qt.ShiftModifier) and self._shape_line
            )
            # Shift 直线约束：仅在落笔瞬间持有 Shift 时启用，锁定起点。
            # 后续移动只更新终点，保证整笔是一条规整直线（画坐标轴/几何图形）。
            self._shift_line = (
                bool(event.modifiers() & Qt.ShiftModifier) and not self._shape_line
            )
            self._shift_start = QPointF(pos) if self._shift_line else None
            self._current = Stroke(
                self.pen_color, self.pen_width, [pos],
                self.eraser, highlighter=self.highlighter,
                shape=self.shape_mode if self._shape_line else None,
            )
            # 记录落笔时间戳（毫秒），供「自然笔」估算书写速度→笔宽
            self._current._times = [event.timestamp()]
            self._start_preview()
        super(WhiteboardView, self).mousePressEvent(event)

    def mouseMoveEvent(self, event):
        # 预览环始终跟随鼠标（即使未落笔），让落点与笔宽在下笔前可见
        self.pen_cursor.move_to(event.pos())
        # 激光点同样跟随鼠标；未激活时 move_to 只移动一个隐藏的叠加层，无副作用
        self._laser.move_to(event.pos())
        if self._panning:
            # 中键平移：把视口像素位移换算到场景坐标后平移视图
            delta = event.pos() - self._pan_last
            self._pan_last = event.pos()
            self.pan(delta.x(), delta.y())
            return
        if self._drawing and self._current is not None:
            pos = self.mapToScene(event.pos())
            if self._shape_line:
                # 几何形状：笔迹始终只有「起点 + 当前点」两点，沿途轨迹忽略；
                # 预览与提交同源（to_path 依据 shape 字段构造规整形状）。
                # 落笔瞬间按住 Shift 时，把终点约束为正方形/正圆对角点（所见即所得）；
                # 不按 Shift 时终点原样，既有自由矩形/椭圆行为零回归。
                end = pos
                if self._shape_square:
                    end = constrain_square_endpoint(self._shape_start, pos)
                self._current.points = [QPointF(self._shape_start), end]
                self._current._times = [self._current._times[0], event.timestamp()]
                self._update_preview()
            elif self._shift_line:
                # Shift 直线约束：笔迹始终只有「起点 + 吸附终点」两点，
                # 鼠标沿途轨迹被忽略，预览与提交同源，所见即所得。
                end = self._snap_straight_endpoint(self._shift_start, pos)
                self._current.points = [QPointF(self._shift_start), end]
                self._current._times = [self._current._times[0], event.timestamp()]
                self._update_preview()
            else:
                last = self._current.points[-1]
                # 仅在「屏幕约 1px」对应的场景距离上采样，减少冗余点、保持笔迹干净；
                # 阈值随缩放自适应（见 _scene_sample_threshold），放大时也采样得足够密。
                if (pos - last).manhattanLength() >= self._scene_sample_threshold():
                    self._current.points.append(pos)
                    self._current._times.append(event.timestamp())
                    self._update_preview()
        super(WhiteboardView, self).mouseMoveEvent(event)

    def enterEvent(self, event):
        self._mouse_inside = True
        self._update_cursor_visibility()
        super(WhiteboardView, self).enterEvent(event)

    def leaveEvent(self, event):
        self._mouse_inside = False
        # 统一走显隐同步：非激光模式隐藏画笔环，激光模式同时隐藏激光点
        self._update_cursor_visibility()
        super(WhiteboardView, self).leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._panning and event.button() == Qt.MiddleButton:
            # 结束平移，恢复指针光标
            self._panning = False
            self.setCursor(Qt.ArrowCursor)
            event.accept()
            return
        if self._drawing and event.button() == Qt.LeftButton:
            self._drawing = False
            self._finish_preview()
            self._commit_current()
        super(WhiteboardView, self).mouseReleaseEvent(event)

    def _commit_current(self):
        """抬起笔时：把当前笔迹抽稀（减小存储）后提交到场景。

        抽稀仅作用于提交给场景/序列化的点序列，预览阶段仍使用完整采样点，
        因此书写手感不变，成品笔迹在 epsilon 容差内与原轨迹视觉一致。
        「自然笔」开启时，会依据采样时间戳估算逐点半宽，使笔迹随书写速度变化粗细。
        """
        if self._current is None:
            return
        # 书写尖刺过滤：先剔除「孤立单点飞出又折返」的抖动点（触屏/电磁干扰常见）。
        # 放在抽稀之前，使后续 RDP 与半宽计算都基于干净点序列；时间戳同步剔除，
        # 保证自然笔「点—半宽」一一对应。干净笔迹逐点原样返回（零回归），
        # 形状笔/Shift 直线仅 2 点不生效。实时预览仍用原始采样，书写手感不变。
        if len(self._current.points) >= 3:
            pts, times = remove_spikes_with_meta(
                self._current.points, getattr(self._current, "_times", None)
            )
            self._current.points = pts
            if times is not None:
                self._current._times = times
        widths = getattr(self._current, "_half_widths", None)
        times = getattr(self._current, "_times", None)
        if (
            self.variable_width
            and widths is None
            and times is not None
            and len(times) == len(self._current.points)
            and len(self._current.points) >= 1
        ):
            # 先按速度估算逐点半宽；若点数足够则先抽稀（点与时间戳同步抽），
            # 再基于抽稀后的点重算半宽，保证"点—半宽"一一对应且存储精简。
            hw = compute_half_widths(
                self._current.points, times, self._current.width
            )
            if len(self._current.points) >= 3 and self.simplify_epsilon > 0:
                pts, times = simplify_with_meta(
                    self._current.points, times, self.simplify_epsilon
                )
                self._current.points = pts
                self._current._times = times
                hw = compute_half_widths(pts, times, self._current.width)
            self._current._half_widths = hw
        elif len(self._current.points) >= 3 and self.simplify_epsilon > 0:
            # 固定宽度笔迹：仅抽稀点序列（与原行为一致）
            self._current.points = simplify_points(
                self._current.points, self.simplify_epsilon
            )
        if len(self._current.points) >= 1:
            self.scene().add_stroke(self._current)
        self._current = None

    # -- 精确擦除（右键删除整条笔迹）--
    def _erase_stroke_at(self, screen_pos):
        self._erase_stroke_at_scene(self.mapToScene(screen_pos))

    # 右键精确擦除的"宽容"命中半径（屏幕像素）。课堂投影 / 低分辨率场景下
    # 教师鼠标常有 ±几像素偏差，固定屏幕像素半径（而非场景像素）保证任意缩放下
    # 容差手感一致，避免放大时误以为"擦不掉"反复点击。
    ERASER_HIT_TOLERANCE_PX = 6.0

    def _erase_stroke_at_scene(self, scene_pos):
        """删除场景坐标命中的整条笔迹；命中空白（且邻域无笔迹）则无操作。

        命中策略（宽容化改进）：
        1) 先尝试精确命中 itemAt（点位于笔迹形状内即命中，自带半个笔宽容差）；
        2) 未精确命中时，在「固定屏幕像素」半径（约 6px，换算到场景坐标）的
           邻域内寻找最近的笔迹并整条删除，使右键擦除对轻微偏差更宽容，
           改善课堂投影下的擦除体验。该容差仅作用于命中判定，不改动任何
           笔迹数据、渲染或序列化，对既有书写管线零侵入。
        """
        stroke = self._stroke_at(scene_pos)
        if stroke is None:
            return False
        return self.scene().remove_stroke(stroke)

    def _stroke_at(self, scene_pos):
        """返回 scene_pos 命中的笔迹；精确命中优先，否则在屏幕像素容差邻域内找最近笔迹。

        返回 WhiteboardScene._strokes 中的 Stroke 或 None。
        """
        # 1) 精确命中：itemAt 的命中形状已含半个笔宽，是最直接的命中。
        item = self.scene().itemAt(scene_pos, self.transform())
        if item is not None and item is not self._preview:
            s = self.scene()._stroke_of.get(item)
            if s is not None:
                return s

        # 2) 宽容命中：把固定屏幕像素容差换算成场景距离（缩放下手感一致），
        #    用场景空间索引 items(region) 快速拿到邻域候选，再取最近笔迹。
        scale = self.transform().m11()
        if not scale or scale <= 0.0:
            scale = 1.0
        radius = self.ERASER_HIT_TOLERANCE_PX / scale
        region = QRectF(
            scene_pos.x() - radius, scene_pos.y() - radius,
            2.0 * radius, 2.0 * radius,
        )
        stroke_of = self.scene()._stroke_of
        candidates = [
            it for it in self.scene().items(region)
            if it is not self._preview and it in stroke_of
        ]
        if not candidates:
            return None

        best, best_d = None, None
        for it in candidates:
            d = self._distance_to_item(it, scene_pos)
            if d is None:
                continue
            if best_d is None or d < best_d:
                best, best_d = stroke_of[it], d
        # 仅当最近笔迹确实落在容差半径内才删除，避免"远处的笔迹被误删"
        if best is not None and best_d <= radius:
            return best
        return None

    @staticmethod
    def _distance_to_item(item, scene_pos):
        """计算 scene_pos 到某笔迹图元的最近距离（场景坐标，px）；点在笔迹形状内返回 0。

        用 item.shape()（QGraphicsPathItem 已按画笔/填充算好轮廓）而非原始 path()，
        因此：
        - 对固定宽度细笔迹：shape 是「带笔宽的描边轮廓」，点到其外缘即最近距离；
        - 对变宽（自然笔）/荧光笔（填充轮廓）笔迹：点在墨迹内 contains() 即命中 0，
          不会因"点到封闭轮廓边界很远"而漏擦粗笔迹。
        QGraphicsPathItem 仅设置 ZValue（无平移/旋转），shape() 坐标即场景坐标，可直接比较。
        采样失败 / 形状为空时返回 None（该候选跳过）。
        """
        shape = item.shape()
        if shape.contains(scene_pos):
            return 0.0
        length = shape.length()
        if length <= 0.0:
            return None
        # 沿轮廓按弧长均匀采样（约每场景单位一点，最多 2000 点），取最近距离
        steps = min(max(2, int(length)), 2000)
        best = None
        for i in range(steps + 1):
            p = shape.pointAtPercent(i / steps)
            dd = (p.x() - scene_pos.x()) ** 2 + (p.y() - scene_pos.y()) ** 2
            if best is None or dd < best:
                best = dd
        return best ** 0.5

    # -- 预览管理 --
    def _preview_pen(self):
        bg = self.scene().backgroundBrush().color()
        color = bg if self._current.eraser else self._current.color
        return QPen(color, self._current.width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)

    def _start_preview(self):
        if self._preview is not None:
            self.scene().removeItem(self._preview)
        self._preview = QGraphicsPathItem()
        # 自然笔模式下预览用「填充轮廓」实时反映变宽效果；否则沿用恒定宽度 QPen
        if self.variable_width and self._current is not None:
            bg = self.scene().backgroundBrush().color()
            color = bg if self._current.eraser else self._current.color
            self._preview.setBrush(QBrush(color))
            self._preview.setPen(Qt.NoPen)
        else:
            self._preview.setPen(self._preview_pen())
        self._preview.setZValue(1)
        # 荧光笔预览同样半透明，与最终渲染一致（不透明预览会误导下笔效果）
        hl = self._current.highlighter if self._current is not None else False
        if hl and not self._current.eraser:
            from .whiteboard import HL_ALPHA
            self._preview.setOpacity(HL_ALPHA)
        # 落笔预览置顶：旧实现固定 z=1，板上已有 3 条以上笔迹时，正在书写的
        # 预览会被后画的墨迹遮住（橡皮预览尤其明显——擦除区域看不到即时反馈）。
        # 改用场景的 next_z()（恒高于所有已提交笔迹），与下一条笔迹最终 z 对齐；
        # 提交前预览已从场景移除，故对最终层叠顺序、序列化与导出零侵入。
        self._preview.setZValue(self.scene().next_z())
        self.scene().addItem(self._preview)
        self._update_preview()

    def _update_preview(self):
        if self._preview is None or self._current is None:
            return
        if self.variable_width and getattr(self._current, "_times", None):
            # 实时按速度估算半宽并构造变宽轮廓，下笔前即可看到粗细变化
            hw = compute_half_widths(
                self._current.points,
                self._current._times,
                self._current.width,
            )
            self._preview.setPath(
                build_variable_width_path(self._current.points, hw)
            )
        else:
            self._preview.setPath(self._current.to_path(smooth=True))

    def _finish_preview(self):
        if self._preview is not None:
            self.scene().removeItem(self._preview)
            self._preview = None

    # -- 图片导出 --
    def content_rect(self, padding=24.0):
        """返回刚好包围「可见板书」的内容矩形（含 padding 留白）。

        橡皮擦以背景色覆盖擦除、本身不产生可见墨迹，因此被排除在内容边界之外：
        否则教师在空白处随手一擦，就会把「适应内容 / 导出图片」的范围撑到那片
        空白，板书被挤到角落。这对「导出图片」尤为关键——导出 PNG 不应凭空多出
        大片留白。

        边界口径与旧实现 itemsBoundingRect() 完全一致（同一套 Qt 场景包围盒），
        仅多了一层「排除橡皮擦」过滤；无橡皮擦时结果逐像素相同，零侵入。
        无可见笔迹（空板，或整板都是橡皮擦）时回退默认画布，避免导出巨幅空白图。
        """
        rect = self.scene().content_bounding_rect()
        if rect.isNull() or rect.isEmpty():
            return QRectF(-100.0, -100.0, 200.0, 200.0)
        return rect.adjusted(-padding, -padding, padding, padding)

    def export_image(self, path, fmt="PNG", scale=1.0, max_dimension=None):
        """将当前白板渲染为图片并保存到 path，返回是否保存成功。

        设计要点（均只使用 PySide6 6.2.4 已具备的 QPixmap/QPainter/Scene.render）：
        - 仅渲染「笔迹内容区域 + 留白」，而非默认 4000×4000 巨幅画布，文件体积可控；
        - 先以场景背景色填充整张图，再渲染笔迹（平滑路径），保证所见即所得；
        - 采用 IgnoreAspectRatio，规避尺寸取整带来的轻微比例偏差导致留白不均。

        scale：导出分辨率倍率，1.0 为原始尺寸（与旧行为完全一致），2.0/3.0 输出
        2×/3× 高清图。白板笔迹由 QGraphicsPathItem（矢量路径）承载，scene.render
        会把同一路径重新光栅化到更大的 QRectF 目标上，因此高清图是「真正的矢量
        高分辨率重绘」——边缘更平滑、非常适合投影大屏 / 课件 / 打印，而非把低
        分辨率位图简单拉伸。scale 只影响导出像素尺寸，不触碰场景笔迹、平移缩放、
        序列化与界面，对既有功能零侵入；非法值（<=0 / 非数值）安全回退为 1.0。

        max_dimension：导出最长边像素上限（None 时用模块常量 MAX_EXPORT_DIMENSION）。
        板书范围很大时，2×/3× 高清导出可能分配上百 MB 的 QPixmap 导致 OOM；
        超过上限时按统一比例等比缩小，保持宽高比、不崩溃。常规尺寸（远小于
        上限）逐像素零回归。只影响导出图片分辨率，不触碰场景数据与序列化。
        """
        try:
            scale = float(scale)
        except (TypeError, ValueError):
            scale = 1.0
        if scale <= 0.0:
            scale = 1.0
        rect = self.content_rect()
        width = max(1, int(math.ceil(rect.width() * scale)))
        height = max(1, int(math.ceil(rect.height() * scale)))
        # 尺寸安全上限：超大板书等比限幅，防止分配超大 QPixmap 导致 OOM 崩溃。
        # 常规尺寸不受影响（clamp_export_size 内部原样返回）。
        width, height = clamp_export_size(width, height, max_dimension)

        pixmap = QPixmap(width, height)
        bg = self.scene().backgroundBrush().color()
        pixmap.fill(bg)

        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        target = QRectF(0.0, 0.0, float(width), float(height))
        self.scene().render(painter, target, rect, Qt.IgnoreAspectRatio)
        painter.end()

        # 原子落盘：与手动保存 / SVG 导出 / 草稿一致，覆盖已有 PNG 时先编码到
        # 内存缓冲区，再写同目录临时文件并 os.replace，避免磁盘满/断电/中断把
        # 教师上次导出的板书图片截断成损坏文件。编码参数与 pixmap.save(path, fmt)
        # 完全一致，普通场景下图片内容逐字节相同（零回归）。
        from .autosave import atomic_write_bytes
        buf = QBuffer()
        if not buf.open(QIODevice.WriteOnly):
            return False
        try:
            if not pixmap.save(buf, fmt):
                return False
            return atomic_write_bytes(path, bytes(buf.data()))
        finally:
            buf.close()

    # -- SVG 矢量导出 --
    def export_svg(self, path, padding=24.0):
        """把当前白板导出为 SVG 矢量图并保存到 path，返回是否成功。

        矢量导出复用每条笔迹的 QPainterPath（与屏幕渲染、PNG 导出同源），
        可无限缩放不失真；橡皮擦/荧光笔/变宽笔迹的语义由 svg_export 模块统一
        处理。本方法只读取场景数据并写文件，不改动任何笔迹、视图变换或序列化。
        """
        from .autosave import atomic_write_text
        from .svg_export import scene_to_svg
        try:
            svg = scene_to_svg(self.scene(), padding=padding)
            # 与手动保存 / 草稿一致的原子落盘：覆盖已有 SVG 时不会中途截断旧文件
            return atomic_write_text(path, svg)
        except (OSError, ValueError, TypeError):
            return False
