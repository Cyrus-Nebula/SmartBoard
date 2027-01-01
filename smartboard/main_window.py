"""智学白板 SmartBoard —— 主窗口与工具栏。

兼容目标：Python 3.7 / PySide6 6.2.4。
"""

import json
import math
import os
import tempfile

from PySide6.QtCore import Qt, QSize, QTimer, QObject, QRunnable, QThreadPool, Signal
from PySide6.QtGui import QColor, QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QMainWindow, QToolBar, QPushButton, QSlider, QFileDialog, QMessageBox, QWidget, QLabel,
)

from .whiteboard import WhiteboardScene, BACKGROUND_THEMES
from .view import WhiteboardView
from .ai_link import AITeacher, board_dict_to_text
from .autosave import DraftManager, DEFAULT_INTERVAL_MS, atomic_write_text

_PALETTE = ["#1A1A1A", "#E53935", "#1E88E5", "#43A047", "#FB8C00", "#8E24AA"]


# ---------------------------------------------------------------------------
# 课堂快捷键 / 操作速查（单一数据源）
#
# 代码体检发现：软件已有 17 个键盘快捷键与多种鼠标手势，但仅在 README 与一处
# 很长的 tooltip 中出现，课堂上教师远离电脑、无法查阅文档时无从发现。这里把
# 所有快捷操作集中为一份数据，既供 F1 / 工具栏「帮助」弹窗展示，又保持与
# _install_shortcuts 中的绑定一一对应。数据本身是常量，渲染函数为纯函数，
# 不依赖 Qt 事件循环，便于 headless 单测；对既有书写/AI/导出零侵入。
# ---------------------------------------------------------------------------

SHORTCUT_GROUPS = (
    ("书写与编辑", (
        ("左键拖动", "自由书写（先选颜色与线宽）"),
        ("Shift + 左键拖动", "规整直线，方向吸附 45°"),
        ("右键点击", "精确删除命中的整条笔迹"),
        ("中键拖动", "平移画布"),
        ("滚轮", "以光标为锚点缩放"),
        ("Ctrl + Z", "撤销（清空可整批撤销）"),
        ("Ctrl + Shift + Z / Ctrl + Y", "重做"),
        ("Ctrl + L", "清空板面（可撤销）"),
    )),
    ("工具切换", (
        ("E", "橡皮擦开关"),
        ("H", "荧光笔（高亮）开关"),
        ("R", "矩形工具（拖出规整矩形）"),
        ("O", "椭圆工具（拖出规整椭圆）"),
        ("G", "书写辅助网格开关"),
        ("L", "激光笔开关（不留笔迹）"),
        ("B", "循环切换背景主题"),
    )),
    ("视图与文件", (
        ("Ctrl + +", "放大"),
        ("Ctrl + -", "缩小"),
        ("Ctrl + 0", "复位视图"),
        ("Ctrl + F", "适应内容（一键总览板书）"),
        ("Ctrl + S", "保存白板"),
        ("Ctrl + O", "载入白板"),
        ("F1", "打开本速查帮助"),
    )),
    ("课堂操作提示", (
        ("矩形/椭圆 + Shift", "拖拽时画正方形 / 正圆"),
        ("切换背景", "画笔色自动反相，保证投影可辨"),
        ("自然笔", "工具栏开关：笔迹随书写速度变粗细"),
        ("AI 答疑", "可问「总结 / 图形 / 颜色 / 线宽 / 布局 / 看不清 / 能投影吗」等"),
    )),
)


def shortcut_help_text(groups=SHORTCUT_GROUPS):
    """把快捷键数据渲染为纯文本速查（纯函数，无 GUI 依赖，兼容 Python 3.7）。

    - 默认渲染模块级 SHORTCUT_GROUPS；可传入自定义分组便于单测；
    - 每组标题独占一行，条目按「键位 + 说明」两列对齐，便于投影阅读；
    - 非法入参（None / 非序列 / 元素结构异常）一律安全跳过，绝不抛异常；
    - 不修改任何入参，确定性输出，便于端到端比对「文档与实际绑定一致」。
    """
    lines = ["智学白板 SmartBoard —— 快捷键与课堂操作速查", ""]
    if not groups or not isinstance(groups, (list, tuple)):
        return "\n".join(lines).rstrip()
    try:
        iterator = iter(groups)
    except TypeError:
        return "\n".join(lines).rstrip()
    for group in iterator:
        if not (isinstance(group, (list, tuple)) and len(group) == 2):
            continue
        title, items = group
        lines.append("【%s】" % title)
        if not isinstance(items, (list, tuple)) or not items:
            lines.append("  （暂无）")
            lines.append("")
            continue
        valid = [
            (k, d) for k, d in items
            if isinstance(k, str) and isinstance(d, str)
        ]
        if not valid:
            lines.append("  （暂无）")
            lines.append("")
            continue
        width = max(len(k) for k, _ in valid)
        for key, desc in valid:
            lines.append("  %-*s  %s" % (width, key, desc))
        lines.append("")
    return "\n".join(lines).rstrip()


# ---------------------------------------------------------------------------
# AI 答疑异步执行（界面不卡顿）
#
# 代码体检发现：MainWindow._ask_ai 原先同步调用 AITeacher.ask，一旦配置了
# SMARTBOARD_AI_ENDPOINT 接入远程大模型，urllib 请求最长阻塞 8 秒（DNS/网络
# 异常时更久），期间主窗口完全无响应，教师无法继续书写/擦除，也没有「正在
# 提问」反馈，容易重复点击叠加多个弹窗。这里用 Qt 线程池把 ask 放到后台，
# 结果经信号回到主线程展示；默认本地答疑与既有 AITeacher.ask 逻辑零改动。
# ---------------------------------------------------------------------------

class _AISignals(QObject):
    """跨线程回传 AI 答疑结果（Qt 自动以 QueuedConnection 投递到主线程）。"""

    answerReady = Signal(str)


class _AITask(QRunnable):
    """在 QThreadPool 中执行一次 AITeacher.ask，并把文本答案经信号回传。

    只读取纯 Python 参数与 AITeacher（无 GUI 调用），线程安全；任何异常都
    转为降级文案回传，绝不静默失败或让工作线程抛出未捕获异常。
    """

    def __init__(self, teacher, question, context, board, signals):
        super(_AITask, self).__init__()
        self.setAutoDelete(True)
        self._teacher = teacher
        self._question = question
        self._context = context
        self._board = board
        self._signals = signals

    def run(self):
        try:
            answer = self._teacher.ask(
                self._question, self._context, board=self._board
            )
        except Exception as exc:  # noqa: BLE001 —— 工作线程兜底，绝不让界面永久等待
            answer = "[AI 答疑异常，请重试：%s]" % (str(exc) or exc.__class__.__name__)
        self._signals.answerReady.emit(answer)


