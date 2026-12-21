"""智学白板 SmartBoard —— AI 教学联动（可插拔：默认本地答疑，可配置远程后端）。

兼容目标：Python 3.7+ / PySide6 6.2.4+。

设计要点：
- 本模块不依赖任何 GUI / Qt 组件，仅基于白板的 JSON 序列化结构（dict）工作，
  因此既能被 MainWindow 在运行时调用，也能被纯单元测试覆盖，无需显示环境。
- 默认走本地规则答疑（mock），无需联网即可演示与测试；
- 若配置了 endpoint（环境变量 SMARTBOARD_AI_ENDPOINT / SMARTBOARD_AI_KEY 注入，
  不写死密钥），则预留远程调用钩子，便于将来接真实大模型而不改动界面代码。
"""

from __future__ import annotations

import json
import math
import os
import urllib.error
import urllib.request
from typing import Dict, List, Optional


def board_dict_to_text(board):
    """把 WhiteboardScene.to_dict() 产出的结构转为便于 AI 理解的文本快照。

    board 形如 {"version": 1, "strokes": [ {color,width,eraser,points}, ... ]}。
    """
    if not isinstance(board, dict):
        return "(空白白板)"
    strokes = board.get("strokes", []) or []
    # 概览行：先给 AI 一个总体统计，便于快速把握板面规模与配色，
    # 再附逐条采样点细节；两者互补，比纯罗列采样点更有信息量。
    stats = analyze_board(board)
    if stats["total"] == 0:
        return "(空白白板)"
    shape_part = (
        "，几何图形 %d 个" % stats["shapes"] if stats.get("shapes") else ""
    )
    lines = [
        "白板概览：共 {total} 条内容（笔迹 {normal} 条"
        "{erase}），使用 {ncolor} 种颜色{shape_part}。".format(
            total=stats["total"],
            normal=stats["normal"],
            erase=("，橡皮修正 %d 次" % stats["eraser"]) if stats["eraser"] else "",
            ncolor=len(stats["colors"]),
            shape_part=shape_part,
        )
    ]
    # 可读性概览：默认白板且无低对比笔迹时不输出任何额外行（老文件逐字零回归）；
    # 非白背景或在低对比笔迹时补一句，让本地/远程 AI 都能感知投影可读性风险。
    bg = stats.get("background")
    low = stats.get("low_contrast", 0)
    if (bg and bg.lower() != DEFAULT_BACKGROUND) or low:
        lines.append("背景色 %s；其中 %d 条笔迹与背景对比度偏低、投影可能看不清。"
                     % (bg, low))
    for idx, s in enumerate(strokes, start=1):
        if not isinstance(s, dict):
            continue
        # 几何形状笔迹只存两个对角点：标注形状类型并说明口径，避免 AI 把
        # 对角点误读为「只画了一条短线」。无 shape 字段时格式与旧版逐字一致。
        shape_label = {
            _SHAPE_RECT: "矩形", _SHAPE_ELLIPSE: "椭圆",
        }.get(s.get("shape"))
        kind = shape_label or ("橡皮擦" if s.get("eraser") else "笔迹")
        # 用 _finite_point 过滤脏坐标（NaN/inf），与 analyze_board 同源，
        # 避免损坏文件的非有限值进入快照文本、干扰 AI 判断（正常点零回归）。
        pts = _stroke_points(s)
        # 仅采样首尾若干点，避免超长快照淹没关键信息
        if len(pts) > 5:
            sample = pts[:3] + ["..."] + pts[-2:]
        else:
            sample = pts
        pts_text = ", ".join(_fmt_point(p) for p in sample)
        if shape_label:
            lines.append(
                "第{}条{}（两点为对角点，按形状周长计入板书量） 颜色{} 线宽{} 对角点: {}"
                .format(idx, kind, s.get("color", "?"), s.get("width", "?"), pts_text)
            )
        else:
            lines.append("第{}条{} 颜色{} 线宽{} 采样点: {}".format(
                idx, kind, s.get("color", "?"), s.get("width", "?"), pts_text))
    return "\n".join(lines)


def _fmt_point(p):
    if isinstance(p, (list, tuple)) and len(p) >= 2:
        return "({:.0f},{:.0f})".format(p[0], p[1])
    return str(p)


def _finite_point(p):
    """把点解析为 (x, y) **有限**浮点二元组；脏点返回 None（纯标准库）。

    脏点包括：非二元组 / 长度不足 / 坐标不可转 float / NaN / ±inf。
    Python 的 ``json.load`` 默认接受 NaN、Infinity、-Infinity 这些非标准 JSON
    字面量，因此外部工具生成或轻微损坏的白板文件完全可能带入非有限坐标。
    若不在解析源头拦下，它们会经 ``float()`` 悄悄混入点序列，进而把 bbox
    与墨迹长度污染成 NaN/inf，让 AI 答疑输出「nan 场景像素」这类荒谬结果。

    把容错口径统一到本函数，供 ``_stroke_points`` / ``_polyline_length`` /
    ``shape_stroke_length`` 共用，保证所有教学统计对脏坐标免疫。
    兼容 Python 3.7、无 GUI 依赖、确定性，便于独立单测。
    """
    if not (isinstance(p, (list, tuple)) and len(p) >= 2):
        return None
    try:
        x = float(p[0])
        y = float(p[1])
    except (TypeError, ValueError, OverflowError):
        return None
    if math.isnan(x) or math.isnan(y) or math.isinf(x) or math.isinf(y):
        return None
    return (x, y)


def _stroke_points(s):
    """把一条笔迹的 points 字段解析为 [(x, y), ...] **有限**浮点坐标列表。

    复用 :func:`_finite_point` 跳过脏点（含 NaN/inf），使 bbox 统计对损坏文件免疫。
    仅用标准库，保持本模块「无 GUI 依赖、兼容 Python 3.7」的特性，便于纯单测覆盖。
    """
    out = []
    for p in (s.get("points", []) or []):
        xy = _finite_point(p)
        if xy is not None:
            out.append(xy)
    return out


# 几何形状笔迹的 shape 取值（与 whiteboard.SUPPORTED_SHAPES 保持一致）。
# 此处只用字符串字面量，刻意不 import whiteboard，保持本模块「无 GUI 依赖」特性。
_SHAPE_RECT = "rect"
_SHAPE_ELLIPSE = "ellipse"


