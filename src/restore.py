#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Antigravity 汉化补丁 —— 还原程序（Restore）。

优先用备份 preload.js.agcn.orig / main.js.agcn.orig 覆盖回原文件；
没有备份时直接从 preload.js / main.js 中剥离注入块与主进程 shim。

用法：
    Restore.exe                   无参数进入交互模式
    Restore.exe --app-dir PATH    指定 Antigravity 安装目录
    Restore.exe --keep-orig       还原后保留 preload.js.agcn.orig 备份
    Restore.exe --check           只检查状态
    Restore.exe --version         打印版本

退出码：0 成功；1 失败；2 参数错误；3 未找到安装目录；4 校验失败。
"""

import argparse
import os
import sys
import traceback

import agcn_core as core

_W = chr(92)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="Restore",
        description="Antigravity 简体中文汉化补丁（还原到原始英文界面）",
    )
    parser.add_argument("--app-dir", dest="app_dir", metavar="PATH", help="Antigravity 安装目录")
    parser.add_argument("--keep-orig", action="store_true",
                        help="还原后保留 .agcn.orig 备份文件")
    parser.add_argument("--check", action="store_true", help="只检查状态，不修改任何文件")
    parser.add_argument("--yes", "-y", action="store_true", help="跳过交互确认")
    parser.add_argument("--version", action="store_true", help="打印版本信息")
    return parser


def print_version():
    print("Antigravity 汉化补丁 - 还原程序 (Restore)")
    print("  版本    : %s (%s)" % (core.PATCHER_VERSION, core.PATCHER_BUILD))
    print("  Python  : %s" % sys.version.split()[0])
    frozen, mode_desc = core.runtime_mode()
    print("  运行方式: %s" % mode_desc)
    if frozen:
        print("  解包目录: %s" % getattr(sys, "_MEIPASS", "?"))
    try:
        text, path, nbytes = core.load_payload_text()
        print("  内置 payload: %s" % path)
        print("  payload 字节数: %d" % nbytes)
        print("  payload 字符数: %d" % len(text))
        print("  payload 版本: %s（主翻译表 %d 键）" % (core.PAYLOAD_TAG, core.PAYLOAD_DICT_KEYS))
    except Exception as exc:
        print("  x 无法加载内置 payload：%s" % exc)
        return core.EXIT_FAIL
    try:
        shim_text, shim_path, shim_bytes = core.load_shim_text()
        print("  内置 shim   : %s" % shim_path)
        print("  shim 字节数 : %d" % shim_bytes)
        print("  shim 字符数 : %d" % len(shim_text))
        print("  shim 版本   : %s" % core.MAIN_SHIM_TAG)
        print("  shim 词典   : %d 条（原生菜单 / 对话框）" % core.MAIN_SHIM_DICT_KEYS)
    except Exception as exc:
        print("  x 无法加载主进程 shim：%s" % exc)
        return core.EXIT_FAIL
    return core.EXIT_OK


def describe_state(state):
    print("  安装目录    : %s" % state["app_dir"])
    print("  preload.js  : %s" % ("存在（%d 字节）" % state["size"] if state["preload_exists"] else "不存在"))
    print("  原始备份    : %s" % ("已存在（%d 字节）" % state["orig_size"] if state["orig_exists"] else "不存在"))
    print("  main.js     : %s" % ("存在（%d 字节）" % state.get("main_size", 0)
                                   if state.get("main_exists") else "不存在"))
    print("  主进程备份  : %s" % ("已存在（%d 字节）" % state.get("main_orig_size", 0)
                                  if state.get("main_orig_exists") else "不存在"))
    if state["injected"]:
        print("  当前状态    : 已安装汉化（注入块 %d 个）" % state["inject_blocks"])
    else:
        print("  当前状态    : 未安装汉化")
    if state.get("main_shimmed"):
        fmt = "旧格式（无标记）" if state.get("main_legacy_shim") else "新格式"
        print("  主进程汉化  : 已安装（%s，shim 块 %d 个）" % (fmt, state.get("main_shim_blocks", 0)))
    else:
        print("  主进程汉化  : 未安装")


def report_write_blocked(logger, exc, target):
    """受限环境（安全策略禁止写安装目录）下给出可操作的中文指引。"""
    logger.error("写入被拦截：%s（%s）" % (target, exc))
    print()
    print("x 写入失败：目标目录写入被系统安全策略拦截。")
    print(core.describe_write_blocked(target))


def ask_yes(prompt, default=True, assume_yes=False):
    if assume_yes:
        return True
    suffix = " [Y/n] " if default else " [y/N] "
    try:
        answer = input(prompt + suffix).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    if not answer:
        return default
    return answer in ("y", "yes", "是", "1")


def do_restore(app_dir, logger, args):
    state = core.inspect_state(app_dir)
    describe_state(state)

    if not state["preload_exists"]:
        logger.error("找不到 preload.js：%s" % state["preload"])
        print()
        print("x 找不到 %s，无法还原。" % state["preload"])
        print("  如果 app 目录已被删除，可尝试把 resources%sapp.asar.disabled 改回 app.asar。" % _W)
        return core.EXIT_NOT_FOUND

    preload = core.preload_path(app_dir)
    backup = core.orig_backup_path(app_dir)

    if args.check:
        return core.EXIT_OK

    has_backup = os.path.isfile(backup)
    if has_backup:
        print()
        print("将用备份文件覆盖 preload.js：")
        print("  备份  : %s（%d 字节）" % (backup, os.path.getsize(backup)))
        print("  目标  : %s（%d 字节）" % (preload, os.path.getsize(preload)))
        if not ask_yes("确认还原？", True, args.yes):
            print("已取消，未做任何修改。")
            return core.EXIT_FAIL
        try:
            core.restore_from_backup(preload, backup, logger)
        except Exception as exc:
            logger.error("从备份还原失败：%s" % exc)
            print()
            print("x 还原失败：%s" % exc)
            if core.is_write_blocked(exc):
                print(core.describe_write_blocked(preload))
            return core.EXIT_FAIL
        if not args.keep_orig:
            try:
                os.remove(backup)
                logger.info("已删除备份文件（--keep-orig 未指定）：%s" % backup)
                print("  已删除备份文件：%s" % backup)
            except Exception as exc:
                logger.warn("删除备份失败（可手动删除）：%s" % exc)
        else:
            logger.info("按 --keep-orig 保留备份：%s" % backup)
            print("  已保留备份文件：%s" % backup)
    else:
        if not state["injected"]:
            print()
            print("当前 preload.js 没有汉化注入块，也没有备份文件，无需还原。")
            return core.EXIT_OK
        print()
        print("未找到备份文件，将从 preload.js 中剥离注入块：")
        print("  目标  : %s（%d 字节）" % (preload, os.path.getsize(preload)))
        if not ask_yes("确认剥离注入块？", True, args.yes):
            print("已取消，未做任何修改。")
            return core.EXIT_FAIL
        text, has_bom = core.read_text_file(preload)
        cleaned, removed = core.strip_injection(text)
        if removed == 0:
            print("  没有找到完整的注入块，文件未改动。")
            return core.EXIT_OK
        data = core.encode_text(cleaned, has_bom)
        try:
            core.atomic_write_bytes(preload, data)
        except Exception as exc:
            if core.is_write_blocked(exc):
                report_write_blocked(logger, exc, preload)
                return core.EXIT_FAIL
            raise
        logger.info("已剥离 %d 个注入块，写入 %d 字节。" % (removed, len(data)))
        print("  已剥离 %d 个注入块，剩余 %d 字节。" % (removed, len(data)))

    # ---- 主进程 main.js（原生对话框 / 菜单）的还原 ----
    main = core.main_path(app_dir)
    main_size = None
    if os.path.isfile(main):
        main_backup = core.main_orig_backup_path(app_dir)
        main_text, main_has_bom = core.read_text_file(main)
        main_has_shim = bool(core.MAIN_SHIM_RE.search(main_text)) or (
            core.MAIN_LEGACY_HEAD in main_text)
        if os.path.isfile(main_backup) or main_has_shim:
            print()
            if os.path.isfile(main_backup):
                print("将用备份文件覆盖 main.js：")
                print("  备份  : %s（%d 字节）" % (main_backup, os.path.getsize(main_backup)))
                print("  目标  : %s（%d 字节）" % (main, os.path.getsize(main)))
            else:
                print("未找到 main.js 备份，将从 main.js 中剥离主进程 shim：")
                print("  目标  : %s（%d 字节）" % (main, os.path.getsize(main)))
            if not ask_yes("确认同时还原 main.js（主进程原生 UI）？", True, args.yes):
                print("  已跳过 main.js（保留主进程原生 UI 汉化）。")
            else:
                if os.path.isfile(main_backup):
                    try:
                        core.restore_main_from_backup(main, main_backup, logger)
                    except Exception as exc:
                        logger.error("从备份还原 main.js 失败：%s" % exc)
                        print("  x 还原 main.js 失败：%s" % exc)
                        if core.is_write_blocked(exc):
                            print(core.describe_write_blocked(main))
                        return core.EXIT_FAIL
                    if not args.keep_orig:
                        try:
                            os.remove(main_backup)
                            print("  已删除 main.js 备份文件：%s" % main_backup)
                        except Exception as exc:
                            logger.warn("删除 main.js 备份失败（可手动删除）：%s" % exc)
                    else:
                        print("  已保留 main.js 备份文件：%s" % main_backup)
                else:
                    try:
                        shim_text = core.load_shim_text(logger=logger)[0]
                    except Exception as exc:
                        logger.warn("无法加载内置 shim，将按旧格式尾部特征剥离：%s" % exc)
                        shim_text = None
                    cleaned_main, removed_main = core.strip_main_shim(main_text, shim_text)
                    if removed_main == 0:
                        print("  没有找到完整的主进程 shim，main.js 未改动。")
                    else:
                        data = core.encode_text(cleaned_main, main_has_bom)
                        try:
                            core.atomic_write_bytes(main, data)
                        except Exception as exc:
                            if core.is_write_blocked(exc):
                                report_write_blocked(logger, exc, main)
                                return core.EXIT_FAIL
                            raise
                        logger.info("已剥离 %d 个主进程 shim，写入 %d 字节。"
                                    % (removed_main, len(data)))
                        print("  已剥离 %d 个主进程 shim，剩余 %d 字节。"
                              % (removed_main, len(data)))
                main_size = os.path.getsize(main)
        else:
            print()
            print("  当前 main.js 没有主进程 shim，无需还原。")

    # 校验：还原后不应再有 START/END 标记与 MAIN 标记
    text, _bom = core.read_text_file(preload)
    start = text.count(core.START_MARKER)
    end = text.count(core.END_MARKER)
    blocks = len(list(core.INJECT_BLOCK_RE.finditer(text)))
    size = os.path.getsize(preload)
    print()
    print("校验结果：")
    print("  START 标记 %d 个、END 标记 %d 个、注入块 %d 个（期望全为 0）" % (start, end, blocks))
    print("  文件大小 %d 字节" % size)
    if start or end or blocks:
        logger.error("还原后仍检测到注入标记，请检查备份文件是否有效。")
        print("  x 仍检测到注入标记，还原可能不完整。")
        return core.EXIT_VERIFY

    if main_size is not None:
        main_text, _bom = core.read_text_file(main)
        main_start = main_text.count(core.MAIN_START_MARKER)
        main_end = main_text.count(core.MAIN_END_MARKER)
        main_blocks = len(list(core.MAIN_SHIM_RE.finditer(main_text)))
        main_legacy = core.MAIN_LEGACY_HEAD in main_text
        print("  main.js：MAIN_START %d 个、MAIN_END %d 个、shim 块 %d 个、旧格式残留 %s（期望全为 0 / 无）"
              % (main_start, main_end, main_blocks, "有" if main_legacy else "无"))
        print("  main.js 文件大小 %d 字节" % main_size)
        if main_start or main_end or main_blocks or main_legacy:
            logger.error("还原后 main.js 仍检测到主进程 shim 标记。")
            print("  x main.js 仍有主进程 shim 残留，还原可能不完整。")
            return core.EXIT_VERIFY

    logger.info("还原成功：%s（%d 字节）" % (preload, size))
    print()
    print("=" * 64)
    print("  已还原为原始英文界面。")
    print("  请完全退出并重新启动 Antigravity 才会生效。")
    print("  日志文件：%s" % core.log_path())
    print("=" * 64)
    return core.EXIT_OK


def main(argv=None):
    core.setup_console()
    args = build_parser().parse_args(argv)

    if args.version:
        return print_version()

    logger = core.Logger("restore")
    try:
        core.banner("Antigravity 汉化补丁 - 还原工具 v%s" % core.PATCHER_VERSION,
                    "把 preload.js 与 main.js 还原为原始版本")

        app_dir, source = core.find_install_dir(args.app_dir, logger)
        if not app_dir:
            logger.error("未找到 Antigravity 安装目录。")
            print()
            print("x 未找到 Antigravity 安装目录。已尝试：")
            for note in (source if isinstance(source, list) else []):
                print("    " + note)
            print()
            try:
                typed = input("请手动输入安装目录后回车（留空退出）：").strip().strip('"')
            except (EOFError, KeyboardInterrupt):
                typed = ""
            if not typed:
                return core.EXIT_NOT_FOUND
            app_dir, source = core.find_install_dir(typed, logger)
            if not app_dir:
                return core.EXIT_NOT_FOUND

        logger.info("使用安装目录：%s（来源：%s）" % (app_dir, source))
        print("定位结果：%s（%s）" % (app_dir, source))
        return do_restore(app_dir, logger, args)
    except KeyboardInterrupt:
        print()
        logger.warn("用户中断。")
        return core.EXIT_FAIL
    except Exception as exc:
        logger.error("未预期的错误：%s" % exc)
        logger.error(traceback.format_exc())
        print()
        print("x 发生未预期的错误：%s" % exc)
        print("  详细信息见日志：%s" % core.log_path())
        return core.EXIT_FAIL
    finally:
        logger.close()


if __name__ == "__main__":
    sys.exit(main())
