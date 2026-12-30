# -*- coding: utf-8 -*-
"""「文件关联与打开方式」设置窗口。

用户在这里勾选：哪些扩展名要关联、三种注册方式各开哪一个。

几条实现上的注意（和 :class:`~enm.ui.tts_overlay_dialog.TtsOverlaySettingsDialog`
同一个分工）：

* 这里**只管取值**，不写注册表也不存配置；点「确定」后由主窗口统一写配置、
  调 :mod:`enm.managers.file_association` 去写 HKCU。按「取消」没有任何副作用。
* 扩展名清单一律来自 :func:`enm.managers.file_association.supported_extensions`，
  别在这里另写一份 —— 以后新增格式只改 ``EXTENSION_READERS`` 就够了。
* 「设为默认打开程序」这一项必须写清 Windows 10/11 的限制：系统用带哈希的
  ``UserChoice`` 记默认程序，第三方程序改不了；本程序能做的是给出「打开方式」
  和注册表里的候选，必要时请用户去系统的「默认应用」里选。不写清楚就是骗人。
"""

from PyQt5.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox,
                             QGridLayout, QHBoxLayout, QLabel, QPushButton,
                             QVBoxLayout)

from .. import i18n
from ..managers import file_association
from .theme_qss import build_style_sheet
from .titlebar import apply_to_widget

#: 扩展名复选框排成几列（一共十来个，四列正好四行）
EXTENSION_COLUMNS = 4


class FileAssociationDialog(QDialog):
    """文件关联设置。

    :meth:`values` 返回 ``{"extensions", "include_in_open_with",
    "set_default", "add_context_menu"}``。
    """

    def __init__(self, extensions=None, include_in_open_with=True,
                 set_default=True, add_context_menu=True, registered=None,
                 parent=None, ui_theme=None, titlebar_theme=None):
        super().__init__(parent)

        if extensions is None:
            selected = set(file_association.supported_extensions())
        else:
            selected = set(file_association.normalise_extensions(extensions))
        self._selected = selected
        self._registered = list(registered or [])
        #: 三个能力开关的初始值（构造后由界面自身维持状态）
        self._open_with = bool(include_in_open_with)
        self._set_default = bool(set_default)
        self._add_context_menu = bool(add_context_menu)
        #: 标题栏配色（showEvent 里才能套，那时 winId 才有效）
        self._titlebar_theme = titlebar_theme

        if ui_theme:
            self.setStyleSheet(build_style_sheet(ui_theme))

        self.setWindowTitle(i18n.t("open_with.title",
                                   default="文件关联与打开方式"))
        self.setModal(True)
        self.setMinimumWidth(520)
        self.setup_ui()

    def showEvent(self, event):
        """窗口真正显示之后才给标题栏上色"""
        super().showEvent(event)
        apply_to_widget(self, self._titlebar_theme)

    def apply_ui_theme(self, ui_theme, titlebar_theme=None):
        """外部换主题时重新套样式（和别的窗口保持同一接口）"""
        self._titlebar_theme = titlebar_theme
        if ui_theme:
            self.setStyleSheet(build_style_sheet(ui_theme))

    # ------------------------------------------------------------------ 界面

    def setup_ui(self):
        layout = QVBoxLayout(self)

        intro = QLabel(i18n.t("open_with.intro",
                              default="勾选要让 NovelMaster 打开的扩展名，"
                                      "以及要注册的方式。全部写在当前用户"
                                      "（HKCU）下，不需要管理员权限。"))
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.status_label = QLabel(self._status_text())
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        # 扩展名：标题 + 全选 / 全不选 + 计数
        header = QHBoxLayout()
        header.addWidget(QLabel(i18n.t("open_with.extensions_title",
                                       default="关联的扩展名:")))
        self.count_label = QLabel("")
        header.addWidget(self.count_label)
        header.addStretch()

        self.select_all_btn = QPushButton(
            i18n.t("open_with.select_all", default="全选"))
        self.select_all_btn.clicked.connect(lambda: self._set_all(True))
        header.addWidget(self.select_all_btn)

        self.clear_all_btn = QPushButton(
            i18n.t("open_with.clear_all", default="全不选"))
        self.clear_all_btn.clicked.connect(lambda: self._set_all(False))
        header.addWidget(self.clear_all_btn)
        layout.addLayout(header)

        grid = QGridLayout()
        self._extension_checks = {}
        for index, ext in enumerate(file_association.supported_extensions()):
            check = QCheckBox(ext)
            check.setChecked(ext in self._selected)
            check.stateChanged.connect(self._update_count)
            grid.addWidget(check, index // EXTENSION_COLUMNS,
                           index % EXTENSION_COLUMNS)
            self._extension_checks[ext] = check
        layout.addLayout(grid)

        self.open_with_check = QCheckBox(i18n.t(
            "open_with.capability_open_with",
            default="加入「打开方式」候选列表（右键 → 打开方式）"))
        self.open_with_check.setChecked(self._open_with)
        layout.addWidget(self.open_with_check)

        self.context_check = QCheckBox(i18n.t(
            "open_with.capability_context_menu",
            default="右键菜单添加「用 NovelMaster 打开」"))
        self.context_check.setChecked(self._add_context_menu)
        layout.addWidget(self.context_check)

        self.default_check = QCheckBox(i18n.t(
            "open_with.capability_default", default="设为默认打开程序"))
        self.default_check.setChecked(self._set_default)
        layout.addWidget(self.default_check)

        default_hint = QLabel(i18n.t(
            "open_with.capability_default_hint",
            default="Windows 10/11 的默认程序由系统记录并带校验，第三方程序"
                    "改不了。这里能做的是把 NovelMaster 登记为候选并在系统"
                    "还没有为某个扩展名指定默认程序时把它设为默认；已经被"
                    "系统指定了别的程序的扩展名，请到系统「设置 → 应用 → "
                    "默认应用」里手动改。"))
        default_hint.setWordWrap(True)
        layout.addWidget(default_hint)

        source_hint = QLabel(i18n.t(
            "open_with.note_user_choice",
            default="如果某个扩展名之前用别的程序打开过，Windows 可能仍会"
                    "沿用原来的默认程序；「打开方式」和右键菜单不受影响。"))
        source_hint.setWordWrap(True)
        layout.addWidget(source_hint)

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

        self._update_count()

    def _status_text(self):
        if self._registered:
            separator = i18n.t("common.list_separator", default="、")
            return i18n.t("open_with.status_registered",
                          extensions=separator.join(self._registered))
        return i18n.t("open_with.status_not_registered")

    # ------------------------------------------------------------------ 交互

    def _update_count(self, *_args):
        checked = sum(1 for check in self._extension_checks.values()
                      if check.isChecked())
        self.count_label.setText(
            i18n.t("open_with.selected_count", count=checked,
                   total=len(self._extension_checks)))

    def _set_all(self, checked):
        for check in self._extension_checks.values():
            check.setChecked(bool(checked))

    def reset_defaults(self):
        """回到默认值：全部扩展名 + 三种方式全开"""
        self._set_all(True)
        self.open_with_check.setChecked(True)
        self.default_check.setChecked(True)
        self.context_check.setChecked(True)

    def values(self):
        """把界面上的值收成一个字典"""
        return {
            "extensions": [ext for ext, check
                           in self._extension_checks.items()
                           if check.isChecked()],
            "include_in_open_with": bool(self.open_with_check.isChecked()),
            "set_default": bool(self.default_check.isChecked()),
            "add_context_menu": bool(self.context_check.isChecked()),
        }
