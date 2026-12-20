"""智学白板 SmartBoard —— 课堂快捷键 / 操作速查帮助 headless 测试。

运行：QT_QPA_PLATFORM=offscreen python3 tests/test_shortcut_help.py

覆盖：
- shortcut_help_text 纯函数：分组标题、全部键位、两列对齐、确定性、无副作用；
- 非法入参（None / 非序列 / 结构异常元素）安全兜底，绝不抛异常；
- 主窗口 F1 快捷键与工具栏「帮助」动作都能弹出完整速查文本；
- 「文档与实际绑定一致」：_install_shortcuts 注册的每个 QShortcut 键位都能在
  速查文本中找到（防止新增快捷键后忘记更新帮助）；
- 弹出帮助不改变任何笔迹 / 工具 / 视图状态（零侵入）。
"""

import os
import sys
import unittest
from unittest import mock

# 必须在 import PySide6 之前设定 offscreen 平台
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt, QPointF  # noqa: E402
from PySide6.QtGui import QShortcut, QAction  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from smartboard.main_window import (  # noqa: E402
    MainWindow, SHORTCUT_GROUPS, shortcut_help_text,
)
from smartboard.whiteboard import Stroke  # noqa: E402

# 全局唯一 QApplication，规避 offscreen 下构造 QGraphicsScene 段错误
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


def _norm_key(text):
    """把键位写法归一为「去空格、小写」，便于比对 Qt 与帮助文本的同一键位。"""
    return "".join(str(text).split()).lower()


def _documented_keys(text):
    """从速查文本中提取所有键位（形如「Ctrl + Z」「E」「F1」）。"""
    keys = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("【") or stripped.startswith("智学"):
            continue
        # 条目行形如「Ctrl + Z            撤销」；用两个及以上空格切分两列
        parts = stripped.split("  ")
        head = parts[0].strip()
        if not head:
            continue
        # 一个条目可能含多个等价键位（如「Ctrl + Shift + Z / Ctrl + Y」）
        for one in head.split("/"):
            k = _norm_key(one)
            if k:
                keys.add(k)
    return keys


class ShortcutHelpTextTest(unittest.TestCase):
    """纯文本渲染函数：内容完整、确定性、无副作用、非法入参兜底。"""

    def test_all_group_titles_present(self):
        text = shortcut_help_text()
        for title, _ in SHORTCUT_GROUPS:
            self.assertIn("【%s】" % title, text)

    def test_all_registered_keys_documented(self):
        text = shortcut_help_text()
        for _, items in SHORTCUT_GROUPS:
            for key, desc in items:
                self.assertIn(key, text)
                self.assertIn(desc, text)

    def test_deterministic_and_no_mutation(self):
        import copy
        groups = copy.deepcopy(SHORTCUT_GROUPS)
        first = shortcut_help_text(groups)
        second = shortcut_help_text(groups)
        self.assertEqual(first, second)
        self.assertEqual(groups, SHORTCUT_GROUPS)  # 入参未被修改

    def test_two_column_alignment(self):
        text = shortcut_help_text((("组", (("K", "说明"), ("LONGKEY", "另一说明"))),))
        lines = [l for l in text.splitlines()
                 if l.strip() and not l.startswith("【") and l.startswith("  ")]
        self.assertEqual(len(lines), 2)
        # 两个条目的说明列起点一致（按最长键位补齐）
        self.assertEqual(lines[0].index("说明"), lines[1].index("另一说明"))

    def test_invalid_inputs_safe(self):
        self.assertIn("速查", shortcut_help_text(None))
        self.assertIn("速查", shortcut_help_text(123))
        self.assertIn("速查", shortcut_help_text([]))
        self.assertIn("速查", shortcut_help_text((("组", None),)))
        self.assertIn("速查", shortcut_help_text((("坏元素",), (1, 2))))
        self.assertIn("（暂无）", shortcut_help_text((("空组", ()),)))


class ShortcutHelpWindowTest(unittest.TestCase):
    """主窗口 F1 / 帮助按钮：可触发、内容完整、与实际绑定一致、零侵入。"""

    def setUp(self):
        self.win = MainWindow()

    def tearDown(self):
        self.win.close()

    def _capture_dialog(self):
        """monkeypatch 弹窗，返回 (调用次数, 标题, 文本)。"""
        calls = []

        def fake(parent, title, text, *args, **kwargs):
            calls.append((title, text))

        patcher = mock.patch(
            "smartboard.main_window.QMessageBox.information", side_effect=fake
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    def test_f1_shortcut_registered_and_shows_help(self):
        keys = {sc.key().toString() for sc in self.win.findChildren(QShortcut)}
        self.assertIn("F1", keys)
        calls = self._capture_dialog()
        sc = next(s for s in self.win.findChildren(QShortcut)
                  if s.key().toString() == "F1")
        sc.activated.emit()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "快捷键帮助")
        self.assertEqual(calls[0][1], shortcut_help_text())

    def test_toolbar_help_action_shows_help(self):
        actions = {a.text(): a for a in self.win.findChildren(QAction)}
        self.assertIn("帮助", actions)
        calls = self._capture_dialog()
        actions["帮助"].trigger()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1], shortcut_help_text())

    def test_help_documents_every_installed_shortcut(self):
        """实际注册的每个快捷键都必须出现在帮助文本里（防文档漂移）。"""
        documented = _documented_keys(shortcut_help_text())
        for sc in self.win.findChildren(QShortcut):
            key = _norm_key(sc.key().toString())
            # Qt 对 F1 等键的 toString 即 "F1"；组合键去空格后比对
            self.assertIn(key, documented, "快捷键未在帮助中登记：%s" % key)

    def test_showing_help_does_not_change_board_state(self):
        scene = self.win.board.scene()
        scene.add_stroke(Stroke("#1A1A1A", 4, [QPointF(0, 0), QPointF(10, 10)]))
        before_count = scene.count()
        before_color = self.win._active_color
        before_tool = self.win.board.eraser
        before_scale = self.win.board.transform().m11()

        self._capture_dialog()
        self.win._show_shortcut_help()

        self.assertEqual(scene.count(), before_count)
        self.assertEqual(self.win._active_color, before_color)
        self.assertEqual(self.win.board.eraser, before_tool)
        self.assertEqual(self.win.board.transform().m11(), before_scale)


if __name__ == "__main__":
    unittest.main()