def _normalize_width(w):
    """把笔迹 width 归一为正整数（像素）；非法/缺失返回 None（纯标准库）。

    - 兼容 int / float / 纯数字字符串；负数、0、NaN、inf、非数字一律 None；
    - 与 _normalize_color 一样刻意不依赖 PySide6 / QColor，保持本模块
      「无 GUI 依赖、兼容 Python 3.7」的特性，便于纯单测覆盖。
    """
    if isinstance(w, bool) or w is None:
        return None
    try:
        v = float(w)
    except (TypeError, ValueError):
        return None
    if math.isnan(v) or math.isinf(v) or v <= 0.0:
        return None
    return int(round(v))


def _polyline_length(points):
    """采样点折线总长（场景坐标 px），容错跳过脏点。

    与 _stroke_points 的容错口径完全一致：非二元组 / 无法转 float / NaN / ±inf
    的点一律跳过（见 :func:`_finite_point`），避免单条脏坐标把板书量污染成 nan。
    """
    total = 0.0
    prev = None
    for p in (points or []):
        cur = _finite_point(p)
        if cur is None:
            continue
        if prev is not None:
            dx, dy = cur[0] - prev[0], cur[1] - prev[1]
            total += (dx * dx + dy * dy) ** 0.5
        prev = cur
    return total


def shape_stroke_length(shape, points):
    """计算几何形状笔迹的「真实墨迹长度」（周长），用于量化板书量。

    几何形状笔迹在白板 JSON 中只保存「起点 + 终点」两个对角点（见
    Stroke.to_dict）。若沿用普通折线长度，一个 100×100 的正方形只会算成对角线
    约 141px，而其实际板书量（周长）是 400px——这会让 AI 把画满示意图的板书
    误判为「内容偏少」，给出相反的建议。本函数按形状语义还原其周长：

    - rect：周长 = 2 × (宽 + 高)；
    - ellipse：Ramanujan 椭圆周长近似 π[3(a+b) − √((3a+b)(a+3b))]，
      a/b 为半轴；当 a == b（正圆）时精确退化为 2πr；
    - shape 非法或点数不足 2：回退为普通折线长度（与旧行为完全一致）；
    - 退化形状（宽或高为 0）公式自然给出约 2 × 长边，符合压扁闭合轮廓的语义。
    纯标准库、无 GUI 依赖，兼容 Python 3.7，便于独立单测。
    """
    if shape not in (_SHAPE_RECT, _SHAPE_ELLIPSE):
        return _polyline_length(points)
    pts = []
    for p in (points or []):
        xy = _finite_point(p)
        if xy is not None:
            pts.append(xy)
    if len(pts) < 2:
        return 0.0
    x0, y0 = pts[0]
    x1, y1 = pts[-1]
    w, h = abs(x1 - x0), abs(y1 - y0)
    if shape == _SHAPE_RECT:
        return 2.0 * (w + h)
    a, b = w / 2.0, h / 2.0
    return max(0.0, math.pi * (
        3.0 * (a + b) - math.sqrt((3.0 * a + b) * (a + 3.0 * b))
    ))


def _normalize_color(c):
    """把任意形式的颜色描述归一为 lowercase 6 位 hex（如 '#FFF' -> '#ffffff'）。

    无法识别的输入返回 None。仅用字符串操作，不依赖 QColor，保持本模块「无 GUI
    依赖、兼容 Python 3.7 标准库」的特性，便于纯单元测试覆盖。
    """
    if not isinstance(c, str):
        return None
    h = c.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    if len(h) == 6 and all(ch in "0123456789abcdefABCDEF" for ch in h):
        return "#" + h.lower()
    return None


# ---------------------------------------------------------------------------
# 笔迹 / 背景对比度（可读性）感知
#
# 教学投影场景的真实痛点：教师把背景从白板切到黑板（或护眼绿）后，早先写下的
# 深色笔迹与新背景明度接近，投影时学生几乎看不清，而现有 AI 答疑对配色只做
# 数量统计、对背景变化全无感知，无法给出「看不清」这类可执行提醒。
#
# 这里新增一组纯标准库函数（无 GUI 依赖、兼容 Python 3.7），用 WCAG 2.1 的
# 相对亮度与对比度比值量化「墨迹 vs 背景」的可辨性，并接入 analyze_board 统计、
# 新提问意图与教学建议。默认白板 + 默认调色板全部高于阈值，老文件与既有答疑
# 文本逐字零回归。
# ---------------------------------------------------------------------------

# 与 whiteboard.DEFAULT_BACKGROUND 保持一致（此处用字面量以维持本模块无 GUI 依赖）。
DEFAULT_BACKGROUND = "#ffffff"

# 低对比判定阈值（WCAG 对比度比值，1.0~21.0）。板书通常为大字号，WCAG 对大字号
# 的可读性底线是 3:1；这里取更保守的 2.0，只标记「明显看不清」的笔迹，避免把
# 白板上正常的彩色笔（如橙色约 2.4:1、绿色约 3.3:1）误报为低对比。黑板上的
# 深色旧笔迹约 1.0~1.2:1，会被精准识别。
LOW_CONTRAST_RATIO = 2.0


def _srgb_linear(channel):
    """把 0~255 的 sRGB 通道线性化（WCAG 2.1 公式），返回 0.0~1.0。"""
    c = float(channel) / 255.0
    if c <= 0.03928:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def relative_luminance(color):
    """颜色的 WCAG 相对亮度（0.0~1.0）；非法颜色返回 None（纯函数）。

    用 _normalize_color 归一后取 RGB，因此 #FFF / #ffffff / '#ffffff' 等价。
    """
    h = _normalize_color(color)
    if h is None:
        return None
    r = int(h[1:3], 16)
    g = int(h[3:5], 16)
    b = int(h[5:7], 16)
    return (0.2126 * _srgb_linear(r)
            + 0.7152 * _srgb_linear(g)
            + 0.0722 * _srgb_linear(b))


def contrast_ratio(color_a, color_b):
    """两色的 WCAG 对比度比值（1.0 同色 ~ 21.0 黑白）；任一色非法返回 None。

    纯标准库、确定性，便于独立单测「黑白=21、同色=1、非法=None」。
    """
    la = relative_luminance(color_a)
    lb = relative_luminance(color_b)
    if la is None or lb is None:
        return None
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def background_color_of(board):
    """读取 board dict 的背景色并归一为 lowercase hex；缺省/非法回退默认白板。

    老白板文件无 background 字段（默认白色主题不写入），返回 DEFAULT_BACKGROUND，
    保证既有文件与统计口径零回归。纯函数。
    """
    if not isinstance(board, dict):
        return DEFAULT_BACKGROUND
    norm = _normalize_color(board.get("background"))
    return norm if norm is not None else DEFAULT_BACKGROUND


