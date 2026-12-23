"""AI 答疑异步化专项测试（headless，QT_QPA_PLATFORM=offscreen）。

覆盖：
- 远程后端慢响应时 _ask_ai 立即返回、主线程可继续书写（不阻塞 UI）；
- 结果经信号回到主线程并展示，期间禁用按钮 + 状态栏提示、完成后恢复；
- 远程不可达时降级本地答疑，不崩溃；
- 本地模式（无 endpoint）异步结果与旧版逐字一致（零回归）；
- _AITask 异常兜底、窗口关闭时机智断开回调，不弹窗。

兼容：Python 3.7 / PySide6 6.2.4（仅标准库 + Qt 公共 API）。
"""

import json
import os
import sys
import tempfile
import threading
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault(
    "SMARTBOARD_DRAFT_DIR", tempfile.mkdtemp(prefix="smartboard_ai_async_draft_")
)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox  # noqa: E402
try:
    from unittest.mock import patch
except ImportError:  # Python 3.7 也应具备，保留显式兜底
    from mock import patch

from smartboard.ai_link import AITeacher, board_dict_to_text  # noqa: E402
from smartboard.main_window import MainWindow, _AISignals, _AITask  # noqa: E402
from smartboard.whiteboard import Stroke  # noqa: E402

_APP = QApplication.instance() or QApplication([])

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


