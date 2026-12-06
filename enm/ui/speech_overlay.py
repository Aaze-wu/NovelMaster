# -*- coding: utf-8 -*-
"""朗读浮窗：置顶的「桌面歌词」式小窗。

主窗口底部那条朗读条（:mod:`enm.ui.tts_bar`）只在主窗口里看得见——窗口最小化、
收进托盘、或者被别的窗口盖住之后，正在读哪一句就完全不知道了。这个浮窗补的就是
这一段：一个**独立**的无边框置顶小窗，显示当前这句（可切换成带上前一句 / 后一句），
外加「上一句 / 暂停|继续 / 下一句」三个按钮。

改之前先看清几条实现上的规矩：

* 它是**独立顶层窗口**（``parent=None`` + ``Qt.Tool``）。挂成主窗口的子窗口时，主窗口
  一收进托盘，浮窗会跟着不见——那就白做了。代价是生命周期得自己管：主窗口真退出时
  显式关掉它，并设 ``WA_QuitOnClose=False``，免得关掉浮窗被当成「最后一个窗口关了」
  而退出整个程序。
* 拖动是自己算的（``event.globalPos()`` 减窗口左上角）：无边框窗口没有系统标题栏可拖。
  PyQt5 没有 ``globalPosition()``（那是 Qt6 的接口）。
* 透明度走 ``setWindowOpacity()``，**不要**用 ``QGraphicsOpacityEffect``——后者会把文字
  一起做成半透明贴图，调低之后字直接糊成一团。
* 「鼠标穿透」必须用窗口标志 ``Qt.WindowTransparentForInput``。``WA_TransparentForMouseEvents``
  只管「同一个窗口里的子控件」，管不到「点穿到别的程序」，两者一起设才干净。开了穿透
  之后用户点不到浮窗，所以这个开关必须在主窗口菜单里也能关（浮窗自己的右键菜单也留一份）。
* **穿透要自己改原生样式**（见 :func:`set_native_click_through`）。Qt 5 的 Windows
  后端在 ``setWindowFlags`` 里只会**加上** ``WS_EX_TRANSPARENT``，从不判断「该去掉
  了」，于是把标志位去掉之后 Qt 认为不穿透、系统仍然穿透：窗口点不到、拖不动，看着
  就是「关掉穿透没恢复」。反过来，因为关的时候绕过 Qt 改了原生样式，Qt 内部还认为
  「已穿透」，**再打开又会失效** —— 两个方向都得写原生。附带一条易踩的顺序：
  ``WA_TransparentForMouseEvents`` 还开着时 ``setWindowFlag(…, False)`` 是**空操作**
  （Qt 会把标志位再并回去），所以必须先清属性、再清标志。
* 样式表由 :func:`enm.ui.theme_qss.build_style_sheet` 现算：Qt 样式表不继承，只给浮窗写
  几条自己的规则而不带通用规则的话，按钮会退回 Qt 默认的浅色样式。
* 这里**不做**任何业务判断（跟朗读条一样）：按钮只发信号，由主窗口决定读什么、存什么。
"""

import ctypes
import sys

from PyQt5.QtCore import QPoint, QRect, Qt, pyqtSignal
from PyQt5.QtGui import QGuiApplication
from PyQt5.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QMenu,
                             QPushButton, QVBoxLayout, QWidget)

from .. import i18n
from ..managers.theme import derive_missing
from .theme_qss import build_style_sheet

#: 浮窗默认宽度（像素）：留够一行中文，又不至于横跨半个屏幕
WIDTH_DEFAULT = 560
WIDTH_MIN = 280
WIDTH_MAX = 1200

#: 正文字号范围（像素）。上限给得高一点，躺着看的时候确实需要很大的字
FONT_SIZE_DEFAULT = 20
FONT_SIZE_MIN = 11
FONT_SIZE_MAX = 44
FONT_SIZE_STEP = 2