# 与 whiteboard.BACKGROUND_THEMES 的三种教学主题保持一致（此处用字面量，
# 维持本模块「无 GUI 依赖」特性；键为 _normalize_color 归一后的 lowercase hex）。
_BACKGROUND_LABELS = {
    "#ffffff": "白板",
    "#1e1e1e": "黑板",
    "#e3f0e3": "护眼绿",
}


def background_label(color):
    """把背景色翻译为教师熟悉的主题名（白板 / 黑板 / 护眼绿）。

    - 已知主题色 → 主题名；自定义背景色 → 「自定义背景 #xxxxxx」；
    - 缺省 / 非法入参 → 回退「白板」，与 background_color_of 的兜底口径一致。
    纯标准库、确定性、无 GUI 依赖，兼容 Python 3.7，便于独立单测。
    """
    h = _normalize_color(color)
    if h is None:
        return "白板"
    return _BACKGROUND_LABELS.get(h, "自定义背景 %s" % h)


def count_low_contrast_strokes(board, background=None, threshold=LOW_CONTRAST_RATIO):
    """统计与背景对比度偏低的「非橡皮、非荧光笔」笔迹，返回 (条数, 颜色分布)。

    - background 缺省时从 board 读取（见 background_color_of）；
    - 只统计非橡皮笔迹（橡皮是修正动作、本身以背景色覆盖，不构成可读墨迹）；
      同时排除荧光笔——它半透明叠加、最终视觉是混合色，单独按原始色计算会误报；
    - 颜色非法 / 无法计算对比度的笔迹跳过，不打断统计；
    - threshold 非法（非数值 / <=0 / NaN / inf）回退默认常量，绝不抛异常。
    仅标准库、确定性，便于独立单测，不改变 analyze_board 的既有字段。
    """
    bg = background if background is not None else background_color_of(board)
    try:
        th = float(threshold)
    except (TypeError, ValueError):
        th = LOW_CONTRAST_RATIO
    if th <= 0.0 or math.isnan(th) or math.isinf(th):
        th = LOW_CONTRAST_RATIO

    count = 0
    colors = {}
    if not isinstance(board, dict):
        return count, colors
    for s in (board.get("strokes", []) or []):
        if not isinstance(s, dict):
            continue
        if s.get("eraser") or s.get("highlighter"):
            continue
        ratio = contrast_ratio(s.get("color"), bg)
        if ratio is None or ratio >= th:
            continue
        count += 1
        c = _normalize_color(s.get("color"))
        if c is not None:
            colors[c] = colors.get(c, 0) + 1
    return count, colors


def analyze_board(board):
    """把白板 dict 解析为可量化的教学统计（确定性、纯标准库、无 GUI 依赖）。

    返回 dict：
      - total / normal / eraser：总条数 / 普通笔迹数 / 橡皮擦条数；
      - highlighted：荧光笔（高亮）笔迹数（仅统计非橡皮笔迹）；
      - colors：{归一 hex: 出现次数}（仅统计普通笔迹，便于识别教师配色习惯）；
      - dominant_color：出现最多的颜色（无笔迹时为 None）；
      - ink_length：所有非橡皮笔迹的墨迹总长（场景坐标 px），量化「板书量」；
        几何形状笔迹按形状周长计算（见 shape_stroke_length），不再误算为对角线；
      - shapes：几何形状笔迹条数（rect / ellipse）；shape_breakdown：各形状分布；
      - bbox：所有非橡皮笔迹的包围盒 {"x","y","w","h"}（无笔迹时为 None），反映版面布局；
      - widths：{线宽(int): 出现次数}（仅非橡皮笔迹），反映教师的笔画粗细习惯；
      - natural_count：自然笔（速度感知变宽，含 half_widths 字段）笔迹条数；
      - background：当前背景色（归一 lowercase hex，缺省/非法默认白板）；
      - low_contrast：与背景对比度偏低、投影时可能看不清的笔迹条数（排除橡皮/荧光笔）；
      - low_contrast_colors：低对比笔迹的颜色分布 {归一 hex: 条数}；
      - empty：是否空白白板。
    这些量化指标让本地答疑能给出「板书偏少 / 建议用荧光笔突出重点 / 配色看不清」等
    可执行的板面建议，也可作为结构化上下文随远程请求一并发送，让真实大模型更快
    把握板面规模与配色，无需逐行解析采样点文本。
    """
    total = normal = eraser = highlighted = 0
    colors = {}
    ink_length = 0.0
    shapes = 0
    shape_breakdown = {}
    widths = {}          # 线宽分布 {int 线宽: 条数}（仅非橡皮笔迹）
    natural_count = 0    # 自然笔（半宽变宽笔迹）条数
    min_x = min_y = None
    max_x = max_y = None
    if isinstance(board, dict):
        for s in (board.get("strokes", []) or []):
            if not isinstance(s, dict):
                continue
            total += 1
            is_eraser = bool(s.get("eraser"))
            if is_eraser:
                eraser += 1
            else:
                normal += 1
                if bool(s.get("highlighter")):
                    highlighted += 1
                c = _normalize_color(s.get("color"))
                if c:
                    colors[c] = colors.get(c, 0) + 1
                # 线宽分布与自然笔计数（与配色同口径，仅统计非橡皮笔迹）：
                # width 非法 / 缺失时由 _normalize_width 返回 None 并跳过，
                # 脏数据不会打断统计；变宽笔迹以 half_widths 字段标识，
                # 代表教师启用了「自然笔」。
                w = _normalize_width(s.get("width"))
                if w is not None:
                    widths[w] = widths.get(w, 0) + 1
                if s.get("half_widths"):
                    natural_count += 1
            # 仅统计「非橡皮」笔迹的板书量与版面（橡皮是修正动作，不应计入有效板书面积）
            if not is_eraser:
                pts = _stroke_points(s)
                shape = s.get("shape")
                if shape in (_SHAPE_RECT, _SHAPE_ELLIPSE):
                    # 几何形状按真实周长计入板书量，避免把示意图误判为「内容偏少」
                    shapes += 1
                    shape_breakdown[shape] = shape_breakdown.get(shape, 0) + 1
                    ink_length += shape_stroke_length(shape, s.get("points"))
                else:
                    ink_length += _polyline_length(pts)
                for x, y in pts:
                    if min_x is None or x < min_x:
                        min_x = x
                    if min_y is None or y < min_y:
                        min_y = y
                    if max_x is None or x > max_x:
                        max_x = x
                    if max_y is None or y > max_y:
                        max_y = y
    dominant = max(colors.items(), key=lambda kv: kv[1])[0] if colors else None
    bbox = (
        None if min_x is None
        else {"x": min_x, "y": min_y, "w": max_x - min_x, "h": max_y - min_y}
    )
    # 可读性：墨迹与背景的对比度感知（纯统计，不改变上面任何既有字段）
    bg_color = background_color_of(board)
    low_count, low_colors = count_low_contrast_strokes(board, bg_color)
    return {
        "total": total,
        "normal": normal,
        "eraser": eraser,
        "highlighted": highlighted,
        "colors": colors,
        "dominant_color": dominant,
        "ink_length": ink_length,
        "shapes": shapes,
        "shape_breakdown": shape_breakdown,
        "widths": widths,
        "natural_count": natural_count,
        "bbox": bbox,
        "background": bg_color,
        "low_contrast": low_count,
        "low_contrast_colors": low_colors,
        "empty": total == 0,
    }


