# -*- coding: utf-8 -*-
"""朗读浮窗设置窗口：字号、宽度、不透明度、显示内容、鼠标穿透。

浮窗的显示项以前只能一项一项从菜单里点（字号加减、透明度加减、两个勾选），
调起来没有对照、也看不出「现在到底是多少」。这个窗口把它们排成一张表，
一次改完点「确定」。

几条实现上的注意：

* 这里**只管取值**，不存配置也不碰浮窗：点「确定」后由主窗口统一写配置并套
  到控件上（和 :class:`~enm.ui.typography_dialog.TypographySettingsDialog`
  同一个分工）。所以按「取消」不会留下任何副作用。
* 范围与默认值全部从 :mod:`enm.ui.speech_overlay` 里那几个常量取，别在这里
  另写一份 —— 菜单里的加减档和这里的滑块必须是同一套范围，不然会出现
  「菜单能调到 100、这里最大只给 90」这类对不上的问题。
* 「鼠标穿透」这一项必须写清后果：开着时浮窗收不到鼠标，也右键不到；只能从
  主窗口菜单或快捷键关回来。不写清楚就是一个坑。
"""

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox,
                             QFormLayout, QHBoxLayout, QLabel, QPushButton,
                             QSlider, QSpinBox, QVBoxLayout)

from .. import i18n
from .speech_overlay import (FONT_SIZE_DEFAULT, FONT_SIZE_MAX,
                             FONT_SIZE_MIN, FONT_SIZE_STEP, OPACITY_DEFAULT,
                             OPACITY_MAX, OPACITY_MIN, SETTINGS_LABEL_KEYS,
                             WIDTH_DEFAULT, WIDTH_MAX, WIDTH_MIN,
                             clamp_int)
from .theme_qss import build_style_sheet
from .titlebar import apply_to_widget


