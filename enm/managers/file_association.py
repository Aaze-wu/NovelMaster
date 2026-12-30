# -*- coding: utf-8 -*-
"""Windows 文件关联 / 「打开方式」注册（v1.6.0）。

把 NovelMaster 登记成阅读格式的打开程序，全部写在 **HKCU** 下：

* ``Software\\Classes\\<ProgID>`` —— ProgID 本体（图标、显示名、打开命令）；
* ``Software\\Classes\\<ext>\\OpenWithProgids`` —— 加入「打开方式」候选列表；
* ``Software\\Classes\\<ext>`` 默认值 —— 旧式「默认打开程序」（没有
  ``UserChoice`` 时生效）；
* ``Software\\<App>\\Capabilities`` + ``Software\\RegisteredApplications`` ——
  「设置 → 默认应用」里出现 NovelMaster 的入口（Windows 10/11 官方做法）；
* ``Software\\Classes\\SystemFileAssociations\\<ext>\\shell\\...`` —— 右键
  「用 NovelMaster 打开」。

几条不能忘的事实：

* **只允许安装包版本注册**（源码运行 ``python NovelMaster.py`` 时整个功能
  置灰）：源码运行的进程没有稳定的可执行文件路径，注册进去的关联会在挪目录
  或换解释器之后失效，只会留下一个打不开的右键菜单。
* **Windows 10/11 的默认程序由 ``UserChoice`` 决定，而且它带哈希校验**，
  第三方程序写不进去（写进去也会被系统忽略）。所以「设为默认」这一项能做的
  是写上面的 Capabilities 与旧式默认值，并在系统已有其它 ``UserChoice`` 时
  **如实报告**「这次没抢到，需要去系统设置里改」，绝不谎称成功。
* 写入前先清掉本模块上一次写的所有条目（取消勾选某个扩展名 / 关掉某项能力
  才能真的从注册表里消失），但绝不碰其它程序的值。
"""

import sys
from pathlib import Path

from .. import i18n
from ..constants import PROJECT_NAME
from ..logger import logger

try:
    import winreg
except ImportError:          # 非 Windows：整个模块保持可导入，只是功能不可用
    winreg = None


def _reader_extensions():
    """返回 ``(EXTENSION_READERS, SUPPORTED_EXTENSIONS)``（**延迟导入**）。

    ``enm.readers`` 与 ``enm.managers`` 互相 import（``readers.base`` →
    ``enm.i18n`` → ``managers.language`` → ``managers.__init__`` → 本模块
    → ``readers.factory``），在模块顶层导入会让 ``import enm.readers`` 撞上
    "cannot import name 'BaseReader' from partially initialized module"，
    所以留到真正用到时再导。
    """
    from ..readers.factory import EXTENSION_READERS, SUPPORTED_EXTENSIONS
    return EXTENSION_READERS, SUPPORTED_EXTENSIONS

#: 我们登记的 ProgID。用固定名字（不随安装路径变），卸载/换路径后能清理干净
PROG_ID = "NovelMaster.File"

#: 右键菜单里那一项的键名（放在 SystemFileAssociations\<ext>\shell 下）
CONTEXT_MENU_KEY = "NovelMasterOpenWith"

#: 注册表路径（实际使用时从 HKCU 下打开；写成模块级常量是为了方便测试替换）
CLASSES_PATH = r"Software\Classes"
REGISTERED_APPLICATIONS_PATH = r"Software\RegisteredApplications"
CAPABILITIES_PATH = r"Software\NovelMaster\Capabilities"
FILE_EXTS_PATH = r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts"


class AssociationReport:
    """一次注册 / 注销的结果，供界面如实展示。"""

    def __init__(self, ok=True, applied=None, blocked=None, errors=None,
                 reason=""):
        self.ok = bool(ok)
        #: 实际写入成功的扩展名
        self.applied = list(applied) if applied else []
        #: ``{ext: 当前 UserChoice 的 ProgId}``：要求设为默认、但系统已指定别的程序
        self.blocked = dict(blocked) if blocked else {}
        #: 写注册表失败时的错误文本
        self.errors = list(errors) if errors else []
        #: 功能整体不可用时的 i18n 键（例如仅安装包版本支持）
        self.reason = reason or ""

    def __repr__(self):
        return (f"AssociationReport(ok={self.ok!r}, applied={self.applied!r}, "
                f"blocked={self.blocked!r}, errors={self.errors!r}, "
                f"reason={self.reason!r})")