# ---------------------------------------------------------------------------
# 问题意图感知：让本地答疑不再「答非所问」
#
# 既有 _ask_local 只回显问题，回答内容对任何问题都一样（千篇一律的板面统计+
# 建议），让 analyze_board 的丰富统计形同虚设。这里新增轻量关键词意图分类
# （纯标准库、无 GUI 依赖、兼容 Python 3.7），把常见问题映射到可识别意图，
# 再用结构化统计生成针对性回答。
# 设计约束：
# - 无法识别的问题返回 "general"，_ask_local 回答逐字保持既有行为（零回归）；
# - 只增强本地答疑文本，不改 analyze_board / 远程请求 / 序列化 / 界面；
# - 空板不生成针对性回答（由既有空板分支统一处理）。
# ---------------------------------------------------------------------------

# (意图, 关键词元组)；元组顺序即匹配优先级，越具体的意图越靠前。
_QUESTION_INTENTS = (
    ("summary", ("总结", "概括", "小结", "回顾", "归纳", "梳理")),
    ("shape", ("图形", "形状", "矩形", "椭圆", "正方形", "正圆", "几何")),
    ("highlight", ("荧光笔", "荧光", "高亮", "重点", "标注")),
    # 背景主题：与 analyze_board 的 background 字段呼应，回答教师「背景是什么
    # 颜色 / 用的是黑板还是白板 / 护眼绿主题」这类提问。必须排在 color 之前，
    # 否则「背景是什么颜色」会被 color 的「颜色 / 什么色」抢先命中而答非所问。
    # 关键词不含「白板 / 主题 / 看不清」等泛词，避免误伤条数 / 总结 / 对比度提问。
    ("background", ("背景", "底色", "黑板", "护眼绿")),
    ("color", ("颜色", "配色", "色彩", "几种色", "什么色")),
    # 笔触/线宽：与「自然笔」开关呼应，回答用了几种线宽、主笔宽、是否用了变宽笔。
    # 关键词刻意避开 layout 的「多宽」（那是问版面跨度），只匹配明确指向笔画粗细的词。
    ("pen", ("线宽", "笔宽", "笔画宽", "笔触", "粗细", "多粗", "自然笔", "变宽")),
    ("eraser", ("橡皮", "擦除", "擦掉", "修改", "纠错", "改动", "修正")),
    # 版面/布局：与 analyze_board 的 bbox 统计呼应，回答板书范围与排版建议。
    # 关键词须避开上面更具体的意图（如「图形」「高亮」），只有纯版面提问才命中。
    ("layout", ("版面", "布局", "排版", "版式", "位置", "分布", "占多大",
                "多大范围", "多宽", "多高", "范围多大", "写在什么位置")),
    # 「条数」类问题必须排在「板书量」之前：否则「写了多少条笔迹」会被
    # amount 的「写了多少」抢先命中，答成板书长度而非条数（答非所问）。
    ("count", ("多少条", "几条", "几笔", "多少笔", "条数", "有多少条", "多少个笔迹")),
    ("amount", ("板书量", "写了多少", "多少字", "内容多", "篇幅")),
    # 可读性/对比度：与「颜色」「高亮」意图区分——这里问的是「看不看得清」，
    # 关键词聚焦投影看不清、字太淡、对比不足等，不含「颜色/重点/高亮」等已被占用的词。
    ("contrast", ("看不清", "看不清楚", "看不清", "太淡", "太浅", "很淡", "很浅",
                  "对比度", "对比不足", "可读性", "看不明显", "不明显", "认不出",
                  "辨识度", "模糊不清")),
    # 完整性自查：与 summary（平铺统计）区分——这里问的是"讲解要素是否齐全"。
    # 放在最后（最低优先级）：含「图形 / 颜色 / 总结」等更具体词的问题仍归原意图；
    # 关键词刻意避开上面所有已占用词与 general 兜底问题（如「这道题怎么讲」）。
    ("completeness", ("完整", "完整性", "要素", "自查", "齐全", "缺什么", "还缺",
                      "漏了", "漏掉", "到位", "够不够全面", "全不全", "够全面")),
    # 投影就绪度：教师问「这块板能不能投影 / 后排看不看得清 / 投屏到大屏效果」。
    # 与 contrast（看不清 / 太淡 / 对比度）刻意区分：这里问的是「整体能不能拿去
    # 投影」的综合判断，关键词聚焦投影场景与「看/清晰吗」的疑问句；「投影看不清
    # 怎么办」仍由 contrast 的「看不清」先命中（contrast 排在前面），零回归。
    # 放在最后（最低优先级），含「图形 / 颜色 / 总结 / 完整」等更具体词的问题
    # 仍归原意图。
    ("projection", ("投影", "投屏", "大屏", "后排", "教室", "清晰吗", "看得清吗",
                    "看得清楚吗", "看得到吗", "能投吗")),
)


def classify_question(question):
    """把自然语言问题归为已知意图之一，无法识别返回 "general"。

    纯字符串匹配，忽略大小写与首尾空白；"general" 表示保持既有回答行为。
    仅用标准库，便于独立单测（无需 GUI / Qt）。
    """
    if not isinstance(question, str):
        return "general"
    q = question.strip().lower()
    if not q:
        return "general"
    for intent, keywords in _QUESTION_INTENTS:
        for kw in keywords:
            if kw in q:
                return intent
    return "general"