#: 窗口不透明度（百分比）。下限不给 0：全透明等于浮窗丢了，用户还得去菜单里找回来
OPACITY_DEFAULT = 90
OPACITY_MIN = 30
OPACITY_MAX = 100
OPACITY_STEP = 10

#: 调字号 / 透明度时用到的键（右键菜单与主窗口菜单共用）
CONTEXT_KEY = "menu.tts_overlay_context"
CLICK_THROUGH_KEY = "menu.tts_overlay_click_through"
FONT_UP_KEY = "menu.tts_overlay_font_up"
FONT_DOWN_KEY = "menu.tts_overlay_font_down"
OPACITY_UP_KEY = "menu.tts_overlay_opacity_up"
OPACITY_DOWN_KEY = "menu.tts_overlay_opacity_down"
CLOSE_KEY = "tts.overlay.close"

#: 设置窗口的字段标签
SETTINGS_LABEL_KEYS = {
    "font_size": "tts.overlay.field_font_size",
    "width": "tts.overlay.field_width",
    "opacity": "tts.overlay.field_opacity",
    "context": "tts.overlay.field_context",
    "click_through": "tts.overlay.field_click_through",
}

# ---- Win32 扩展窗口样式（穿透要自己同步到原生，见 set_native_click_through）----
_GWL_EXSTYLE = -20
_WS_EX_TRANSPARENT = 0x00000020
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020


def set_native_click_through(widget, enabled):
    """直接改原生窗口的 ``WS_EX_TRANSPARENT``，返回是否改成功。

    **开和关都得自己来**，两边各有一个坑：

    * 关：Qt 5 的 Windows 后端（``QWindowsWindow::setWindowFlags``）只会把
      ``WS_EX_LAYERED | WS_EX_TRANSPARENT`` **或进**样式表，没有反方向的清理
      分支。于是 ``setWindowFlag(Qt.WindowTransparentForInput, False)`` 在 Qt
      内部看着成功了，系统层面什么都没变 —— 实测 ``GetWindowLongW(GWL_EXSTYLE)``
      前后都是 ``0x800a8``，用户点不到浮窗。
    * 开：因为关的时候是绕过 Qt 改的，Qt 内部依然认为「穿透 = 已开启」。再调
      ``setWindowFlag(..., True)`` 时 Qt 判断「标志没变」就不再碰原生样式，
      结果是 **关过一次之后再也打不开**（实测三轮交替只有第一轮生效）。

    所以两个方向都用 ``SetWindowLongW`` 写到底，别指望 Qt 去补。这里只动
    ``WS_EX_TRANSPARENT``，**保留** ``WS_EX_LAYERED``：后者是
    ``WA_TranslucentBackground``（圆角卡片）赖以生效的样式，摘掉会变成黑底方块。
    """
    if sys.platform != "win32":
        # 其他平台没有这个坑，Qt 自己能处理（也就没有原生代码要补）
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetWindowLongW.argtypes = (ctypes.c_void_p, ctypes.c_int)
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.SetWindowLongW.argtypes = (ctypes.c_void_p, ctypes.c_int,
                                          ctypes.c_long)
        user32.SetWindowLongW.restype = ctypes.c_long
        user32.SetWindowPos.argtypes = (ctypes.c_void_p, ctypes.c_void_p,
                                        ctypes.c_int, ctypes.c_int,
                                        ctypes.c_int, ctypes.c_int,
                                        ctypes.c_uint)
        user32.SetWindowPos.restype = ctypes.c_int

        hwnd = int(widget.winId() or 0)
        if not hwnd:
            return False
        style = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE) & 0xFFFFFFFF
        wanted = (style | _WS_EX_TRANSPARENT if enabled
                  else style & ~_WS_EX_TRANSPARENT)
        if wanted == style:
            return True
        user32.SetWindowLongW(hwnd, _GWL_EXSTYLE, wanted)
        # 光改样式表还不够：要让系统重算非客户区，鼠标命中测试才会跟着变
        user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0,
                            _SWP_NOSIZE | _SWP_NOMOVE | _SWP_NOZORDER
                            | _SWP_NOACTIVATE | _SWP_FRAMECHANGED)
        return True
    except Exception:  # noqa: BLE001 - 改不动就退回 Qt 的做法，不能让程序崩
        return False


