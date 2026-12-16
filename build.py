# -*- coding: utf-8 -*-
r"""Antigravity 汉化补丁工具 —— 一键打包脚本。

产出两种发布形态：

    dist\Antigravity-Patcher.exe        安装 / 更新汉化（onefile 单文件）
    dist\Restore.exe                    还原（onefile 单文件）
    dist\onedir\Antigravity-Patcher\    安装 / 更新汉化（onedir 目录形态）
        Antigravity-Patcher.exe
        _internal\...
    dist\onedir\Restore\                还原（onedir 目录形态）
        Restore.exe
        _internal\...

为什么要两种形态：onefile 启动时要把自身解包到系统临时目录下的 _MEIxxxx 子目录，个别受管控
环境（组策略 / 沙箱）不允许在默认临时目录建子目录，会直接报
"Could not create temporary directory!" 而无法启动；onedir 直接就地加载 _internal，不依赖临时
目录，因此在那种环境里也能正常跑。普通用户优先用 onefile（单文件、便携），受限环境改用 onedir。

用法：
    python build.py                 # 完整打包（onefile + onedir）并冒烟
    python build.py --clean-only    # 只清理中间产物
    python build.py --keep-build    # 打包后保留 build 中间目录
    python build.py --no-smoke      # 跳过冒烟
    python build.py --only onefile  # 只打 onefile
    python build.py --only onedir   # 只打 onedir

依赖：Python 3.9+、PyInstaller 6.x（若命令不在 PATH，本脚本会自动用 python -m PyInstaller）。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "src")
DIST = os.path.join(HERE, "dist")
DIST_ONEDIR = os.path.join(DIST, "onedir")
BUILD = os.path.join(HERE, "build")
PAYLOAD = os.path.join(HERE, "payload", "inject.js")
PAYLOAD_SHIM = os.path.join(HERE, "payload", "main_shim.js")

START_TOKEN = "'__ANTIGRAVITY_CHINESE_LOCALIZATION_START__';"
END_TOKEN = "'__ANTIGRAVITY_CHINESE_LOCALIZATION_END__';"
MAIN_START_MARKER = "/* __ANTIGRAVITY_CHINESE_LOCALIZATION_MAIN_START__ */"
MAIN_END_MARKER = "/* __ANTIGRAVITY_CHINESE_LOCALIZATION_MAIN_END__ */"

TARGETS = [
    ("Antigravity-Patcher", os.path.join(SRC, "patcher.py"), "Antigravity 汉化补丁（安装/更新）"),
    ("Restore", os.path.join(SRC, "restore.py"), "Antigravity 汉化还原"),
]


def log(msg):
    sys.stdout.write(msg + "\n")
    sys.stdout.flush()


def hr(ch="="):
    log(ch * 68)


def fmt_size(nbytes):
    return "%.1f MB" % (nbytes / 1048576.0)


def tree_size(path):
    """目录总字节数。"""
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def check_python():
    if sys.version_info < (3, 9):
        raise SystemExit("x 需要 Python 3.9 或更高版本，当前为 %s" % sys.version.split()[0])
    log("  Python      : %s" % sys.version.split()[0])
    log("  解释器      : %s" % sys.executable)


def check_pyinstaller():
    try:
        import PyInstaller  # noqa: F401
    except Exception:
        raise SystemExit(
            "x 未安装 PyInstaller。请先执行：\n    python -m pip install --upgrade pyinstaller"
        )
    log("  PyInstaller : %s" % getattr(PyInstaller, "__version__", "?"))
    return [sys.executable, "-m", "PyInstaller"]


# payload 基准（v16 字典 3596 键）。这些是"下限"而非精确值：注入脚本迭代时条目只会增不会
# 无故减少，一旦有人误传了截断/串版本的 inject.js，下面任一条都会立刻失败。
PAYLOAD_MIN_BYTES = 760000
PAYLOAD_MIN_KEYS = 3500
PAYLOAD_REQUIRED_MARKERS = (
    "__MP_DYNAMIC_RULES__",
    "function getThoughtHeaderTranslation",
    "data-ag-localization-skip",
)


def count_main_map_keys(text):
    """数主翻译表 map = new Map(Object.entries({ ... })) 的顶层键数量。

    不做完整 JS 解析，只按花括号深度扫描（跳过字符串），足够识别"被截断的 payload"。
    """
    anchor = "const map = new Map(Object.entries({"
    start = text.find(anchor)
    if start < 0:
        return -1
    i = text.index("{", start + len(anchor) - 1) + 1
    depth = 1
    quote = None
    esc = False
    keys = 0
    while i < len(text) and depth > 0:
        ch = text[i]
        if quote:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                break
        elif ch == ":" and depth == 1:
            keys += 1
        i += 1
    return keys


def check_payload():
    if not os.path.isfile(PAYLOAD):
        raise SystemExit("x 缺少注入脚本：%s" % PAYLOAD)
    with open(PAYLOAD, "rb") as fh:
        raw = fh.read()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SystemExit("x payload 不是合法 UTF-8：%s" % exc)
    if raw.startswith(b"\xef\xbb\xbf"):
        raise SystemExit("x payload 不应带 UTF-8 BOM（会破坏首行标记）")
    n_start = text.count(START_TOKEN)
    n_end = text.count(END_TOKEN)
    if n_start != 1 or n_end != 1:
        raise SystemExit(
            "x payload 标记异常：START=%d（应为 1），END=%d（应为 1）" % (n_start, n_end)
        )
    if not text.lstrip().startswith(START_TOKEN):
        raise SystemExit("x payload 未以 START 标记开头，注入后会破坏 preload 语法")
    if "require(" in text:
        raise SystemExit("x payload 中出现了 require(，注入块必须自包含")
    missing = [m for m in PAYLOAD_REQUIRED_MARKERS if m not in text]
    if missing:
        raise SystemExit("x payload 缺少关键特征串：%s（可能是别的版本/被截断）" % ", ".join(missing))
    if len(raw) < PAYLOAD_MIN_BYTES:
        raise SystemExit(
            "x payload 只有 %d 字节，低于基准 %d 字节（疑似被截断）" % (len(raw), PAYLOAD_MIN_BYTES)
        )
    keys = count_main_map_keys(text)
    if keys < PAYLOAD_MIN_KEYS:
        raise SystemExit(
            "x 主翻译表只有 %d 个键，低于基准 %d（疑似被截断或串了旧版本）" % (keys, PAYLOAD_MIN_KEYS)
        )
    log("  payload     : %s" % PAYLOAD)
    log("                 %d 字节 / %d 字符，主翻译表 %d 键" % (len(raw), len(text), keys))
    log("                 标记 START=1 / END=1、无 require(、关键特征串齐全（校验通过）")
    return len(raw), len(text)


# 主进程 shim 基准。它必须 require('electron')，所以不能套用 payload 的「禁止 require(」检查。
SHIM_MIN_BYTES = 200000
SHIM_REQUIRED_MARKERS = (
    "require('electron')",
    "Menu.buildFromTemplate",
    "showMessageBox",
    "Confirm Quit",
    "var CATALOG",
    "Mark Unread",
    "Fork in Current Workspace",
)


def check_shim():
    """校验 payload\\main_shim.js：标记、特征串、字节下限。"""
    if not os.path.isfile(PAYLOAD_SHIM):
        raise SystemExit("x 缺少主进程 shim：%s" % PAYLOAD_SHIM)
    with open(PAYLOAD_SHIM, "rb") as fh:
        raw = fh.read()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SystemExit("x main_shim.js 不是合法 UTF-8：%s" % exc)
    if raw.startswith(b"\xef\xbb\xbf"):
        raise SystemExit("x main_shim.js 不应带 UTF-8 BOM")
    n_start = text.count(MAIN_START_MARKER)
    n_end = text.count(MAIN_END_MARKER)
    if n_start != 1 or n_end != 1:
        raise SystemExit(
            "x main_shim.js 标记异常：MAIN_START=%d（应为 1），MAIN_END=%d（应为 1）"
            % (n_start, n_end)
        )
    if not text.lstrip().startswith(MAIN_START_MARKER):
        raise SystemExit("x main_shim.js 未以 MAIN_START 标记开头")
    missing = [m for m in SHIM_REQUIRED_MARKERS if m not in text]
    if missing:
        raise SystemExit("x main_shim.js 缺少关键特征串：%s" % ", ".join(missing))
    if len(raw) < SHIM_MIN_BYTES:
        raise SystemExit(
            "x main_shim.js 只有 %d 字节，低于基准 %d 字节（疑似被截断）"
            % (len(raw), SHIM_MIN_BYTES)
        )
    log("  shim        : %s" % PAYLOAD_SHIM)
    log("                 %d 字节 / %d 字符，MAIN 标记各 1、关键特征串齐全（校验通过）"
        % (len(raw), len(text)))
    return len(raw), len(text)


def compile_sources():
    """预编译检查，避免 PyInstaller 到一半才发现语法错误。"""
    import ast

    for name in os.listdir(SRC):
        if not name.endswith(".py") or name.startswith("_"):
            continue
        path = os.path.join(SRC, name)
        with open(path, "rb") as fh:
            source = fh.read()
        try:
            ast.parse(source, filename=path)
        except SyntaxError as exc:
            raise SystemExit("x 语法错误 %s:%s %s" % (path, exc.lineno, exc.msg))
        log("  语法检查通过: %s" % name)


def clean():
    for path in (DIST, BUILD, SMOKE_TMP):
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
            log("  已删除 %s" % path)


def build_one(pyi_cmd, name, script, desc, onefile=True):
    """打包一个目标。onefile=True 出单文件，False 出 onedir 目录形态。"""
    mode = "onefile" if onefile else "onedir"
    log("")
    log("-> 正在打包 %s —— %s（%s）" % (name, desc, mode))
    data_arg = "%s%spayload" % (PAYLOAD, os.pathsep)
    distpath = DIST if onefile else DIST_ONEDIR
    workpath = os.path.join(BUILD, "%s-%s" % (name, mode))
    specpath = os.path.join(BUILD, mode)
    os.makedirs(workpath, exist_ok=True)
    os.makedirs(specpath, exist_ok=True)
    shim_arg = "%s%spayload" % (PAYLOAD_SHIM, os.pathsep)
    cmd = list(pyi_cmd) + [
        "--noconfirm",
        "--clean",
        "--onefile" if onefile else "--onedir",
        "--console",
        "--name", name,
        "--distpath", distpath,
        "--workpath", workpath,
        "--specpath", specpath,
        "--paths", SRC,
        "--add-data", data_arg,
        "--add-data", shim_arg,
        "--hidden-import", "agcn_core",
        "--exclude-module", "tkinter",
        "--exclude-module", "unittest",
        "--exclude-module", "pydoc",
        "--exclude-module", "doctest",
        "--exclude-module", "email",
        "--exclude-module", "http",
        "--exclude-module", "xml",
        "--exclude-module", "pdb",
        script,
    ]
    log("   %s" % " ".join(cmd[3:]))
    started = time.time()
    proc = subprocess.run(cmd, cwd=HERE)
    elapsed = time.time() - started
    if proc.returncode != 0:
        raise SystemExit("x 打包 %s（%s）失败（PyInstaller 退出码 %d）"
                         % (name, mode, proc.returncode))
    if onefile:
        exe = os.path.join(DIST, name + ".exe")
        if not os.path.isfile(exe):
            raise SystemExit("x 打包结束但未找到产物：%s" % exe)
        log("   √ 完成，用时 %.1f 秒，单文件 %d 字节（%s）"
            % (elapsed, os.path.getsize(exe), fmt_size(os.path.getsize(exe))))
    else:
        outdir = os.path.join(DIST_ONEDIR, name)
        exe = os.path.join(outdir, name + ".exe")
        if not os.path.isfile(exe):
            raise SystemExit("x 打包结束但未找到产物：%s" % exe)
        total = tree_size(outdir)
        log("   √ 完成，用时 %.1f 秒，目录 %d 字节（%s，含 exe %d 字节）"
            % (elapsed, total, fmt_size(total), os.path.getsize(exe)))
    return exe


SMOKE_TMP = os.path.join(HERE, "_smoke_tmp")


def run_frozen(exe, extra_args, timeout=300, allow_fallback=True):
    """运行 PyInstaller 产物，返回 (rc, out, err)。

    allow_fallback=True 时，若命中 "Could not create temporary directory"（onefile 在受管控
    环境的默认临时目录里无法解包），改用本目录下的临时目录重试一次。

    allow_fallback=False 时绝不改环境，用于证明 onedir 产物在默认 %TEMP% 下确实能启动。
    """
    def _run(tmpdir):
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        if tmpdir:
            env["TEMP"] = tmpdir
            env["TMP"] = tmpdir
            os.makedirs(tmpdir, exist_ok=True)
        proc = subprocess.run(
            [exe] + extra_args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            timeout=timeout,
        )
        return (
            proc.returncode,
            (proc.stdout or b"").decode("utf-8", "replace"),
            (proc.stderr or b"").decode("utf-8", "replace"),
        )

    rc, out, err = _run(None)
    if allow_fallback and rc != 0 and "Could not create temporary directory" in (out + err):
        log("   ! 默认临时目录不可用（受管控环境），回退到 %s 重试" % SMOKE_TMP)
        rc, out, err = _run(SMOKE_TMP)
    return rc, out, err


def smoke(exe, extra_args, expect_payload_bytes, allow_fallback=True, expect_extra=None):
    """冒烟：只跑 --version，不触碰任何真实安装目录。返回 (ok, 说明)。"""
    rc, out, err = run_frozen(exe, extra_args, allow_fallback=allow_fallback)
    label = os.path.basename(exe)
    if rc != 0:
        return False, "退出码 %d\n%s\n%s" % (rc, out.strip(), err.strip())
    if str(expect_payload_bytes) not in out:
        return False, "未能读到内嵌 payload（期望输出含 %d）\n%s" % (expect_payload_bytes, out)
    if expect_extra and str(expect_extra) not in out:
        return False, "未能读到内嵌主进程 shim（期望输出含 %s）\n%s" % (expect_extra, out)
    log("   √ 冒烟通过：%s --version" % label)
    for line in out.strip().splitlines():
        if "payload" in line or "版本" in line:
            log("       " + line.strip())
    return True, ""


def main(argv=None):
    ap = argparse.ArgumentParser(description="打包 Antigravity 汉化补丁工具")
    ap.add_argument("--clean-only", action="store_true", help="只清理中间产物")
    ap.add_argument("--keep-build", action="store_true", help="保留 build 中间目录")
    ap.add_argument("--no-smoke", action="store_true", help="跳过打包后的 --version 冒烟")
    ap.add_argument("--only", choices=["all", "onefile", "onedir"], default="all",
                    help="只打某一种形态（默认 all）")
    args = ap.parse_args(argv)

    do_onefile = args.only in ("all", "onefile")
    do_onedir = args.only in ("all", "onedir")

    hr()
    log("  Antigravity 汉化补丁工具 —— 打包脚本")
    hr()

    if args.clean_only:
        clean()
        log("清理完成。")
        return 0

    log("[1/5] 检查环境")
    check_python()
    pyi_cmd = check_pyinstaller()
    payload_bytes, payload_chars = check_payload()
    shim_bytes, shim_chars = check_shim()

    log("")
    log("[2/5] 预编译检查源码")
    compile_sources()

    log("")
    log("[3/5] 清理旧产物")
    clean()

    log("")
    log("[4/5] PyInstaller 打包")
    built = []          # [(name, desc, onefile, exe_path)]
    for name, script, desc in TARGETS:
        if do_onefile:
            exe = build_one(pyi_cmd, name, script, desc, onefile=True)
            built.append((name, desc, True, exe))
        if do_onedir:
            exe = build_one(pyi_cmd, name, script, desc, onefile=False)
            built.append((name, desc, False, exe))

    log("")
    log("[5/5] 冒烟测试（只调用 --version，不触碰真实安装目录）")
    problems = []
    if args.no_smoke:
        log("  已跳过。")
    else:
        # 先测 onedir：要求它在“默认 TEMP、不回退”下就跑通 —— 这是本机受限环境的可用形态。
        for name, _desc, onefile, exe in built:
            if onefile:
                continue
            ok, detail = smoke(exe, ["--version"], payload_bytes, allow_fallback=False,
                               expect_extra=str(shim_bytes))
            if not ok:
                problems.append("onedir %s 冒烟失败：%s" % (name, detail))
        # 再测 onefile：允许回退；失败只提示，不让整体失败（它是给普通用户机器的形态）。
        for name, _desc, onefile, exe in built:
            if not onefile:
                continue
            ok, detail = smoke(exe, ["--version"], payload_bytes, allow_fallback=True,
                               expect_extra=str(shim_bytes))
            if not ok:
                problems.append("onefile %s 冒烟失败：%s" % (name, detail))
                log("   ! onefile %s 未能启动（不影响 onedir 形态）：%s"
                    % (name, detail.splitlines()[0] if detail else ""))

    if not args.keep_build:
        shutil.rmtree(BUILD, ignore_errors=True)
        log("")
        log("  已清理中间目录 build/")

    log("")
    hr()
    log("  打包完成！产物：")
    for name, desc, onefile, exe in built:
        if onefile:
            log("    [onefile] %-64s %8s   %s"
                % (exe, fmt_size(os.path.getsize(exe)), desc))
        else:
            outdir = os.path.join(DIST_ONEDIR, name)
            log("    [onedir ] %-64s %8s   %s"
                % (exe, fmt_size(tree_size(outdir)), desc))
    log("")
    log(r"  普通机器：直接双击 dist\Antigravity-Patcher.exe（单文件，可单独拷走）。")
    log("  受限环境（onefile 报 Could not create temporary directory）：")
    log(r"      改用 dist\onedir\Antigravity-Patcher\Antigravity-Patcher.exe（整个目录一起拷走）。")
    hr()

    if problems:
        log("")
        log("  ! 冒烟发现有 %d 个问题：" % len(problems))
        for p in problems:
            log("    - " + p.replace("\n", "\n      "))
        # onefile 在受限环境启动不了属于已知环境限制，不判整体失败；但 onedir 失败必须失败。
        if any(p.startswith("onedir") for p in problems):
            log("")
            log("  x onedir 形态冒烟失败，打包结果不可用。")
            return 1
        log("")
        log("  （onefile 的失败通常是受管控环境的临时目录限制，onedir 形态可用。）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
