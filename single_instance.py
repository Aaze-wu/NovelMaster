"""单实例守卫：原子判定「我是不是唯一的那一个」，并把已经跑着的实例叫回前台。

为什么它待在仓库根、而不是 ``enm/`` 里：``enm/__init__.py`` 一被导入就会连带导入
``enm/constants.py``，而后者在**导入期**就做旧数据目录迁移、建目录等副作用。
单实例判定必须早于这些副作用（否则第二个进程在退出前已经动过共享目录了），
所以本模块只依赖标准库 + PyQt5 的 ``QtNetwork``，绝不 import ``enm``。

两道机制各司其职：

* **Win32 命名互斥体**：原子地回答「是不是已经有一个活着的实例」。互斥体归内核所有，
  进程怎么死（崩溃 / 被结束）都由内核回收，不存在需要手工清理、也可能被误留的锁文件。
  名字带 ``Local\\`` 前缀 ⇒ 作用域就是**当前登录会话**，两个用户各跑各的不互相干扰。
* **``QLocalServer`` 命名管道**：后启动的那一个靠它把「有人又点了一次」告诉先启动的实例。
  Windows 上命名管道随最后一个句柄一起消失，不会像 Unix socket 文件那样残留。
  通道里可以带一行命令：旧式 ``activate`` 只唤回窗口；``{"action": "open", "path": ...}``
  让主实例顺手把文件打开（注册「打开方式」后双击第二个文件走的就是这条路）。

**发行版和开发运行刻意用两套名字**：调用方按「是不是冻结/编译过的可执行文件」在
``APP_ID`` 与 ``APP_ID_DEV`` 之间二选一（见 ``NovelMaster.main``）。判别键是
「冻结与否」，**不是 ``DEBUG_MODE``** —— 正式安装包也常常不带 ``--debug`` 启动，
拿它当判据会让发行版落进开发通道。两套名字 ⇒ 互斥体与管道都不同 ⇒ 一边 `python
NovelMaster.py` 一边开着装好的发行版时，两个进程都活着（这是要的行为，不是漏判）。

用法（顺序有讲究，见各方法注释）::

    guard = SingleInstance()
    if not guard.claim():          # 纯 ctypes，不创建任何 Qt 对象
        guard.wake_primary()       # 只能拿到 QLocalSocket，不需要 QCoreApplication
        sys.exit(0)
    app = QApplication(sys.argv)   # 互斥体判定之后才建 QApplication
    guard.serve(window.restore_and_activate)   # 管道在 QApplication 之后才开
"""

import ctypes
import inspect
import json
import sys
import time

APP_ID = "NovelMaster"

#: 开发运行的通道名（发行版用上面的 ``APP_ID``）。名字不同 ⇒ 互斥体、管道
#: 都不同 ⇒ 「一边跑脚本一边开着装好的发行版」互不影响（见 ``NovelMaster.main``）。
#: 这里只提供常量，用哪个由调用方按「是否冻结成可执行文件」决定 —— 本模块
#: 不 import ``enm``，也就不该去猜 ``DEBUG_MODE``（正式安装包也常常不带 --debug）。
APP_ID_DEV = "NovelMaster-dev"

#: ``CreateMutexW`` 通过 ``GetLastError`` 报告「同名互斥体已经存在」
_ERROR_ALREADY_EXISTS = 183

_IS_WINDOWS = sys.platform == "win32"

if _IS_WINDOWS:
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
    _kernel32.CreateMutexW.restype = ctypes.c_void_p
    _kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    _kernel32.CloseHandle.restype = ctypes.c_int
    _kernel32.GetCurrentProcessId.restype = ctypes.c_ulong
    _kernel32.ProcessIdToSessionId.argtypes = (
        ctypes.c_ulong,
        ctypes.POINTER(ctypes.c_ulong),
    )
    _kernel32.ProcessIdToSessionId.restype = ctypes.c_int
else:  # pragma: no cover - 目标平台是 Windows，其余平台走管道探活的退路
    _kernel32 = None