class _SlowAIHandler(object):
    """极简本地 HTTP 后端：延时后返回 {"answer": ...}。"""

    delay = 0.4
    answer = "远程答疑：请按步骤推导并注意符号变化。"

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length:
            self.rfile.read(length)
        time.sleep(self.delay)
        body = json.dumps({"answer": self.answer}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass


def _start_backend(delay):
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Handler(_SlowAIHandler, BaseHTTPRequestHandler):
        pass

    Handler.delay = delay
    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.daemon = True
    thread.start()
    return server, "http://127.0.0.1:%d/ai" % server.server_port


def _pump_until(condition, timeout=5.0):
    """在主线程运行事件循环直到 condition 成立（或超时）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        _APP.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    _APP.processEvents()
    return condition()


class TestAIAsync(unittest.TestCase):
    def setUp(self):
        self._proxy_env = {
            k: os.environ.pop(k)
            for k in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY")
            if k in os.environ
        }
        self._windows = []
        self._servers = []

    def tearDown(self):
        for win in self._windows:
            try:
                win.close()
            except Exception:
                pass
        _APP.processEvents()
        for server in self._servers:
            server.shutdown()
            server.server_close()
        os.environ.update(self._proxy_env)
        gc.collect()

    def _make_window(self, endpoint=None):
        win = MainWindow()
        win._ai = AITeacher(endpoint=endpoint)
        self._windows.append(win)
        return win

    def _make_backend(self, delay=0.4):
        server, url = _start_backend(delay)
        self._servers.append(server)
        return url

    def test_remote_slow_response_does_not_block_ui(self):
        url = self._make_backend(delay=0.45)
        win = self._make_window(endpoint=url)
        scene = win.board.scene()
        scene.add_stroke(Stroke("#1A1A1A", 4, _points()))
        before = scene.count()

        dialogs = []
        with patch.object(QInputDialog, "getText", return_value=("总结", True)), \
                patch.object(QMessageBox, "information",
                             side_effect=lambda parent, title, text: dialogs.append(text)):
            t0 = time.time()
            win._ask_ai()
            elapsed = time.time() - t0

            # 关键断言：远程后端睡 0.45s，_ask_ai 必须立即返回
            self.assertLess(elapsed, 0.2, "AI 提问阻塞了主线程 %.3fs" % elapsed)
            self.assertFalse(win._ai_act.isEnabled(), "提问期间应防止重复点击")
            self.assertEqual(win.statusBar().currentMessage(), "正在向 AI 提问…")
            self.assertEqual(len(dialogs), 0)

            # 等待期间主线程仍可书写/刷新（UI 未冻结）
            scene.add_stroke(Stroke("#E53935", 4, _points(20)))
            self.assertEqual(scene.count(), before + 1)
            self.assertTrue(win._status_label.text().startswith("工具："))

            reached = _pump_until(lambda: win._ai_pending is None)
            self.assertTrue(reached, "AI 异步结果未在限定时间内回传")
            _APP.processEvents()

        self.assertEqual(len(dialogs), 1)
        self.assertIn("[远程 AI 答疑]", dialogs[0])
        self.assertIn("远程答疑：请按步骤推导", dialogs[0])
        self.assertIn("--- 白板快照 ---", dialogs[0])
        self.assertTrue(win._ai_act.isEnabled())
        self.assertEqual(win.statusBar().currentMessage(), "")

    def test_remote_unavailable_degrades_to_local(self):
        win = self._make_window(endpoint="http://127.0.0.1:1/ai")
        win.board.scene().add_stroke(Stroke("#1A1A1A", 4, _points()))
        dialogs = []
        with patch.object(QInputDialog, "getText", return_value=("总结", True)), \
                patch.object(QMessageBox, "information",
                             side_effect=lambda parent, title, text: dialogs.append(text)):
            win._ask_ai()
            self.assertTrue(_pump_until(lambda: win._ai_pending is None))
            _APP.processEvents()
        self.assertEqual(len(dialogs), 1)
        self.assertIn("已回退本地答疑", dialogs[0])
        self.assertIn("[本地教学助手]", dialogs[0])
        self.assertTrue(win._ai_act.isEnabled())

    def test_local_mode_matches_legacy_answer(self):
        win = self._make_window(endpoint=None)
        win.board.scene().add_stroke(Stroke("#1A1A1A", 4, _points()))
        board = win.board.scene().to_dict()
        expected = AITeacher().ask("总结", board_dict_to_text(board), board=board)

        dialogs = []
        with patch.object(QInputDialog, "getText", return_value=("总结", True)), \
                patch.object(QMessageBox, "information",
                             side_effect=lambda parent, title, text: dialogs.append(text)):
            win._ask_ai()
            self.assertTrue(_pump_until(lambda: win._ai_pending is None))
            _APP.processEvents()
        self.assertEqual(len(dialogs), 1)
        self.assertEqual(dialogs[0], expected + "\n\n--- 白板快照 ---\n" + board_dict_to_text(board))

    def test_ai_task_exception_is_reported_not_silent(self):
        class BrokenTeacher(object):
            def ask(self, *args, **kwargs):
                raise RuntimeError("boom")

        received = []
        signals = _AISignals()
        signals.answerReady.connect(lambda text: received.append(text))
        task = _AITask(BrokenTeacher(), "总结", "", {}, signals)
        from PySide6.QtCore import QThreadPool
        QThreadPool.globalInstance().start(task)
        self.assertTrue(_pump_until(lambda: bool(received)))
        self.assertIn("AI 答疑异常", received[0])
        self.assertIn("boom", received[0])

    def test_close_with_pending_task_does_not_popup(self):
        url = self._make_backend(delay=0.3)
        win = self._make_window(endpoint=url)
        win.board.scene().add_stroke(Stroke("#1A1A1A", 4, _points()))
        dialogs = []
        with patch.object(QInputDialog, "getText", return_value=("总结", True)), \
                patch.object(QMessageBox, "information",
                             side_effect=lambda parent, title, text: dialogs.append(text)):
            win._ask_ai()
            self.assertIsNotNone(win._ai_pending)
            win.close()
            _APP.processEvents()
            time.sleep(0.4)
            _APP.processEvents()
        self.assertEqual(len(dialogs), 0, "窗口关闭后不应再弹出 AI 答疑框")
        self.assertIsNone(win._ai_pending)

    def test_canceled_input_dialog_does_not_start_task(self):
        url = self._make_backend(delay=0.1)
        win = self._make_window(endpoint=url)
        with patch.object(QInputDialog, "getText", return_value=("", False)), \
                patch.object(QMessageBox, "information") as msg:
            win._ask_ai()
            _APP.processEvents()
        self.assertIsNone(win._ai_pending)
        self.assertTrue(win._ai_act.isEnabled())
        msg.assert_not_called()


def _points(offset=0):
    from PySide6.QtCore import QPointF
    return [QPointF(10 + offset, 10), QPointF(60 + offset, 10), QPointF(60 + offset, 60)]


if __name__ == "__main__":
    unittest.main()