# ---------------------------------------------------------------------------
# AI 答疑弹窗的白板快照展示上限（仅展示层，不影响 AI 分析上下文）
#
# 代码体检发现：_ask_ai / _on_ai_answer 把 board_dict_to_text 生成的整块
# 白板快照原样贴在答疑答案后面。课堂板书会随授课持续累积，几十上百条笔迹
# 时快照可达上百行，QMessageBox 被撑出屏幕，教师真正要看的「针对你的问题」
# 回答反被挤到顶部看不见。这里对「弹窗展示」做自适应折叠：短快照逐字零回归，
# 超限时保留概览行与前若干条并提示省略行数；传给 AITeacher / 远程后端的
# context 仍为完整快照，AI 分析质量不受任何影响。
# ---------------------------------------------------------------------------

MAX_SNAPSHOT_LINES = 40       # 展示行数上限（含省略提示行）
MAX_SNAPSHOT_CHARS = 3000     # 展示字符数上限
SNAPSHOT_HEAD_LINES = 30      # 超限时优先保留的前部行数（含概览行）


def compact_context_for_display(context, max_lines=MAX_SNAPSHOT_LINES,
                                max_chars=MAX_SNAPSHOT_CHARS):
    """把 AI 答疑的白板快照收敛到适合弹窗展示的长度（纯函数，兼容 Python 3.7）。

    - 行数与字符数均在上限内：原样返回（逐字零回归，含空串）；
    - 超限时保留前 min(SNAPSHOT_HEAD_LINES, max_lines) 行，并追加一行省略提示
      （含总行数与实际展示行数），不把长行从中间切断；单行本身超过字符预算时
      按字符截断并以「…」结尾，保证结果字符数受控；
    - 非法入参（非 str / 非数值 / NaN / inf / <=0 的上限）安全兜底，绝不抛异常；
    - 不修改入参，确定性输出，仅用标准库，便于独立单测。
    """
    if not isinstance(context, str):
        return ""
    try:
        ml = int(max_lines)
        mc = int(max_chars)
    except (TypeError, ValueError, OverflowError):
        ml, mc = MAX_SNAPSHOT_LINES, MAX_SNAPSHOT_CHARS
    if ml < 1:
        ml = MAX_SNAPSHOT_LINES
    if mc < 1:
        mc = MAX_SNAPSHOT_CHARS

    lines = context.splitlines()
    if len(lines) <= ml and len(context) <= mc:
        return context

    # ml 为含省略提示在内的总行数上限，故内容行最多 ml - 1 行
    head = lines[:min(ml - 1, SNAPSHOT_HEAD_LINES)]
    # 省略提示形如「…（共 N 行，此处仅展示前 M 行；完整快照已用于 AI 分析）」，
    # 先按总行数估算其长度以预留字符预算，裁剪后再用实际展示行数回填。
    notice_tpl = "…（共 %d 行，此处仅展示前 %%d 行；完整快照已用于 AI 分析）" % len(lines)
    budget = max(1, mc - len(notice_tpl) - 4)
    shown = []
    used = 0
    for line in head:
        sep = 1 if shown else 0
        if used + sep + len(line) > budget:
            if shown:
                break
            # 首行即超预算：按字符截断并加省略号，避免返回空内容
            line = line[:max(0, budget - sep - 1)] + "…"
        shown.append(line)
        used += sep + len(line)
    notice = notice_tpl % len(shown)
    return "\n".join(shown + [notice])


# ---------------------------------------------------------------------------
# 文件对话框路径记忆（保存 / 载入 / 导出）
#
# 代码体检发现：_save / _load / _export_svg / _export_with_scale 均把
# QFileDialog 的起始路径硬编码为用户主目录。课堂连续授课时，教师每次按
# Ctrl+S 保存、导出图片或载入上节课板书，都要重新定位到常用目录并重输文件名；
# 反复覆盖同名板书时极易存错位置或产生多份副本。这里按用途记住「最近一次
# 成功使用」的文件路径，下次对话框直接以该目录为起点并预填文件名，连续保存
# 一键即可覆盖同一文件；仅在操作成功后记录，取消/失败不污染记忆，目录失效
# （如 U 盘拔出）自动回退默认目录。纯逻辑，兼容 Python 3.7，对文件内容、
# 序列化、渲染、导出管线零侵入。
# ---------------------------------------------------------------------------

DIALOG_ROLE_BOARD = "board"   # 保存 / 载入白板（.json）
DIALOG_ROLE_PNG = "png"       # 导出图片 / 高清导出（.png）
DIALOG_ROLE_SVG = "svg"       # 导出 SVG（.svg）
DIALOG_ROLES = (DIALOG_ROLE_BOARD, DIALOG_ROLE_PNG, DIALOG_ROLE_SVG)

BOARD_EXTENSION = ".json"     # 白板文件统一后缀（与「载入」的 *.json 过滤器一致）
BOARD_FILE_FILTER = "白板文件 (*.json);;所有文件 (*)"


def ensure_board_extension(path, extension=BOARD_EXTENSION):
    """为白板保存路径补齐 .json 后缀（纯函数，兼容 Python 3.7）。

    代码体检发现：_export_svg / _export_with_scale 都会在保存前检查并补齐
    .svg / .png 后缀，而 _save 直接把 QFileDialog 返回的路径交给磁盘写入；
    QFileDialog 默认 defaultSuffix 为空（已实测），教师输入「第三章板书」这类
    不带后缀的文件名时会落盘成无扩展名文件，随后「载入」对话框的 *.json 过滤器
    根本看不到它——板书明明保存成功却「找不到、载不回」，课堂连续性受损。

    - 已以 extension 结尾（忽略大小写）：原样返回，逐字零回归；
    - 未带后缀：追加 extension，与 PNG/SVG 导出的规范化口径一致；
    - 非法入参（None / 非 str / 空串 / 非法 extension）安全兜底，绝不抛异常；
    - 仅做字符串规范化，不触碰文件系统、不修改入参、无 Qt 依赖，便于独立单测。
    """
    if not isinstance(path, str) or not path.strip():
        return path
    if not isinstance(extension, str) or not extension.startswith(".") or len(extension) < 2:
        extension = BOARD_EXTENSION
    if path.lower().endswith(extension.lower()):
        return path
    return path + extension