def session_id():
    """当前进程所在的登录会话号（拿不到就返回 0）。"""
    if not _IS_WINDOWS:
        return 0
    sid = ctypes.c_ulong(0)
    try:
        ok = _kernel32.ProcessIdToSessionId(
            _kernel32.GetCurrentProcessId(), ctypes.byref(sid)
        )
    except Exception:  # noqa: BLE001 - 取不到就当 0，不影响同会话内互斥
        return 0
    return sid.value if ok else 0


def _accepts_payload(callback):
    """回调能不能接住一个 payload 参数（兼容只写 ``def activate():`` 的旧回调）"""
    try:
        params = inspect.signature(callback).parameters
    except (TypeError, ValueError):
        # 拿不到签名就按「能接」处理：真接不住时宁可让调用方看见报错
        return True
    for param in params.values():
        if param.kind in (param.POSITIONAL_ONLY,
                          param.POSITIONAL_OR_KEYWORD,
                          param.VAR_POSITIONAL):
            return True
    return False


class SingleInstance:
    """单实例判定 + 唤醒通道。

    生命周期约定：一个进程只建一个，并且要活到进程退出（管道与互斥体都挂在它身上）。
    """

    def __init__(self, app_id=APP_ID):
        self.app_id = app_id
        self.is_primary = False
        self._mutex = None
        self._server = None
        self._activate = None
        self._connections = []
        # 每个连接各攒各的输入：数据可能分几次到，一行收齐才解析
        self._buffers = {}
        self._delivered = {}
        self._wants_payload = False

    # ------------------------------------------------------------------
    # 命名
    # ------------------------------------------------------------------
    def _mutex_name(self):
        # Local\ ⇒ 会话局部命名空间，天然做到「当前用户会话内唯一」
        return "Local\\%s-single-instance" % self.app_id

    def _pipe_name(self):
        # 命名管道是机器全局的，所以把会话号拼进名字，避免多用户共用一个名字。
        # （互斥体把不同用户的实例分成两拨，管道名也必须跟着分开。）
        return "%s-single-instance-%d" % (self.app_id, session_id())

    # ------------------------------------------------------------------
    # 阶段一：判定
    # ------------------------------------------------------------------
    def claim(self):
        """判定本进程是不是主实例，返回 ``True`` 表示「由我来当主实例」。

        这一步**不创建任何 Qt 对象**，因此可以安全地放在 ``QApplication``
        和数据目录迁移之前。
        """
        if _IS_WINDOWS:
            self._mutex = _kernel32.CreateMutexW(None, 0, self._mutex_name())
            if not self._mutex:
                # 连互斥体都建不出来（理论上不会发生）：宁可让人打开程序，
                # 也不要变成「双击了没反应」。
                self.is_primary = True
                return True
            self.is_primary = ctypes.get_last_error() != _ERROR_ALREADY_EXISTS
            return self.is_primary
        # 非 Windows：没有等价的原子原语，退化成「管道名字有没有人在听」
        self.is_primary = not self._pipe_alive()
        return self.is_primary

    def _pipe_alive(self):
        from PyQt5.QtNetwork import QLocalSocket

        sock = QLocalSocket()
        sock.connectToServer(self._pipe_name())
        alive = bool(sock.waitForConnected(200))
        sock.abort()
        return alive

    # ------------------------------------------------------------------
    # 阶段二：主实例开启管道（必须在 QApplication 建好之后调用）
    # ------------------------------------------------------------------
    def serve(self, activate):
        """开启命名管道；每收到一条命令就调用 ``activate(payload)``。

        ``activate`` 是「把窗口叫回前台」的回调：能接参数时收到解析后的命令字典
        （``{"action": "activate"}`` 或 ``{"action": "open", "path": "..."}``）；
        只写了无参签名的旧回调照旧不带参数调用。客户端连上来却什么都没写就断开时，
        退回老语义「连接本身即激活」，保证旧版本客户端也能叫醒新版本主实例。
        """
        from PyQt5.QtNetwork import QLocalServer

        self._activate = activate
        self._wants_payload = _accepts_payload(activate)
        server = QLocalServer()
        # 主实例是新起的：清掉可能残留的 socket 文件（Windows 上是空操作，
        # 命名管道随进程消失，不会残留）。
        server.removeServer(self._pipe_name())
        if not server.listen(self._pipe_name()):
            server = None
            return False
        server.newConnection.connect(self._on_new_connection)
        self._server = server
        return True

    def _on_new_connection(self):
        while True:
            conn = self._server.nextPendingConnection()
            if conn is None:
                break
            self._connections.append(conn)
            self._buffers[conn] = bytearray()
            self._delivered[conn] = False
            conn.readyRead.connect(lambda c=conn: self._drain(c))
            conn.disconnected.connect(lambda c=conn: self._on_disconnected(c))
            # 数据可能已经跟着连接一起到了，也可能等会儿才来（readyRead）
            self._drain(conn)

    def _on_disconnected(self, conn):
        # 断开前把最后一点缓冲读完；一行都没收到的连接按「连接即激活」处理
        self._drain(conn, flush=True)
        if conn in self._delivered and not self._delivered[conn]:
            self._deliver({"action": "activate"})
        self._forget(conn)

    def _drain(self, conn, flush=False):
        try:
            data = bytes(conn.readAll())
        except RuntimeError:  # 连接已经被删掉了
            return
        buf = self._buffers.get(conn)
        if buf is None:
            return
        if data:
            buf.extend(data)
        while True:
            idx = buf.find(b"\n")
            if idx < 0:
                break
            line = bytes(buf[:idx])
            del buf[:idx + 1]
            if line.strip():
                self._deliver(self._parse_message(line))
                self._delivered[conn] = True
        if flush and buf.strip():
            # 客户端没带换行就断了：最后这点也算一条命令
            line = bytes(buf)
            buf.clear()
            self._deliver(self._parse_message(line))
            self._delivered[conn] = True

    @staticmethod
    def _parse_message(raw):
        """解析一行命令；认不出来的内容一律当成普通的「叫回窗口」"""
        text = raw.decode("utf-8", "replace").strip()
        if not text or text == "activate":
            return {"action": "activate"}
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            return {"action": "activate"}
        if isinstance(data, dict) and isinstance(data.get("action"), str):
            return data
        return {"action": "activate"}

    def _deliver(self, payload):
        if self._activate is None:
            return
        if self._wants_payload:
            self._activate(payload)
        else:
            self._activate()

    def _forget(self, conn):
        if conn in self._connections:
            self._connections.remove(conn)
        self._buffers.pop(conn, None)
        self._delivered.pop(conn, None)
        conn.deleteLater()

    # ------------------------------------------------------------------
    # 阶段三：从进程唤醒主实例
    # ------------------------------------------------------------------
    def wake_primary(self, timeout_ms=1500, open_path=None):
        """把「有人又启动了本程序」告诉主实例，返回是否送达。

        ``open_path`` 为空时只唤回窗口（老行为）；给了路径就请主实例顺手打开它。
        主实例从 ``claim()`` 到 ``serve()`` 之间有一小段管道还没开的空隙
        （中间要建 ``QApplication``），所以这里按 ``timeout_ms`` 重试，
        既覆盖这段空隙，也覆盖「用户连点两下」的情况。
        """
        from PyQt5.QtNetwork import QLocalSocket

        if open_path:
            message = json.dumps({"action": "open", "path": str(open_path)})
        else:
            message = "activate"
        data = (message + "\n").encode("utf-8")

        deadline = time.monotonic() + timeout_ms / 1000.0
        while True:
            sock = QLocalSocket()
            sock.connectToServer(self._pipe_name())
            if sock.waitForConnected(200):
                sock.write(data)
                sock.flush()
                sock.waitForBytesWritten(300)
                sock.disconnectFromServer()
                return True
            sock.abort()
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.1)

    # ------------------------------------------------------------------
    # 收尾
    # ------------------------------------------------------------------
    def close(self):
        """释放命名管道与互斥体（进程正常退出时由内核兜底，这里只是干净一些）。"""
        if self._server is not None:
            try:
                self._server.close()
            except RuntimeError:
                pass
            self._server = None
        for conn in list(self._connections):
            self._forget(conn)
        if self._mutex:
            _kernel32.CloseHandle(self._mutex)
            self._mutex = None
        self.is_primary = False
