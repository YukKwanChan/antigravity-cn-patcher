#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Antigravity 汉化补丁 —— 安装 / 更新程序（Patcher）。

用法：
    Antigravity-Patcher.exe                 无参数进入交互模式
    Antigravity-Patcher.exe --app-dir PATH  指定 Antigravity 安装目录
    Antigravity-Patcher.exe --check         只检查当前汉化状态，不修改任何文件
    Antigravity-Patcher.exe --dry-run       预演：走完整流程但不写盘
    Antigravity-Patcher.exe --version       打印版本与内置 payload 信息

退出码：0 成功；1 失败；2 参数错误；3 未找到安装目录；4 注入校验失败。
"""

import argparse
import os
import sys
import traceback

import agcn_core as core

_W = chr(92)
RES_APP = _W + "resources" + _W + "app"
DIST_PRELOAD = RES_APP + _W + "dist" + _W + "preload.js"


def build_parser():
    parser = argparse.ArgumentParser(
        prog="Antigravity-Patcher",
        description="Antigravity 简体中文汉化补丁（安装 / 更新）",
        add_help=True,
    )
    parser.add_argument("--app-dir", dest="app_dir", metavar="PATH", help="Antigravity 安装目录")
    parser.add_argument("--check", action="store_true", help="只检查状态，不修改任何文件")
    parser.add_argument("--dry-run", action="store_true", help="预演完整流程但不写入磁盘")
    parser.add_argument("--yes", "-y", action="store_true", help="跳过交互确认")
    parser.add_argument("--payload", dest="payload", metavar="PATH", help="使用指定的注入脚本（调试用）")
    parser.add_argument("--shim", dest="shim", metavar="PATH", help="使用指定的主进程 shim（调试用）")
    parser.add_argument("--version", action="store_true", help="打印版本信息")
    return parser


def print_version():
    print("Antigravity 汉化补丁 (Antigravity CN Patcher)")
    print("  版本      : %s (%s)" % (core.PATCHER_VERSION, core.PATCHER_BUILD))
    print("  Python    : %s" % sys.version.split()[0])
    frozen, mode_desc = core.runtime_mode()
    print("  运行方式  : %s" % mode_desc)
    if frozen:
        print("  解包目录  : %s" % getattr(sys, "_MEIPASS", "?"))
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
    print("  preload.js  : %s" % ("存在" if state["preload_exists"] else "不存在") +
          ("（%d 字节）" % state["size"] if state["preload_exists"] else ""))
    print("  原始备份    : %s" % ("已存在（%d 字节）" % state["orig_size"] if state["orig_exists"] else "不存在"))
    print("  app.asar    : %s" % ("存在" if state["asar_exists"] else "不存在"))
    print("  asar.disabled: %s" % ("存在" if state["disabled_asar_exists"] else "不存在"))
    print("  main.js     : %s" % ("存在" if state.get("main_exists") else "不存在") +
          ("（%d 字节）" % state.get("main_size", 0) if state.get("main_exists") else ""))
    print("  主进程备份  : %s" % ("已存在（%d 字节）" % state.get("main_orig_size", 0)
                                  if state.get("main_orig_exists") else "不存在"))
    if state["asar_exists"] and state["preload_exists"]:
        print("  当前状态    : app.asar 优先加载，app 目录内的汉化不会生效")
        return
    if state["injected"]:
        print("  当前状态    : 已安装汉化（注入块 %d 个，START 标记 %d 个，END 标记 %d 个）"
              % (state["inject_blocks"], state["start_count"], state["end_count"]))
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


def do_patch(app_dir, logger, args):
    """执行安装 / 更新。返回退出码。"""
    state = core.inspect_state(app_dir)
    describe_state(state)

    preload = core.preload_path(app_dir)
    asar = core.app_asar_path(app_dir)

    if state["asar_exists"] or not state["preload_exists"]:
        if state["asar_exists"]:
            print()
            print("检测到 app.asar，Antigravity 会优先加载此包。已有 app 目录将改名保留。")
            print("将先用内置 asar 解包器把 app.asar 解包成 app 目录（原 asar 改名 .disabled）。")
            print("注意：解包会写入安装目录，建议先完全退出 Antigravity。")
            if args.dry_run:
                logger.info("[dry-run] 跳过 asar 解包（本应解包 %s）" % asar)
                return core.EXIT_OK
            if core.is_app_running() and os.path.isfile(os.path.join(app_dir, "Antigravity.exe")):
                print("请完全退出 Antigravity 后再解包。")
                return core.EXIT_FAIL
            if not ask_yes("是否继续解包？", True, args.yes):
                print("已取消。")
                return core.EXIT_FAIL
            try:
                stats = core.extract_asar_or_die(app_dir, logger)
                print("解包完成：%d 个文件（其中 unpacked %d）、%d 个目录、共 %d 字节。"
                      % (stats["files"], stats["unpacked"], stats["dirs"], stats["bytes"]))
            except core.AsarError as exc:
                logger.error(str(exc))
                print()
                print("x 解包失败：%s" % exc)
                return core.EXIT_FAIL
            state = core.inspect_state(app_dir)
        else:
            logger.error("既没有 %s，也没有 resources%sapp.asar，无法继续。"
                         % (DIST_PRELOAD, _W))
            print()
            print("x 该目录不是有效的 Antigravity 安装目录：")
            print("  缺少 %s" % DIST_PRELOAD)
            print("  也缺少 %s" % (core.resources_of(app_dir) + _W + "app.asar"))
            print("  请用 --app-dir 指定正确的安装目录。")
            return core.EXIT_NOT_FOUND

    if not os.path.isfile(preload):
        logger.error("解包后仍然找不到 %s" % preload)
        return core.EXIT_NOT_FOUND

    if core.is_app_running():
        logger.warn("检测到 Antigravity 正在运行（本程序不会结束它）。建议退出后再安装。")
        print()
        print("! Antigravity 似乎正在运行。安装完成后需要重启 Antigravity 才会生效。")

    # 读取 payload
    payload_text, payload_path, payload_bytes = core.load_payload_text(args.payload, logger)
    print("  注入脚本    : %s（%d 字节）" % (payload_path, payload_bytes))
    shim_text, shim_path, shim_bytes = core.load_shim_text(args.shim, logger)
    print("  主进程 shim : %s（%d 字节）" % (shim_path, shim_bytes))

    # ---- preload.js：读取当前内容，计算剥离注入块后的基线大小 ----
    current_text, has_bom = core.read_text_file(preload)
    cleaned, removed = core.strip_injection(current_text)
    clean_bytes = len(core.encode_text(cleaned, has_bom))
    print("  当前注入块  : %d 个%s" % (removed, "（将先移除再重新注入）" if removed else ""))
    print("  剥离后大小  : %d 字节" % clean_bytes)

    new_text, _ = core.build_injected_text(current_text, payload_text)
    new_bytes = core.encode_text(new_text, has_bom)

    # ---- main.js：主进程原生 UI（对话框 / 菜单）汉化 ----
    main = core.main_path(app_dir)
    main_text = None
    main_has_bom = False
    main_cleaned = ""
    main_clean_bytes = 0
    main_removed = 0
    main_new_bytes = b""
    if os.path.isfile(main):
        main_text, main_has_bom = core.read_text_file(main)
        main_cleaned, main_removed = core.strip_main_shim(main_text, shim_text)
        main_clean_bytes = len(core.encode_text(main_cleaned, main_has_bom))
        main_new_text, _ = core.build_main_shimmed_text(main_text, shim_text)
        main_new_bytes = core.encode_text(main_new_text, main_has_bom)
        legacy = main_removed > 0 and not core.MAIN_SHIM_RE.search(main_text)
        print("  已有 shim   : %d 个%s"
              % (main_removed,
                 "（旧格式无标记，将先移除再重新注入）" if legacy
                 else ("（将先移除再重新注入）" if main_removed else "")))
        print("  main.js     : %d 字节 -> %d 字节"
              % (os.path.getsize(main), len(main_new_bytes)))
    else:
        logger.warn("找不到 main.js，将跳过主进程原生 UI 汉化：%s" % main)
        print("  ! 找不到 main.js，将跳过主进程原生 UI 汉化（仅汉化 Web 界面）。")

    if args.dry_run:
        logger.info("[dry-run] 预演结束：将写入 %d 字节（原文件 %d 字节），未做任何修改。"
                    % (len(new_bytes), os.path.getsize(preload)))
        print()
        print("[预演] 一切正常：正式运行将把 %s 从 %d 字节更新为 %d 字节。"
              % (preload, os.path.getsize(preload), len(new_bytes)))
        if main_text is not None:
            print("[预演] 同时把 %s 从 %d 字节更新为 %d 字节。"
                  % (main, os.path.getsize(main), len(main_new_bytes)))
        else:
            print("[预演] main.js 不存在，将跳过主进程原生 UI 汉化。")
        return core.EXIT_OK

    if not ask_yes("确认写入汉化补丁？", True, args.yes):
        print("已取消，未做任何修改。")
        return core.EXIT_FAIL

    # 备份
    backup, backup_state = core.ensure_backup(preload, logger)
    if backup_state == "exists":
        print("  原始备份    : 已存在，保持不变（%s）" % backup)
    main_backup = None
    if main_text is not None:
        main_backup, main_backup_state = core.ensure_main_backup(main, logger)
        if main_backup_state == "exists":
            print("  主进程备份  : 已存在，保持不变（%s）" % main_backup)

    # 写入 preload.js
    logger.step("写入注入后的 preload.js（%d 字节）" % len(new_bytes))
    try:
        core.atomic_write_bytes(preload, new_bytes)
    except Exception as exc:
        if core.is_write_blocked(exc):
            report_write_blocked(logger, exc, preload)
            return core.EXIT_FAIL
        raise

    # 校验 preload.js
    ok, details = core.verify_injected_file(preload, clean_bytes, logger)
    print()
    print("校验结果（preload.js）：")
    for line in details:
        print("  " + line)

    if not ok:
        logger.error("注入校验失败，开始回滚。")
        print()
        print("x 注入校验未通过，正在回滚……")
        try:
            if backup and os.path.isfile(backup):
                core.restore_from_backup(preload, backup, logger)
                print("  已从备份还原 preload.js。")
            else:
                try:
                    core.atomic_write_bytes(preload, core.encode_text(cleaned, has_bom))
                except Exception as exc:
                    if core.is_write_blocked(exc):
                        report_write_blocked(logger, exc, preload)
                        return core.EXIT_FAIL
                    raise
                print("  已写回剥离注入后的原始内容。")
        except Exception as exc:
            logger.error("回滚失败：%s" % exc)
            print("  ! 回滚失败：%s" % exc)
            print("  请手动用 %s 覆盖 %s" % (backup or "原始文件", preload))
        return core.EXIT_VERIFY

    # 写入 main.js（主进程原生 UI）
    if main_text is not None:
        logger.step("写入注入后的 main.js（%d 字节）" % len(main_new_bytes))
        try:
            core.atomic_write_bytes(main, main_new_bytes)
        except Exception as exc:
            if core.is_write_blocked(exc):
                report_write_blocked(logger, exc, main)
                print("  ! preload.js 已写入成功，但 main.js 写入失败（Web 界面汉化不受影响）。")
                return core.EXIT_FAIL
            raise

        main_ok, main_details = core.verify_main_shimmed_file(main, main_clean_bytes, logger)
        print()
        print("校验结果（main.js）：")
        for line in main_details:
            print("  " + line)

        if not main_ok:
            logger.error("main.js 注入校验失败，开始回滚。")
            print()
            print("x main.js 注入校验未通过，正在回滚……")
            try:
                if main_backup and os.path.isfile(main_backup):
                    core.restore_main_from_backup(main, main_backup, logger)
                    print("  已从备份还原 main.js。")
                else:
                    core.atomic_write_bytes(
                        main, core.encode_text(main_cleaned, main_has_bom))
                    print("  已写回剥离 shim 后的原始内容。")
            except Exception as exc:
                logger.error("main.js 回滚失败：%s" % exc)
                print("  ! main.js 回滚失败：%s" % exc)
                print("  请手动用 %s 覆盖 %s" % (main_backup or "原始文件", main))
            return core.EXIT_VERIFY

    logger.info("汉化补丁安装/更新成功：%s，%s" % (preload, main))
    print()
    print("=" * 64)
    print("  汉化补丁安装成功！")
    print("  请完全退出并重新启动 Antigravity 才会生效。")
    print("  如需还原：运行 Restore.exe（或 python src/restore.py）")
    print("  日志文件：%s" % core.log_path())
    print("=" * 64)
    return core.EXIT_OK


def main(argv=None):
    core.setup_console()
    args = build_parser().parse_args(argv)

    if args.version:
        return print_version()

    logger = core.Logger("patcher")
    try:
        core.banner("Antigravity 简体中文汉化补丁 v%s" % core.PATCHER_VERSION,
                    "安装 / 更新：自动定位安装目录并注入汉化脚本")

        app_dir, source = core.find_install_dir(args.app_dir, logger)
        if not app_dir:
            logger.error("未找到 Antigravity 安装目录。")
            print()
            print("x 未找到 Antigravity 安装目录。已尝试：")
            for note in (source if isinstance(source, list) else []):
                print("    " + note)
            print()
            print("请手动指定安装目录，例如：")
            print('    Antigravity-Patcher.exe --app-dir "C:%sUsers%s<你的用户名>%sAppData%sLocal%sPrograms%santigravity"'
                  % (_W, _W, _W, _W, _W, _W))
            try:
                typed = input("或直接在此输入安装目录后回车（留空退出）：").strip().strip('"')
            except (EOFError, KeyboardInterrupt):
                typed = ""
            if not typed:
                return core.EXIT_NOT_FOUND
            app_dir, source = core.find_install_dir(typed, logger)
            if not app_dir:
                return core.EXIT_NOT_FOUND

        logger.info("使用安装目录：%s（来源：%s）" % (app_dir, source))
        print("定位结果：%s（%s）" % (app_dir, source))
        print()

        if args.check:
            describe_state(core.inspect_state(app_dir))
            return core.EXIT_OK

        return do_patch(app_dir, logger, args)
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
