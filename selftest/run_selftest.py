# -*- coding: utf-8 -*-
"""Antigravity 汉化补丁工具 —— 安全自测脚本。

安全边界：只在本机临时目录里伪造安装树做测试，绝不读取/写入真实安装目录的内容
（仅以只读方式复制真实原版 preload 作为样本），绝不启动或停止 Antigravity 进程。

用法：
    python selftest/run_selftest.py                # 测 Python 源码 + dist 下已存在的 exe
    python selftest/run_selftest.py --no-exe       # 只测源码
    python selftest/run_selftest.py --report selftest/REPORT.txt

退出码：0 全部通过，1 有失败项。
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC_DIR = os.path.join(ROOT, "src")
DIST_DIR = os.path.join(ROOT, "dist")
DIST_ONEDIR = os.path.join(DIST_DIR, "onedir")
PAYLOAD_PATH = os.path.join(ROOT, "payload", "inject.js")
SHIM_PATH = os.path.join(ROOT, "payload", "main_shim.js")

sys.path.insert(0, SRC_DIR)
import agcn_core as core  # noqa: E402

START = core.START_MARKER
END = core.END_MARKER
PAYLOAD_BYTES = os.path.getsize(PAYLOAD_PATH) if os.path.isfile(PAYLOAD_PATH) else -1
SHIM_BYTES = os.path.getsize(SHIM_PATH) if os.path.isfile(SHIM_PATH) else -1

REAL_INSTALL = os.path.join(
    os.environ.get("LOCALAPPDATA", ""), "Programs", "antigravity"
)
REAL_DIST = os.path.join(REAL_INSTALL, "resources", "app", "dist")
# 2.38 时代备份名是 preload.orig.js，2.39 起是 preload.js.agcn.orig，两个都认。
REAL_ORIG_CANDIDATES = [
    os.path.join(REAL_DIST, "preload.js" + core.ORIG_SUFFIX),
    os.path.join(REAL_DIST, "preload.orig.js"),
]


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Results(object):
    def __init__(self):
        self.rows = []
        self.failed = 0
        self.passed = 0

    def add(self, name, ok, detail=""):
        ok = bool(ok)
        if ok:
            self.passed += 1
        else:
            self.failed += 1
        self.rows.append((name, ok, detail))
        sys.stdout.write(("[PASS] " if ok else "[FAIL] ") + name)
        if detail:
            sys.stdout.write("  -> " + detail)
        sys.stdout.write("\n")
        sys.stdout.flush()
        return ok

    def check(self, name, cond, detail=""):
        return self.add(name, cond, detail)


# PyInstaller 单文件 exe 的解包目录：优先系统临时目录，若该环境不允许在那里建子目录
# （部分受限沙箱会这样），回退到本工程目录下的临时目录（实测可用）。
FALLBACK_TMP = os.path.join(ROOT, "_selftest_mei_tmp")
_NOFILE_TMP_ERROR = "Could not create temporary directory"


def _spawn(cmd, cwd, env, timeout):
    proc = subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )
    out = (proc.stdout or b"").decode("utf-8", "replace")
    err = (proc.stderr or b"").decode("utf-8", "replace")
    return proc.returncode, out, err


def run_cmd(cmd, cwd=None, timeout=300):
    """运行命令并返回 (rc, stdout, stderr)。

    PyInstaller 单文件 exe 启动时要解包到 %TEMP% 下的 _MEI 子目录；个别受管控
    环境不允许在默认临时目录建子目录（报 "Could not create temporary directory!"），
    这种情况自动换到 FALLBACK_TMP 重试一次，避免把环境问题误判成程序缺陷。
    """
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    try:
        rc, out, err = _spawn(cmd, cwd, env, timeout)
        if rc != 0 and _NOFILE_TMP_ERROR in (out + err):
            os.makedirs(FALLBACK_TMP, exist_ok=True)
            env2 = dict(env)
            env2["TEMP"] = FALLBACK_TMP
            env2["TMP"] = FALLBACK_TMP
            rc, out, err = _spawn(cmd, cwd, env2, timeout)
            out = "[已回退临时目录] " + out
        return rc, out, err
    except subprocess.TimeoutExpired:
        return -1, "", "TIMEOUT"
    except Exception as exc:
        return -2, "", "EXEC-ERROR: %s" % exc


def read_bytes(path):
    with open(path, "rb") as fh:
        return fh.read()


# 伪造的原始 main.js（主进程入口）。真实文件里必须有 require('electron')，
# 用来验证「追加 shim 后语法仍合法、且 strip 能精确还原」。
SAMPLE_MAIN = (
    "// selftest main entry\n"
    "const { app, BrowserWindow, dialog } = require('electron');\n"
    "function createWindow() {\n"
    "  const win = new BrowserWindow({ width: 800, height: 600 });\n"
    "}\n"
    "app.whenReady().then(() => { createWindow(); });\n"
).encode("utf-8")


def make_tree(base, preload_bytes, with_asar=False, main_bytes=SAMPLE_MAIN):
    """在 base 下伪造安装树：base/resources/app/dist/{preload.js,main.js}"""
    dist = os.path.join(base, "resources", "app", "dist")
    os.makedirs(dist)
    preload = os.path.join(dist, "preload.js")
    with open(preload, "wb") as fh:
        fh.write(preload_bytes)
    if main_bytes is not None:
        with open(os.path.join(dist, "main.js"), "wb") as fh:
            fh.write(main_bytes)
    return preload


def build_fake_asar(asar_path, entries, unpacked_names=()):
    """按 Electron asar 官方布局造一个合法 asar，用于测试纯 Python 解包器。

    布局：u32=4 | u32 headerBufSize | [u32 payloadSize | u32 jsonLen | json | pad] | data
    entries: {相对路径(posix): bytes}
    """
    tree = {"files": {}}
    blobs = []
    offset = 0
    for name in sorted(entries):
        data = entries[name]
        parts = name.split("/")
        node = tree
        for part in parts[:-1]:
            node = node["files"].setdefault(part, {"files": {}})
        item = {"size": len(data)}
        if name in unpacked_names:
            item["unpacked"] = True
        else:
            item["offset"] = str(offset)
            blobs.append(data)
            offset += len(data)
        node["files"][parts[-1]] = item

    json_bytes = json.dumps(tree, ensure_ascii=False).encode("utf-8")
    padded = (len(json_bytes) + 3) & ~3
    header_buf_size = 8 + padded
    payload_size = 4 + padded
    with open(asar_path, "wb") as fh:
        fh.write(struct.pack("<I", 4))
        fh.write(struct.pack("<I", header_buf_size))
        fh.write(struct.pack("<I", payload_size))
        fh.write(struct.pack("<I", len(json_bytes)))
        fh.write(json_bytes)
        fh.write(b"\x00" * (padded - len(json_bytes)))
        for blob in blobs:
            fh.write(blob)
    return tree


def load_sample_preload():
    """取真实原版 preload 的只读副本；拿不到则退化成一份最小合法 preload。"""
    for real_orig in REAL_ORIG_CANDIDATES:
        if os.path.isfile(real_orig):
            data = read_bytes(real_orig)
            return data, "真实原版 %s 只读副本（%d 字节）" % (os.path.basename(real_orig), len(data))
    fallback = (
        "// minimal preload for selftest\n"
        "const { contextBridge, ipcRenderer } = require('electron');\n"
        "window.__agcn_selftest = true;\n"
        "contextBridge.exposeInMainWorld('api', { ping: () => ipcRenderer.invoke('ping') });\n"
    ).encode("utf-8")
    return fallback, "内置最小 preload 样本（%d 字节，未找到真实原版）" % len(fallback)


def count_marks(path):
    text = read_bytes(path).decode("utf-8", "surrogateescape")
    return text.count(START), text.count(END)


def count_main_marks(path):
    """统计 main.js 里的 MAIN_START / MAIN_END / 完整 shim 块数量。"""
    text = read_bytes(path).decode("utf-8", "surrogateescape")
    return (
        text.count(core.MAIN_START_MARKER),
        text.count(core.MAIN_END_MARKER),
        len(list(core.MAIN_SHIM_RE.finditer(text))),
    )


def cmd_for(mode):
    if mode == "python":
        return [sys.executable, os.path.join(SRC_DIR, "patcher.py")]
    return [mode]


def restore_cmd_for(mode):
    if mode == "python":
        return [sys.executable, os.path.join(SRC_DIR, "restore.py")]
    return [mode]


def test_patcher_flow(res, mode, label, sample, tmp_root):
    """完整走一遍：注入 -> 幂等重跑 -> 还原 -> keep-orig。"""
    base = os.path.join(tmp_root, "flow_" + label)
    os.makedirs(base)
    preload = make_tree(base, sample)
    backup = preload + core.ORIG_SUFFIX
    payload_text, _ppath, _pbytes = core.load_payload_text()
    marker = payload_text[:0] or "getThoughtHeaderTranslation"
    patcher = cmd_for(mode) + ["--app-dir", base, "--yes"]

    rc, out, err = run_cmd(patcher)
    res.check("%s 首次运行退出码 0" % label, rc == 0, "rc=%d %s" % (rc, (out + err).strip().splitlines()[-1] if (out + err).strip() else ""))
    s, e = count_marks(preload)
    res.check("%s 注入后 START 标记恰 1 处" % label, s == 1, "实际 %d" % s)
    res.check("%s 注入后 END 标记恰 1 处" % label, e == 1, "实际 %d" % e)
    size_after_1 = os.path.getsize(preload)
    res.check("%s 注入后文件变大" % label, size_after_1 > len(sample), "%d > %d" % (size_after_1, len(sample)))
    res.check("%s 生成备份 preload.js.agcn.orig" % label, os.path.isfile(backup), backup)
    if os.path.isfile(backup):
        res.check("%s 备份与原版逐字节相同" % label, sha256_file(backup) == sha256_bytes(sample))
    patched_text = read_bytes(preload).decode("utf-8", "surrogateescape")
    res.check("%s payload 内容确实写入（特征串）" % label, marker in patched_text)
    res.check("%s 注入块数量为 1" % label, len(list(core.INJECT_BLOCK_RE.finditer(patched_text))) == 1)
    hash_after_1 = sha256_file(preload)

    # 第二次运行（幂等）
    rc2, out2, err2 = run_cmd(patcher)
    s2, e2 = count_marks(preload)
    res.check("%s 第二次运行退出码 0" % label, rc2 == 0, "rc=%d" % rc2)
    res.check("%s 幂等：START 仍只有 1 处" % label, s2 == 1, "实际 %d" % s2)
    res.check("%s 幂等：END 仍只有 1 处" % label, e2 == 1, "实际 %d" % e2)
    res.check(
        "%s 幂等：重复运行输出文件哈希不变" % label,
        sha256_file(preload) == hash_after_1,
        "size=%d" % os.path.getsize(preload),
    )
    if os.path.isfile(backup):
        res.check("%s 幂等：备份未被改写" % label, sha256_file(backup) == sha256_bytes(sample))

    # 核心函数级：对“已注入最新 payload”的文本再跑一次 build_injected_text，应逐字节不变
    patched_now = read_bytes(preload).decode("utf-8", "surrogateescape")
    _p_text, _p_path, _p_bytes = core.load_payload_text()
    rebuilt, _rm = core.build_injected_text(patched_now, _p_text)
    res.check(
        "%s 重建结果与现有文件逐字节一致（不产生多余换行/字节漂移）" % label,
        core.encode_text(rebuilt, False) == read_bytes(preload),
        "现有 %d 字节，重建 %d 字节" % (len(read_bytes(preload)), len(core.encode_text(rebuilt, False))),
    )

    # 还原（默认删除备份）
    rc3, out3, err3 = run_cmd(restore_cmd_for(mode) + ["--app-dir", base, "--yes"])
    res.check("%s 还原退出码 0" % label, rc3 == 0, "rc=%d" % rc3)
    res.check("%s 还原后与原始样本逐字节相同" % label, read_bytes(preload) == sample)
    res.check("%s 还原后 START/END 均为 0" % label, count_marks(preload) == (0, 0))
    res.check("%s 默认还原会删除备份" % label, not os.path.exists(backup))

    # 再注入一次，用 --keep-orig 还原
    rc4, _o, _e = run_cmd(patcher)
    rc5, _o5, _e5 = run_cmd(restore_cmd_for(mode) + ["--app-dir", base, "--keep-orig", "--yes"])
    res.check("%s --keep-orig 还原后备份保留" % label, (rc5 == 0 and os.path.isfile(backup)), "rc=%d" % rc5)
    res.check("%s --keep-orig 还原后文件仍等于原版" % label, read_bytes(preload) == sample)

    # ---- 主进程 main.js（v1.4.0 起一并注入） ----
    # 上面 keep-orig 分支最后把 preload 还原了，这里再注入一次进入"已打补丁"状态。
    rc0, _o0, _e0 = run_cmd(patcher)
    res.check("%s 主进程用例：重新注入退出码 0" % label, rc0 == 0, "rc=%d" % rc0)
    main = core.main_path(base)
    main_backup = main + core.ORIG_SUFFIX
    res.check("%s main.js 已生成" % label, os.path.isfile(main), main)
    if os.path.isfile(main):
        ms, me, mb = count_main_marks(main)
        res.check("%s main.js 注入后 MAIN 标记各 1 处" % label, (ms, me) == (1, 1),
                  "START=%d END=%d" % (ms, me))
        res.check("%s main.js 注入后恰 1 个完整 shim 块" % label, mb == 1, "实际 %d" % mb)
        res.check("%s main.js 注入后文件变大" % label, os.path.getsize(main) > len(SAMPLE_MAIN),
                  "%d > %d" % (os.path.getsize(main), len(SAMPLE_MAIN)))
        res.check("%s 生成主进程备份 main.js.agcn.orig" % label, os.path.isfile(main_backup))
        if os.path.isfile(main_backup):
            res.check("%s 主进程备份与原版逐字节相同" % label,
                      read_bytes(main_backup) == SAMPLE_MAIN)
        main_patched = read_bytes(main).decode("utf-8", "surrogateescape")
        res.check("%s main.js 含 shim 特征串（Menu.buildFromTemplate）" % label,
                  "Menu.buildFromTemplate" in main_patched)
        res.check("%s main.js 原始内容仍完整保留在 shim 之前" % label,
                  main_patched.startswith(SAMPLE_MAIN.decode("utf-8")))
        # 幂等：再跑一次 patcher，main.js 哈希不变
        main_hash_1 = sha256_file(main)
        rc6, _o6, _e6 = run_cmd(patcher)
        res.check("%s 幂等：main.js 哈希不变" % label, sha256_file(main) == main_hash_1,
                  "size=%d" % os.path.getsize(main))
        ms2, me2, mb2 = count_main_marks(main)
        res.check("%s 幂等：main.js MAIN 标记仍各 1 处" % label, (ms2, me2, mb2) == (1, 1, 1),
                  "START=%d END=%d blocks=%d" % (ms2, me2, mb2))
        # core 级重建与磁盘逐字节一致
        shim_text, _sp, _sb = core.load_shim_text()
        rebuilt_main, _rm = core.build_main_shimmed_text(main_patched, shim_text)
        res.check("%s main.js 重建结果与现有文件逐字节一致" % label,
                  core.encode_text(rebuilt_main, False) == read_bytes(main))
        # 还原：main.js 必须回到原版
        rc7, _o7, _e7 = run_cmd(restore_cmd_for(mode) + ["--app-dir", base, "--yes"])
        res.check("%s 还原后再测 main.js 已还原为原版" % label,
                  (rc7 == 0 and read_bytes(main) == SAMPLE_MAIN), "rc=%d" % rc7)
        res.check("%s 还原后 main.js MAIN 标记全为 0" % label, count_main_marks(main) == (0, 0, 0))
        res.check("%s 默认还原会删除 main.js 备份" % label, not os.path.exists(main_backup))
    shutil.rmtree(base, ignore_errors=True)


def test_patcher_misc(res, mode, label, sample, tmp_root):
    base = os.path.join(tmp_root, "misc_" + label)
    os.makedirs(base)
    preload = make_tree(base, sample)
    patcher = cmd_for(mode)

    rc, out, err = run_cmd(patcher + ["--check", "--app-dir", base])
    res.check("%s --check 未注入时退出码 0" % label, rc == 0, "rc=%d" % rc)
    res.check("%s --check 输出含状态信息" % label, ("状态" in out) or ("注入" in out))

    rc, out, err = run_cmd(patcher + ["--version"])
    res.check("%s --version 退出码 0" % label, rc == 0, "rc=%d" % rc)
    res.check(
        "%s --version 报告内置 payload 字节数 %d" % (label, PAYLOAD_BYTES),
        str(PAYLOAD_BYTES) in out,
        out.strip().replace("\n", " | ")[:160],
    )
    res.check(
        "%s --version 报告内置主进程 shim 字节数 %d" % (label, SHIM_BYTES),
        str(SHIM_BYTES) in out,
        " ".join(ln.strip() for ln in out.splitlines() if "shim" in ln)[:160],
    )

    rc, out, err = run_cmd(patcher + ["--app-dir", os.path.join(tmp_root, "no_such_dir_xyz"), "--yes"])
    res.check("%s 目录不存在时退出码非 0" % label, rc != 0, "rc=%d" % rc)

    rc, out, err = run_cmd(restore_cmd_for(mode) + ["--app-dir", base, "--yes"])
    res.check("%s 未注入时还原仍成功（无操作）" % label, rc == 0, "rc=%d" % rc)
    res.check("%s 未注入时还原不改动文件" % label, read_bytes(preload) == sample)

    # 没有 main.js 的老/精简安装：只汉化 Web 界面，patcher 必须成功而不是报错
    base2 = os.path.join(tmp_root, "nomisc_" + label)
    os.makedirs(base2)
    preload2 = make_tree(base2, sample, main_bytes=None)
    rc, out, err = run_cmd(cmd_for(mode) + ["--app-dir", base2, "--yes"])
    res.check("%s 无 main.js 时注入仍成功（仅汉化 Web 界面）" % label, rc == 0, "rc=%d" % rc)
    s, e = count_marks(preload2)
    res.check("%s 无 main.js 时 preload 注入正常" % label, (s, e) == (1, 1), "START=%d END=%d" % (s, e))
    res.check("%s 无 main.js 时不会凭空创建 main.js" % label,
              not os.path.exists(os.path.join(base2, "resources", "app", "dist", "main.js")))
    shutil.rmtree(base2, ignore_errors=True)
    shutil.rmtree(base, ignore_errors=True)


def test_asar_unpack(res, mode, label, sample, tmp_root):
    """只给 app.asar，不给 app 目录，验证纯 Python 解包 + 改名禁用 + 后续注入。"""
    base = os.path.join(tmp_root, "asar_" + label)
    resources = os.path.join(base, "resources")
    os.makedirs(resources)
    preload_js = sample
    entries = {
        "dist/preload.js": preload_js,
        "dist/main.js": b"// main entry for selftest\nconsole.log('main');\n",
        "package.json": b'{"name":"antigravity","main":"dist/main.js","version":"0.0.0-selftest"}\n',
        "node_modules/native/index.js": b"// packed native placeholder\n",
        "native/blob.bin": b"\x00\x01\x02unpacked-blob-selftest",
    }
    asar = os.path.join(resources, "app.asar")
    build_fake_asar(asar, entries, unpacked_names=("native/blob.bin",))
    unpacked_dir = os.path.join(resources, "app.asar.unpacked", "native")
    os.makedirs(unpacked_dir)
    with open(os.path.join(unpacked_dir, "blob.bin"), "wb") as fh:
        fh.write(b"\x00\x01\x02unpacked-blob-selftest")

    rc, out, err = run_cmd(cmd_for(mode) + ["--app-dir", base, "--yes"])
    log = (out + err)
    res.check("%s asar 模式首次运行退出码 0" % label, rc == 0, log.strip().splitlines()[-1] if log.strip() else "")
    app_dir = os.path.join(resources, "app")
    res.check("%s 已解出 resources/app/dist/preload.js" % label, os.path.isfile(os.path.join(app_dir, "dist", "preload.js")))
    res.check("%s 其余条目也解出（package.json/main.js）" % label,
              os.path.isfile(os.path.join(app_dir, "package.json")) and os.path.isfile(os.path.join(app_dir, "dist", "main.js")))
    res.check("%s app.asar 已改名为 app.asar.disabled" % label,
              (not os.path.exists(asar)) and os.path.isfile(asar + ".disabled"))
    res.check("%s unpacked 文件已合并进 app 目录" % label,
              os.path.isfile(os.path.join(app_dir, "native", "blob.bin")))
    if os.path.isfile(os.path.join(app_dir, "native", "blob.bin")):
        res.check("%s unpacked 文件内容一致" % label,
                  read_bytes(os.path.join(app_dir, "native", "blob.bin")) == b"\x00\x01\x02unpacked-blob-selftest")
    s, e = count_marks(os.path.join(app_dir, "dist", "preload.js"))
    res.check("%s 解包后继续完成注入（START=1/END=1）" % label, (s, e) == (1, 1), "START=%d END=%d" % (s, e))
    ms, me, mb = count_main_marks(os.path.join(app_dir, "dist", "main.js"))
    res.check("%s 解包后 main.js 也完成主进程 shim 注入" % label,
              (ms, me, mb) == (1, 1, 1), "START=%d END=%d blocks=%d" % (ms, me, mb))
    res.check("%s 解包过程未产生残留临时目录" % label,
              not os.path.exists(os.path.join(resources, "app.__agcn_extract")))
    # A locked archive used to leave an inactive app directory behind.
    from pathlib import Path
    root = Path(resources)
    archive = Path(asar)
    disabled = Path(asar + ".disabled")
    disabled.rename(archive)
    with archive.open("rb") as lock:
        if os.name == "nt":
            rc, _, _ = run_cmd(cmd_for(mode) + ["--app-dir", base, "--yes"])
            res.check("锁定的 asar 不误报成功，旧目录已恢复",
                      rc != 0 and archive.exists() and (root / "app/dist/preload.js").exists()
                      and not list(root.glob("app.__agcn_extract_*")))
    disabled.write_bytes(b"previous archive")
    stale = root / "app/dist/preload.js"
    stale.write_bytes(b"// stale")
    rc, _, _ = run_cmd(cmd_for(mode) + ["--app-dir", base, "--yes", "--dry-run"])
    res.check("共存预演不写盘", rc == 0 and archive.exists() and stale.read_bytes() == b"// stale")
    rc, _, _ = run_cmd(cmd_for(mode) + ["--app-dir", base, "--yes"])
    res.check("共存时从 asar 重建并保留旧目录和旧包",
              rc == 0 and not archive.exists() and disabled.read_bytes() == b"previous archive"
              and any(p.read_bytes() == b"// stale" for p in root.glob("app.previous-*/dist/preload.js"))
              and (root / "app/dist/preload.js.agcn.orig").read_bytes() == sample)
    shutil.rmtree(base, ignore_errors=True)


def test_core_guards(res, sample, tmp_root):
    """核心校验函数自身的负向用例。"""
    bad = "function a() { if (1) { return 1; }\n"  # 少一个右花括号
    ok, msg = core.js_bracket_check(bad)
    res.check("括号粗检能识别缺失的 '}'", ok is False, msg)

    bad2 = "function a() { return '}'; }\n"  # 字符串里的 } 不应被计数
    ok2, msg2 = core.js_bracket_check(bad2)
    res.check("括号粗检跳过字符串内的括号", ok2 is True, msg2)

    text = "var a = 1;\n" + core.START_TOKEN + "\nBODY\n" + core.END_TOKEN + "\n"
    cleaned, removed = core.strip_injection(text)
    res.check("strip_injection 能剥离注入块", removed == 1 and START not in cleaned and END not in cleaned)
    cleaned2, removed2 = core.strip_injection(cleaned)
    res.check("strip_injection 对干净文本是幂等的", removed2 == 0 and cleaned2 == cleaned)

    p = os.path.join(tmp_root, "guard_preload.js")
    with open(p, "wb") as fh:
        fh.write(sample)
    orig_hash = sha256_file(p)
    okv, details = core.verify_injected_file(p, len(sample) + 10)
    res.check("verify_injected_file 对未注入文件报失败", okv is False)
    res.check("verify_injected_file 明细包含 4 项检查", len([d for d in details if d.startswith("(")]) >= 4)


def test_main_shim_units(res, tmp_root):
    """主进程 shim 的剥离 / 追加 / legacy 迁移单元测试（不跑 exe，纯 core 级）。"""
    shim_text, _sp, _sb = core.load_shim_text()
    body = core.main_shim_body(shim_text)
    res.check("shim：MAIN 标记之间的正文非空", bool(body.strip()), "%d 字符" % len(body))
    res.check("shim：正文不以标记开头", core.MAIN_START_MARKER not in body)
    res.check("shim：正文含 electron require", "require('electron')" in body)

    # 原生菜单词典：v2 起内嵌官方 zh-CN 目录映射（右键菜单 / 对话框文案）。
    try:
        cstart = shim_text.index("var CATALOG = ") + len("var CATALOG = ")
        cend = shim_text.index(";\n", cstart)
        catalog = json.loads(shim_text[cstart:cend])
    except Exception as exc:
        catalog = {}
        res.check("shim：能解析内嵌 CATALOG 菜单词典", False, str(exc)[:120])
    res.check("shim：内嵌 CATALOG 菜单词典", len(catalog) >= 3000, "%d 条" % len(catalog))
    res.check("shim：CATALOG 条目数与 core.MAIN_SHIM_DICT_KEYS 一致（%d）" % core.MAIN_SHIM_DICT_KEYS,
              len(catalog) == core.MAIN_SHIM_DICT_KEYS, "实测 %d 条" % len(catalog))
    want_menu = {
        "Rename": "重命名", "Unpin": "取消置顶", "Mark Unread": "标记为未读", "Copy": "复制",
        "Fork": "派生", "Split": "分屏", "Archive": "归档", "Delete": "删除",
        "Conversation Link": "对话链接", "Split Right": "向右分屏", "Split Down": "向下分屏",
        "Fork in Current Workspace": "在当前工作区中派生", "New Group": "新建分组",
        "View Debug": "查看调试信息", "Pin This Conversation": "置顶此对话",
    }
    bad_menu = {k: catalog.get(k) for k, v in want_menu.items() if catalog.get(k) != v}
    res.check("shim：CATALOG 覆盖对话列表右键菜单与子菜单文案", not bad_menu, str(bad_menu)[:200])
    res.check("shim：tr() 在 EXACT 之后查 CATALOG（含 trim 回退）",
              "hasOwnProperty.call(CATALOG, v)" in body and "hasOwnProperty.call(CATALOG, t)" in body)

    base_text = SAMPLE_MAIN.decode("utf-8")
    # 新格式：追加 -> 幂等 -> 剥离回原样
    one, removed1 = core.build_main_shimmed_text(base_text, shim_text)
    res.check("shim：首次追加 removed=0", removed1 == 0, "%d" % removed1)
    two, removed2 = core.build_main_shimmed_text(one, shim_text)
    res.check("shim：重复追加幂等（文本不变）", one == two)
    res.check("shim：重复追加 removed=1", removed2 == 1, "%d" % removed2)
    stripped, removed3 = core.strip_main_shim(one, shim_text)
    # strip 只吃掉注入块本身和它的前导换行，原文本（含结尾换行）原样返回。
    res.check("shim：剥离后与原文本逐字符相同", stripped == base_text,
              "len %d vs %d" % (len(stripped), len(base_text)))
    res.check("shim：剥离 removed=1", removed3 == 1, "%d" % removed3)

    # legacy 格式：无标记，只把正文追加到末尾（v1.3.0 手工部署的形态）
    legacy = base_text + body.strip("\r\n") + "\n"
    res.check("shim legacy：无 MAIN 标记", core.MAIN_START_MARKER not in legacy)
    stripped_legacy, removed_legacy = core.strip_main_shim(legacy, shim_text)
    res.check("shim legacy：能被识别并剥离", removed_legacy == 1, "%d" % removed_legacy)
    res.check("shim legacy：剥离后与原文一致", stripped_legacy == base_text,
              "len %d vs %d" % (len(stripped_legacy), len(base_text)))
    migrated, removed_mig = core.build_main_shimmed_text(legacy, shim_text)
    ms, me, mb = (migrated.count(core.MAIN_START_MARKER),
                  migrated.count(core.MAIN_END_MARKER),
                  len(list(core.MAIN_SHIM_RE.finditer(migrated))))
    res.check("shim legacy：迁移后只剩 1 个新格式块（不重复追加）", (ms, me, mb) == (1, 1, 1),
              "START=%d END=%d blocks=%d" % (ms, me, mb))
    res.check("shim legacy：迁移 removed=1", removed_mig == 1, "%d" % removed_mig)
    res.check("shim legacy：迁移后正文里只有一处 shim 注释头",
              migrated.count(core.MAIN_LEGACY_HEAD) == 1,
              "实际 %d 处" % migrated.count(core.MAIN_LEGACY_HEAD))

    # 安全边界：main.js 末尾有用户自己的代码时，绝不能把那段当 legacy shim 删掉
    tail_user_code = base_text + "// user's own trailing code\nconsole.log('keep me');\n"
    kept, removed_kept = core.strip_main_shim(tail_user_code, shim_text)
    res.check("shim legacy：不误删末尾的用户代码", removed_kept == 0, "%d" % removed_kept)
    res.check("shim legacy：不误删时文本不变", kept == tail_user_code)

    # 带标记但后面还有代码：只剥离标记块、保留后续代码
    mixed = base_text + shim_text.rstrip("\r\n") + "\n// trailing\n"
    mixed_cleaned, mixed_removed = core.strip_main_shim(mixed, shim_text)
    res.check("shim：标记块后面有代码时只剥块", mixed_removed == 1, "%d" % mixed_removed)
    res.check("shim：标记块后面有代码时保留之", mixed_cleaned.rstrip().endswith("// trailing"))

    # verify_main_shimmed_file 的负向用例
    p = os.path.join(tmp_root, "shim_verify.js")
    with open(p, "wb") as fh:
        fh.write(SAMPLE_MAIN)
    okv, details = core.verify_main_shimmed_file(p, len(SAMPLE_MAIN) + 10)
    res.check("verify_main_shimmed_file 对未注入文件报失败", okv is False)
    res.check("verify_main_shimmed_file 明细含 4 项检查",
              len([d for d in details if d.startswith("(")]) >= 4, str(details)[:160])
    with open(p, "wb") as fh:
        fh.write(core.encode_text(one, False))
    okv2, _d2 = core.verify_main_shimmed_file(p, len(SAMPLE_MAIN) - 1)
    res.check("verify_main_shimmed_file 对已注入文件通过", okv2 is True)


def test_atomic_write_fallback(res, sample, tmp_root):
    """受限环境回退：mkstemp 被拒绝时仍能把文件写出去；两者都失败时给出清晰提示。"""
    base = os.path.join(tmp_root, "atomic_fallback")
    os.makedirs(base)

    # --- 用一：mkstemp 抛 PermissionError，回退到同目录固定临时名写入 ---
    target = os.path.join(base, "preload.js")
    payload = b"// atomic_write_bytes fallback selftest\n" + sample[:256]
    with open(target, "wb") as fh:
        fh.write(b"OLD-CONTENT-MUST-BE-REPLACED")
    old_mkstemp = tempfile.mkstemp

    def _boom(*args, **kwargs):
        raise PermissionError(13, "Access is denied", "mkstemp")

    try:
        tempfile.mkstemp = _boom
        core.atomic_write_bytes(target, payload)
    except Exception as exc:
        res.check("atomic_write_bytes：mkstemp 被拒绝时回退不抛异常", False, "%s: %s" % (type(exc).__name__, exc))
        return
    finally:
        tempfile.mkstemp = old_mkstemp

    res.check("atomic_write_bytes：mkstemp 被拒绝时回退能写出文件", True, "已回退写入")
    res.check("atomic_write_bytes：回退写入内容与预期逐字节一致",
              read_bytes(target) == payload, "%d 字节" % len(payload))
    res.check("atomic_write_bytes：回退写入后不残留临时文件",
              not os.path.exists(core._fallback_tmp_path(target)), core._fallback_tmp_path(target))

    # --- 用二：mkstemp 与回退写入都失败，异常信息里要带清晰中文指引 ---
    target2 = os.path.join(base, "blocked.js")
    msgs = []
    import builtins
    old_open = builtins.open

    def _fake_open(*a, **k):
        if a and isinstance(a[0], str) and a[0].endswith(".tmp"):
            raise PermissionError(13, "Access is denied", a[0])
        return old_open(*a, **k)

    try:
        tempfile.mkstemp = _boom
        builtins.open = _fake_open
        try:
            core.atomic_write_bytes(target2, b"should-not-be-written")
        except Exception as exc:
            msgs.append(exc)
    finally:
        tempfile.mkstemp = old_mkstemp
        builtins.open = old_open

    res.check("atomic_write_bytes：mkstemp 与回退写入都失败时抛出异常", len(msgs) == 1,
              type(msgs[0]).__name__ if msgs else "未抛出")
    if msgs:
        text = str(msgs[0])
        res.check("atomic_write_bytes：失败异常是 WriteBlockedError", isinstance(msgs[0], core.WriteBlockedError),
                  type(msgs[0]).__name__)
        res.check("atomic_write_bytes：失败异常带清晰中文提示",
                  "目标目录写入被系统安全策略拦截" in text and "管理员身份运行" in text and "源码模式" in text,
                  text.split("\n")[0][:120])
        res.check("atomic_write_bytes：全失败时不产生目标文件",
                  not os.path.exists(target2), target2)
        res.check("atomic_write_bytes：全失败时不残留临时文件",
                  not os.path.exists(core._fallback_tmp_path(target2)), core._fallback_tmp_path(target2))

    # --- 用三：正常路径仍然走 mkstemp，且不改变原有原子写行为 ---
    target3 = os.path.join(base, "normal.js")
    core.atomic_write_bytes(target3, b"NORMAL-PATH")
    res.check("atomic_write_bytes：正常路径仍能正确写入",
              read_bytes(target3) == b"NORMAL-PATH", "NORMAL-PATH")
    leftovers = [n for n in os.listdir(base) if n.endswith(".tmp")]
    res.check("atomic_write_bytes：正常路径不残留临时文件", not leftovers, str(leftovers))


def test_payload_meta(res):
    """payload 自身的元信息一致性：版本标签 / 主翻译表键数 / 与 build.py 的基准是否吻合。"""
    text, path, nbytes = core.load_payload_text()
    table = json.loads(text.split("new Map(Object.entries(", 1)[1].split("}));", 1)[0] + "}")
    res.check("Gemini Neon 悬浮提示已汉化",
              table.get("For most deep reasoning and complex problems") == "适合大多数深度推理任务和复杂问题")
    res.check("编排器悬浮提示已汉化",
              table.get("Offloads routine steps to a faster executor. Same quality, fewer tokens used.") ==
              "将常规步骤交给更快的执行模型，在保持相同质量的同时减少 Token 用量。")
    res.check("payload 元信息：版本标签为 %s" % core.PAYLOAD_TAG, core.PAYLOAD_TAG == "v18", core.PAYLOAD_TAG)
    res.check("payload 元信息：文件大小与 core 记录一致（%d 字节）" % PAYLOAD_BYTES,
              nbytes == PAYLOAD_BYTES, "%d 字节" % nbytes)
    try:
        sys.path.insert(0, ROOT)
        import build as build_mod
        keys = build_mod.count_main_map_keys(text)
    except Exception as exc:  # 打包/裁剪环境里可能没有 build.py，不算失败
        res.check("payload 元信息：可调用 build.count_main_map_keys", False, "跳过：%s" % exc)
        return
    res.check("payload 主翻译表键数 == core.PAYLOAD_DICT_KEYS（%d）" % core.PAYLOAD_DICT_KEYS,
              keys == core.PAYLOAD_DICT_KEYS, "实测 %d 键" % keys)
    res.check("payload 主翻译表键数 >= build.py 的下限基准 %d" % build_mod.PAYLOAD_MIN_KEYS,
              keys >= build_mod.PAYLOAD_MIN_KEYS, "%d >= %d" % (keys, build_mod.PAYLOAD_MIN_KEYS))
    res.check("payload 字节数 >= build.py 的下限基准 %d" % build_mod.PAYLOAD_MIN_BYTES,
              nbytes >= build_mod.PAYLOAD_MIN_BYTES, "%d >= %d" % (nbytes, build_mod.PAYLOAD_MIN_BYTES))
    missing = [m for m in build_mod.PAYLOAD_REQUIRED_MARKERS if m not in text]
    res.check("payload 含 build.py 要求的全部关键特征串", not missing, "缺少：%s" % (missing or "无"))

    # ---- 主进程 shim 元信息 ----
    shim_text, shim_path, shim_nbytes = core.load_shim_text()
    res.check("shim 元信息：能找到 payload\\main_shim.js", os.path.isfile(shim_path), shim_path)
    res.check("shim 元信息：文件大小与 selftest 记录一致（%d 字节）" % SHIM_BYTES,
              shim_nbytes == SHIM_BYTES, "%d 字节" % shim_nbytes)
    res.check("shim 元信息：MAIN 标记各 1 处",
              (shim_text.count(core.MAIN_START_MARKER), shim_text.count(core.MAIN_END_MARKER)) == (1, 1))
    res.check("shim 元信息：字节数 >= build.py 的下限基准 %d" % build_mod.SHIM_MIN_BYTES,
              shim_nbytes >= build_mod.SHIM_MIN_BYTES, "%d >= %d" % (shim_nbytes, build_mod.SHIM_MIN_BYTES))
    shim_missing = [m for m in build_mod.SHIM_REQUIRED_MARKERS if m not in shim_text]
    res.check("shim 含 build.py 要求的全部关键特征串", not shim_missing,
              "缺少：%s" % (shim_missing or "无"))
    res.check("shim 里允许并确实出现 require('electron')（与 Web payload 的禁令不同）",
              "require('electron')" in shim_text)


def test_exe(res, label, exe_patcher, exe_restore, sample, tmp_root, require_no_fallback=False):
    base = os.path.join(tmp_root, "exe_" + label)
    os.makedirs(base)
    preload = make_tree(base, sample)
    backup = preload + core.ORIG_SUFFIX

    rc, out, err = run_cmd([exe_patcher, "--version"])
    res.check("%s exe --version 退出码 0" % label, rc == 0, "rc=%d err=%s" % (rc, err.strip()[:120]))
    if require_no_fallback:
        res.check(
            "%s 形态在默认临时目录下即可启动（未回退 TEMP）" % label,
            "[已回退临时目录]" not in out,
            "onedir 不依赖 %TEMP% 解包，理应无需回退",
        )
    res.check("%s exe 能读到内嵌 payload（%d 字节）" % (label, PAYLOAD_BYTES),
              str(PAYLOAD_BYTES) in out, out.strip().replace("\n", " | ")[:160])
    res.check("%s exe --version 报告 payload 版本 %s" % (label, core.PAYLOAD_TAG),
              core.PAYLOAD_TAG in out,
              " ".join(ln.strip() for ln in out.splitlines() if "payload 版本" in ln)[:160])
    res.check("%s exe --version 报告内置主进程 shim 字节数 %d" % (label, SHIM_BYTES),
              str(SHIM_BYTES) in out,
              " ".join(ln.strip() for ln in out.splitlines() if "shim" in ln)[:160])
    # 运行形态自报必须与实际一致：onedir 的 exe 不能自称 onefile（反之亦然）。
    want_mode = "onedir 目录形态" if require_no_fallback else "onefile"
    res.check(
        "%s exe --version 自报运行形态含「%s」" % (label, want_mode),
        want_mode in out,
        " ".join(ln.strip() for ln in out.splitlines() if "运行方式" in ln)[:160],
    )

    rc, out, err = run_cmd([exe_patcher, "--app-dir", base, "--yes"])
    log = (out + err)
    res.check("%s exe 注入退出码 0" % label, rc == 0, "rc=%d %s" % (rc, log.strip()[-160:]))
    if os.path.isfile(preload):
        s, e = count_marks(preload)
        res.check("%s exe 注入后 START=1/END=1" % label, (s, e) == (1, 1), "START=%d END=%d" % (s, e))
        res.check("%s exe 注入后文件变大" % label, os.path.getsize(preload) > len(sample))
        res.check("%s exe 备份已生成" % label, os.path.isfile(backup))

    main = os.path.join(base, "resources", "app", "dist", "main.js")
    main_backup = main + core.ORIG_SUFFIX
    res.check("%s exe 注入后 main.js 也存在" % label, os.path.isfile(main))
    if os.path.isfile(main):
        ms, me, mb = count_main_marks(main)
        res.check("%s exe 注入后 main.js MAIN=1/1、shim 块 1" % label,
                  (ms, me, mb) == (1, 1, 1), "START=%d END=%d blocks=%d" % (ms, me, mb))
        res.check("%s exe 注入后 main.js 变大" % label, os.path.getsize(main) > len(SAMPLE_MAIN))
        res.check("%s exe 主进程备份 main.js.agcn.orig 已生成" % label, os.path.isfile(main_backup))
        if os.path.isfile(main_backup):
            res.check("%s exe 主进程备份与原版逐字节相同" % label,
                      read_bytes(main_backup) == SAMPLE_MAIN)
        main_hash = sha256_file(main)

    rc, out, err = run_cmd([exe_patcher, "--app-dir", base, "--yes"])
    s, e = count_marks(preload)
    res.check("%s exe 幂等重跑 START 仍为 1" % label, (rc == 0 and s == 1), "rc=%d START=%d" % (rc, s))
    if os.path.isfile(main):
        res.check("%s exe 幂等重跑 main.js 哈希不变" % label,
                  (rc == 0 and sha256_file(main) == main_hash), "size=%d" % os.path.getsize(main))
        res.check("%s exe 幂等重跑 main.js 仍只有 1 个 shim 块" % label,
                  count_main_marks(main) == (1, 1, 1), "实际 %s" % (count_main_marks(main),))

    rc, out, err = run_cmd([exe_restore, "--app-dir", base, "--yes"])
    log = (out + err)
    res.check("%s exe 还原退出码 0" % label, rc == 0,
              "rc=%d %s" % (rc, log.strip()[-160:].replace("\r", " ").replace("\n", " | ")))
    res.check("%s exe 还原后与原始样本逐字节相同" % label, read_bytes(preload) == sample)
    if os.path.isfile(main):
        res.check("%s exe 还原后 main.js 与原始样本逐字节相同" % label,
                  read_bytes(main) == SAMPLE_MAIN)
        res.check("%s exe 还原后 main.js MAIN 标记全为 0" % label, count_main_marks(main) == (0, 0, 0))
    shutil.rmtree(base, ignore_errors=True)


REAL_CHECK_ROWS = []


def real_install_readonly_check(res):
    """对真实安装目录做一次 **只读** 的 --dry-run 核对（可选，--real-check 开启）。

    只调用 --dry-run：该模式只读文件、不写盘、不落备份、不解包 asar。核对点：
      1) 退出码 0；
      2) dry-run 前后 preload.js 的大小 / SHA256 / mtime 完全不变；
      3) 若现场已装的是当前 payload，则 dry-run 预言的目标大小应等于现有大小（说明重复运行不会漂移）。
    """
    preload = os.path.join(REAL_INSTALL, "resources", "app", "dist", "preload.js")
    if not os.path.isfile(preload):
        res.add("真实安装只读核对", False, "未找到 %s（跳过）" % preload)
        return
    exe = os.path.join(DIST_ONEDIR, "Antigravity-Patcher", "Antigravity-Patcher.exe")
    if not os.path.isfile(exe):
        res.add("真实安装只读核对", False, "未找到 onedir 形态 exe（跳过）")
        return
    before_stat = os.stat(preload)
    before_hash = sha256_file(preload)
    rc, out, err = run_cmd([exe, "--app-dir", REAL_INSTALL, "--dry-run"])
    after_stat = os.stat(preload)
    after_hash = sha256_file(preload)
    log = out + err
    res.add("真实安装只读核对：--dry-run 退出码 0", rc == 0, "rc=%d" % rc)
    res.add(
        "真实安装只读核对：--dry-run 未改动 preload.js（大小/SHA256/mtime 不变）",
        (before_stat.st_size == after_stat.st_size
         and before_hash == after_hash
         and int(before_stat.st_mtime) == int(after_stat.st_mtime)),
        "%d 字节 / %s" % (before_stat.st_size, before_hash[:16]),
    )
    # 解析 "[预演] 一切正常：正式运行将把 <路径> 从 A 字节更新为 B 字节"
    # 注意：v1.4.0 起 dry-run 会同时打印 preload.js 与 main.js 两行，必须只取 preload 那行。
    predicted = None
    predicted_main = None
    for line in log.splitlines():
        if "更新为" not in line or "字节" not in line:
            continue
        try:
            value = int(line.split("更新为")[1].strip().split()[0])
        except (IndexError, ValueError):
            continue
        if "main.js" in line:
            predicted_main = value
        else:
            predicted = value
    if predicted is not None:
        # 现场可能已被别的（更新版）payload 汉化过；只有当磁盘上的注入块与本工具内置
        # payload 完全一致时，"重跑不漂移"才是有意义的断言，否则只记录不判失败。
        same_payload = False
        payload_raw = b""
        clean_bytes = None
        try:
            payload_raw = open(os.path.join(ROOT, "payload", "inject.js"), "rb").read()
            disk_text, disk_bom = core.read_text_file(preload)
            m = re.search(core.INJECT_BLOCK_RE, disk_text)
            if m:
                same_payload = m.group(0).encode("utf-8") == payload_raw
            cleaned, _removed = core.strip_injection(disk_text)
            clean_bytes = len(core.encode_text(cleaned, disk_bom))
        except Exception:
            same_payload = False
            clean_bytes = None
        # 断言 A：现场注入块与本工具内置 payload 逐字节相同（payload 已实机上线）
        res.add(
            "真实安装只读核对：现场注入块与内置 payload 逐字节相同",
            same_payload,
            "现场块 %d 字节 / 内置 %d 字节" % (
                len(re.search(core.INJECT_BLOCK_RE, core.read_text_file(preload)[0]).group(0).encode("utf-8"))
                if same_payload else -1, len(payload_raw)),
        )
        # 断言 B：dry-run 预言的大小 == 剥离后字节 + 1 + payload 字节（即"重建"公式精确成立）
        if clean_bytes is not None:
            expected = clean_bytes + 1 + len(payload_raw)
            res.add(
                "真实安装只读核对：预言大小 == 剥离后 %d + 1 + payload %d" % (clean_bytes, len(payload_raw)),
                predicted == expected,
                "预言 %s 字节，公式 %d 字节" % (predicted, expected),
            )
        if same_payload:
            res.add(
                "真实安装只读核对：重复运行不会产生字节漂移（预言大小 == 现有大小）",
                predicted == before_stat.st_size,
                "预言 %s 字节，现有 %d 字节" % (predicted, before_stat.st_size),
            )
        else:
            res.add(
                "真实安装只读核对：现场注入块与本工具 payload 不同（旧/新版本），仅记录不判漂移",
                True,
                "现场 %d 字节，本工具预言 %s 字节" % (before_stat.st_size, predicted),
            )
        # ---- 主进程 main.js 的只读核对（v1.4.0 起） ----
        main_p = os.path.join(REAL_INSTALL, "resources", "app", "dist", "main.js")
        if os.path.isfile(main_p):
            main_before = os.stat(main_p)
            main_hash = sha256_file(main_p)
            shim_raw = open(os.path.join(ROOT, "payload", "main_shim.js"), "rb").read()
            try:
                shim_text_local = core.load_shim_text()[0]
                mtext, mbom = core.read_text_file(main_p)
                mcleaned, mremoved = core.strip_main_shim(mtext, shim_text_local)
                mclean_bytes = len(core.encode_text(mcleaned, mbom))
                # 现场是否已是新格式（带 MAIN 标记）且 shim 与本工具内置一致
                mblock = core.MAIN_SHIM_RE.search(mtext)
                same_shim = bool(mblock) and mblock.group(0).strip("\r\n") == shim_text_local.strip("\r\n")
            except Exception:
                mclean_bytes = None
                same_shim = False
                mremoved = 0
            res.add("真实安装只读核对：未改动 main.js（大小/SHA256 不变）",
                    main_before.st_size == os.stat(main_p).st_size and main_hash == sha256_file(main_p),
                    "%d 字节 / %s" % (main_before.st_size, main_hash[:16]))
            res.add("真实安装只读核对：main.js 现状可被识别（已注入或原始）",
                    mclean_bytes is not None,
                    "剥离后 %s 字节，识别到 %s 个旧 shim" % (mclean_bytes, mremoved))
            if mclean_bytes is not None and predicted_main is not None:
                # 追加时会 rstrip 掉 shim 文件自身的结尾换行，所以按 1 个前导换行 + 去掉尾换行的 shim 计算。
                shim_body_bytes = len(shim_text_local.rstrip("\r\n").encode("utf-8", "surrogateescape"))
                expected_main = mclean_bytes + 1 + shim_body_bytes
                res.add("真实安装只读核对：main.js 预言大小 == 剥离后 %d + 1 + shim %d"
                        % (mclean_bytes, shim_body_bytes),
                        predicted_main == expected_main,
                        "预言 %s 字节，公式 %d 字节" % (predicted_main, expected_main))
            REAL_CHECK_ROWS.append("现有 main.js：%d 字节，SHA256 %s" % (main_before.st_size, main_hash))
            REAL_CHECK_ROWS.append("main.js --dry-run 预言目标大小：%s 字节%s" % (
                predicted_main,
                "（与现有大小一致）" if predicted_main == main_before.st_size
                else "（现场为旧格式/其它版本，重跑会换成新格式）"))

        REAL_CHECK_ROWS.append("真实安装目录：%s" % REAL_INSTALL)
        REAL_CHECK_ROWS.append("现有 preload.js：%d 字节，SHA256 %s" % (before_stat.st_size, before_hash))
        REAL_CHECK_ROWS.append("--dry-run 预言目标大小：%d 字节%s" % (
            predicted,
            "（与现有大小一致，故重复运行不写盘、不漂移）" if predicted == before_stat.st_size
            else "（与现有大小不同：现场注入的是其它版本的 payload，重跑会把注入块换成内置版本）"))
        REAL_CHECK_ROWS.append("核对前后文件大小/SHA256/mtime 均未改变，确认 --dry-run 全程只读。")


def fmt_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "%.1f %s" % (n, unit) if unit != "B" else "%d B" % n
        n /= 1024.0
    return str(n)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Antigravity 汉化补丁工具自测")
    ap.add_argument("--report", default=os.path.join(HERE, "REPORT.txt"))
    ap.add_argument("--no-exe", action="store_true", help="跳过 dist 下 exe 的冒烟测试")
    ap.add_argument("--keep-temp", action="store_true")
    ap.add_argument("--real-check", action="store_true",
                    help="额外对真实安装目录做一次只读 --dry-run 核对（不写盘）")
    args = ap.parse_args(argv)

    res = Results()
    sample, sample_desc = load_sample_preload()
    # 说明：伪造安装树放在本工程目录下（而不是系统 %TEMP%），
    # 因为本机受管控环境的 %TEMP% 对子进程写入受限，会让 exe 用例误判成缺陷。
    # 放在工程目录内同样不触碰真实安装目录，且测试结束会清理。
    tmp_root = tempfile.mkdtemp(prefix="_selftest_tmp_", dir=ROOT)
    started = time.strftime("%Y-%m-%d %H:%M:%S")
    exes = []
    if not args.no_exe:
        # 优先测 onedir 形态：它不依赖系统临时目录解包，是本机受限环境下真正可用的产物。
        onedir_p = os.path.join(DIST_ONEDIR, "Antigravity-Patcher", "Antigravity-Patcher.exe")
        onedir_r = os.path.join(DIST_ONEDIR, "Restore", "Restore.exe")
        if os.path.isfile(onedir_p) and os.path.isfile(onedir_r):
            exes.append(("onedir", onedir_p, onedir_r, True))
        else:
            sys.stdout.write("[SKIP] dist\\onedir 下尚未发现两个 exe，跳过 onedir 形态测试\n")
        p = os.path.join(DIST_DIR, "Antigravity-Patcher.exe")
        r = os.path.join(DIST_DIR, "Restore.exe")
        if os.path.isfile(p) and os.path.isfile(r):
            exes.append(("onefile", p, r, False))
        else:
            sys.stdout.write("[SKIP] dist 下尚未发现 onefile exe，跳过 onefile 形态测试\n")
        if not exes:
            sys.stdout.write("[SKIP] 尚未发现任何 exe 产物，跳过 exe 测试（可先跑 build）\n")

    try:
        test_core_guards(res, sample, tmp_root)
        test_atomic_write_fallback(res, sample, tmp_root)
        test_main_shim_units(res, tmp_root)
        test_payload_meta(res)
        test_patcher_flow(res, "python", "源码", sample, tmp_root)
        test_patcher_misc(res, "python", "源码", sample, tmp_root)
        test_asar_unpack(res, "python", "源码", sample, tmp_root)
        for label, exe_p, exe_r, strict in exes:
            test_exe(res, label, exe_p, exe_r, sample, tmp_root, require_no_fallback=strict)
        if args.real_check:
            real_install_readonly_check(res)
    except Exception:
        res.add("自测脚本自身异常", False, traceback.format_exc().replace("\n", " | ")[:400])
    finally:
        if not args.keep_temp:
            shutil.rmtree(tmp_root, ignore_errors=True)
            shutil.rmtree(FALLBACK_TMP, ignore_errors=True)

    # ---------------- 生成报告 ----------------
    lines = []
    lines.append("Antigravity 汉化补丁工具 —— 自测报告")
    lines.append("=" * 66)
    lines.append("生成时间：%s" % started)
    lines.append("主机：%s" % os.environ.get("COMPUTERNAME", "?"))
    lines.append("Python：%s" % sys.version.split()[0])
    lines.append("脚本目录：%s" % HERE)
    lines.append("临时测试根目录：%s（测试结束已清理）" % tmp_root)
    lines.append("")
    lines.append("一、安全说明")
    lines.append("-" * 66)
    lines.append("全部用例只在临时目录里的伪造安装树上运行（本机受管控环境的系统 %TEMP% 不允许子进程建目录，")
    lines.append("故临时根目录建在本工程目录下并在测试结束时删除），未读取/写入真实安装目录的可写内容")
    lines.append("（仅以只读方式复制 %s 作为样本），未启动或停止 Antigravity 进程。"
                 % (REAL_ORIG_CANDIDATES[0] if os.path.isfile(REAL_ORIG_CANDIDATES[0])
                    else REAL_ORIG_CANDIDATES[1]))
    lines.append("")
    lines.append("二、样本与产物")
    lines.append("-" * 66)
    lines.append("样本来源：%s" % sample_desc)
    lines.append("样本 SHA256：%s" % sha256_bytes(sample))
    lines.append("payload：%s" % PAYLOAD_PATH)
    lines.append("payload 大小：%d 字节 / %d 字符" % (PAYLOAD_BYTES, len(core.load_payload_text()[0])))
    lines.append("主进程 shim：%s（%d 字节 / %d 字符）"
                 % (SHIM_PATH, SHIM_BYTES, len(core.load_shim_text()[0])))
    for name in ("Antigravity-Patcher.exe", "Restore.exe"):
        p = os.path.join(DIST_DIR, name)
        if os.path.isfile(p):
            lines.append("onefile %s：%s（%d 字节）" % (name, fmt_size(os.path.getsize(p)), os.path.getsize(p)))
        else:
            lines.append("onefile %s：（未生成）" % name)
    for name, sub in (("Antigravity-Patcher", "Antigravity-Patcher"), ("Restore", "Restore")):
        outdir = os.path.join(DIST_ONEDIR, sub)
        exe = os.path.join(outdir, name + ".exe")
        if os.path.isfile(exe):
            total = 0
            for r, _d, fs in os.walk(outdir):
                for f in fs:
                    try:
                        total += os.path.getsize(os.path.join(r, f))
                    except OSError:
                        pass
            lines.append("onedir  %s：%s（目录 %d 字节，exe %d 字节）"
                         % (name, fmt_size(total), total, os.path.getsize(exe)))
        else:
            lines.append("onedir  %s：（未生成）" % name)
    lines.append("")
    lines.append("三、用例明细")
    lines.append("-" * 66)
    for i, (name, ok, detail) in enumerate(res.rows, 1):
        flat = " ".join(str(detail).replace("\r", "\n").split("\n")).strip()
        if len(flat) > 400:
            flat = flat[:400] + " ..."
        lines.append("%3d. [%s] %s%s" % (i, "PASS" if ok else "FAIL", name, ("  -> " + flat) if flat else ""))
    lines.append("")
    lines.append("四、结论")
    lines.append("-" * 66)
    total = res.passed + res.failed
    lines.append("共 %d 项断言，通过 %d 项，失败 %d 项。" % (total, res.passed, res.failed))
    if res.failed == 0:
        lines.append("结论：全部通过。注入幂等、备份/还原逐字节无损、asar 解包与改名禁用、exe 内嵌 payload 读取均正常。")
    else:
        lines.append("结论：存在失败项，见上方 FAIL 明细，需修复后重跑。")
    lines.append("")
    if REAL_CHECK_ROWS:
        lines.append("五、真实安装目录只读核对（--dry-run）")
        lines.append("-" * 66)
        lines.extend(REAL_CHECK_ROWS)
        lines.append("")
    lines.append("六、手工确认项（脚本无法完全覆盖）" if REAL_CHECK_ROWS else "五、手工确认项（脚本无法完全覆盖）")
    lines.append("-" * 66)
    lines.append("1. 真实 Antigravity 界面中文生效需用户自行重启 Antigravity 后目视确认（本脚本不启动进程）。")
    lines.append("2. 打包 exe 在无 Python 环境的机器上运行需另行验证（可用干净的 Windows 沙箱/虚拟机）。")
    lines.append("")
    report = "\r\n".join(lines) + "\r\n"

    os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
    with io.open(args.report, "w", encoding="utf-8", newline="") as fh:
        fh.write(report)
    sys.stdout.write("\n" + "\n".join(lines[-8:]) + "\n")
    sys.stdout.write("\n报告已写入：%s\n" % os.path.abspath(args.report))
    return 0 if res.failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