def is_packaged():
    """当前是否运行在打包后的可执行文件里（Nuitka / PyInstaller）"""
    return bool(getattr(sys, "frozen", False)) or "__compiled__" in globals()


def executable_path():
    """打包版本的可执行文件路径；源码运行或路径不存在时返回 ``None``

    注意：Nuitka standalone 里 ``sys.executable`` 指向 ``<dist>\\python.exe``
    —— 那个文件并不存在（真实的 exe 是 ``NovelMaster.exe``），所以不能只看
    ``sys.executable``。真正的 exe 路径按以下顺序取，取第一个真实存在的：

    1. Nuitka 的 ``__compiled__.original_argv0``（用户启动的那个 exe）；
    2. ``sys.argv[0]``，以及与 ``sys.executable`` 同目录的同名文件；
    3. ``sys.executable``（PyInstaller 等会把它设成 exe 本身）。
    """
    if not is_packaged():
        return None
    candidates = []
    compiled = globals().get("__compiled__")
    original_argv0 = getattr(compiled, "original_argv0", None)
    if original_argv0:
        candidates.append(original_argv0)
    if sys.argv and sys.argv[0]:
        candidates.append(sys.argv[0])
        try:
            candidates.append(Path(sys.executable).with_name(Path(sys.argv[0]).name))
        except (OSError, ValueError):
            pass
    candidates.append(sys.executable)
    for candidate in candidates:
        try:
            path = Path(candidate).resolve()
        except (OSError, ValueError, TypeError):
            continue
        if path.is_file():
            return path
    return None


def available():
    """本机（Windows）且当前是安装包版本时才允许注册"""
    return (sys.platform == "win32" and winreg is not None
            and executable_path() is not None)


def unavailable_reason():
    """功能不可用的原因（i18n 键）；可用时返回空串。

    主窗口用它做菜单项的悬浮提示，对话框用它做禁用说明。
    """
    if sys.platform != "win32" or winreg is None:
        return "open_with.menu_unavailable_platform"
    if not is_packaged():
        return "open_with.menu_unavailable_source"
    if executable_path() is None:
        return "open_with.menu_unavailable_exe"
    return ""


def supported_extensions():
    """按 ``EXTENSION_READERS`` 的顺序返回全部受支持的扩展名"""
    extension_readers, _supported = _reader_extensions()
    return list(extension_readers)


def normalise_extensions(extensions):
    """过滤并规范化扩展名列表，返回受支持扩展名的有序列表（去重）"""
    extension_readers, supported = _reader_extensions()
    selected = set()
    for extension in extensions or ():
        if not isinstance(extension, str):
            continue
        value = extension.strip().lower()
        if not value:
            continue
        if not value.startswith("."):
            value = "." + value
        if value in supported:
            selected.add(value)
    return [ext for ext in extension_readers if ext in selected]


def format_command(exe):
    """shell 打开命令：``"<exe>" "%1"``"""
    return f'"{exe}" "%1"'


def context_menu_label():
    """右键菜单项显示的文字（跟随当前界面语言）"""
    return i18n.t("open_with.context_menu_label", default="Open with NovelMaster")


def _progid_description():
    return i18n.t("open_with.progid_description",
                  default="NovelMaster e-book")


def _capabilities_description():
    return i18n.t("open_with.capabilities_description",
                  default="Open e-books and documents with NovelMaster")


# --------------------------------------------------------------------- 注册表读写

def _set_value(path, name, value):
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0,
                            winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)


def _set_default(path, value):
    _set_value(path, "", value)


def _query_value(path, name):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            value, _value_type = winreg.QueryValueEx(key, name)
            return value
    except OSError:
        return None


def _delete_value(path, name):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0,
                            winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, name)
        return True
    except OSError:
        return False


def _delete_tree(path):
    """递归删除 HKCU 下的一个键（不存在时静默返回 False）"""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0,
                            winreg.KEY_READ | winreg.KEY_WRITE) as key:
            subkeys = []
            index = 0
            while True:
                try:
                    subkeys.append(winreg.EnumKey(key, index))
                except OSError:
                    break
                index += 1
    except OSError:
        return False

    for subkey in subkeys:
        _delete_tree(path + "\\" + subkey)
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
        return True
    except OSError:
        return False