def clear_native_click_through(widget):
    """把 ``WS_EX_TRANSPARENT`` 从原生窗口上摘掉（见 :func:`set_native_click_through`）"""
    return set_native_click_through(widget, False)


#: 浮窗自己的样式规则（拼在通用样式表最前面，id 选择器优先级更高，会盖住通用规则）
OVERLAY_RULES = """
#speechOverlayCard {{
    background-color: {background};
    border: 1px solid {border};
    border-radius: 10px;
}}
#speechOverlayCard QLabel {{
    background: transparent;
}}
#speechOverlayPrevious, #speechOverlayNext {{
    color: {muted};
}}
#speechOverlayCurrent {{
    color: {foreground};
}}
#speechOverlayChapter {{
    color: {accent};
}}
#speechOverlayPosition {{
    color: {muted};
}}
#speechOverlayClose {{
    color: {muted};
    background: transparent;
    border: none;
    padding: 0px 4px;
}}
#speechOverlayClose:hover {{
    color: {foreground};
}}
"""


def clamp_int(value, minimum, maximum, default):
    """把配置里读出来的值夹到合法范围内（脏数据不该把界面弄坏）"""
    try:
        value = int(value)
    except (TypeError, ValueError):
        return int(default)
    return max(minimum, min(maximum, value))


