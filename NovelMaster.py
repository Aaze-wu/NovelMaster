#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""NovelMaster 程序入口。

实现代码已经按职责拆分到 :mod:`enm` 包中：

============================  ====================================
``enm.constants``             全局常量与资源路径
``enm.logger``                日志
``enm.managers``              配置 / 阅读进度 / 主题 / 语言
``enm.readers``               各格式阅读器、格式注册表与工厂
``enm.ui``                    主窗口与对话框
============================  ====================================

运行方式::

    python NovelMaster.py                # 正常启动
    python NovelMaster.py --debug        # 打开调试日志
    python NovelMaster.py book.epub      # 启动后直接打开指定文件
"""

import sys


def _command_line_file(argv):
    """从命令行参数里取得要打开的文件（跳过 ``--debug`` / ``-d`` 这类开关）。

    注册「打开方式」后 Windows 会把文件路径当作第一个参数传进来。
    """
    for arg in argv:
        if arg in ("--debug", "-d"):
            continue
        if arg.startswith("-"):
            continue
        return arg
    return None


def main():
    # 单实例守卫放在最前面，顺序不能挪：
    #   1. 早于 QApplication —— 第二个实例连窗口都不该建；
    #   2. 早于任何 enm 导入 —— ``enm/__init__`` 会连带导入 ``enm.constants``，
    #      而后者在**导入期**就做旧数据目录迁移和建目录，那些副作用不能让
    #      一个马上就要退出的进程去碰。
    # 下面几个 import 因此都写在函数里，而不是模块顶部。
    from single_instance import APP_ID, APP_ID_DEV, SingleInstance

    # 命令行里带过来的文件（双击关联文件、或命令行指定）：
    # 主实例自己打开它；若是重复启动，就把它转发给已经跑着的主实例。
    initial_file = _command_line_file(sys.argv[1:])

    # 发行版和「直接跑脚本」用两套互斥体 / 管道名。否则开发时一边跑着
    # ``python NovelMaster.py``、一边开着装好的发行版，后启动的那一个会被
    # 当成「重复启动」直接退出（甚至把发行版窗口叫到前台）—— 调试时看
    # 起来就是「脚本根本没启动」。
    # 判据用「是否被冻结成可执行文件」，**不能**用 DEBUG_MODE：正式安装包
    # 也经常不带 --debug 参数，两者会撞名。
    packaged = bool(getattr(sys, "frozen", False)) or "__compiled__" in globals()
    guard = SingleInstance(APP_ID if packaged else APP_ID_DEV)
    if not guard.claim():
        # 已经有一个实例在跑：把它叫回前台（顺带把要打开的文件交给它），然后安静退出
        guard.wake_primary(open_path=initial_file)
        sys.exit(0)

    from PyQt5.QtWidgets import QApplication

    from enm.constants import AUTHOR_NAME, PROJECT_NAME, VERSION
    from enm.logger import logger
    from enm.ui.main_window import NovelMaster

    app = QApplication(sys.argv)

    # 设置应用程序信息
    app.setApplicationName(PROJECT_NAME)
    app.setApplicationVersion(VERSION)
    app.setOrganizationName(AUTHOR_NAME)

    # 创建主窗口
    window = NovelMaster()
    window.show()

    # 命名管道要等 QApplication 建好才开（Qt 的套接字通知器依赖事件分发器），
    # 之后每一次「又有人启动了本程序」都会把窗口叫回前台；
    # 如果对方还带了文件路径（双击关联文件），就顺手把它打开。
    def activate_existing(payload=None):
        logger.log("检测到重复启动，唤回已有窗口")
        window.restore_and_activate()
        path = None
        if isinstance(payload, dict):
            candidate = payload.get("path")
            if isinstance(candidate, str) and candidate.strip():
                path = candidate
        if path:
            logger.log(f"接收来自再次启动的文件: {path}")
            window.open_external_file(path)

    if not guard.serve(activate_existing):
        logger.log("单实例唤醒通道未能启动：再次启动本程序不会唤回已有窗口", "WARN")

    # 主实例启动时命令行里带的文件（双击关联文件走的就是这里）
    if initial_file:
        window.open_external_file(initial_file)

    # 运行应用程序
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