def _application_keys():
    """可能用到的 ``Applications\\<exe>`` 键名（当前 exe 与默认名都清理）"""
    names = [f"{PROJECT_NAME}.exe"]
    exe = executable_path()
    if exe is not None and exe.name not in names:
        names.append(exe.name)
    return names


# --------------------------------------------------------------------- 写入各项

def _write_progid(exe, description):
    base = f"{CLASSES_PATH}\\{PROG_ID}"
    _set_default(base, description)
    _set_value(base, "FriendlyTypeName", description)
    _set_value(base, "ApplicationName", PROJECT_NAME)
    _set_value(base, "InfoTip", _capabilities_description())
    _set_value(base, "DefaultIcon", f'"{exe}",0')
    open_path = f"{base}\\shell\\open"
    _set_default(open_path, "")
    _set_default(open_path + "\\command", format_command(exe))


def _write_application(exe, extensions):
    key_name = exe.name
    base = f"{CLASSES_PATH}\\Applications\\{key_name}"
    _delete_tree(base)
    _set_value(base, "FriendlyAppName", PROJECT_NAME)
    _set_value(base, "DefaultIcon", f'"{exe}",0')
    _set_default(base + "\\shell\\open\\command", format_command(exe))
    for ext in extensions:
        _set_value(base + "\\SupportedTypes", ext, "")


def _write_capabilities(exe, extensions):
    _delete_tree(CAPABILITIES_PATH)
    _set_value(CAPABILITIES_PATH, "ApplicationName", PROJECT_NAME)
    _set_value(CAPABILITIES_PATH, "ApplicationDescription",
               _capabilities_description())
    _set_value(CAPABILITIES_PATH, "ApplicationIcon", f'"{exe}",0')
    for ext in extensions:
        _set_value(CAPABILITIES_PATH + "\\FileAssociations", ext, PROG_ID)
    _set_value(REGISTERED_APPLICATIONS_PATH, PROJECT_NAME, CAPABILITIES_PATH)


def _write_open_with(ext):
    _set_value(f"{CLASSES_PATH}\\{ext}\\OpenWithProgids", PROG_ID, "")


def _write_default(ext):
    _set_default(f"{CLASSES_PATH}\\{ext}", PROG_ID)


def _write_context_menu(ext, exe):
    base = (f"{CLASSES_PATH}\\SystemFileAssociations\\{ext}\\shell"
            f"\\{CONTEXT_MENU_KEY}")
    label = context_menu_label()
    _set_default(base, label)
    _set_value(base, "MUIVerb", label)
    _set_value(base, "Icon", f'"{exe}",0')
    _set_default(base + "\\command", format_command(exe))


def _clear_extension_entries(ext):
    """只清掉「我们写的」东西，其它程序登记的关联一律不动"""
    _delete_value(f"{CLASSES_PATH}\\{ext}\\OpenWithProgids", PROG_ID)
    _delete_tree(f"{CLASSES_PATH}\\SystemFileAssociations\\{ext}"
                 f"\\shell\\{CONTEXT_MENU_KEY}")
    if _query_value(f"{CLASSES_PATH}\\{ext}", "") == PROG_ID:
        _delete_value(f"{CLASSES_PATH}\\{ext}", "")


def _clear_all_owned():
    """清掉本模块所有可能留下的条目（全部受支持扩展名 + 全局键）"""
    extension_readers, _supported = _reader_extensions()
    for ext in extension_readers:
        _clear_extension_entries(ext)
    for key_name in _application_keys():
        _delete_tree(f"{CLASSES_PATH}\\Applications\\{key_name}")
    _delete_tree(f"{CLASSES_PATH}\\{PROG_ID}")
    _delete_tree(CAPABILITIES_PATH)
    if _query_value(REGISTERED_APPLICATIONS_PATH, PROJECT_NAME) == CAPABILITIES_PATH:
        _delete_value(REGISTERED_APPLICATIONS_PATH, PROJECT_NAME)


# --------------------------------------------------------------------- 对外查询

def current_user_choice(ext):
    """返回当前 ``UserChoice`` 的 ProgId（没有时返回 ``None``）"""
    if sys.platform != "win32" or winreg is None:
        return None
    value = _query_value(f"{FILE_EXTS_PATH}\\{ext}\\UserChoice", "ProgId")
    if isinstance(value, str) and value:
        return value
    return None