class SpeechOverlay(QWidget):
    """朗读浮窗（置顶、无边框、可拖动、可穿透）。

    只负责显示与发出用户的意图，具体做什么由主窗口接信号决定——这一点和
    :class:`~enm.ui.tts_bar.TtsBar` 保持一致。
    """

    #: 用户点了「上一句 / 暂停|继续 / 下一句」
    previous_clicked = pyqtSignal()
    play_clicked = pyqtSignal()
    next_clicked = pyqtSignal()

    #: 用户关掉了浮窗（菜单里的勾选状态要跟着改）
    close_requested = pyqtSignal()

    #: 用户想打开「浮窗设置」独立窗口（右键菜单里那一项）
    settings_requested = pyqtSignal()

    #: 拖完松手：新的绝对坐标（主窗口记到配置里）
    position_changed = pyqtSignal(QPoint)

    #: 右键菜单 / 主窗口菜单改了这几项设置
    context_changed = pyqtSignal(bool)
    font_size_changed = pyqtSignal(int)
    opacity_changed = pyqtSignal(int)
    click_through_changed = pyqtSignal(bool)

    def __init__(self, parent=None, font_size=FONT_SIZE_DEFAULT,
                 opacity=OPACITY_DEFAULT, context_enabled=False,
                 click_through=False, width=WIDTH_DEFAULT):
        super().__init__(parent, Qt.Tool | Qt.FramelessWindowHint
                         | Qt.WindowStaysOnTopHint)

        # 半透明圆角卡片要靠这行；不然卡片外的圆角会是黑块
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        # 浮窗不是「主窗口」：关它不该让程序退出
        self.setAttribute(Qt.WA_QuitOnClose, False)
        self.setObjectName("speechOverlay")
        self.setWindowTitle(i18n.t("menu.tts_overlay"))

        self._theme = {}
        self._font_size = clamp_int(font_size, FONT_SIZE_MIN, FONT_SIZE_MAX,
                                    FONT_SIZE_DEFAULT)
        self._opacity = clamp_int(opacity, OPACITY_MIN, OPACITY_MAX,
                                  OPACITY_DEFAULT)
        self._context_enabled = bool(context_enabled)
        self._click_through = bool(click_through)
        self._width = clamp_int(width, WIDTH_MIN, WIDTH_MAX, WIDTH_DEFAULT)

        self._chapter = ""
        self._index = -1
        self._total = 0
        self._state = "idle"
        self._current = ""
        self._previous = ""
        self._next = ""

        #: 拖动时记下「按下点 → 窗口左上角」的偏移
        self._drag_offset = None

        self._build_ui()
        self._apply_fonts()
        self.setWindowOpacity(self._opacity / 100.0)
        self.setFixedWidth(self._width)
        # 穿透标志要在窗口建好之后再设（setWindowFlag 会重建窗口）
        if self._click_through:
            self._apply_click_through()

    # ------------------------------------------------------------------ 界面

    def _build_ui(self):
        """搭界面：卡片里一行章节 / 进度，正文，一排控制按钮"""
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.card = QFrame()
        self.card.setObjectName("speechOverlayCard")
        outer.addWidget(self.card)

        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(14, 9, 14, 9)
        card_layout.setSpacing(5)

        # 顶部：章节名 + 「第 n/m 句」+ 关闭。关闭按钮用纯文本 ×，主题里没放
        # 按钮图标素材，字符最少、任何字体都有（和朗读条的 ▴/▾ 同一个理由）
        self.chapter_label = QLabel()
        self.chapter_label.setObjectName("speechOverlayChapter")
        self.position_label = QLabel()
        self.position_label.setObjectName("speechOverlayPosition")
        self.close_btn = QPushButton("\u00d7")
        self.close_btn.setObjectName("speechOverlayClose")
        self.close_btn.setFixedWidth(20)
        self.close_btn.setCursor(Qt.PointingHandCursor)
        self.close_btn.clicked.connect(self.close_requested.emit)

        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(self.chapter_label, 1)
        header.addWidget(self.position_label)
        header.addWidget(self.close_btn)
        card_layout.addLayout(header)

        # 正文：前后两句小字（只有开了「显示上下文」才出现），当前这句大字
        self.previous_label = QLabel()
        self.previous_label.setObjectName("speechOverlayPrevious")
        self.previous_label.setWordWrap(True)
        self.next_label = QLabel()
        self.next_label.setObjectName("speechOverlayNext")
        self.next_label.setWordWrap(True)
        self.current_label = QLabel()
        self.current_label.setObjectName("speechOverlayCurrent")
        self.current_label.setWordWrap(True)
        # 不设文字可选：可选中的标签会吃掉鼠标按下事件，整窗就拖不动了
        for label in (self.previous_label, self.current_label, self.next_label):
            label.setTextInteractionFlags(Qt.NoTextInteraction)

        card_layout.addWidget(self.previous_label)
        card_layout.addWidget(self.current_label)
        card_layout.addWidget(self.next_label)

        self.previous_btn = QPushButton()
        self.play_btn = QPushButton()
        self.next_btn = QPushButton()
        self.previous_btn.setMinimumWidth(64)
        self.play_btn.setMinimumWidth(64)
        self.next_btn.setMinimumWidth(64)
        self.previous_btn.clicked.connect(self.previous_clicked.emit)
        self.play_btn.clicked.connect(self.play_clicked.emit)
        self.next_btn.clicked.connect(self.next_clicked.emit)

        controls = QHBoxLayout()
        controls.setSpacing(6)
        controls.addStretch()
        controls.addWidget(self.previous_btn)
        controls.addWidget(self.play_btn)
        controls.addWidget(self.next_btn)
        controls.addStretch()
        card_layout.addLayout(controls)

        self.retranslate()
        self.setToolTip(i18n.t("tts.overlay.hint"))

    def _apply_fonts(self):
        """字号单独写在控件上（正文字号可调，通用样式表里写死不了）"""
        size = self._font_size
        self.current_label.setStyleSheet(
            f"font-size: {size}px; font-weight: 600;")
        small = max(FONT_SIZE_MIN, size - 6)
        for label in (self.previous_label, self.next_label):
            label.setStyleSheet(f"font-size: {small}px;")
        meta = max(FONT_SIZE_MIN, size - 7)
        for label in (self.chapter_label, self.position_label):
            label.setStyleSheet(f"font-size: {meta}px;")
        self._relayout()

    def _apply_click_through(self):
        """真正去改窗口标志（这个操作会让窗口消失，要自己再显示回来）"""
        visible = self.isVisible()
        position = self.pos()
        # 顺序不能反：``WA_TransparentForMouseEvents`` 还开着的时候，Qt 会把
        # ``WindowTransparentForInput`` 又并回标志位里（实测「关」那一步的前后值
        # 一模一样），于是 Qt 内部永远认为「已穿透」，下次开也不会再动原生样式。
        self.setAttribute(Qt.WA_TransparentForMouseEvents, self._click_through)
        self.setWindowFlag(Qt.WindowTransparentForInput, self._click_through)
        if visible:
            # setWindowFlag 会把窗口藏起来，这里补一次显示
            self.show()

        # Qt 两个方向都不能指望（见 set_native_click_through），自己写到底
        set_native_click_through(self, self._click_through)

        # setWindowFlag 有可能重建原生窗口，重建之后这两个属性会丢，补一次
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setWindowOpacity(self._opacity / 100.0)
        if visible:
            self.move(position)
            self.raise_()

    def _relayout(self):
        """宽度固定、高度随文字自动伸缩（换句 / 换字号 / 切上下文之后都要调）"""
        layout = self.layout()
        if layout is not None:
            layout.activate()
        self.adjustSize()

    # ------------------------------------------------------------------ 文案

    def retranslate(self):
        """按当前界面语言重刷文本（切语言时由主窗口调用）"""
        self.previous_btn.setText(i18n.t("tts.previous_sentence"))
        self.next_btn.setText(i18n.t("tts.next_sentence"))
        self.close_btn.setToolTip(i18n.t(CLOSE_KEY))
        self.setWindowTitle(i18n.t("menu.tts_overlay"))
        self.setToolTip(i18n.t("tts.overlay.hint"))
        self._refresh_play_text()
        self._refresh_position_text()
        self._refresh_body()

    def _play_key(self):
        """按钮文案随播放状态变（和朗读条同一套键）"""
        if self._state == "playing":
            return "tts.pause"
        if self._state == "paused":
            return "tts.resume"
        return "tts.play"

    def _refresh_play_text(self):
        self.play_btn.setText(i18n.t(self._play_key()))

    def _refresh_position_text(self):
        """「第 n/m 句」：没有加载内容时干脆不显示"""
        if self._index < 0 or self._total <= 0:
            self.position_label.setText("")
            return
        self.position_label.setText(
            i18n.t("tts.state.position", index=self._index + 1,
                   total=self._total))

    def _refresh_body(self):
        """把三句文本铺到标签上，并决定前后两句要不要显示"""
        self.current_label.setText(self._current or i18n.t("tts.overlay.idle"))
        self.previous_label.setText(self._previous)
        self.next_label.setText(self._next)
        show_context = self._context_enabled
        self.previous_label.setVisible(show_context and bool(self._previous))
        self.next_label.setVisible(show_context and bool(self._next))
        self._relayout()

    # ------------------------------------------------------------------ 内容

    def set_sentence(self, current, previous="", next_text=""):
        """设置「当前句 / 前一句 / 后一句」文本"""
        current = str(current or "")
        previous = str(previous or "")
        next_text = str(next_text or "")
        if (current, previous, next_text) == (self._current, self._previous,
                                              self._next):
            return
        self._current = current
        self._previous = previous
        self._next = next_text
        self._refresh_body()

    def set_progress(self, index, total):
        """设置「第几句 / 共几句」（index 从 0 开始，-1 表示没有）"""
        try:
            index = int(index)
            total = int(total)
        except (TypeError, ValueError):
            return
        if (index, total) == (self._index, self._total):
            return
        self._index = index
        self._total = total
        self._refresh_position_text()

    def set_chapter_title(self, title):
        """设置顶部显示的章节名"""
        title = str(title or "").strip()
        if title == self._chapter:
            return
        self._chapter = title
        self.chapter_label.setText(title)

    def set_state(self, state):
        """设置朗读状态（``idle`` / ``playing`` / ``paused``），只影响按钮文案"""
        state = str(state or "idle")
        if state not in ("idle", "playing", "paused"):
            state = "idle"
        if state == self._state:
            return
        self._state = state
        self._refresh_play_text()

    # ------------------------------------------------------------------ 设置

    def font_size(self):
        """当前正文字号（像素）"""
        return self._font_size

    def overlay_width(self):
        """当前卡片宽度（像素）"""
        return self._width

    def opacity_percent(self):
        """当前窗口不透明度（百分比）"""
        return self._opacity

    def context_enabled(self):
        """是否显示前后各一句"""
        return self._context_enabled

    def click_through(self):
        """是否鼠标穿透"""
        return self._click_through

    def set_font_size(self, size):
        """改正文字号（用户操作调这个，会发信号回去存配置）"""
        size = clamp_int(size, FONT_SIZE_MIN, FONT_SIZE_MAX, FONT_SIZE_DEFAULT)
        if size == self._font_size:
            return
        self._font_size = size
        self._apply_fonts()
        self.font_size_changed.emit(size)

    def set_opacity_percent(self, percent):
        """改窗口不透明度（百分比）"""
        percent = clamp_int(percent, OPACITY_MIN, OPACITY_MAX,
                            OPACITY_DEFAULT)
        if percent == self._opacity:
            return
        self._opacity = percent
        self.setWindowOpacity(percent / 100.0)
        self.opacity_changed.emit(percent)

    def set_context_enabled(self, enabled):
        """切到「带前后句」或「只显示当前句」"""
        enabled = bool(enabled)
        if enabled == self._context_enabled:
            return
        self._context_enabled = enabled
        self._refresh_body()
        self.context_changed.emit(enabled)

    def set_overlay_width(self, width):
        """改卡片宽度（设置窗口用；宽度不在右键菜单里，所以没有对应信号）"""
        width = clamp_int(width, WIDTH_MIN, WIDTH_MAX, WIDTH_DEFAULT)
        if width == self._width:
            return
        self._width = width
        self.setFixedWidth(width)
        self._relayout()

    def set_click_through(self, enabled):
        """开 / 关鼠标穿透"""
        enabled = bool(enabled)
        if enabled == self._click_through:
            return
        self._click_through = enabled
        self._apply_click_through()
        self.click_through_changed.emit(enabled)

    # ------------------------------------------------------------------ 位置

    def default_position(self):
        """默认落点：主屏可用区域右下角（往里留一点，别贴着任务栏）"""
        screen = QApplication.primaryScreen()
        if screen is None:
            return QPoint(80, 80)
        area = screen.availableGeometry()
        x = area.right() - self.width() - 32
        y = area.bottom() - self.height() - 48
        return QPoint(max(area.left(), x), max(area.top(), y))

    def resolve_position(self, saved=None):
        """把配置里存的绝对坐标换算成这次真正该去的位置

        存的坐标可能落在**已经拔掉的那台显示器**上：那样窗口会出现在看不见的地方，
        用户会以为浮窗坏了。所以只认「还落在某块屏幕里」的坐标，其余一律回主屏右下角。
        """
        if isinstance(saved, (list, tuple)) and len(saved) >= 2:
            try:
                x, y = int(saved[0]), int(saved[1])
            except (TypeError, ValueError):
                x = y = None
            if x is not None and self._point_on_screen(x, y):
                return QPoint(x, y)
        return self.default_position()

    def _point_on_screen(self, x, y):
        """这个坐标（按当前窗口尺寸）还落在某块屏幕上吗"""
        rect = QRect(x, y, max(1, self.width()), max(1, self.height()))
        for screen in QGuiApplication.screens():
            if screen.availableGeometry().intersects(rect):
                return True
        return False

    def show_overlay(self, saved_position=None):
        """按保存的坐标（必要时回退到主屏右下角）显示出来"""
        self._relayout()
        if not self.isVisible():
            self.move(self.resolve_position(saved_position))
        self.show()
        self.raise_()

    def hide_overlay(self):
        """藏起来（菜单里的勾要跟着取消，由主窗口负责）"""
        self.hide()

    def shortcut_widgets(self):
        """按钮 → 动作 id 的映射，供主窗口把快捷键写进按钮提示

        键一律用**动作 id**（``tts.prev_sentence`` 这类），不用文案键——
        文案会随状态变，动作 id 不会。
        """
        return {
            "tts.prev_sentence": self.previous_btn,
            "tts.play_pause": self.play_btn,
            "tts.next_sentence": self.next_btn,
        }

    # ------------------------------------------------------------------ 主题

    def apply_ui_theme(self, ui_theme, titlebar_theme=None):
        """套主题配色。

        浮窗是无边框自绘窗口，没有系统标题栏可上色，``titlebar_theme`` 只为了和
        其它辅助窗口的调用约定保持一致而保留（传进来也不用）。
        """
        self._theme = dict(ui_theme or {})
        if not self._theme:
            self.setStyleSheet("")
            return
        colors = derive_missing(self._theme)
        rules = OVERLAY_RULES.format(
            background=colors.get("background", "#FFFFFF"),
            foreground=colors.get("foreground", "#000000"),
            border=colors.get("border", "#CCCCCC"),
            muted=colors.get("disabled", "#888888"),
            accent=colors.get("accent", "#007ACC"),
        )
        self.setStyleSheet(build_style_sheet(self._theme, extra_rules=rules))

    # ------------------------------------------------------------------ 交互

    def mousePressEvent(self, event):
        """左键按下：记下「按下点 → 窗口左上角」的偏移，准备拖"""
        if event.button() == Qt.LeftButton and not self._click_through:
            self._drag_offset = (event.globalPos()
                                 - self.frameGeometry().topLeft())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        """按住左键拖动窗口（无边框窗口只能自己实现这个）"""
        if self._drag_offset is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPos() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        """松手：把新坐标报给主窗口存起来"""
        if self._drag_offset is not None and event.button() == Qt.LeftButton:
            self._drag_offset = None
            self.position_changed.emit(self.pos())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event):
        """右键菜单：穿透开关必须在这里也能关（主窗口菜单里也有一份）"""
        menu = QMenu(self)

        context_action = menu.addAction(i18n.t(CONTEXT_KEY))
        context_action.setCheckable(True)
        context_action.setChecked(self._context_enabled)
        context_action.toggled.connect(self.set_context_enabled)

        click_action = menu.addAction(i18n.t(CLICK_THROUGH_KEY))
        click_action.setCheckable(True)
        click_action.setChecked(self._click_through)
        click_action.toggled.connect(self.set_click_through)

        menu.addSeparator()
        menu.addAction(i18n.t(FONT_UP_KEY)).triggered.connect(
            lambda: self.set_font_size(self._font_size + FONT_SIZE_STEP))
        menu.addAction(i18n.t(FONT_DOWN_KEY)).triggered.connect(
            lambda: self.set_font_size(self._font_size - FONT_SIZE_STEP))
        menu.addAction(i18n.t(OPACITY_UP_KEY)).triggered.connect(
            lambda: self.set_opacity_percent(self._opacity + OPACITY_STEP))
        menu.addAction(i18n.t(OPACITY_DOWN_KEY)).triggered.connect(
            lambda: self.set_opacity_percent(self._opacity - OPACITY_STEP))

        menu.addSeparator()
        menu.addAction(i18n.t("menu.tts_overlay_settings")).triggered.connect(
            self.settings_requested.emit)
        menu.addAction(i18n.t(CLOSE_KEY)).triggered.connect(
            self.close_requested.emit)

        menu.exec_(event.globalPos())