def default_dialog_dir():
    """返回文件对话框的默认起始目录（用户主目录，不可用时回退系统临时目录）。"""
    try:
        home = os.path.expanduser("~")
        if home and os.path.isdir(home):
            return home
    except Exception:  # noqa: BLE001 —— 环境探测兜底
        pass
    return tempfile.gettempdir()


def resolve_dialog_path(last_path, fallback=None):
    """把上次选择的文件路径解析为本轮对话框起始路径（纯函数，兼容 Python 3.7）。

    - last_path 为有效文件路径且所在目录存在：返回规范化绝对路径（含文件名，
      QFileDialog 据此同时定位目录并预填文件名，连续 Ctrl+S 一键覆盖同一文件）；
    - 目录不存在（U 盘拔出 / 目录被删）、last_path 指向目录或入参非法：安全回退
      到 fallback（若存在且为目录）或默认目录，绝不把对话框指向无效路径；
    - 仅用标准库 os / tempfile，无 Qt 依赖，不修改入参，确定性输出。
    """
    if isinstance(last_path, str) and last_path.strip():
        try:
            abs_path = os.path.abspath(os.path.expanduser(last_path))
            directory = os.path.dirname(abs_path)
            if directory and os.path.isdir(directory) and not os.path.isdir(abs_path):
                return abs_path
        except (OSError, ValueError, TypeError):
            pass
    if isinstance(fallback, str) and fallback.strip():
        try:
            fb = os.path.abspath(os.path.expanduser(fallback))
            if os.path.isdir(fb):
                return fb
        except (OSError, ValueError, TypeError):
            pass
    return default_dialog_dir()


class DialogPathMemory:
    """按用途记住最近一次成功的文件对话框路径（纯逻辑，兼容 Python 3.7）。

    仅在文件操作成功后调用 remember；取消或失败不污染记忆。start_path 读取时
    会校验目录是否仍存在，失效则自动回退默认目录，避免对话框指向已删除位置。
    """

    def __init__(self):
        self._last = {}

    def get(self, role):
        """返回该角色记住的路径（无记录 / 非法 role 返回 None）。"""
        if not isinstance(role, str):
            return None
        return self._last.get(role)

    def remember(self, role, path):
        """记录一次成功路径；非法 role / path 忽略，返回是否记录成功。"""
        if not isinstance(role, str) or not role:
            return False
        if not isinstance(path, str) or not path.strip():
            return False
        try:
            abs_path = os.path.abspath(os.path.expanduser(path))
        except (OSError, ValueError, TypeError):
            return False
        self._last[role] = abs_path
        return True

    def start_path(self, role):
        """返回该角色本轮文件对话框应使用的起始路径。"""
        return resolve_dialog_path(self.get(role))

    def clear(self):
        """清空全部记忆（便于测试与重置）。"""
        self._last.clear()


