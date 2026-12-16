# -*- coding: utf-8 -*-
"""Antigravity 汉化补丁核心模块。

包含：安装目录定位、payload 读取、备份、幂等注入、注入校验、asar 解包与回滚、日志。

本模块被 patcher.py 与 restore.py 共用，打包时由 PyInstaller 自动收集。
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time

APP_DISPLAY_NAME = "Antigravity"
PATCHER_VERSION = "1.5.0"
PATCHER_BUILD = "2026-12-16"
# 内置汉化脚本（payload\inject.js）的版本标识与主翻译表条目数，仅用于 --version 展示与自检提示。
PAYLOAD_TAG = "v16"
PAYLOAD_DICT_KEYS = 3596

START_MARKER = "__ANTIGRAVITY_CHINESE_LOCALIZATION_START__"
END_MARKER = "__ANTIGRAVITY_CHINESE_LOCALIZATION_END__"
START_TOKEN = "'" + START_MARKER + "';"
END_TOKEN = "'" + END_MARKER + "';"

# 规范要求的剥离正则：从 START 标记（含引号与分号）匹配到 END 标记（含引号与分号）
INJECT_BLOCK_RE = re.compile(
    re.escape(START_TOKEN) + r"[\s\S]*?" + re.escape(END_TOKEN)
)

# ---------------------------------------------------------------------------
# 主进程原生 UI 汉化（main.js 末尾追加的主进程 shim）
#
# 与 preload 注入块不同：preload 注入块必须自包含（不能 require 任何模块），
# 而主进程 shim 的整个意义就是去 monkey-patch electron.dialog / electron.Menu，
# 所以它开头就要 require('electron')。两者用各自的标记，互不干扰。
# ---------------------------------------------------------------------------
MAIN_START_MARKER = "/* __ANTIGRAVITY_CHINESE_LOCALIZATION_MAIN_START__ */"
MAIN_END_MARKER = "/* __ANTIGRAVITY_CHINESE_LOCALIZATION_MAIN_END__ */"
MAIN_SHIM_RE = re.compile(
    re.escape(MAIN_START_MARKER) + r"[\s\S]*?" + re.escape(MAIN_END_MARKER)
)
# 旧格式（v1.3.0 及以前的手工部署）直接把 shim 正文追加到 main.js 末尾，没有 MAIN 标记。
# 这段注释头是旧格式唯一的可信锚点，用于把"无标记尾部"安全迁移成带标记的新格式。
MAIN_LEGACY_HEAD = "/* === Antigravity 主进程原生 UI 汉化"
MAIN_SHIM_TAG = "v2"
# v2 起 shim 内嵌官方 zh-CN 菜单词典（CATALOG）的条目数，用于 --version 展示与自检。
MAIN_SHIM_DICT_KEYS = 3879

ORIG_SUFFIX = ".agcn.orig"
BACKUP_SUFFIX = ".agcn.bak"

# ---------------------------------------------------------------------------
# 退出码
# ---------------------------------------------------------------------------
EXIT_OK = 0
EXIT_FAIL = 1
EXIT_BAD_ARGS = 2
EXIT_NOT_FOUND = 3
EXIT_VERIFY = 4


# ---------------------------------------------------------------------------
# 控制台 / 日志
# ---------------------------------------------------------------------------
class _NullStream(object):
    """noconsole 打包时 stdout 可能为 None 的兜底。"""

    def write(self, _s):
        return 0

    def flush(self):
        return None

    def isatty(self):
        return False


def setup_console():
    """把 stdout/stderr 切成 UTF-8，避免 Windows 控制台中文乱码。"""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is None:
            setattr(sys, name, _NullStream())
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def log_dir():
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or tempfile.gettempdir()
    return os.path.join(base, "AntigravityCNPatcher")


def log_path():
    return os.path.join(log_dir(), "patch.log")


class Logger(object):
    """同时输出到控制台与 %LOCALAPPDATA%\\AntigravityCNPatcher\\patch.log。"""

    def __init__(self, tag="patcher", echo=True):
        self.tag = tag
        self.echo = echo
        self._fh = None
        try:
            os.makedirs(log_dir(), exist_ok=True)
            self._fh = open(log_path(), "a", encoding="utf-8", errors="replace")
        except Exception:
            self._fh = None

    def _emit(self, level, msg):
        ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = "[%s] [%s] [%s] %s" % (ts, self.tag, level, msg)
        if self._fh is not None:
            try:
                self._fh.write(line + "\n")
                self._fh.flush()
            except Exception:
                pass
        if self.echo:
            try:
                print(line, flush=True)
            except Exception:
                pass

    def info(self, msg):
        self._emit("INFO", msg)

    def step(self, msg):
        self._emit("STEP", msg)

    def warn(self, msg):
        self._emit("WARN", msg)

    def error(self, msg):
        self._emit("ERROR", msg)

    def close(self):
        if self._fh is not None:
            try:
                self._fh.close()
            except Exception:
                pass
            self._fh = None


def banner(title, subtitle=""):
    """打印中文横幅。"""
    line = "=" * 64
    try:
        print(line, flush=True)
        print("  " + title, flush=True)
        if subtitle:
            print("  " + subtitle, flush=True)
        print(line, flush=True)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 安装目录定位
# ---------------------------------------------------------------------------
def default_install_dir():
    local = os.environ.get("LOCALAPPDATA") or os.path.join(
        os.environ.get("USERPROFILE", r"C:\Users\Default"), "AppData", "Local"
    )
    return os.path.join(local, "Programs", "antigravity")


def registry_install_dirs(log=None):
    """依次扫描 HKCU / HKLM（含 WOW6432Node）Uninstall 项，返回疑似安装目录列表。"""
    results = []
    try:
        import winreg  # type: ignore
    except Exception:
        if log:
            log.warn("当前环境没有 winreg 模块，跳过注册表探测。")
        return results

    roots = [
        (
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
        ),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
        ),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
        ),
    ]
    for hive, subkey in roots:
        try:
            with winreg.OpenKey(hive, subkey) as root:
                index = 0
                while True:
                    try:
                        name = winreg.EnumKey(root, index)
                    except OSError:
                        break
                    index += 1
                    try:
                        with winreg.OpenKey(root, name) as item:
                            display = _reg_value(item, "DisplayName")
                            if not display or "antigravity" not in str(display).lower():
                                continue
                            loc = _reg_value(item, "InstallLocation") or ""
                            icon = _reg_value(item, "DisplayIcon") or ""
                            uninstall = _reg_value(item, "UninstallString") or ""
                            if log:
                                log.info(
                                    "注册表命中：%s（DisplayName=%s）" % (name, display)
                                )
                            for candidate in _candidates_from_registry(loc, icon, uninstall):
                                if candidate not in results:
                                    results.append(candidate)
                    except OSError:
                        continue
        except OSError:
            continue
    return results


def _reg_value(key, name):
    try:
        import winreg  # type: ignore

        value, _kind = winreg.QueryValueEx(key, name)
        return value
    except Exception:
        return None


def _candidates_from_registry(location, icon, uninstall):
    """把 InstallLocation / DisplayIcon / UninstallString 折算成可能的安装根目录。"""
    out = []

    def add(path):
        if not path:
            return
        path = _strip_quotes(str(path).strip())
        if not path:
            return
        if "," in path and path.lower().split(",")[-1].strip().isdigit():
            path = path.split(",")[0]
        path = _strip_quotes(path.strip())
        if not path:
            return
        if os.path.splitext(path)[1].lower() in (".exe", ".ico", ".dll"):
            path = os.path.dirname(path)
        if os.path.basename(path).lower().startswith("uninstall"):
            path = os.path.dirname(path)
        if path:
            out.append(os.path.normpath(path))

    add(location)
    add(icon)
    add(uninstall)
    return out


def _strip_quotes(text):
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
        text = text[1:-1]
    return text


def resources_of(app_dir):
    return os.path.join(app_dir, "resources")


def looks_like_install_dir(path):
    """判断一个目录是否像 Antigravity 安装根目录。"""
    if not path:
        return False
    res = resources_of(path)
    if not os.path.isdir(res):
        return False
    exe = os.path.join(path, "Antigravity.exe")
    if os.path.isfile(exe):
        return True
    # 允许只存在 resources 的最小安装树（自测 / 精简安装）
    return os.path.isdir(os.path.join(res, "app")) or os.path.isfile(
        os.path.join(res, "app.asar")
    )


def find_install_dir(explicit=None, logger=None, quiet=False):
    """按 (1)--app-dir (2)注册表 (3)默认 %LOCALAPPDATA% 的顺序定位安装目录。

    返回 (路径, 来源说明)；找不到返回 (None, 详细原因列表)。
    """
    notes = []

    def say(msg):
        notes.append(msg)
        if logger and not quiet:
            logger.info(msg)

    if explicit:
        path = os.path.normpath(os.path.abspath(explicit))
        say("[1] 使用命令行 --app-dir 指定目录：%s" % path)
        if looks_like_install_dir(path):
            return path, "命令行 --app-dir"
        if os.path.isdir(path):
            say("    该目录存在但结构不完整，仍按指定目录处理。")
            return path, "命令行 --app-dir"
        say("    x 该目录不存在：%s" % path)
        return None, notes

    for candidate in registry_install_dirs(logger):
        say("[2] 注册表候选：%s" % candidate)
        if looks_like_install_dir(candidate):
            return os.path.normpath(candidate), "注册表 Uninstall 项"
        say("    x 该候选目录不包含 resources\\app，跳过。")

    fallback = default_install_dir()
    say("[3] 默认路径候选：%s" % fallback)
    if looks_like_install_dir(fallback):
        return os.path.normpath(fallback), "默认安装路径 LOCALAPPDATA\\Programs\\antigravity"
    say("    x 默认路径不存在或不是有效安装目录。")

    return None, notes


def preload_path(app_dir):
    return os.path.join(resources_of(app_dir), "app", "dist", "preload.js")


def orig_backup_path(app_dir):
    return preload_path(app_dir) + ORIG_SUFFIX


def app_dist_dir(app_dir):
    return os.path.join(resources_of(app_dir), "app", "dist")


def main_path(app_dir):
    r"""主进程入口 main.js（Electron 读取 resources\app\dist\main.js）。"""
    return os.path.join(app_dist_dir(app_dir), "main.js")


def main_orig_backup_path(app_dir):
    return main_path(app_dir) + ORIG_SUFFIX


def app_asar_path(app_dir):
    return os.path.join(resources_of(app_dir), "app.asar")


def disabled_asar_path(app_dir):
    return os.path.join(resources_of(app_dir), "app.asar.disabled")


def unpacked_dir_path(app_dir):
    return os.path.join(resources_of(app_dir), "app.asar.unpacked")


# ---------------------------------------------------------------------------
# payload / 运行形态
# ---------------------------------------------------------------------------
def runtime_mode():
    """返回 (是否已打包, 形态说明)。区分 onefile 与 onedir 两种 PyInstaller 产物。

    onefile 会把自身解包到临时目录，sys._MEIPASS 指向 %TEMP% 下的 _MEIxxxx；
    onedir 的 sys._MEIPASS 就是 exe 同级目录下的 _internal。
    """
    if not getattr(sys, "frozen", False):
        return False, "Python 脚本（未打包）"
    meipass = os.path.abspath(getattr(sys, "_MEIPASS", "") or "")
    exe_dir = os.path.abspath(os.path.dirname(sys.executable))
    # PyInstaller 6.x 的 onedir：资源放在 <exe 所在目录>\_internal，sys._MEIPASS 指向这个 _internal。
    if meipass and os.path.normcase(os.path.basename(meipass)) == "_internal" \
            and os.path.normcase(os.path.dirname(meipass)) == os.path.normcase(exe_dir):
        return True, "PyInstaller onedir 目录形态 exe"
    # PyInstaller 5.x 及更早的 onedir：sys._MEIPASS 就是 exe 所在目录。
    if meipass and os.path.normcase(meipass) == os.path.normcase(exe_dir):
        return True, "PyInstaller onedir 目录形态 exe"
    return True, "PyInstaller onefile 单文件 exe"


def payload_candidates(name="inject.js"):
    """按优先级返回 payload 的可能路径。name 区分注入脚本与主进程 shim。"""
    cands = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        cands.append(os.path.join(sys._MEIPASS, "payload", name))
        cands.append(os.path.join(sys._MEIPASS, name))
    here = os.path.dirname(os.path.abspath(__file__))
    cands.append(os.path.join(here, "..", "payload", name))
    cands.append(os.path.join(here, "payload", name))
    cands.append(os.path.join(os.getcwd(), "payload", name))
    return [os.path.normpath(p) for p in cands]


def load_payload_text(explicit=None, logger=None):
    """读取要注入的 preload JS（UTF-8 文本）并做基本合法性检查。"""
    paths = [explicit] if explicit else payload_candidates("inject.js")
    for path in paths:
        if path and os.path.isfile(path):
            with open(path, "rb") as fh:
                raw = fh.read()
            text = decode_bytes(raw)
            if START_TOKEN not in text or END_TOKEN not in text:
                raise RuntimeError("payload 缺少 START/END 标记，拒绝注入：%s" % path)
            if logger:
                logger.info(
                    "已加载内置 payload：%s（%d 字节 / %d 字符）" % (path, len(raw), len(text))
                )
            return text, path, len(raw)
    raise FileNotFoundError(
        "找不到 payload\\inject.js。请确认 exe 打包时包含 --add-data，或源码运行时 payload 目录存在。"
    )


def load_shim_text(explicit=None, logger=None):
    """读取主进程 shim（payload\\main_shim.js）并校验 MAIN 标记。"""
    paths = [explicit] if explicit else payload_candidates("main_shim.js")
    for path in paths:
        if path and os.path.isfile(path):
            with open(path, "rb") as fh:
                raw = fh.read()
            text = decode_bytes(raw)
            if MAIN_START_MARKER not in text or MAIN_END_MARKER not in text:
                raise RuntimeError("主进程 shim 缺少 MAIN_START/MAIN_END 标记，拒绝注入：%s" % path)
            if logger:
                logger.info(
                    "已加载主进程 shim：%s（%d 字节 / %d 字符）" % (path, len(raw), len(text))
                )
            return text, path, len(raw)
    raise FileNotFoundError(
        "找不到 payload\\main_shim.js。请确认 exe 打包时包含 --add-data，或源码运行时 payload 目录存在。"
    )


# ---------------------------------------------------------------------------
# 文本 / 文件工具
# ---------------------------------------------------------------------------
def decode_bytes(raw):
    """无损解码：保留任意非 UTF-8 字节（surrogateescape）。"""
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", "surrogateescape")
    return raw.decode("utf-8", "surrogateescape")


def encode_text(text, has_bom=False):
    data = text.encode("utf-8", "surrogateescape")
    if has_bom:
        data = b"\xef\xbb\xbf" + data
    return data


def read_text_file(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    return decode_bytes(raw), raw.startswith(b"\xef\xbb\xbf")


class WriteBlockedError(OSError):
    """目标文件写入失败。

    最常见的原因是：未签名的可执行文件（PyInstaller 打包的 exe）被系统安全策略
    （WDAC / 写沙箱）限制，只能写入用户工作目录，写 Antigravity 安装目录会
    PermissionError；也可能是目录只读、被占用或权限不足。

    异常 message 里直接带有可照着操作的中文指引，即使调用方没有专门捕获，
    用户也能看到有意义的提示。
    """

    def __init__(self, path, cause=None, stage=""):
        self.path = path
        self.cause = cause
        self.stage = stage
        detail = ""
        if cause is not None:
            detail = "%s: %s" % (type(cause).__name__, cause)
        text = (
            "目标目录写入被系统安全策略拦截，请尝试以管理员身份运行，"
            "或改用源码模式 python src/patcher.py。\n"
            "  目标文件：%s" % path
        )
        if stage:
            text += "\n  失败环节：%s" % stage
        if detail:
            text += "\n  底层错误：%s" % detail
        OSError.__init__(self, text)
        self.message = text

    def __str__(self):
        return self.message or OSError.__str__(self)


def is_write_blocked(exc):
    """判断一个异常是否属于「目标目录不让写」（安全策略 / 只读 / 权限不足）。"""
    if isinstance(exc, WriteBlockedError):
        return True
    if isinstance(exc, PermissionError):
        return True
    if isinstance(exc, OSError):
        return getattr(exc, "errno", None) in (1, 13)  # EPERM / EACCES
    return False


def describe_write_blocked(path=None):
    """受限环境下给用户看的多行中文指引（现象 / 原因 / 两种解决方式）。"""
    lines = []
    if path:
        lines.append("  目标文件：%s" % path)
    lines.extend([
        "  现象：写 Antigravity 安装目录失败，报 PermissionError / 拒绝访问。",
        "  原因：本机安全策略（WDAC / 写沙箱）限制了未签名的可执行文件，只允许它写",
        "        用户工作目录，不允许写安装目录（这不是补丁逻辑错误，也不是目录权限问题）。",
        "  解决方式（任选其一）：",
        "    1) 右键「以管理员身份运行」Antigravity-Patcher.exe 后重试；",
        "    2) 改用源码模式运行（Python 不受该策略限制）：",
        "       python src\\patcher.py --app-dir \"<Antigravity 安装目录>\" --yes",
        "       还原：python src\\restore.py --app-dir \"<Antigravity 安装目录>\" --yes",
    ])
    return "\n".join(lines)


def _remove_if_exists(path):
    """尽力删除临时文件，任何异常都不向外扩散。"""
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def _fallback_tmp_path(path):
    """回退路径使用的同目录固定临时文件名（不依赖 tempfile.mkstemp）。"""
    directory = os.path.dirname(os.path.abspath(path))
    return os.path.join(directory, ".agcn_" + os.path.basename(path) + ".tmp")


def _atomic_write_bytes_fallback(path, data, mkstemp_error=None):
    """mkstemp 被拒绝时的回退写入：同目录固定临时名 open('wb') + os.replace。

    与正常路径同样保证「先完整写入临时文件，成功后才替换目标文件」：
    写失败时清理临时文件，原文件保持原样，绝不留半成品。
    """
    tmp = _fallback_tmp_path(path)
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError as exc:
        _remove_if_exists(tmp)
        reason = "mkstemp 不可用"
        if mkstemp_error is not None:
            reason += "（%s）" % type(mkstemp_error).__name__
        raise WriteBlockedError(
            path, exc, "%s，回退写入临时文件 %s 也失败" % (reason, tmp)
        ) from exc
    except Exception:
        _remove_if_exists(tmp)
        raise
    return path


def atomic_write_bytes(path, data):
    """同目录临时文件 + os.replace，避免写坏原文件。

    正常路径：tempfile.mkstemp 生成随机临时文件 -> 写入并 fsync -> os.replace，
    保持原有原子性，行为与旧版完全一致。

    受限环境（未签名 exe 被安全策略 / 沙箱限制，mkstemp 直接抛 PermissionError）：
    回退到「同目录固定临时名 + open('wb') + os.replace」。回退也失败时抛出
    WriteBlockedError，其 message 带清晰中文指引。
    """
    directory = os.path.dirname(os.path.abspath(path))
    try:
        os.makedirs(directory, exist_ok=True)
    except OSError as exc:
        raise WriteBlockedError(path, exc, "创建目标目录 %s" % directory) from exc

    try:
        fd, tmp = tempfile.mkstemp(prefix=".agcn_", suffix=".tmp", dir=directory)
    except OSError as exc:
        # 受限环境下 mkstemp 本身就可能被拒绝（连随机临时文件都建不了），改走回退路径。
        return _atomic_write_bytes_fallback(path, data, exc)

    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        _remove_if_exists(tmp)
        raise


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 256), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# 注入 / 剥离 / 校验
# ---------------------------------------------------------------------------
def strip_injection(text):
    """删除所有已存在的注入块，返回 (清理后的文本, 删除块数)。

    除了规范中的 START..END 正则外，还会精确抵消“追加时额外添加的换行”：
    注入格式为 原内容 + NL + payload + NL，因此当注入块位于文件末尾时，
    同时移除其前面的一个换行与结尾的换行，使还原结果与原始文件逐字节一致。
    """
    matches = list(INJECT_BLOCK_RE.finditer(text))
    if not matches:
        return text, 0
    cleaned = text
    for match in reversed(matches):
        start, end = match.start(), match.end()
        head = cleaned[:start]
        tail = cleaned[end:]
        if not tail.strip(" \t\r\n"):
            if head.endswith("\n"):
                head = head[:-1]
            cleaned = head + tail.lstrip("\r\n")
        else:
            cleaned = head + tail
    return cleaned, len(matches)


def build_injected_text(original_text, payload_text):
    """先剥离旧块，再在文件末尾追加 payload。

    追加格式严格为：原内容 + 一个换行 + payload 本体（payload 末尾的换行先去掉，
    不额外追加结尾换行）。这与上游 JS 版汉化工具写出的文件格式逐字节一致，
    因此“内容已是最新”的重复运行，重建结果与磁盘上的现有文件完全相同，
    不会出现每次运行都多/少字节的漂移。
    """
    cleaned, removed = strip_injection(original_text)
    body = payload_text.rstrip("\r\n")
    new_text = cleaned + "\n" + body
    return new_text, removed


# ---- 主进程 shim 的剥离 / 追加 -------------------------------------------
def main_shim_body(shim_text):
    """取出 shim 里 MAIN_START/MAIN_END 之间的正文（去掉两端空白）。"""
    start = shim_text.find(MAIN_START_MARKER)
    end = shim_text.find(MAIN_END_MARKER)
    if start < 0 or end < 0 or end < start:
        return ""
    return shim_text[start + len(MAIN_START_MARKER):end].strip("\r\n")


def strip_main_shim(text, shim_text=None):
    """删除 main.js 里的主进程 shim，返回 (清理后的文本, 删除段数)。

    两种格式都要能剥离：
      1) v1.4.0 起的新格式：MAIN_START_MARKER .. MAIN_END_MARKER 注释块；
      2) 旧格式（v1.3.0 及以前的手工部署）：没有标记，整段 shim 正文直接追加在文件末尾。
    旧格式只认「从 MAIN_LEGACY_HEAD 到文件末尾」且内容与内置 shim 正文逐字符相同的情况，
    避免误删用户自己写在 main.js 末尾的代码。
    """
    cleaned = text
    removed = 0
    matches = list(MAIN_SHIM_RE.finditer(cleaned))
    for match in reversed(matches):
        head = cleaned[:match.start()]
        tail = cleaned[match.end():]
        if not tail.strip(" \t\r\n"):
            if head.endswith("\n"):
                head = head[:-1]
            cleaned = head + tail.lstrip("\r\n")
        else:
            cleaned = head + tail
        removed += 1

    body = main_shim_body(shim_text) if shim_text else ""
    if body:
        idx = cleaned.rfind(MAIN_LEGACY_HEAD)
        if idx >= 0 and cleaned[idx:].rstrip("\r\n") == body.strip("\r\n"):
            # 旧格式是「原文件原样 + shim 正文」直接拼在末尾（v1.3.0 的 apply 脚本用
            # orig.rstrip("\r\n") + "\n" + shim 写回，等于保留了原文件自己的结尾换行），
            # 所以这里把 shim 之前的内容原样保留，不再多吃一个换行，才能逐字节还原。
            cleaned = cleaned[:idx]
            removed += 1
    return cleaned, removed


def build_main_shimmed_text(original_text, shim_text):
    """先剥离旧的 shim，再把带标记的 shim 追加到 main.js 末尾（幂等零漂移）。"""
    cleaned, removed = strip_main_shim(original_text, shim_text)
    body = shim_text.rstrip("\r\n")
    return cleaned + "\n" + body, removed


# ---- 轻量 JS 括号/语法粗检 -------------------------------------------------
def js_bracket_check(text):
    """扫描 JS 文本，检查 (), [], {} 是否配平；跳过字符串/注释/模板串/正则。

    返回 (ok, message)。
    """
    n = len(text)
    stack = []
    pairs = {")": "(", "]": "[", "}": "{"}
    i = 0
    prev = ""
    tick = chr(96)

    def line_of(pos):
        return text.count("\n", 0, pos) + 1

    while i < n:
        ch = text[i]
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if ch in ("'", '"'):
            quote = ch
            j = i + 1
            closed = False
            while j < n:
                c2 = text[j]
                if c2 == "\\":
                    j += 2
                    continue
                if c2 == quote:
                    closed = True
                    break
                if c2 == "\n":
                    break
                j += 1
            if not closed:
                return False, "第 %d 行附近的字符串未闭合" % line_of(i)
            i = j + 1
            prev = "a"
            continue
        if ch == tick:
            j = i + 1
            depth = 0
            closed = False
            while j < n:
                c2 = text[j]
                if c2 == "\\":
                    j += 2
                    continue
                if depth == 0 and c2 == tick:
                    closed = True
                    break
                if c2 == "$" and j + 1 < n and text[j + 1] == "{":
                    depth += 1
                    j += 2
                    continue
                if depth > 0 and c2 == "}":
                    depth -= 1
                j += 1
            if not closed:
                return False, "第 %d 行附近的模板字符串未闭合" % line_of(i)
            i = j + 1
            prev = "a"
            continue
        if ch == "/" and (prev == "" or prev in "=(,:[!&|?{};+-*%<>~^"):
            j = i + 1
            in_class = False
            closed = False
            while j < n:
                c2 = text[j]
                if c2 == "\\":
                    j += 2
                    continue
                if c2 == "[":
                    in_class = True
                elif c2 == "]":
                    in_class = False
                elif c2 == "/" and not in_class:
                    closed = True
                    break
                elif c2 == "\n":
                    break
                j += 1
            if closed:
                i = j + 1
                prev = "a"
                continue
        if ch in "([{":
            stack.append((ch, i))
        elif ch in ")]}":
            if not stack:
                return False, "第 %d 行出现多余的 '%s'" % (line_of(i), ch)
            top, pos = stack[-1]
            if top != pairs[ch]:
                return False, "第 %d 行的 '%s' 与第 %d 行的 '%s' 不匹配" % (
                    line_of(i),
                    ch,
                    line_of(pos),
                    top,
                )
            stack.pop()
        if not ch.isspace():
            prev = ch
        i += 1

    if stack:
        top, pos = stack[-1]
        return False, "第 %d 行的 '%s' 未闭合" % (line_of(pos), top)
    return True, "括号配平检查通过"


def js_syntax_check(path, logger=None):
    """如系统有 node 则调用 node --check；没有则跳过（不算失败）。"""
    node = shutil.which("node") or shutil.which("node.exe")
    if not node:
        return True, "skipped: 未检测到 node，跳过 node --check"
    try:
        proc = subprocess.run(
            [node, "--check", path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=120,
        )
        if proc.returncode == 0:
            return True, "node --check 通过"
        detail = (proc.stderr or b"").decode("utf-8", "replace").strip()
        return False, "node --check 失败：%s" % detail[:800]
    except Exception as exc:
        if logger:
            logger.warn("node --check 调用异常，跳过：%s" % exc)
        return True, "skipped: node --check 调用异常 %s" % exc


def verify_injected_file(path, clean_size, logger=None):
    """按规范校验注入结果，返回 (ok, 明细列表)。"""
    details = []
    try:
        text, _bom = read_text_file(path)
    except Exception as exc:
        return False, ["读取注入后的文件失败：%s" % exc]

    ok = True
    start_count = text.count(START_MARKER)
    end_count = text.count(END_MARKER)
    details.append("(1) START 标记出现 %d 次（期望 1 次）" % start_count)
    if start_count != 1:
        ok = False
    details.append("(2) END 标记出现 %d 次（期望 1 次）" % end_count)
    if end_count != 1:
        ok = False

    bracket_ok, bracket_msg = js_bracket_check(text)
    node_ok, node_msg = js_syntax_check(path, logger)
    details.append("(3) 语法粗检：%s；%s" % (bracket_msg, node_msg))
    if not (bracket_ok and node_ok):
        ok = False

    try:
        new_size = os.path.getsize(path)
    except OSError:
        new_size = -1
    details.append(
        "(4) 文件大小 %d 字节 > 原始 %d 字节：%s"
        % (new_size, clean_size, "是" if new_size > clean_size else "否")
    )
    if new_size <= clean_size:
        ok = False

    matches = list(INJECT_BLOCK_RE.finditer(text))
    if len(matches) != 1:
        ok = False
        details.append("附加检查：完整注入块数量为 %d（期望 1）" % len(matches))
    else:
        tail = text[matches[0].end():]
        if tail.strip():
            ok = False
            details.append("附加检查：注入块之后还有 %d 个非空白字符" % len(tail.strip()))
    return ok, details


def verify_main_shimmed_file(path, clean_size, logger=None):
    """校验主进程 shim 注入结果，返回 (ok, 明细列表)。"""
    details = []
    try:
        text, _bom = read_text_file(path)
    except Exception as exc:
        return False, ["读取注入后的 main.js 失败：%s" % exc]

    ok = True
    start_count = text.count(MAIN_START_MARKER)
    end_count = text.count(MAIN_END_MARKER)
    details.append("(1) MAIN_START 标记出现 %d 次（期望 1 次）" % start_count)
    if start_count != 1:
        ok = False
    details.append("(2) MAIN_END 标记出现 %d 次（期望 1 次）" % end_count)
    if end_count != 1:
        ok = False

    bracket_ok, bracket_msg = js_bracket_check(text)
    node_ok, node_msg = js_syntax_check(path, logger)
    details.append("(3) 语法粗检：%s；%s" % (bracket_msg, node_msg))
    if not (bracket_ok and node_ok):
        ok = False

    try:
        new_size = os.path.getsize(path)
    except OSError:
        new_size = -1
    details.append(
        "(4) 文件大小 %d 字节 > 原始 %d 字节：%s"
        % (new_size, clean_size, "是" if new_size > clean_size else "否")
    )
    if new_size <= clean_size:
        ok = False

    matches = list(MAIN_SHIM_RE.finditer(text))
    if len(matches) != 1:
        ok = False
        details.append("附加检查：完整 shim 块数量为 %d（期望 1）" % len(matches))
    else:
        tail = text[matches[0].end():]
        if tail.strip():
            ok = False
            details.append("附加检查：shim 块之后还有 %d 个非空白字符" % len(tail.strip()))
    return ok, details


# ---------------------------------------------------------------------------
# 备份
# ---------------------------------------------------------------------------
def ensure_backup(preload, logger):
    """备份原始 preload.js -> preload.js.agcn.orig（已存在则绝不覆盖）。"""
    backup = preload + ORIG_SUFFIX
    if os.path.exists(backup):
        logger.info("备份已存在，保持不变：%s" % backup)
        return backup, "exists"
    if not os.path.exists(preload):
        raise FileNotFoundError("preload.js 不存在，无法备份：%s" % preload)
    text, _bom = read_text_file(preload)
    if INJECT_BLOCK_RE.search(text):
        logger.warn(
            "当前 preload.js 已含汉化注入块且没有备份，跳过备份（还原时将直接剥离注入块）。"
        )
        return None, "skipped-already-patched"
    tmp = backup + ".tmp"
    shutil.copy2(preload, tmp)
    os.replace(tmp, backup)
    logger.info("已备份原始文件：%s（%d 字节）" % (backup, os.path.getsize(backup)))
    return backup, "created"


def restore_from_backup(preload, backup, logger):
    """把备份复制回 preload.js（先留安全副本，便于失败回滚）。"""
    safety = preload + BACKUP_SUFFIX
    try:
        shutil.copy2(preload, safety)
        logger.info("还原前安全副本：%s" % safety)
    except Exception as exc:
        logger.warn("创建还原前安全副本失败（继续）：%s" % exc)
        safety = None
    tmp = preload + ".restore.tmp"
    shutil.copy2(backup, tmp)
    os.replace(tmp, preload)
    logger.info("已从备份还原 preload.js：%s" % backup)
    return safety


def ensure_main_backup(main, logger):
    """备份原始 main.js -> main.js.agcn.orig（已存在则绝不覆盖）。"""
    backup = main + ORIG_SUFFIX
    if os.path.exists(backup):
        logger.info("主进程备份已存在，保持不变：%s" % backup)
        return backup, "exists"
    if not os.path.exists(main):
        raise FileNotFoundError("main.js 不存在，无法备份：%s" % main)
    text, _bom = read_text_file(main)
    if MAIN_SHIM_RE.search(text) or MAIN_LEGACY_HEAD in text:
        logger.warn(
            "当前 main.js 已含主进程 shim 且没有备份，跳过备份（还原时将直接剥离 shim）。"
        )
        return None, "skipped-already-patched"
    tmp = backup + ".tmp"
    shutil.copy2(main, tmp)
    os.replace(tmp, backup)
    logger.info("已备份原始文件：%s（%d 字节）" % (backup, os.path.getsize(backup)))
    return backup, "created"


def restore_main_from_backup(main, backup, logger):
    """把备份复制回 main.js（先留安全副本，便于失败回滚）。"""
    safety = main + BACKUP_SUFFIX
    try:
        shutil.copy2(main, safety)
        logger.info("还原前安全副本：%s" % safety)
    except Exception as exc:
        logger.warn("创建还原前安全副本失败（继续）：%s" % exc)
        safety = None
    tmp = main + ".restore.tmp"
    shutil.copy2(backup, tmp)
    os.replace(tmp, main)
    logger.info("已从备份还原 main.js：%s" % backup)
    return safety


# ---------------------------------------------------------------------------
# asar 解包（纯 Python，无第三方依赖）
# ---------------------------------------------------------------------------
class AsarError(RuntimeError):
    """asar 解析 / 解包失败。"""


def _u32(data, offset):
    return struct.unpack_from("<I", data, offset)[0]


def _align4(value):
    return (value + 3) & ~3


def _max_extent(tree):
    """递归求目录树里 offset+size 的最大值，用于判断 data 段起点是否正确。

    只统计**真正打包在 asar 数据区里**的条目：
      * unpacked=true 的条目（如 app.asar.unpacked 里的原生模块）没有 offset，
        其文件内容根本不在 asar 数据区里，绝不能把它的 size 算进 extent；
      * 没有 offset 字段的条目同理。
    否则树里只要有一个几十 MB 的 unpacked 文件，extent 就会远超数据区实际长度，
    导致误判「数据区不足」而解包失败（Antigravity 2.39.0 起就会这样）。
    """
    best = 0
    stack = [tree]
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        files = node.get("files")
        if isinstance(files, dict):
            for _name, child in files.items():
                if not isinstance(child, dict):
                    continue
                if "files" in child:
                    stack.append(child)
                    continue
                if child.get("unpacked"):
                    continue
                raw_offset = child.get("offset")
                if raw_offset is None:
                    continue
                try:
                    end = int(raw_offset) + int(child.get("size", 0) or 0)
                except Exception:
                    continue
                if end > best:
                    best = end
    return best


def parse_asar_header(path, logger=None):
    """解析 asar 头部，返回 (tree_dict, data_start)。

    Chromium Pickle 头布局（本机实测的 electron asar）：
        u32[0]  = 4                  头部长度字段自身
        u32[4]  = header payload size
        u32[8]  = 8 + json_len       （部分版本写作整段 payload 长度）
        u32[12] = json_len
        \16     = JSON 目录树（4 字节对齐）
    data 段起点 = 8 + u32[4]。

    不同工具版本存在 8 / 12 / 16 三种 JSON 起始偏移，这里用“能解析成 JSON 且
    树内最大 offset+size 放得下”作为判据做多候选探测，避免单一假设失效。
    """
    if not os.path.isfile(path):
        raise AsarError("asar 文件不存在：%s" % path)
    total = os.path.getsize(path)
    if total < 16:
        raise AsarError("asar 文件过小，头部不完整：%s（%d 字节）" % (path, total))

    errors = []
    with open(path, "rb") as fh:
        head = fh.read(32)
        if len(head) < 16:
            raise AsarError("asar 头部读取失败：%s" % path)
        u0 = _u32(head, 0)
        u4 = _u32(head, 4)
        u8 = _u32(head, 8)
        u12 = _u32(head, 12)

        if logger:
            logger.info(
                "asar 头部：u32[0]=%d u32[4]=%d u32[8]=%d u32[12]=%d 文件大小=%d"
                % (u0, u4, u8, u12, total)
            )

        candidates = []
        seen = set()
        for json_start in (16, 12, 8):
            if json_start == 16:
                json_len = u12
            elif json_start == 12:
                json_len = u8
            else:
                json_len = u4
            if json_len <= 0 or json_start + json_len > total:
                continue
            hints = [8 + u4, 8 + u8, _align4(json_start + json_len), json_start + json_len]
            for data_start in hints:
                if 0 < data_start <= total:
                    key = (json_start, json_len, data_start)
                    if key in seen:
                        continue
                    seen.add(key)
                    candidates.append(key)

        for json_start, json_len, data_start in candidates:
            fh.seek(json_start)
            blob = fh.read(json_len)
            if not blob:
                continue
            stripped = blob.rstrip(b"\x00 \t\r\n")
            try:
                text = stripped.decode("utf-8")
                tree = json.loads(text)
            except Exception as exc:
                errors.append("JSON@%d(len=%d) 解析失败：%s" % (json_start, json_len, exc))
                continue
            if not isinstance(tree, dict) or "files" not in tree:
                errors.append("JSON@%d 不是合法 asar 目录树（缺少 files）" % json_start)
                continue
            max_end = _max_extent(tree)
            available = total - data_start
            if max_end > available:
                errors.append(
                    "JSON@%d data_start=%d 数据区不足：需要 %d，实际 %d"
                    % (json_start, data_start, max_end, available)
                )
                continue
            if logger:
                logger.info(
                    "asar 目录树解析成功：JSON@%d len=%d data_start=%d，数据区 %d 字节，"
                    "树内最大 extent=%d" % (json_start, json_len, data_start, available, max_end)
                )
            return tree, data_start

    raise AsarError(
        "无法解析 asar 头部（尝试 8/12/16 三种 JSON 偏移均失败）：%s%s"
        % (path, ("；" + "；".join(errors[:4])) if errors else "")
    )


def _safe_join(root, *parts):
    """安全拼接，阻止 ../ 逃逸。"""
    target = os.path.normpath(os.path.join(root, *parts))
    root_abs = os.path.normpath(os.path.abspath(root))
    target_abs = os.path.normpath(os.path.abspath(target))
    if target_abs != root_abs and not target_abs.startswith(root_abs + os.sep):
        raise AsarError("asar 内存在非法路径（试图逃逸目标目录）：%s" % os.path.join(*parts))
    return target_abs


def extract_asar(asar_path, dest_dir, unpacked_dir=None, logger=None):
    """把 asar 完整解包到 dest_dir，返回统计信息 dict。

    unpacked_dir 存在时，对标记 unpacked=true 的条目从该目录复制真实文件
    （app.asar.unpacked），并覆盖解包结果。
    """
    tree, data_start = parse_asar_header(asar_path, logger)
    total = os.path.getsize(asar_path)
    os.makedirs(dest_dir, exist_ok=True)

    stats = {
        "files": 0,
        "dirs": 0,
        "unpacked": 0,
        "links": 0,
        "bytes": 0,
        "missing_unpacked": [],
        "integrity_fail": [],
    }

    with open(asar_path, "rb") as fh:
        stack = [("", tree)]
        while stack:
            prefix, node = stack.pop()
            files = node.get("files")
            if not isinstance(files, dict):
                continue
            for name, child in files.items():
                if not isinstance(child, dict):
                    continue
                rel = os.path.join(prefix, name) if prefix else name
                if "files" in child:
                    target = _safe_join(dest_dir, rel)
                    os.makedirs(target, exist_ok=True)
                    stats["dirs"] += 1
                    stack.append((rel, child))
                    continue

                target = _safe_join(dest_dir, rel)
                os.makedirs(os.path.dirname(target), exist_ok=True)

                if child.get("link"):
                    stats["links"] += 1
                    if logger:
                        logger.warn("跳过符号链接条目：%s -> %s" % (rel, child.get("link")))
                    continue

                is_unpacked = bool(child.get("unpacked"))
                try:
                    size = int(child.get("size", 0) or 0)
                    offset = int(child.get("offset", 0) or 0)
                except Exception:
                    raise AsarError("asar 条目 size/offset 非法：%s" % rel)

                if is_unpacked:
                    stats["unpacked"] += 1
                    source = None
                    if unpacked_dir:
                        candidate = os.path.join(unpacked_dir, rel.replace("/", os.sep))
                        if os.path.isfile(candidate):
                            source = candidate
                    if source:
                        shutil.copy2(source, target)
                        stats["files"] += 1
                        stats["bytes"] += os.path.getsize(target)
                        continue
                    stats["missing_unpacked"].append(rel)
                    # 回落到 asar 内联数据（部分版本 unpacked 条目仍保留数据）

                if offset < 0 or size < 0 or data_start + offset + size > total:
                    raise AsarError(
                        "asar 条目越界：%s（offset=%d size=%d data_start=%d 文件大小=%d）"
                        % (rel, offset, size, data_start, total)
                    )
                fh.seek(data_start + offset)
                blob = fh.read(size)
                if len(blob) != size:
                    raise AsarError(
                        "asar 条目读取不完整：%s（期望 %d 字节，实得 %d）"
                        % (rel, size, len(blob))
                    )
                with open(target, "wb") as out:
                    out.write(blob)
                stats["files"] += 1
                stats["bytes"] += size

                integrity = child.get("integrity")
                if isinstance(integrity, dict):
                    block_size = int(integrity.get("blockSize", 0) or 0)
                    blocks = integrity.get("blocks") or []
                    if block_size and blocks and size <= block_size * 4:
                        digest = hashlib.sha256(blob).hexdigest()
                        expected = [str(b).lower() for b in blocks]
                        if digest not in expected:
                            stats["integrity_fail"].append(rel)

    if logger:
        logger.info(
            "asar 解包完成：文件 %d（其中 unpacked %d）、目录 %d、共 %d 字节"
            % (stats["files"], stats["unpacked"], stats["dirs"], stats["bytes"])
        )
        if stats["missing_unpacked"]:
            logger.warn(
                "有 %d 个 unpacked 条目在 app.asar.unpacked 中缺失：%s"
                % (len(stats["missing_unpacked"]), ", ".join(stats["missing_unpacked"][:5]))
            )
        if stats["integrity_fail"]:
            logger.warn(
                "有 %d 个条目 integrity 校验不一致（解包结果可能不可靠）：%s"
                % (len(stats["integrity_fail"]), ", ".join(stats["integrity_fail"][:5]))
            )
    return stats


def _overlay_copy(src_dir, dst_dir):
    """递归把 src_dir 覆盖复制到 dst_dir。"""
    for root, _dirs, files in os.walk(src_dir):
        rel = os.path.relpath(root, src_dir)
        target_root = dst_dir if rel == "." else os.path.join(dst_dir, rel)
        os.makedirs(target_root, exist_ok=True)
        for name in files:
            source = os.path.join(root, name)
            target = os.path.join(target_root, name)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy2(source, target)


def extract_asar_or_die(app_dir, logger):
    """把 resources\\app.asar 解包成 resources\\app，并把 asar 改名为 .disabled。

    流程：解到同目录临时目录 -> 校验 dist\\preload.js 存在 -> 旧 app 目录改名
    -> 解包结果原子就位 -> 禁用 asar。任何一步失败都回滚到调用前状态。
    """
    asar = app_asar_path(app_dir)
    dest = os.path.join(resources_of(app_dir), "app")
    staging = dest + ".__agcn_extract"
    old_dir = dest + ".__agcn_old"
    unpacked = unpacked_dir_path(app_dir)

    if not os.path.isfile(asar):
        raise AsarError("找不到 app.asar：%s" % asar)

    logger.step("开始解包 app.asar -> %s" % dest)
    for leftover in (staging, old_dir):
        if os.path.isdir(leftover):
            logger.warn("清理上次残留目录：%s" % leftover)
            shutil.rmtree(leftover, ignore_errors=True)

    try:
        stats = extract_asar(asar, staging, unpacked, logger)
    except Exception as exc:
        shutil.rmtree(staging, ignore_errors=True)
        raise AsarError("asar 解包失败，已清理临时目录并回滚：%s" % exc)

    staged_preload = os.path.join(staging, "dist", "preload.js")
    if not os.path.isfile(staged_preload):
        shutil.rmtree(staging, ignore_errors=True)
        raise AsarError(
            "asar 解包结果缺少 dist\\preload.js，判定解包不可靠，已回滚（未改动安装目录）。"
        )

    if os.path.isdir(unpacked):
        try:
            _overlay_copy(unpacked, staging)
            logger.info("已合并 app.asar.unpacked 到解包结果：%s" % unpacked)
        except Exception as exc:
            shutil.rmtree(staging, ignore_errors=True)
            raise AsarError("合并 app.asar.unpacked 失败，已回滚：%s" % exc)

    moved_old = False
    disabled_ok = False
    disabled_asar = disabled_asar_path(app_dir)
    try:
        if os.path.isdir(dest):
            os.replace(dest, old_dir)
            moved_old = True
            logger.info("已把旧 app 目录临时改名为：%s" % old_dir)
        os.replace(staging, dest)
        logger.info("已把解包结果就位：%s" % dest)

        if os.path.exists(disabled_asar):
            os.remove(disabled_asar)
            logger.warn("已删除同名的旧 app.asar.disabled")
        os.replace(asar, disabled_asar)
        disabled_ok = True
        logger.info("已把 app.asar 改名为 app.asar.disabled（禁用原 asar）")
    except Exception as exc:
        logger.error("解包结果就位失败，开始回滚：%s" % exc)
        if moved_old and os.path.isdir(dest) and not os.path.isdir(old_dir):
            shutil.rmtree(dest, ignore_errors=True)
        if moved_old and os.path.isdir(old_dir):
            try:
                os.replace(old_dir, dest)
                logger.info("已恢复原 app 目录。")
            except Exception as exc2:
                logger.error("恢复原 app 目录失败：%s" % exc2)
        if disabled_ok:
            try:
                os.replace(disabled_asar, asar)
                logger.info("已把 app.asar.disabled 改回 app.asar。")
            except Exception as exc3:
                logger.error("恢复 app.asar 失败：%s" % exc3)
        shutil.rmtree(staging, ignore_errors=True)
        raise AsarError("解包流程失败并已回滚：%s" % exc)

    if moved_old:
        shutil.rmtree(old_dir, ignore_errors=True)

    return stats


# ---------------------------------------------------------------------------
# 进程 / 状态检查
# ---------------------------------------------------------------------------
def is_app_running():
    """检查 Antigravity.exe 是否在运行（只检测，绝不结束进程）。"""
    try:
        proc = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq Antigravity.exe", "/NH"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
        )
        out = (proc.stdout or b"").decode("mbcs", "replace").lower()
        return "antigravity.exe" in out
    except Exception:
        return False


def inspect_state(app_dir):
    """收集当前安装目录的汉化状态，供 UI / 命令行展示。"""
    preload = preload_path(app_dir)
    state = {
        "app_dir": app_dir,
        "preload": preload,
        "preload_exists": os.path.isfile(preload),
        "orig_exists": os.path.isfile(preload + ORIG_SUFFIX),
        "asar_exists": os.path.isfile(app_asar_path(app_dir)),
        "disabled_asar_exists": os.path.isfile(disabled_asar_path(app_dir)),
        "injected": False,
        "start_count": 0,
        "end_count": 0,
        "size": 0,
        "orig_size": 0,
        "inject_blocks": 0,
    }
    if state["preload_exists"]:
        state["size"] = os.path.getsize(preload)
        try:
            text, _bom = read_text_file(preload)
            state["start_count"] = text.count(START_MARKER)
            state["end_count"] = text.count(END_MARKER)
            state["inject_blocks"] = len(list(INJECT_BLOCK_RE.finditer(text)))
            state["injected"] = state["inject_blocks"] > 0
        except Exception:
            pass
    backup = preload + ORIG_SUFFIX
    if os.path.isfile(backup):
        state["orig_size"] = os.path.getsize(backup)

    # ---- 主进程 main.js（原生对话框 / 右键菜单等）的状态 ----
    main = main_path(app_dir)
    state["main"] = main
    state["main_exists"] = os.path.isfile(main)
    state["main_orig_exists"] = os.path.isfile(main + ORIG_SUFFIX)
    state["main_shimmed"] = False
    state["main_size"] = 0
    state["main_orig_size"] = 0
    state["main_shim_blocks"] = 0
    state["main_legacy_shim"] = False
    if state["main_exists"]:
        state["main_size"] = os.path.getsize(main)
        try:
            text, _bom = read_text_file(main)
            state["main_shim_blocks"] = len(list(MAIN_SHIM_RE.finditer(text)))
            state["main_legacy_shim"] = (
                state["main_shim_blocks"] == 0 and MAIN_LEGACY_HEAD in text
            )
            state["main_shimmed"] = (
                state["main_shim_blocks"] > 0 or state["main_legacy_shim"]
            )
        except Exception:
            pass
    main_backup = main + ORIG_SUFFIX
    if os.path.isfile(main_backup):
        state["main_orig_size"] = os.path.getsize(main_backup)
    return state