def registered_extensions():
    """当前注册表里实际登记了「打开方式」或右键菜单的扩展名"""
    if sys.platform != "win32" or winreg is None:
        return []
    extension_readers, _supported = _reader_extensions()
    result = []
    for ext in extension_readers:
        open_with = _query_value(
            f"{CLASSES_PATH}\\{ext}\\OpenWithProgids", PROG_ID)
        context = _query_value(
            f"{CLASSES_PATH}\\SystemFileAssociations\\{ext}\\shell"
            f"\\{CONTEXT_MENU_KEY}", "")
        if open_with is not None or context is not None:
            result.append(ext)
    return result


def is_registered():
    """ProgID 是否已登记且打开命令指向当前这个可执行文件"""
    if sys.platform != "win32" or winreg is None:
        return False
    command = _query_value(f"{CLASSES_PATH}\\{PROG_ID}\\shell\\open\\command", "")
    if not isinstance(command, str) or not command:
        return False
    exe = executable_path()
    if exe is not None:
        return command == format_command(exe)
    return True


# --------------------------------------------------------------------- 对外操作

def apply(extensions, include_in_open_with=True, set_default=True,
          add_context_menu=True):
    """按勾选结果重新注册（先清掉旧条目，再写入新条目）。

    返回 :class:`AssociationReport`。所有三项能力都没勾、或没有选中任何
    扩展名时等价于 :func:`unregister`。
    """
    report = AssociationReport()
    if not available():
        report.ok = False
        report.reason = unavailable_reason()
        return report

    exe = executable_path()
    selected = normalise_extensions(extensions)
    capabilities = (include_in_open_with, set_default, add_context_menu)
    if not selected or not any(capabilities):
        return unregister()

    description = _progid_description()
    try:
        _clear_all_owned()
    except OSError as exc:                       # noqa: BLE001
        report.errors.append(str(exc))

    # 任何一项能力都需要 ProgID 本体存在（图标、显示名、命令）
    try:
        _write_progid(exe, description)
    except OSError as exc:                       # noqa: BLE001
        report.ok = False
        report.reason = "open_with.menu_register_failed"
        report.errors.append(str(exc))
        logger.log(f"写入文件关联 ProgID 失败: {exc}", "ERROR")
        return report

    if include_in_open_with:
        try:
            _write_application(exe, selected)
        except OSError as exc:                   # noqa: BLE001
            report.errors.append(str(exc))

    for ext in selected:
        ext_ok = True
        try:
            if include_in_open_with:
                _write_open_with(ext)
            if set_default:
                _write_default(ext)
            if add_context_menu:
                _write_context_menu(ext, exe)
        except OSError as exc:                   # noqa: BLE001
            ext_ok = False
            report.errors.append(f"{ext}: {exc}")
            logger.log(f"注册扩展名 {ext} 的文件关联失败: {exc}", "ERROR")

        if set_default:
            choice = current_user_choice(ext)
            if choice and choice != PROG_ID:
                report.blocked[ext] = choice
        if ext_ok:
            report.applied.append(ext)

    if include_in_open_with or set_default:
        try:
            _write_capabilities(exe, selected)
        except OSError as exc:                   # noqa: BLE001
            report.errors.append(str(exc))

    if report.errors:
        report.ok = False
    logger.log(
        "文件关联注册完成：扩展名={}，候选列表={}，默认={}，右键={}，"
        "被系统默认程序拦截={}，错误={}".format(
            ",".join(report.applied) or "无",
            bool(include_in_open_with), bool(set_default),
            bool(add_context_menu),
            ",".join(sorted(report.blocked)) or "无",
            "; ".join(report.errors) or "无"),
        "INFO" if report.ok else "WARN")
    return report


def unregister():
    """移除 NovelMaster 写入的全部文件关联条目"""
    report = AssociationReport()
    if sys.platform != "win32" or winreg is None:
        report.ok = False
        report.reason = "open_with.menu_unavailable_platform"
        return report
    try:
        _clear_all_owned()
    except OSError as exc:                       # noqa: BLE001
        report.ok = False
        report.errors.append(str(exc))
        logger.log(f"移除文件关联失败: {exc}", "ERROR")
        return report
    logger.log("已移除 NovelMaster 注册的文件关联", "INFO")
    return report