class TtsOverlaySettingsDialog(QDialog):
    """朗读浮窗的显示设置。

    :meth:`values` 返回 ``{"font_size", "width", "opacity", "context",
    "click_through"}``，字段名与配置键一一对应（去掉 ``tts_overlay_`` 前缀）。
    """

    def __init__(self, font_size=FONT_SIZE_DEFAULT, width=WIDTH_DEFAULT,
                 opacity=OPACITY_DEFAULT, context_enabled=False,
                 click_through=False, parent=None, ui_theme=None,
                 titlebar_theme=None):
        super().__init__(parent)

        self._font_size = clamp_int(font_size, FONT_SIZE_MIN, FONT_SIZE_MAX,
                                    FONT_SIZE_DEFAULT)
        self._width = clamp_int(width, WIDTH_MIN, WIDTH_MAX, WIDTH_DEFAULT)
        self._opacity = clamp_int(opacity, OPACITY_MIN, OPACITY_MAX,
                                  OPACITY_DEFAULT)
        self._context_enabled = bool(context_enabled)
        self._click_through = bool(click_through)
        #: 标题栏配色（showEvent 里才能套，那时 winId 才有效）
        self._titlebar_theme = titlebar_theme

        if ui_theme:
            self.setStyleSheet(build_style_sheet(ui_theme))

        self.setWindowTitle(i18n.t("tts.overlay.settings_title"))
        self.setModal(True)
        self.setMinimumWidth(420)
        self.setup_ui()

    def showEvent(self, event):
        """窗口真正显示之后才给标题栏上色"""
        super().showEvent(event)
        apply_to_widget(self, self._titlebar_theme)

    # ------------------------------------------------------------------ 界面

    def setup_ui(self):
        """搭界面：一张表 + 重置 + 确定 / 取消"""
        layout = QVBoxLayout(self)

        hint = QLabel(i18n.t("tts.overlay.settings_hint"))
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.font_spin = QSpinBox()
        self.font_spin.setRange(FONT_SIZE_MIN, FONT_SIZE_MAX)
        self.font_spin.setSingleStep(FONT_SIZE_STEP)
        self.font_spin.setSuffix(" px")
        self.font_spin.setValue(self._font_size)

        self.width_spin = QSpinBox()
        self.width_spin.setRange(WIDTH_MIN, WIDTH_MAX)
        self.width_spin.setSingleStep(20)
        self.width_spin.setSuffix(" px")
        self.width_spin.setValue(self._width)

        self.opacity_slider = QSlider(Qt.Horizontal)
        self.opacity_slider.setRange(OPACITY_MIN, OPACITY_MAX)
        self.opacity_slider.setSingleStep(5)
        self.opacity_slider.setPageStep(10)
        self.opacity_slider.setValue(self._opacity)
        self.opacity_value_label = QLabel(f"{self._opacity}%")
        self.opacity_value_label.setMinimumWidth(46)
        self.opacity_slider.valueChanged.connect(self._on_opacity_changed)

        opacity_row = QHBoxLayout()
        opacity_row.addWidget(self.opacity_slider)
        opacity_row.addWidget(self.opacity_value_label)

        self.context_check = QCheckBox()
        self.context_check.setChecked(self._context_enabled)
        # 勾选框自己不显示文字，标签由左边的表单行负责（和朗读条一个套路）
        self.click_through_check = QCheckBox()
        self.click_through_check.setChecked(self._click_through)

        form = QFormLayout()
        form.addRow(i18n.t(SETTINGS_LABEL_KEYS["font_size"]), self.font_spin)
        form.addRow(i18n.t(SETTINGS_LABEL_KEYS["width"]), self.width_spin)
        form.addRow(i18n.t(SETTINGS_LABEL_KEYS["opacity"]), opacity_row)
        form.addRow(i18n.t(SETTINGS_LABEL_KEYS["context"]), self.context_check)
        form.addRow(i18n.t(SETTINGS_LABEL_KEYS["click_through"]),
                    self.click_through_check)
        layout.addLayout(form)

        # 穿透的后果必须写出来，否则用户开了之后会以为程序卡死
        click_hint = QLabel(i18n.t("tts.overlay.click_through_hint"))
        click_hint.setWordWrap(True)
        layout.addWidget(click_hint)

        button_row = QHBoxLayout()
        self.reset_btn = QPushButton(i18n.t("common.reset_default"))
        self.reset_btn.clicked.connect(self.reset_defaults)
        button_row.addWidget(self.reset_btn)
        button_row.addStretch()

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText(i18n.t("common.ok"))
        buttons.button(QDialogButtonBox.Cancel).setText(i18n.t("common.cancel"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        button_row.addWidget(buttons)
        layout.addLayout(button_row)

    # ------------------------------------------------------------------ 交互

    def _on_opacity_changed(self, value):
        """滑块旁边那个百分比要跟着走"""
        self.opacity_value_label.setText(f"{value}%")

    def reset_defaults(self):
        """全部回到默认值"""
        self.font_spin.setValue(FONT_SIZE_DEFAULT)
        self.width_spin.setValue(WIDTH_DEFAULT)
        self.opacity_slider.setValue(OPACITY_DEFAULT)
        self.context_check.setChecked(False)
        self.click_through_check.setChecked(False)

    def values(self):
        """把界面上的值收成一个字典（字段名对应配置键）"""
        return {
            "font_size": clamp_int(self.font_spin.value(), FONT_SIZE_MIN,
                                   FONT_SIZE_MAX, FONT_SIZE_DEFAULT),
            "width": clamp_int(self.width_spin.value(), WIDTH_MIN, WIDTH_MAX,
                               WIDTH_DEFAULT),
            "opacity": clamp_int(self.opacity_slider.value(), OPACITY_MIN,
                                 OPACITY_MAX, OPACITY_DEFAULT),
            "context": bool(self.context_check.isChecked()),
            "click_through": bool(self.click_through_check.isChecked()),
        }