def layout_summary(stats):
    """依据 analyze_board 的 bbox 给出版面布局描述与可执行建议（纯函数）。

    bbox 是「所有非橡皮笔迹」的包围盒 {"x","y","w","h"}。本函数把它转成教师
    用得上的信息：板书横向 / 纵向跨度、宽高比（是否过于狭长）、以及一条下一步
    动作建议（如「内容偏右上角，可向中心铺开」）。仅用 bbox 与基础数学，无 GUI
    依赖、兼容 Python 3.7、确定性，便于独立单测；不改变 analyze_board 的结构。

    - stats 非空且 bbox 有效时返回一句中文描述；
    - bbox 缺失 / 非法 / 尺寸为 0 时返回安全兜底句，绝不抛异常。
    """
    if not isinstance(stats, dict) or stats.get("empty"):
        return "当前白板为空，暂无版面可分析。"
    bbox = stats.get("bbox")
    if not isinstance(bbox, dict):
        return "当前白板暂无可分析的版面内容。"
    try:
        x = float(bbox.get("x", 0.0))
        y = float(bbox.get("y", 0.0))
        w = float(bbox.get("w", 0.0))
        h = float(bbox.get("h", 0.0))
    except (TypeError, ValueError):
        return "当前白板暂无可分析的版面内容。"
    if any(math.isnan(v) or math.isinf(v) for v in (x, y, w, h)):
        return "当前白板暂无可分析的版面内容。"
    if w <= 0.0 or h <= 0.0:
        # 内容集中在单点（如只有一个落笔点），宽高接近 0
        return ("板书集中在约 (%.0f, %.0f) 附近，尚未展开成版面；"
                "建议书写或绘制更多内容后再分析布局。" % (x, y))
    ratio = w / h
    text = ("板书版面约 %.0f × %.0f（场景像素），横向与纵向跨度比约 %.1f∶1"
            % (w, h, ratio))
    if ratio >= 2.0:
        text += "，版面偏横向铺开；讲解时注意右侧内容是否超出投影范围。"
    elif ratio <= 0.5:
        text += "，版面偏纵向铺开；讲解到下方时记得滚动或缩小视图。"
    else:
        text += "，横纵比例均衡，适合整体讲解。"
    return text


def completeness_check(stats):
    """依据 analyze_board 的统计生成"板书完整性自查"清单（纯函数）。

    把零散的量化指标组织成教师用得上的自查视角：哪些教学要素已具备、
    哪些还可以补充。区别于 summary 的"平铺统计"，completeness 聚焦
    "讲解是否完整、学生能否跟上"，给出可执行的下一步动作。

    检查的教学要素（均复用 analyze_board 既有字段，零侵入 stats 结构）：
    - 板书主体：有实质墨迹（normal >= 1 且 ink_length > 0）；
    - 几何图示：shapes >= 1（示意图帮助理解抽象概念）；
    - 重点高亮：highlighted >= 1（荧光笔强调结论）；
    - 多色分层：colors >= 2（颜色区分概念层次）；
    - 易错点标注：eraser >= 1（加分项，把橡皮修正转化为讲解机会）；
    - 可读性：low_contrast == 0（否则投影前提醒）。

    容错约定：
    - 空板 / 非 dict / 关键字段非法时返回安全兜底句，绝不抛异常；
    - 只读取 stats，不修改它；NaN/inf 等非有限数值一律按"缺失"处理；
    - 纯标准库、无 GUI 依赖、兼容 Python 3.7、确定性，便于独立单测。
    """
    if not isinstance(stats, dict) or stats.get("empty"):
        return "当前白板为空，暂无板书可做完整性自查，建议先书写再提问。"
    try:
        normal = int(stats.get("normal", 0) or 0)
        ink = float(stats.get("ink_length", 0.0) or 0.0)
        shapes = int(stats.get("shapes", 0) or 0)
        highlighted = int(stats.get("highlighted", 0) or 0)
        eraser = int(stats.get("eraser", 0) or 0)
    except (TypeError, ValueError, OverflowError):
        return "当前白板暂无可做完整性自查的内容。"
    # ink_length 是浮点量，脏坐标可能算出 NaN 或 inf。NaN/inf 都属"非有限值"，
    # 与本模块 _normalize_width 等归一化函数"NaN/inf 一律按缺失"的口径保持一致：
    # 非有限的墨迹长度不能作为"板书主体已具备"的凭据，归零后自然落入待补充分支。
    if math.isnan(ink) or math.isinf(ink):
        ink = 0.0

    colors = stats.get("colors", {}) or {}
    have = []    # 已具备的教学要素
    todo = []    # 建议补充的教学要素

    # 1) 板书主体：有实质墨迹才算形成讲解主体
    if normal >= 1 and ink >= 1.0:
        have.append("板书主体")
    else:
        todo.append("板书主体内容（先写下关键概念与步骤）")
    # 2) 几何图示
    if shapes >= 1:
        have.append("几何图示")
    else:
        todo.append("几何图示（可用「矩形 / 椭圆」快捷键 R / O 画示意图）")
    # 3) 重点高亮
    if highlighted >= 1:
        have.append("重点高亮")
    else:
        todo.append("重点高亮（可用「荧光笔」快捷键 H 强调结论）")
    # 4) 多色分层
    if isinstance(colors, dict) and len(colors) >= 2:
        have.append("多色分层")
    else:
        todo.append("多色分层（用不同颜色区分概念层次）")
    # 5) 易错点标注：加分项，有则肯定，不作为"必须补充"项
    if eraser >= 1:
        have.append("易错点标注（%d 处橡皮修正）" % eraser)

    text = "板书完整性自查："
    if have:
        text += "已具备" + "、".join(have) + "。"
    else:
        text += "尚未形成可辨认的板书主体。"
    if todo:
        text += "建议补充" + "；".join(todo) + "，让讲解更完整。"
    else:
        text += "各教学要素较齐全，可按板书顺序逐步讲解。"

    # 可读性兜底提醒：与 contrast 意图呼应，只在确有低对比笔迹时附一句，
    # 不抢占 contrast 意图的专门问答。
    try:
        low = int(stats.get("low_contrast", 0) or 0)
    except (TypeError, ValueError, OverflowError):
        low = 0
    if low > 0:
        text += " 另有 %d 条笔迹对比度偏低，投影前请先确认清晰可见。" % low
    return text