class MainWindow(QMainWindow):
    def __init__(self, parent=None):
        super(MainWindow, self).__init__(parent)
        self.setWindowTitle("智学白板 SmartBoard")
        self.resize(1000, 700)

        self.board = WhiteboardView(WhiteboardScene(), self)
        self.board.setToolTip(
            "左键书写 · 右键删除笔迹 · 中键拖拽平移 · 滚轮缩放 · "
            "E 橡皮擦 · R 矩形 · O 椭圆 · L 激光笔 · Ctrl+Z 撤销"
        )
        self.setCentralWidget(self.board)

        # 文件对话框路径记忆（保存/载入/导出），按用途隔离，首次回退用户目录
        self._dialog_paths = DialogPathMemory()

        # AI 教学联动：默认本地答疑，可经环境变量接入远程后端
        self._ai = AITeacher()
        # 进行中的 AI 异步任务（task, signals, context）；既保活 Python 对象，
        # 又用于在结果回传前防重复点击、窗口关闭时断开信号回调。
        self._ai_pending = None

        # 当前激活画笔颜色（用于工具栏高亮），默认取调色板第一色
        self._active_color = _PALETTE[0]
        self._color_buttons = {}   # hex -> QPushButton
        # 当前背景主题（白板 / 黑板 / 护眼绿），取自场景，随文件载入同步
        self._active_bg = self.board.scene().background_color()
        self._bg_buttons = {}      # hex -> QPushButton

        self._build_toolbar()
        self._build_statusbar()
        self._install_shortcuts()

        # 工具栏状态联动：场景笔迹变化时刷新撤销/重做/清空按钮可用态
        self.board.scene().strokesChanged.connect(self._refresh_actions)
        # 背景变化（工具栏切换 / 载入 / 草稿恢复）同步工具栏与状态栏
        self.board.scene().backgroundChanged.connect(self._on_background_changed)
        self._refresh_color_buttons()
        self._refresh_actions()

        # 草稿自动保存（崩溃恢复）：笔迹变化标记脏，定时器周期原子落盘。
        # 完全增量：草稿写独立文件，仅复用 scene.to_dict()，不触碰任何既有功能；
        # 无显示环境下 QTimer 不触发，因此对所有 headless 测试零影响。
        self._drafts = DraftManager()
        self._draft_dirty = False
        self._draft_timer = QTimer(self)
        self._draft_timer.setInterval(DEFAULT_INTERVAL_MS)
        self._draft_timer.timeout.connect(self._autosave_draft)
        self._draft_timer.start()
        self.board.scene().strokesChanged.connect(self._mark_draft_dirty)
        # 背景主题也随白板文件 background 字段持久化（工具栏切换 / B 键 / 载入 /
        # 草稿恢复均经 backgroundChanged 信号）。此前草稿脏标记只挂 strokesChanged，
        # 仅切换背景而不落笔时不会被定时任务或退出保存写入：教师写完板书、自动保存
        # 草稿后再切到黑板投影，未再落笔就崩溃/断电，重启恢复出的仍是切换前的白底，
        # 与「草稿恢复与导出同源还原背景」的承诺不符。这里把背景变化一并收口到脏标记，
        # 使 scene.to_dict() 的任何持久状态变化都能触发草稿原子落盘（同色/非法色
        # 由 set_background 幂等拦截，不产生无谓磁盘写入）。
        self.board.scene().backgroundChanged.connect(self._mark_draft_dirty)

        # 视图变换（缩放 / 适应内容 / 复位）时同步刷新状态栏缩放百分比。
        # 使用 WhiteboardView 自有的 viewTransformChanged 信号：QGraphicsView
        # 本身并无 transformChanged 信号，旧实现用 try/except 连接该不存在属性，
        # 异常被静默吞掉，导致缩放后状态栏百分比长期停留在旧读数。
        self.board.viewTransformChanged.connect(self._update_status)

    # -- 工具栏 --
    def _build_toolbar(self):
        tb = QToolBar("工具", self)
        tb.setIconSize(QSize(28, 28))
        tb.setMovable(False)
        self.addToolBar(tb)

        # 颜色按钮
        for hex_color in _PALETTE:
            btn = QPushButton("")
            btn.setFixedSize(26, 26)
            btn.setStyleSheet(
                "background-color: %s; border: 1px solid #888;" % hex_color
            )
            btn.setToolTip("画笔颜色 %s" % hex_color)
            btn.clicked.connect(
                lambda _checked=False, c=hex_color: self._pick_color(c)
            )
            tb.addWidget(btn)
            self._color_buttons[hex_color] = btn

        tb.addSeparator()

        # 背景主题：白板 / 黑板 / 护眼绿。教学常用的一键切换，投影与长时间
        # 书写更舒适。切换时自动同步重着色橡皮笔迹并随白板文件持久化。
        tb.addWidget(self._label("背景"))
        for label, hex_color, text_color in BACKGROUND_THEMES:
            btn = QPushButton(label)
            btn.setFixedSize(38, 26)
            btn.setToolTip("切换背景：%s" % label)
            btn.clicked.connect(
                lambda _checked=False, c=hex_color: self._pick_background(c)
            )
            tb.addWidget(btn)
            self._bg_buttons[hex_color] = btn
        self._refresh_bg_buttons()

        tb.addSeparator()

        # 线宽
        tb.addWidget(self._label("线宽"))
        self._width = QSlider(Qt.Horizontal)
        self._width.setRange(1, 40)
        self._width.setValue(self.board.pen_width)
        self._width.setFixedWidth(120)
        self._width.valueChanged.connect(self._on_width)
        tb.addWidget(self._width)

        tb.addSeparator()

        # 橡皮擦
        self._eraser_act = self._add_action(tb, "橡皮擦", self._toggle_eraser)
        self._eraser_act.setCheckable(True)
        self._eraser_act.setToolTip("橡皮擦：以背景色覆盖擦除；右键点击任意笔迹可整条删除")

        # 荧光笔（高亮笔）：半透明叠加，强调关键结论/公式而不遮挡其下文字
        self._hl_act = self._add_action(tb, "荧光笔", self._toggle_highlighter)
        self._hl_act.setCheckable(True)
        self._hl_act.setToolTip(
            "荧光笔：半透明高亮笔，叠在板书上突出关键结论/公式，不遮挡其下文字"
        )

        # 几何形状（矩形 / 椭圆）：两点拖拽绘制规整图形，教学画坐标轴/示意图刚需。
        # 默认关闭（自由书写），与橡皮擦/荧光笔/激光笔/自然笔互斥。
        self._rect_act = self._add_action(tb, "矩形", self._toggle_rect)
        self._rect_act.setCheckable(True)
        self._rect_act.setToolTip("矩形：按住左键从起点拖到终点，画规整矩形（快捷键 R）")
        self._ellipse_act = self._add_action(tb, "椭圆", self._toggle_ellipse)
        self._ellipse_act.setCheckable(True)
        self._ellipse_act.setToolTip("椭圆：按住左键从起点拖到终点，画规整椭圆（快捷键 O）")

        tb.addSeparator()

        # 撤销 / 重做 / 清空
        self._undo_act = self._add_action(tb, "撤销", self.board.scene().undo)
        self._redo_act = self._add_action(tb, "重做", self.board.scene().redo)
        self._clear_act = self._add_action(tb, "清空", self._clear)

        tb.addSeparator()

        # 保存 / 载入 / 导出图片
        self._add_action(tb, "保存", self._save)
        self._add_action(tb, "载入", self._load)
        self._add_action(tb, "导出图片", self._export)
        self._export_hd_act = self._add_action(tb, "高清导出", self._export_hd)
        self._export_hd_act.setToolTip(
            "高清导出：以 2× 分辨率导出 PNG，矢量笔迹重新光栅化，边缘更平滑，适合投影/课件/打印"
        )
        self._export_svg_act = self._add_action(tb, "导出 SVG", self._export_svg)
        self._export_svg_act.setToolTip(
            "导出 SVG：矢量格式，无限缩放不失真、体积小，适合插入课件/论文/网页或二次编辑"
        )
        self._add_action(tb, "重置视图", self.board.reset_view)
        self._add_action(tb, "适应内容", self.board.fit_to_content)

        tb.addSeparator()

        # 书写辅助网格：可勾选的淡色参考线，帮助对齐与保持书写水平
        self._grid_act = self._add_action(tb, "网格", self._toggle_grid)
        self._grid_act.setCheckable(True)
        self._grid_act.setToolTip("书写辅助网格：淡淡的参考线，帮助对齐与保持书写水平")

        tb.addSeparator()

        # 自然笔（速度感知变宽）：开启后笔迹随书写速度变化粗细，模拟真实钢笔/毛笔手感
        self._natural_act = self._add_action(tb, "自然笔", self._toggle_natural)
        self._natural_act.setCheckable(True)
        self._natural_act.setToolTip(
            "自然笔：开启后笔迹随书写速度变化粗细（慢笔粗、快笔细），模拟真实钢笔/毛笔手感"
        )

        # 激光笔（演示指示点）：投影讲解时用红色光点指示重点，不留下任何笔迹
        self._laser_act = self._add_action(tb, "激光笔", self._toggle_laser)
        self._laser_act.setCheckable(True)
        self._laser_act.setToolTip(
            "激光笔：投影讲解时用红色光点指示重点，讲完即消失——不留下笔迹、"
            "不进入导出图片；开启后左键仅作指示、不再书写（快捷键 L）"
        )

        tb.addSeparator()

        # AI 教学联动：将当前白板内容作为上下文，向 AI 提问（后台线程执行）
        self._ai_act = self._add_action(tb, "AI 答疑", self._ask_ai)

        tb.addSeparator()

        # 帮助：课堂上随时查看快捷键与操作速查（F1 同效），无需查阅外部文档
        self._add_action(tb, "帮助", self._show_shortcut_help)

    def _build_statusbar(self):
        """在底部状态栏常驻一块「实时状态」标签，反映当前工具与白板概况。

        目的：课堂场景下教师常远离屏幕或经低分辨率投影授课，工具栏按钮的
        高亮（如颜色边框）不易察觉；状态栏以文字形式常驻展示
        「工具 / 颜色 / 线宽 / 笔迹数 / 可撤销/重做」，使书写状态一目了然。
        该标签仅做展示，不参与任何笔迹逻辑，对既有功能零侵入。
        """
        label = QLabel()
        label.setStyleSheet("padding: 0 8px;")
        # 右侧常驻部件，窗口缩放时保持可见
        self.statusBar().addPermanentWidget(label)
        self._status_label = label
        self._update_status()

    def _update_status(self):
        """根据当前画笔/橡皮擦/荧光笔状态与场景笔迹数，刷新状态栏文本。

        纯展示逻辑：读取 self.board / self._active_color / 场景计数，不做任何写操作，
        因此可安全地挂在 strokesChanged 信号链路上随笔迹变化自动刷新。
        """
        scene = self.board.scene()
        if self.board.is_laser_mode():
            tool = "激光笔"
            color_part = ""                      # 激光笔模式下颜色无意义，省略
        elif self.board.eraser:
            tool = "橡皮擦"
            color_part = ""                      # 橡皮擦模式下颜色无意义，省略
        elif self.board.is_shape_mode():
            tool = "矩形" if self.board.shape_mode == "rect" else "椭圆"
            color_part = " | 颜色 " + self._active_color
        elif self.board.highlighter:
            tool = "荧光笔"
            color_part = " | 颜色 " + self._active_color
        else:
            tool = "画笔"
            color_part = " | 颜色 " + self._active_color
        width_part = " | 线宽 %dpx" % self.board.pen_width
        grid_part = " | 网格 开" if self.board.is_grid_enabled() else " | 网格 关"
        natural_part = " | 自然笔 开" if self.board.variable_width else " | 自然笔 关"
        # 实时缩放百分比：屏幕像素 ↔ 场景坐标的缩放系数 ×100（默认 100%）。
        # 只读视图变换矩阵，不改变任何笔迹/状态，完全无副作用。
        scale = self.board.transform().m11()
        if not math.isfinite(scale) or scale <= 0.0:
            scale = 1.0
        zoom_part = " | 缩放 %d%%" % int(round(scale * 100.0))
        bg_label = next(
            (t[0] for t in BACKGROUND_THEMES if t[1].lower() == self._active_bg.lower()),
            "自定义",
        )
        bg_part = " | 背景 " + bg_label
        undo = "可撤销" if scene.can_undo() else "不可撤销"
        redo = "可重做" if scene.can_redo() else "不可重做"
        text = "工具：%s%s%s%s%s%s%s | 笔迹 %d 条 | %s | %s" % (
            tool, color_part, width_part, grid_part, natural_part, bg_part, zoom_part,
            scene.count(), undo, redo,
        )
        self._status_label.setText(text)

    def _label(self, text):
        from PySide6.QtWidgets import QLabel
        w = QLabel(text)
        w.setStyleSheet("padding: 0 4px;")
        return w

    def _add_action(self, tb, text, slot):
        act = QAction(text, self)
        act.triggered.connect(slot)
        tb.addAction(act)
        return act

    # -- 键盘快捷键 --
    def _install_shortcuts(self):
        """为常用操作绑定键盘快捷键，提升白板书写与编辑效率。

        仅使用 Qt 6.2.4 已具备的 QShortcut / QKeySequence 公共 API，
        兼容 Python 3.7。快捷键全部挂在主窗口（WindowShortcut 上下文），
        不影响既有工具栏按钮与鼠标书写流程。
        """
        def add(key, slot):
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.WindowShortcut)
            sc.activated.connect(slot)
            return sc

        scene = self.board.scene()
        add("Ctrl+Z", scene.undo)                       # 撤销
        add("Ctrl+Shift+Z", scene.redo)                 # 重做（Mac/通用）
        add("Ctrl+Y", scene.redo)                       # 重做（Windows 习惯）
        add("Ctrl+L", self._clear)                      # 清空
        add("E", lambda: self._toggle_eraser(not self.board.eraser))  # 橡皮擦开关
        add("Ctrl+S", self._save)                       # 保存
        add("Ctrl+O", self._load)                       # 载入
        # 画布缩放与复位（交互增强）：滚轮也可缩放，中键拖拽平移
        add("Ctrl++", lambda: self.board.zoomBy(1.1))           # 放大
        add("Ctrl+-", lambda: self.board.zoomBy(1.0 / 1.1))      # 缩小
        add("Ctrl+0", self.board.reset_view)                     # 复位视图
        add("Ctrl+F", self.board.fit_to_content)                 # 适应内容（一键总览整块板书）
        add("G", lambda: self._toggle_grid(not self.board.is_grid_enabled()))  # 网格开关
        add("H", lambda: self._toggle_highlighter(not self.board.highlighter))  # 荧光笔开关
        add("L", lambda: self._toggle_laser(not self.board.is_laser_mode()))  # 激光笔开关
        add("B", self._cycle_background)                 # 背景主题循环切换
        add("R", lambda: self._toggle_rect(not self._rect_act.isChecked()))  # 矩形工具
        add("O", lambda: self._toggle_ellipse(not self._ellipse_act.isChecked()))  # 椭圆工具
        add("F1", self._show_shortcut_help)             # 课堂快捷键/操作速查

    # -- 状态联动 --
    def _refresh_color_buttons(self):
        """高亮当前激活画笔颜色；橡皮擦激活时所有颜色按钮降亮。"""
        eraser_on = self.board.eraser
        for hex_color, btn in self._color_buttons.items():
            active = (not eraser_on) and (hex_color == self._active_color)
            if active:
                btn.setStyleSheet(
                    "background-color: %s; border: 3px solid #FFD54F;" % hex_color
                )
            else:
                btn.setStyleSheet(
                    "background-color: %s; border: 1px solid #888;" % hex_color
                )

    def _refresh_bg_buttons(self):
        """高亮当前背景主题按钮（含自定义背景时全部不高亮）。"""
        for hex_color, btn in self._bg_buttons.items():
            theme = next(
                (t for t in BACKGROUND_THEMES if t[1].lower() == hex_color.lower()),
                None,
            )
            label, _, text_color = theme if theme else ("?", "#000000", "#000000")
            active = hex_color.lower() == self._active_bg.lower()
            border = "3px solid #FFD54F" if active else "1px solid #888"
            btn.setStyleSheet(
                "background-color: %s; color: %s; border: %s;"
                % (hex_color, text_color, border)
            )
            btn.setText(label)

    # -- 背景主题 --
    @staticmethod
    def _visible_pen_color(bg_hex, pen_hex):
        """保证当前画笔色在背景上可见：对比度过低时换为该主题建议墨色。

        只影响「之后」的书写，不改已有笔迹。阈值 60（QColor.lightness 0~255）
        足以拦住「白底白笔 / 黑底黑笔」，又不会误伤红、蓝等彩色墨迹。
        """
        bg, pen = QColor(bg_hex), QColor(pen_hex)
        if not bg.isValid() or not pen.isValid():
            return pen_hex
        if abs(bg.lightness() - pen.lightness()) < 60:
            return "#FFFFFF" if bg.lightness() < 128 else "#1A1A1A"
        return pen_hex

    def _pick_background(self, hex_color):
        """切换背景主题：先保证墨迹可辨，再由场景完成重着色与持久化数据更新。"""
        new_pen = self._visible_pen_color(hex_color, self._active_color)
        if new_pen != self._active_color:
            # keep_tool=True：自动反相笔色不应把正在使用的橡皮擦等工具切掉
            self._pick_color(new_pen, keep_tool=True)
        # 场景发 backgroundChanged，_on_background_changed 统一同步工具/状态栏
        self.board.scene().set_background(hex_color)

    def _cycle_background(self):
        """快捷键 B：按 白板 → 黑板 → 护眼绿 顺序循环切换背景。"""
        current = self._active_bg.lower()
        for i, theme in enumerate(BACKGROUND_THEMES):
            if theme[1].lower() == current:
                hex_color = BACKGROUND_THEMES[(i + 1) % len(BACKGROUND_THEMES)][1]
                self._pick_background(hex_color)
                return
        self._pick_background(BACKGROUND_THEMES[0][1])

    def _on_background_changed(self, hex_color):
        """场景背景变化（工具栏 / 载入 / 草稿恢复）后同步按钮、笔色与状态栏。

        代码体检发现：工具栏切换背景时 _pick_background 会先经 _visible_pen_color
        保证当前笔色可辨，但「载入白板文件」与「草稿恢复」是由 scene.load_dict
        直接调用 set_background 改变背景，绕过了这一步——黑板模式下（笔色已自动
        反相为白）载入一份白板板书，笔色仍是白色，教师落笔完全看不见，且状态栏、
        颜色按钮都显示正常，排查困难；反向（白底黑笔载入黑板文件）同理。

        这里把「笔色可见性」统一收口到 backgroundChanged 信号：无论背景因何种
        途径改变，只要当前笔色与新背景对比不足，就自动换为该主题建议墨色，且
        用 keep_tool=True 只同步笔色与光标环、不改变当前工具。已有笔迹、序列化、
        撤销与 PNG/SVG 导出完全不受影响，与工具栏切换路径幂等。
        """
        self._active_bg = hex_color
        new_pen = self._visible_pen_color(hex_color, self._active_color)
        if new_pen != self._active_color:
            self._pick_color(new_pen, keep_tool=True)
        self._refresh_bg_buttons()
        self._update_status()

    def _refresh_actions(self):
        """根据场景状态启用/禁用 撤销 / 重做 / 清空 按钮。"""
        scene = self.board.scene()
        self._undo_act.setEnabled(scene.can_undo())
        self._redo_act.setEnabled(scene.can_redo())
        self._clear_act.setEnabled(scene.count() > 0)
        # 笔迹数/可撤销重做状态同时反映到状态栏（strokesChanged 会自动触发本方法）
        self._update_status()

    # -- 回调 --
    def _pick_color(self, hex_color, keep_tool=False):
        self.board.set_pen_color(hex_color, keep_tool=keep_tool)
        self._active_color = hex_color
        # 用户主动选色退出橡皮擦（橡皮与画笔颜色无关）；荧光笔保留——颜色即高亮色。
        # keep_tool=True（背景改变自动反相笔色）时按视图实际状态同步，不误退橡皮擦。
        self._eraser_act.setChecked(self.board.eraser if keep_tool else False)
        self._hl_act.setChecked(self.board.highlighter)
        self._sync_shape_buttons()
        self._refresh_color_buttons()
        self._update_status()

    def _on_width(self, value):
        self.board.set_pen_width(value)
        self._update_status()

    def _toggle_eraser(self, checked):
        self.board.set_eraser(checked)
        # 让工具栏勾选态与实际状态自洽（无论经按钮点击还是程序调用都一致）
        self._eraser_act.setChecked(self.board.eraser)
        # 橡皮擦与荧光笔互斥：开启橡皮擦时取消荧光笔勾选
        self._hl_act.setChecked(self.board.highlighter)
        # 视图层开启橡皮擦会退出激光笔，工具栏勾选态据此同步，避免「按钮仍勾选
        # 激光笔、实际已退出」的新不一致（与 _toggle_laser 的同步口径一致）。
        self._laser_act.setChecked(self.board.is_laser_mode())
        self._sync_shape_buttons()
        # 橡皮擦激活时取消颜色高亮，关闭时恢复
        self._refresh_color_buttons()
        self._update_status()

    def _toggle_highlighter(self, checked):
        """开启/关闭荧光笔（高亮笔），并同步工具栏勾选态与状态栏。"""
        self.board.set_highlighter(checked)
        self._hl_act.setChecked(self.board.highlighter)
        self._eraser_act.setChecked(self.board.eraser)
        # 视图层开启荧光笔会退出激光笔，同步工具栏激光按钮勾选态。
        self._laser_act.setChecked(self.board.is_laser_mode())
        self._sync_shape_buttons()
        self._refresh_color_buttons()
        self._update_status()

    def _toggle_grid(self, checked):
        """开启/关闭书写辅助网格，并同步工具栏勾选态与状态栏。"""
        self.board.set_grid_enabled(checked)
        self._grid_act.setChecked(self.board.is_grid_enabled())
        self._update_status()

    def _toggle_natural(self, checked):
        """开启/关闭自然笔（速度感知变宽），并同步工具栏勾选态与状态栏。"""
        self.board.set_variable_width(checked)
        self._natural_act.setChecked(self.board.variable_width)
        self._sync_shape_buttons()
        self._update_status()

    def _toggle_laser(self, checked):
        """开关激光笔：与橡皮擦/荧光笔互斥，并同步工具栏勾选态与状态栏。

        激光笔模式下左键只作指示、不书写，因此主动退出橡皮擦与荧光笔，
        避免出现「工具显示为橡皮擦却实际不擦除」的状态歧义。
        """
        self.board.set_laser_mode(bool(checked))
        if self.board.is_laser_mode():
            self.board.set_eraser(False)
            self.board.set_highlighter(False)
        self._laser_act.setChecked(self.board.is_laser_mode())
        self._eraser_act.setChecked(self.board.eraser)
        self._hl_act.setChecked(self.board.highlighter)
        self._sync_shape_buttons()
        self._refresh_color_buttons()
        self._update_status()

    # -- 几何形状工具 --
    def _sync_shape_buttons(self):
        """让矩形/椭圆按钮勾态与视图 shape_mode 一致，并与其它工具按钮互斥自洽。"""
        self._rect_act.setChecked(self.board.shape_mode == "rect")
        self._ellipse_act.setChecked(self.board.shape_mode == "ellipse")

    def _apply_shape_mode(self, mode):
        """切换到指定形状模式（或 mode=None 退出），统一同步所有工具按钮勾态。"""
        self.board.set_shape_mode(mode)
        # 视图层开启形状会退出橡皮擦/荧光笔/激光笔/自然笔，同步全部相关按钮
        self._rect_act.setChecked(self.board.shape_mode == "rect")
        self._ellipse_act.setChecked(self.board.shape_mode == "ellipse")
        self._eraser_act.setChecked(self.board.eraser)
        self._hl_act.setChecked(self.board.highlighter)
        self._laser_act.setChecked(self.board.is_laser_mode())
        self._natural_act.setChecked(self.board.variable_width)
        self._refresh_color_buttons()
        self._update_status()

    def _toggle_rect(self, checked):
        """矩形工具开关：勾选进入矩形模式，取消则回到自由书写。"""
        self._apply_shape_mode("rect" if checked else None)

    def _toggle_ellipse(self, checked):
        """椭圆工具开关：勾选进入椭圆模式，取消则回到自由书写。"""
        self._apply_shape_mode("ellipse" if checked else None)

    def _clear(self):
        self.board.scene().clear_all()

    # -- 草稿自动保存 / 崩溃恢复 --
    def _mark_draft_dirty(self):
        """场景笔迹一旦变化即标记草稿为脏，等待下次定时/退出保存。

        挂在 strokesChanged 上，因此书写、撤销、重做、精确擦除、清空、载入等所有
        改变板面的操作都会自动覆盖，无需在各处手工埋点。
        """
        self._draft_dirty = True

    def _autosave_draft(self):
        """把当前板面原子写入草稿；仅在「有变化」时才写，避免无谓磁盘 IO。

        空白板（含刚清空）则删除草稿，防止重启后恢复出无意义的空板/旧板书。
        保存失败被 DraftManager 内部吞掉并返回 False，绝不影响白板主流程。
        """
        if not self._draft_dirty:
            return
        scene = self.board.scene()
        if scene.count() > 0:
            self._drafts.save(scene.to_dict())
        else:
            self._drafts.clear()
        self._draft_dirty = False

    def restore_draft(self):
        """从草稿恢复板面（无交互，供测试与启动提示内部调用），成功返回 True。

        恢复失败（草稿损坏 / 内容非法）会清除坏草稿并安全返回 False，不抛异常、
        不改变当前板面——与「载入原子性」一致的防护口径。
        """
        board = self._drafts.load()
        if board is None:
            # 无草稿或草稿损坏/版本过期：无法恢复。顺手清理可能存在的坏草稿文件，
            # 实现自愈，避免其长期残留（无效草稿绝不会被误恢复到板面）。
            self._drafts.clear()
            return False
        try:
            self.board.scene().load_dict(board)
        except ValueError:
            self._drafts.clear()
            self._draft_dirty = False
            return False
        self._drafts.clear()
        self._draft_dirty = False
        # 恢复后自动总览板书：视图的缩放/平移此前从不随草稿复位，若崩溃前
        # 教师正放大讲解细节，重启恢复出的板书可能完全落在视口之外，看起来
        # 像「恢复失败」。fit_to_content 遵守 [10%, 800%] 软边界、空板退化为
        # reset_view，且只改视图变换，不触碰场景数据/序列化/撤销/导出。
        self.board.fit_to_content()
        self._update_status()
        return True

    def _prompt_restore_draft(self):
        """启动时检测草稿并询问是否恢复（仅真实启动流程调用，headless 测试不触发）。

        检测到有效草稿 -> 弹窗询问；确认则恢复，拒绝则清除草稿避免反复提示。
        无草稿时静默返回 False，不弹任何窗口。
        """
        info = self._drafts.info()
        if not info or info.get("stroke_count", 0) <= 0:
            return False
        when = info.get("saved_at") or "未知时间"
        answer = QMessageBox.question(
            self, "恢复草稿",
            "检测到上次未保存的板书草稿（%s，%d 条笔迹）。\n是否恢复？"
            % (when, info.get("stroke_count", 0)),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
        )
        if answer == QMessageBox.Yes:
            return self.restore_draft()
        # 教师选择不恢复：清除草稿，避免下次启动重复打扰
        self._drafts.clear()
        self._draft_dirty = False
        return False

    def closeEvent(self, event):
        """退出前补一次自动保存，覆盖「未到定时器触发就关闭窗口」的场景。"""
        # AI 后台任务仍在跑时断开结果槽，避免窗口销毁后仍弹窗打断退出；
        # 工作线程由全局线程池自行跑完并释放，不阻塞窗口关闭。
        if self._ai_pending is not None:
            self._ai_pending[1].answerReady.disconnect(self._on_ai_answer)
            self._ai_pending = None
        try:
            self._autosave_draft()
        except Exception:  # noqa: BLE001 —— 退出路径守卫，绝不让保存异常阻碍关闭
            pass
        super(MainWindow, self).closeEvent(event)

    def _save(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "保存白板", self._dialog_paths.start_path(DIALOG_ROLE_BOARD),
            "白板文件 (*.json)"
        )
        if not path:
            return
        # 与 PNG / SVG 导出一致：补齐 .json 后缀，避免「保存成功却因无后缀
        # 被载入对话框的 *.json 过滤器隐藏」；已带后缀时逐字零回归。
        path = ensure_board_extension(path)
        try:
            # 原子落盘：覆盖已有白板文件时，先写同目录临时文件再 os.replace，
            # 避免写入中途断电/磁盘满把教师先前保存的板书截断成坏文件。
            ok = atomic_write_text(path, self.board.scene().to_json())
        except (OSError, TypeError, ValueError) as e:
            QMessageBox.warning(self, "保存失败", str(e))
            return
        if not ok:
            QMessageBox.warning(self, "保存失败", "保存失败，请检查路径与权限。")
            return
        # 手动保存成功：记住路径（下次 Ctrl+S 直接覆盖同一文件）并清除草稿
        self._dialog_paths.remember(DIALOG_ROLE_BOARD, path)
        self._drafts.clear()
        self._draft_dirty = False

    def _load(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "载入白板", self._dialog_paths.start_path(DIALOG_ROLE_BOARD),
            BOARD_FILE_FILTER
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.board.scene().load_dict(data)
            # 载入成功后以文件为当前基线：记住路径、清除草稿并复位脏标记
            self._dialog_paths.remember(DIALOG_ROLE_BOARD, path)
            self._drafts.clear()
            self._draft_dirty = False
            # 载入后自动总览板书：此前只替换场景数据、不复位视图，教师在
            # 放大/平移状态下按 Ctrl+O 载入下一节课板书时，新板书可能完全
            # 落在视口之外，状态栏却显示「笔迹 N 条」，极易误判为载入失败。
            # 仅作用于视图变换（遵守缩放软边界、空板退化为复位），对场景
            # 笔迹、序列化、撤销栈、草稿与导出零侵入。
            self.board.fit_to_content()
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "载入失败", str(e))

    def _export(self):
        """将当前白板导出为 PNG 图片（原始分辨率，供课堂分享 / 留存）。"""
        self._export_with_scale(1.0, "导出白板图片")

    def _export_hd(self):
        """高清导出：以 2× 分辨率导出 PNG，矢量笔迹重新光栅化，边缘更平滑。

        适合投影大屏 / 插入课件 / 打印板书。与「导出图片」共用同一路径，仅传入
        2.0 的分辨率倍率；对笔迹数据、序列化、视图变换零侵入。
        """
        self._export_with_scale(2.0, "高清导出白板图片")

    def _export_svg(self):
        """导出 SVG 矢量图：无限缩放不失真，便于插入课件 / 论文 / 网页或二次编辑。"""
        path, _ = QFileDialog.getSaveFileName(
            self, "导出 SVG 矢量图", self._dialog_paths.start_path(DIALOG_ROLE_SVG),
            "SVG 矢量图 (*.svg)"
        )
        if not path:
            return
        if not path.lower().endswith(".svg"):
            path += ".svg"
        try:
            ok = self.board.export_svg(path)
        except Exception as e:  # noqa: BLE001 —— 捕获任何异常并提示，绝不影响白板主流程
            QMessageBox.warning(self, "导出失败", str(e))
            return
        if not ok:
            QMessageBox.warning(self, "导出失败", "SVG 保存失败，请检查路径与权限。")
            return
        self._dialog_paths.remember(DIALOG_ROLE_SVG, path)

    def _export_with_scale(self, scale, title):
        """导出实现：scale 为分辨率倍率，1.0 即原有「导出图片」行为。"""
        path, _ = QFileDialog.getSaveFileName(
            self, title, self._dialog_paths.start_path(DIALOG_ROLE_PNG),
            "PNG 图片 (*.png)"
        )
        if not path:
            return
        if not path.lower().endswith(".png"):
            path += ".png"
        try:
            ok = self.board.export_image(path, "PNG", scale=scale)
        except Exception as e:  # noqa: BLE001 —— 捕获渲染/保存过程中的任何异常并提示
            QMessageBox.warning(self, "导出失败", str(e))
            return
        if not ok:
            QMessageBox.warning(self, "导出失败", "图片保存失败，请检查路径与权限。")
            return
        self._dialog_paths.remember(DIALOG_ROLE_PNG, path)

    def _show_shortcut_help(self):
        """F1 / 工具栏「帮助」：弹出快捷键与课堂操作速查。

        纯展示：只读取 SHORTCUT_GROUPS 生成文本，不触碰笔迹、工具、视图或 AI 状态，
        因此对既有功能零侵入。headless 测试可 monkeypatch QMessageBox.information 捕获文本。
        """
        QMessageBox.information(self, "快捷键帮助", shortcut_help_text())

    def _ask_ai(self):
        """AI 教学联动入口：后台线程提问、主线程展示答疑，不阻塞课堂书写。

        配置 SMARTBOARD_AI_ENDPOINT 时远程请求最长可阻塞数秒；放进 QThreadPool
        后主窗口保持可书写/可交互，期间禁用本动作并显示状态栏提示，避免教师
        误以为无响应而重复点击。默认本地答疑内容逐字不变（零回归）。
        仍同时传入结构化白板，使本地答疑「板面感知」、远程请求带上 stats 上下文。
        """
        from PySide6.QtWidgets import QInputDialog

        question, ok = QInputDialog.getText(self, "AI 教学答疑", "请输入你的问题：")
        if not ok or not question.strip():
            return
        question = question.strip()
        board_dict = self.board.scene().to_dict()
        context = board_dict_to_text(board_dict)

        self._ai_act.setEnabled(False)
        self.statusBar().showMessage("正在向 AI 提问…")
        signals = _AISignals()
        signals.answerReady.connect(self._on_ai_answer)
        task = _AITask(self._ai, question, context, board_dict, signals)
        self._ai_pending = (task, signals, context)
        try:
            # QThreadPool.start 在 Qt 5/6 中返回 void（PySide6 为 None），
            # 线程池满时会自动排队，不会阻塞主线程。
            QThreadPool.globalInstance().start(task)
            return
        except RuntimeError:
            # 线程池不可用（极端情况）：同步兜底，保证答疑仍可用
            self._ai_pending = None
            answer = self._ai.ask(question, context, board=board_dict)
            self.statusBar().clearMessage()
            self._ai_act.setEnabled(True)
            QMessageBox.information(
                self, "AI 教学答疑",
                answer + "\n\n--- 白板快照 ---\n" + compact_context_for_display(context)
            )

    def _on_ai_answer(self, answer):
        """主线程槽：展示后台 AI 答疑结果，并解除防重复点击与状态栏提示。

        答案在前、白板快照在后；快照经 compact_context_for_display 收敛，
        避免长板书把 AI 结论挤出弹窗可视区（传给 AI 的完整 context 不变）。
        """
        pending = self._ai_pending
        self._ai_pending = None
        self._ai_act.setEnabled(True)
        self.statusBar().clearMessage()
        context = pending[2] if pending else ""
        QMessageBox.information(
            self, "AI 教学答疑",
            answer + "\n\n--- 白板快照 ---\n" + compact_context_for_display(context)
        )