# ---------------------------------------------------------------------------
# 投影就绪度自查（projection intent）
#
# 课堂痛点：教师讲完一板板书后，最常问的不是「用了几种颜色」「写了多少条」，
# 而是「这块板拿到教室能投影看清吗 / 后排学生看得清吗 / 投到大屏上效果如何」。
# 这类问题此前全部落入 general 兜底，只得到一段千篇一律的板面统计，答非所问。
# 而 analyze_board 其实早已采集了回答它所需的全部信号：背景主题、低对比笔迹
# 数、bbox 版面比例、颜色数量——只是没有被组织成一句「能不能投影」的结论。
#
# 本函数把这些既有统计综合成一句可执行的投影就绪度结论：
# - 背景主题（白板 / 黑板 / 护眼绿 / 自定义）经 background_label 翻译；
# - 低对比笔迹（low_contrast）是「后排看不清」的直接风险，优先播报；
# - bbox 横纵比给出「横向铺开超投影范围 / 纵向铺开需滚动」的版面提醒；
# - 颜色过多给出「后排辨识困难」的克制提醒（>= 5 种才提示，避免噪音）。
#
# 设计约束：纯标准库、无 GUI 依赖、兼容 Python 3.7；只读 stats、不修改入参、
# 确定性；空板 / 非 dict / 非法字段 / NaN·inf 一律安全兜底，绝不抛异常；
# 不改变 analyze_board 的 stats 结构与远程请求，仅增强本地答疑文本。
# ---------------------------------------------------------------------------

# 触发「配色过多」提醒的颜色数下限（含）：常规教学 2~4 色属正常分层，不打扰。
PROJECTION_MAX_COLORS = 5
# bbox 横纵比超过该值视为「偏横向铺开」，低于其倒数视为「偏纵向铺开」。
PROJECTION_WIDE_RATIO = 2.5


def projection_readiness(stats):
    """依据 analyze_board 统计生成「投影就绪度」一句结论（纯函数）。

    - stats 非 dict / 空板：返回安全兜底句，不抛异常；
    - background 经 background_label 翻译为教师熟悉的主题名（非法回退白板）；
    - low_contrast 非法（非数值 / NaN / inf / 负数）按 0 处理；
    - bbox 非法（非 dict / 非数值 / NaN / inf / 非正尺寸）时跳过版面提醒；
    - colors 非 dict 时跳过配色提醒；
    - 只读 stats、不修改入参，确定性输出，便于独立单测。
    """
    if not isinstance(stats, dict) or not stats or stats.get("empty"):
        return "当前白板为空，暂无板书可评估投影效果，建议先书写内容。"

    bg = stats.get("background", DEFAULT_BACKGROUND)
    label = background_label(bg)
    bg_desc = label if label.startswith("自定义") else (label + "背景")

    try:
        low = int(stats.get("low_contrast", 0) or 0)
    except (TypeError, ValueError, OverflowError):
        low = 0
    if low < 0:
        low = 0

    if low > 0:
        text = ("投影就绪度：当前为%s，检测到 %d 条笔迹与背景对比度偏低，"
                "投影到教室后排可能看不清；建议切换背景主题，"
                "或把这些笔迹改成与背景反差更大的颜色。" % (bg_desc, low))
    else:
        text = ("投影就绪度：当前为%s，未发现明显低对比的笔迹，"
                "正常投影下应可清晰辨认。" % bg_desc)

    # 版面比例提醒：横纵比过大（横向铺开）注意超出投影范围，过小（纵向铺开）
    # 注意下方内容需滚动；比例均衡时不打扰（零噪音）。
    bbox = stats.get("bbox")
    if isinstance(bbox, dict):
        try:
            w = float(bbox.get("w", 0.0))
            h = float(bbox.get("h", 0.0))
        except (TypeError, ValueError, OverflowError):
            w = h = 0.0
        if (math.isfinite(w) and math.isfinite(h) and w > 0.0 and h > 0.0):
            ratio = w / h
            if ratio >= PROJECTION_WIDE_RATIO:
                text += " 版面偏横向铺开，注意右侧内容是否超出投影范围。"
            elif ratio <= (1.0 / PROJECTION_WIDE_RATIO):
                text += " 版面偏纵向铺开，讲解到下方时记得滚动或缩小视图。"

    # 配色过多提醒：仅当 >= 下限且 colors 为 dict 时附加，避免对常规分层打扰。
    colors = stats.get("colors", {}) or {}
    if isinstance(colors, dict) and len(colors) >= PROJECTION_MAX_COLORS:
        text += " 用了 %d 种颜色，后排可能不易区分，建议控制配色数量。" % len(colors)

    return text


def answer_for_intent(intent, stats):
    """按意图与板面统计生成一句针对性回答；无需回答时返回 None。

    支持的意图：count / background / color / pen / shape / highlight / eraser /
    contrast / amount / layout / completeness（板书完整性自查）/ projection
    （投影就绪度自查）/ summary。
    stats 来自 analyze_board。返回 None 时调用方保持既有回答行为，确保老问题
    （含无法识别的提问）逐字不变、零回归。纯逻辑、确定性、无 GUI 依赖。
    """
    if intent == "general" or not isinstance(stats, dict) or stats.get("empty"):
        return None
    total = stats.get("total", 0)
    normal = stats.get("normal", 0)
    eraser = stats.get("eraser", 0)
    highlighted = stats.get("highlighted", 0)
    shapes = stats.get("shapes", 0)
    colors = stats.get("colors", {}) or {}
    breakdown = stats.get("shape_breakdown", {}) or {}
    ink = stats.get("ink_length", 0.0)
    bbox = stats.get("bbox")
    widths = stats.get("widths", {}) or {}
    natural = stats.get("natural_count", 0)

    if intent == "count":
        text = "当前白板共 %d 条内容（笔迹 %d 条" % (total, normal)
        if eraser:
            text += "、橡皮修正 %d 处" % eraser
        if shapes:
            text += "、几何图形 %d 个" % shapes
        return text + "）。"

    if intent == "background":
        bg = stats.get("background", DEFAULT_BACKGROUND)
        label = background_label(bg)
        # 自定义背景色描述里已含 hex，避免重复拼接两次色值
        desc = label if label.startswith("自定义") else "%s（%s）" % (label, bg)
        low = stats.get("low_contrast", 0)
        if low:
            return ("当前使用 %s，检测到 %d 条笔迹与背景对比度偏低、投影时可能看不清；"
                    "建议切换背景主题或改用反差更大的墨色。" % (desc, low))
        return ("当前使用 %s，未检测到明显低对比的笔迹，正常投影下应可清晰辨认。"
                % desc)

    if intent == "color":
        if not colors:
            return "当前白板尚未记录颜色信息。"
        ordered = sorted(colors.items(), key=lambda kv: (-kv[1], kv[0]))
        detail = "、".join("%s ×%d" % (c, n) for c, n in ordered[:6])
        dominant = stats.get("dominant_color")
        text = "当前板面使用 %d 种颜色：%s" % (len(colors), detail)
        if dominant:
            text += "，其中 %s 用得最多" % dominant
        return text + "。"

    if intent == "pen":
        if not widths:
            return "当前白板尚未记录笔画线宽信息。"
        ordered = sorted(widths.items(), key=lambda kv: (-kv[1], kv[0]))
        detail = "、".join("%dpx ×%d" % (w, n) for w, n in ordered[:6])
        dominant_w = ordered[0][0]
        text = "当前板面用了 %d 种线宽：%s，最常用 %dpx" % (
            len(widths), detail, dominant_w)
        if natural:
            text += "，其中 %d 条为自然笔（随书写速度变粗细）" % natural
        return text + "。"

    if intent == "shape":
        if not shapes:
            return ("当前板面没有几何图形；可用工具栏「矩形 / 椭圆」"
                    "（快捷键 R / O）拖拽绘制规整示意图。")
        return ("当前板面有 %d 个几何图形：矩形 %d 个、椭圆 %d 个，"
                "讲解时可结合图形标注关键步骤与公式。"
                % (shapes, breakdown.get("rect", 0), breakdown.get("ellipse", 0)))

    if intent == "highlight":
        if highlighted:
            return ("当前板面有 %d 处荧光笔高亮，讲解时可优先聚焦这些重点区域。"
                    % highlighted)
        return ("当前板面尚未使用荧光笔高亮；可用「荧光笔」（快捷键 H）"
                "强调关键结论与公式。")

    if intent == "eraser":
        if eraser:
            return ("当前板面有 %d 处橡皮修正，可顺势把这些位置作为易错点讲解。"
                    % eraser)
        return "当前板面没有橡皮修正痕迹。"

    if intent == "contrast":
        low = stats.get("low_contrast", 0)
        bg = stats.get("background", DEFAULT_BACKGROUND)
        if low:
            low_colors = stats.get("low_contrast_colors", {}) or {}
            detail = "、".join("%s ×%d" % (c, n) for c, n in
                              sorted(low_colors.items(), key=lambda kv: (-kv[1], kv[0])))
            text = ("当前背景为 %s，检测到 %d 条笔迹与背景对比度偏低、投影时可能看不清"
                    % (bg, low))
            if detail:
                text += "（" + detail + "）"
            return (text + "；建议切换更合适的背景主题，或把这些笔迹改成与背景反差更大的颜色。")
        return ("当前背景为 %s，未检测到明显低对比的笔迹，正常投影下应可清晰辨认。"
                % bg)

    if intent == "amount":
        text = "当前板书墨迹总长约 %.0f 场景像素" % ink
        if isinstance(bbox, dict):
            text += "，版面包围盒约 %.0f × %.0f" % (
                bbox.get("w", 0), bbox.get("h", 0))
        return text + "。"

    if intent == "layout":
        return layout_summary(stats)

    if intent == "completeness":
        return completeness_check(stats)

    if intent == "projection":
        return projection_readiness(stats)

    if intent == "summary":
        text = "这块板书共 %d 条内容（笔迹 %d 条" % (total, normal)
        if eraser:
            text += "、橡皮修正 %d 处" % eraser
        if shapes:
            text += "、图形 %d 个" % shapes
        text += "），使用 %d 种颜色，墨迹总长约 %.0f 场景像素" % (len(colors), ink)
        if highlighted:
            text += "，含 %d 处高亮" % highlighted
        return text + "。"

    return None


class AITeacher:
    """AI 教学联动核心。

    默认走本地规则答疑（无需联网即可演示与测试）；若配置了 endpoint
    （环境变量 SMARTBOARD_AI_ENDPOINT / SMARTBOARD_AI_KEY 注入，不写死密钥），
    则发起一次标准库 HTTP 请求，兼容纯文本 / JSON / OpenAI 风格应答。
    任何网络异常都**优雅降级**到本地答疑，绝不抛出中断白板使用。
    """

    def __init__(self, endpoint=None, api_key=None, timeout=8.0):
        self.endpoint = endpoint or os.environ.get("SMARTBOARD_AI_ENDPOINT")
        self.api_key = api_key or os.environ.get("SMARTBOARD_AI_KEY")
        # 单次远程请求超时（秒）：过长会卡住界面，过短易误判为失败。
        # 仅作用于已配置 endpoint 的远程模式，默认本地模式不受影响。
        self.timeout = float(timeout)

    def ask(self, question, context="", board=None):
        """答疑入口。

        - question：用户问题（必填）；
        - context：便于 AI 理解的白板文本快照（可选，仍可单独使用）；
        - board：WhiteboardScene.to_dict() 的结构化白板（可选，强烈建议传入）：
          传入后会做精确的结构化统计，使本地答疑「板面感知」、远程请求带上
          stats 上下文；不传则保持旧行为（从 context 文本粗略统计），向后兼容。
        """
        if not question or not question.strip():
            return "请先提出一个教学问题。"
        stats = analyze_board(board) if board is not None else None
        if self.endpoint:
            return self._ask_remote(question, context, stats=stats)
        return self._ask_local(question, context, stats=stats)

    def _ask_local(self, question, context="", stats=None):
        # 未传入结构化白板时，退化为旧逻辑：从 context 文本粗略统计条数
        if stats is None:
            total = context.count("第") if context else 0
            stats = {
                "total": total, "normal": total, "eraser": 0, "highlighted": 0,
                "colors": {}, "dominant_color": None,
                "ink_length": 0.0, "shapes": 0, "shape_breakdown": {},
                "bbox": None, "empty": total == 0,
            }
        if stats.get("empty"):
            return ("[本地教学助手] 收到问题：{q}\n"
                    "当前白板为空，建议先书写板书或图形，再向我提问，"
                    "便于结合板面内容给出针对性讲解。").format(q=question)

        total = stats["total"]
        normal = stats["normal"]
        eraser = stats["eraser"]
        colors = stats.get("colors", {}) or {}

        # 依据真实板面特征生成有帮助的提示（而非泛泛而谈）
        tips = []
        if eraser:
            tips.append("含 %d 处橡皮修正" % eraser)
        if len(colors) >= 2:
            tips.append("使用 %d 种颜色分层标注" % len(colors))
        extra = ("（" + "，".join(tips) + "）") if tips else ""
        color_desc = (
            "、".join("%s ×%d" % (c, n) for c, n in colors.items())
            or "默认黑"
        )
        answer = ("[本地教学助手] 收到问题：{q}\n"
                  "当前白板共 {total} 条内容（笔迹 {normal} 条{extra}），"
                  "主要配色：{color_desc}。").format(
                      q=question, total=total, normal=normal,
                      extra=extra, color_desc=color_desc)

        # 问题意图感知：识别教师问的是「数量 / 配色 / 图形 / 高亮 / 橡皮 /
        # 板书量 / 总结」中的哪一类，给出针对性回答，避免「答非所问」。
        # 无法识别的问题 answer_for_intent 返回 None，回答逐字保持既有行为。
        targeted = answer_for_intent(classify_question(question), stats)
        if targeted:
            answer += "\n\n针对你的问题：\n" + targeted

        # 板面感知的「可执行」教学建议：基于量化指标给出下一步动作，
        # 而非泛泛的「按步骤讲解」。仅在确有可操作点时附加，避免空话。
        suggestions = self._board_suggestions(stats)
        if suggestions:
            answer += "\n\n教学建议：\n" + "\n".join("· " + s for s in suggestions)
        return answer

    def _board_suggestions(self, stats):
        """基于 analyze_board 的量化指标，给出针对性的板面教学建议（确定性、纯逻辑）。

        设计原则：建议必须是「可执行的下一步动作」，而非重复统计。重点识别两类课堂痛点：
        (1) 板书量偏少 —— 学生跟不上节奏，建议补充步骤/图示；
        (2) 已有一定内容却未用荧光笔 —— 关键结论易被淹没，建议高亮突出重点。
        另对「已用高亮 / 含橡皮修正（即时纠错）/ 多色分层」给出顺势引导。
        """
        suggestions = []
        normal = stats.get("normal", 0)
        highlighted = stats.get("highlighted", 0)
        eraser = stats.get("eraser", 0)
        ink = stats.get("ink_length", 0.0)
        colors = stats.get("colors", {}) or {}
        shapes = stats.get("shapes", 0)

        # 板书量偏少：单/双笔且总书写路径过短（经验阈值 600 场景 px，约一两条短线的量），
        # 提示教师补充关键步骤与图示。若板上已有几何图形（示意图），则不再说
        # 「补充图示」——那会与教师刚画的内容相反——改为引导在图旁标注步骤。
        if normal <= 2 and ink < 600.0 and shapes == 0:
            suggestions.append(
                "板面内容偏少，建议补充关键步骤与图示，便于学生跟上节奏")
        if shapes >= 1:
            suggestions.append(
                "板面含 %d 个几何图形，建议在图旁标注关键步骤与公式，讲清图形含义"
                % shapes)
        # 已有一定内容但尚未使用高亮：关键结论易被淹没，建议用荧光笔突出重点。
        if highlighted == 0 and normal >= 3:
            suggestions.append(
                "本板尚未使用荧光笔，可用它高亮关键结论/公式，让重点一目了然")
        # 已用高亮：顺势引导教师聚焦高亮区域讲解。
        if highlighted > 0:
            suggestions.append(
                "已用荧光笔突出重点，讲解时可优先聚焦高亮区域")
        # 课堂即时纠错：把橡皮修正转化为「此处易错点」的讲解机会。
        if eraser > 0:
            suggestions.append(
                "含 %d 处橡皮修正（课堂即时纠错），可顺势讲解此处易错点" % eraser)
        # 多色分层：肯定其结构清晰，鼓励继续用颜色区分/对比。
        if len(colors) >= 3:
            suggestions.append(
                "已用 %d 种颜色分层标注，对比与强调更清晰" % len(colors))
        # 可读性：切到深色/彩色背景后，早先写下的笔迹可能与新背景明度接近，
        # 投影时学生看不清。给出可执行的补救建议（换背景 / 换高对比色）。
        low = stats.get("low_contrast", 0)
        if low:
            bg = stats.get("background", DEFAULT_BACKGROUND)
            suggestions.append(
                "当前背景 %s 下有 %d 条笔迹对比度偏低、投影可能看不清，"
                "建议切换背景主题或改用反差更大的颜色" % (bg, low))
        return suggestions

    def _ask_remote(self, question, context="", stats=None):
        """已配置远程后端时，真正发起一次 HTTP 请求并把答复回传。

        设计约束：
        - 仅用标准库 urllib，无第三方依赖，兼容 Python 3.7 / 离线环境；
        - 带超时（默认 8s），不把界面长时间卡死；
        - 任何失败（网络不可达 / 超时 / 非 200 / 响应畸形）一律**优雅降级**
          到本地规则答疑，并附一句提示，绝不抛异常中断白板使用。
        - 传入 board 统计时，把结构化 stats 一并放进请求体，让远程大模型
          更快把握板面规模与配色（context 文本仍保留以兼容既有后端）。
        """
        try:
            payload = {"question": question, "context": context}
            if stats is not None:
                payload["stats"] = stats
            raw = _http_post_json(
                self.endpoint,
                payload,
                api_key=self.api_key,
                timeout=self.timeout,
            )
            answer = _extract_answer(raw)
            if not answer:
                return ("[远程后端未返回有效答复，已回退本地答疑]\n"
                        + self._ask_local(question, context, stats=stats))
            return "[远程 AI 答疑]\n" + answer
        except Exception as exc:  # noqa: BLE001 —— 主动兜底，降级而非崩溃
            return ("[远程后端不可用，已回退本地答疑：%s]\n" % _safe_msg(exc)
                    + self._ask_local(question, context, stats=stats))


def _http_post_json(url, payload, api_key=None, timeout=8.0):
    """用标准库 urllib 发送 JSON POST，返回解码后的响应体（str）。

    仅依赖 Python 3.7 标准库，不引入 requests 等第三方依赖，保证兼容性。
    任何网络 / 超时 / HTTP 错误都会抛出，由调用方决定如何降级。
    """
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/plain",
        },
    )
    if api_key:
        req.add_header("Authorization", "Bearer %s" % api_key)
    # urlopen 在 4xx/5xx 时抛 HTTPError（URLError 子类），统一交由调用方降级
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def _extract_answer(raw):
    """从响应体稳健提取答复文本。

    兼容三种常见格式：
    - 纯文本
    - JSON {"answer": "..."}
    - OpenAI 风格 {"choices":[{"message":{"content":"..."}}]}
    解析失败或字段缺失时退化为原始文本（兜底），空响应返回 ""。
    """
    text = (raw or "").strip()
    if not text:
        return ""
    try:
        obj = json.loads(text)
    except (ValueError, TypeError):
        return text
    if isinstance(obj, dict):
        if "answer" in obj and obj["answer"]:
            return str(obj["answer"])
        choices = obj.get("choices")
        if isinstance(choices, list) and choices:
            msg = (choices[0] or {}).get("message") or {}
            content = msg.get("content")
            if content:
                return str(content)
        # 兜底：取第一个看起来像正文的字符串值
        for value in obj.values():
            if isinstance(value, str) and value.strip():
                return value
    return text


def _safe_msg(exc):
    """把异常转成一句话文案（网络错误常无友好 str，回退到类名）。"""
    return str(exc) or exc.__class__.__name__
