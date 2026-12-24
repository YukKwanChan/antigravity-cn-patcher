# Antigravity 简体中文汉化补丁工具（Antigravity CN Patcher）

版本：**1.7**（2026-12-24）　内置汉化脚本：**v18**（主翻译表 3679 键）　主进程汉化：**v2**

一个面向 Antigravity（Electron 桌面应用）的**可分发的简体中文汉化补丁**，用 Python 编写、
PyInstaller 打包成免安装 exe。

* `Antigravity-Patcher.exe` —— 安装 / 更新汉化
* `Restore.exe` —— 还原到原始英文界面

两段汉化脚本（Web 界面 `payload\inject.js`，803,892 字节 / 660,428 字符；主进程原生 UI
`payload\main_shim.js`，240,518 字节 / 173,633 字符）都已用 `--add-data` 内嵌进 exe，
**用户机器上不需要安装 Python，也不需要额外的 JS 文件**。

本版本提供**两种发布形态**，功能完全相同，按你的环境选一种即可：

| 形态 | 位置 | 适用场景 |
| ---- | ---- | ---- |
| **onefile 单文件** | `dist\Antigravity-Patcher.exe`、`dist\Restore.exe` | **推荐给普通用户**：一个 exe 就是全部，可单独拷走 |
| **onedir 目录形态** | `dist\onedir\Antigravity-Patcher\`、`dist\onedir\Restore\` | 受限环境（沙箱 / 组策略禁止在临时目录建子目录）下的备用形态；必须整个目录一起拷走 |

> 为什么要有 onedir：onefile 启动时要先把自己解包到系统临时目录下的 `_MEIxxxx` 子目录。
> 个别受管控的机器不允许在临时目录建子目录，onefile 会直接报
> `Could not create temporary directory!` 而无法启动；onedir 直接在 exe 旁边的
> `_internal\` 目录里加载文件，不依赖临时目录，因此在这种情况下仍能正常使用。

---

## 一、快速开始（普通用户）

1. **完全退出 Antigravity**（右键任务栏托盘图标退出，不要只关窗口）。
2. 双击运行 `Antigravity-Patcher.exe`（如果放在只读目录或提示权限不足，右键“以管理员身份运行”）。
3. 程序会自动定位安装目录，显示当前状态，询问是否写入，按提示输入 `Y` 回车。
4. 看到“汉化补丁安装成功”后，**重新启动 Antigravity**，界面即为简体中文。

> 安装过程只修改两个文件（都在 `<安装目录>\resources\app\dist\` 下）：
> `preload.js`（Web 界面汉化）与 `main.js`（主进程原生对话框 / 菜单汉化），
> 并分别生成同目录备份 `preload.js.agcn.orig`、`main.js.agcn.orig`
> （首次安装时创建，之后永不覆盖）。

如果双击 onefile 版报 `Could not create temporary directory!`，改用目录形态：

    dist\onedir\Antigravity-Patcher\Antigravity-Patcher.exe

（把整个 `Antigravity-Patcher` 文件夹一起拷走，不要只拷 exe。）

---

## 二、命令行用法

### 2.1 Antigravity-Patcher.exe（安装 / 更新）

    Antigravity-Patcher.exe                    进入交互模式（推荐普通用户）
    Antigravity-Patcher.exe --app-dir PATH     指定 Antigravity 安装目录
    Antigravity-Patcher.exe --check            只检查当前汉化状态，不修改任何文件
    Antigravity-Patcher.exe --dry-run          预演完整流程但不写盘（会打印预计写入的字节数）
    Antigravity-Patcher.exe --yes              跳过交互确认（适合批处理）
    Antigravity-Patcher.exe --payload PATH     使用指定的注入脚本（调试用）
    Antigravity-Patcher.exe --version          打印版本与内置 payload 信息
    Antigravity-Patcher.exe -h / --help        查看帮助

示例：

    Antigravity-Patcher.exe --app-dir "C:\Users\me\AppData\Local\Programs\antigravity" --yes

### 2.2 Restore.exe（还原）

    Restore.exe                    交互式还原
    Restore.exe --app-dir PATH     指定安装目录
    Restore.exe --keep-orig        还原后保留 preload.js.agcn.orig 备份文件
    Restore.exe --check            只检查状态，不修改任何文件
    Restore.exe --yes              跳过交互确认
    Restore.exe --version          打印版本信息

### 2.3 退出码

| 退出码 | 含义 |
| ------ | ---- |
| 0 | 成功 |
| 1 | 失败（写入/回滚/用户取消等） |
| 2 | 参数错误 |
| 3 | 未找到 Antigravity 安装目录 |
| 4 | 注入或还原校验失败 |

---

## 三、安装目录是怎么定位的

按以下顺序自动尝试，命中即用：

1. 命令行参数 `--app-dir <path>`（优先级最高）；
2. 注册表 `HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall` 与
   `HKLM\...\Uninstall`（含 WOW6432Node）下 `DisplayName` 含 `Antigravity` 的项的 `InstallLocation`；
3. 默认路径 `%LOCALAPPDATA%\Programs\antigravity`（即
   `C:\Users\<用户名>\AppData\Local\Programs\antigravity`）。

全部失败时会列出已尝试的位置，并提示你手动粘贴安装目录（也可直接用 `--app-dir`）。

> 目录里必须能找到 `resources\app\dist\preload.js`，或者 `resources\app.asar`，否则视为无效目录。

---

## 四、它是怎么汉化的

1. **必要时先解包 asar**
   只要存在 `resources\app.asar`，程序会用**纯 Python 实现的 asar 解包器**
   把整个 asar 解到 `resources\app`（若存在 `resources\app.asar.unpacked` 则一并合并覆盖），
   成功后把 `app.asar` 改名为 `app.asar.disabled`。已有同名备份时新备份附加唯一后缀。旧 app 目录保留为 `app.previous-*`。
   解包全程在临时目录完成，校验通过才替换，任一步失败都会清理并回滚，不会留下半成品。

2. **备份原始文件**
   首次安装前把 `preload.js` / `main.js` 分别复制为同目录 `preload.js.agcn.orig` / `main.js.agcn.orig`；
   **这两个备份已存在时绝不覆盖**，保证任何一次操作后都还能回到最早的原版。

3. **幂等注入（两个文件）**
   读取内嵌的 `payload\inject.js`（Web 界面）与 `payload\main_shim.js`（主进程原生 UI），
   先删掉文件里已存在的旧注入块，再在文件末尾追加新块。因此反复运行**永远只有 1 个注入块**，不会叠加。
   * `preload.js`：从 `'__ANTIGRAVITY_CHINESE_LOCALIZATION_START__';` 到
     `'__ANTIGRAVITY_CHINESE_LOCALIZATION_END__';`（正则非贪婪匹配），注入块是自包含的纯 JS
     （不 require 任何模块），通过 MutationObserver 在运行时改写 DOM 文案。
   * `main.js`：从 `/* __ANTIGRAVITY_CHINESE_LOCALIZATION_MAIN_START__ */` 到
     `..._MAIN_END__ */`，注入块在主进程里 monkey-patch `electron.dialog` / `electron.Menu`
     （所以它允许且必须 `require('electron')`），用运行时包装把原生对话框与菜单文案换成中文，
     不改动应用自身的任何业务逻辑。v1.3.0 时代手工部署的、带注释头但没有标记行的旧格式也能被识别并迁移，
     迁移后只保留 1 份新格式块。

   追加格式为 `原内容 + 换行 + payload`（不额外追加结尾换行），与上游 JS 版汉化工具写出的
   文件格式一致，所以“内容已是最新”的重复运行结果与文件现有内容**逐字节一致**，不会产生任何字节漂移。

4. **四项校验 + 自动回滚**
   每个文件写入后立即检查：
   * START / MAIN_START 标记恰好出现 1 次；
   * END / MAIN_END 标记恰好出现 1 次；
   * 文件能通过括号/语法粗检（系统若有 `node` 则额外跑 `node --check`，没有则自动跳过，不算失败）；
   * 文件大小大于剥离注入后的基线大小。
   任一项失败就用对应备份写回，并返回非 0 退出码。

5. 成功后提示“请完全退出并重新启动 Antigravity 才会生效”。

---

## 五、还原 / 卸载汉化

双击运行 `Restore.exe`（onedir 形态是 `dist\onedir\Restore\Restore.exe`），或在命令行：

    Restore.exe --yes

还原逻辑（`preload.js` 与 `main.js` 都会处理）：

* 若存在 `preload.js.agcn.orig` / `main.js.agcn.orig` → 直接复制回去覆盖对应文件；
* 若没有备份 → 从 `preload.js` / `main.js` 里剥离注入块与主进程 shim（同样基于标记）；
* 默认**删除**备份文件（相当于彻底还原到“从未装过”的状态）；加 `--keep-orig` 可保留备份，方便以后再次安装。
* 还原后再次校验 START/END/注入块/MAIN 标记均为 0，否则返回退出码 4。

还原完成后同样需要重启 Antigravity。

---

## 六、彻底移除本工具（卸载）

本工具是绿色免安装的：

1. 先运行 `Restore.exe` 还原汉化；
2. 删除补丁所在的整个文件夹（含 `Antigravity-Patcher.exe`、`Restore.exe`、onedir 目录）；
3. 如需清理日志，删除 `%LOCALAPPDATA%\AntigravityCNPatcher\` 目录；
4. 安装目录里如还留有 `preload.js.agcn.orig` / `main.js.agcn.orig`（用了 `--keep-orig` 或还原失败时），可手动删除。

如果曾经触发过 asar 解包，`resources\` 下会留下 `app.asar.disabled` 与解包出来的 `app\` 目录 ——
这是汉化能生效的前提，**不要删除它们**；要恢复原状需重装 Antigravity。

---

## 七、日志与排错

所有操作都会同时写日志：

    %LOCALAPPDATA%\AntigravityCNPatcher\patch.log

即 `C:\Users\<用户名>\AppData\Local\AntigravityCNPatcher\patch.log`。日志按时间追加，包含每一步的结果，
反馈问题时请附上该文件最后 50 行。

---

## 八、受限环境（写入被安全策略拦截）

在开启 WDAC / 应用控制策略或写入沙箱的机器上，**未签名**的 `Antigravity-Patcher.exe` 会被限制：
它只能写用户工作目录，写 Antigravity 安装目录会直接失败。这是系统策略，不是补丁逻辑错误。

**现象**：读取、`--check`、`--dry-run` 全部正常，但一确认写入就报 `PermissionError` / “拒绝访问”，
并看到下面这段提示（程序会主动打印，日志里也有）：

    目标目录写入被系统安全策略拦截，请尝试以管理员身份运行，或改用源码模式 python src/patcher.py。
      目标文件：C:\Users\<用户名>\AppData\Local\Programs\antigravity\resources\app\dist\preload.js
      失败环节：mkstemp 不可用（PermissionError），回退写入临时文件 ... 也失败

**原因**：本机安全策略只信任已签名的可执行文件，PyInstaller 打出来的 exe 没有签名，
于是被限制为“只读安装目录”。同样的操作换成 Python 源码执行就不会被拦，因为受限的是那个 exe 进程。

程序内部对此做了两层处理：先用 `tempfile.mkstemp` 建随机临时文件（正常路径，保持原子替换的语义）；
`mkstemp` 被拒绝时自动回退成“同目录固定临时名 + `open(...,'wb')` + `os.replace`”，
仍然失败才抛出上面那条带指引的异常（失败时会清掉临时文件，原文件保持不变）。

**解决方式（任选其一）**：

1. **以管理员身份运行**：右键 `Antigravity-Patcher.exe` →“以管理员身份运行”，再按提示操作；
2. **改用源码模式**（Python 不受该策略限制，需要 Python 3.9+）：

       python src\patcher.py --app-dir "C:\Users\<用户名>\AppData\Local\Programs\antigravity" --yes
       python src\restore.py --app-dir "C:\Users\<用户名>\AppData\Local\Programs\antigravity" --yes

   在项目根目录（`antigravity-cn-patcher\`）下执行；不加 `--app-dir` 也会自动定位安装目录。

若两种方式都行不通，说明该机器连源码进程都被策略限制，只能把 Antigravity 装到用户可写目录后再打补丁。

---

## 九、常见问题（FAQ）

**Q1. 提示“未找到 Antigravity 安装目录”？**

用 `--app-dir` 手动指定，例如：

    Antigravity-Patcher.exe --app-dir "D:\Apps\antigravity"

目录里必须有 `resources\app\dist\preload.js` 或 `resources\app.asar`。

**Q2. 双击 exe 一闪而过 / 提示 `Could not create temporary directory!`？**

这是 onefile 在受限环境里无法解包到临时目录导致的（本机受管控时实测会出现）。改用 onedir：

    dist\onedir\Antigravity-Patcher\Antigravity-Patcher.exe

**注意要把整个 `Antigravity-Patcher` 目录一起拷走**（里面有 `_internal\`），
只拷 exe 是跑不起来的。Restore 同理。

**Q3. 提示安装成功，但界面还是英文？**

1. 必须**完全退出** Antigravity（含托盘图标、后台进程）再启动，Electron 的 preload 只在进程启动时加载；
2. 用 `Antigravity-Patcher.exe --check` 看状态是否为“已安装汉化（注入块 1 个）”；
3. 若 Antigravity 在安装后自动更新过，更新会重写 `resources`，重新运行一次 Patcher 即可。

**Q4. 杀毒软件报毒 / 提示文件被拦截？**

PyInstaller 打包的 exe 被少数杀软误报是常见现象。可以：把它加入白名单；或者直接用源码运行
（需要 Python 3.9+）：

    python src\patcher.py
    python src\restore.py

**Q5. 提示“Antigravity 似乎正在运行”？**

本工具**不会**结束或启动 Antigravity 进程。这只是提醒：写入时若应用正在运行，改动要等重启后才生效。
建议先退出再安装。

**Q6. 需要管理员权限吗？**

默认安装位置在 `%LOCALAPPDATA%` 下，当前用户一般**不需要**管理员权限。
若 Antigravity 装在 `C:\Program Files` 等受保护目录，请右键“以管理员身份运行”。

**Q7. 重复运行会叠加多个汉化块吗？**

不会。注入是幂等的：每次先剥离旧块再追加新块，运行多少次都只有 1 个 START 标记；
而且内容已是最新时，重新运行得到的结果与现有文件逐字节一致。

**Q8. 备份文件 `preload.js.agcn.orig` / `main.js.agcn.orig` 可以删吗？**

建议保留 —— 它是最早的原版文件，还原时优先用它，能保证逐字节回到原样。
删掉后 `Restore.exe` 仍可工作（改为从文件里剥离注入块 / shim），但遇到文件被其它工具改过的情况就不如备份可靠。

**Q9. 为什么注入后 preload.js 变成 800 多 KB？**

Web 界面注入块本身约 785 KiB（660,428 字符）。这是自包含脚本，换来的是运行时无需联网、无需额外文件、
且不依赖任何 npm 模块。main.js 只多约 235 KB（主进程 shim 240,518 字节，其中内嵌约 3,879 条 zh-CN 菜单词条）。

**Q10. 没有安装 Node.js 会怎样？**

没关系。语法校验会优先尝试 `node --check`，系统没有 node 时自动跳过该子项，改用内置括号扫描器，
不会因此失败。

**Q11. 控制台中文乱码？**

程序内部已把 stdout/stderr 切到 UTF-8。若在很老的控制台（cmd 默认 GBK）里看日志仍有乱码，
先执行 `chcp 65001` 再运行；PowerShell 里可用
`[Console]::OutputEncoding = [Text.Encoding]::UTF8`。

**Q12. 卸载 Antigravity 后补丁还在吗？**

补丁只存在于 Antigravity 的 `resources` 目录里，应用卸载时会被一并删除。
另外建议手动删掉 `%LOCALAPPDATA%\AntigravityCNPatcher\patch.log`。

---

## 十、目录结构与从源码构建

    antigravity-cn-patcher\
      src\
        agcn_core.py      核心库（定位/备份/注入/校验/asar 解包）
        patcher.py        安装 / 更新入口
        restore.py        还原入口
      payload\
        inject.js         要注入的 Web 界面汉化脚本（自包含，不 require 任何模块）
        main_shim.js      要注入的主进程原生 UI shim（monkey-patch dialog / Menu）
      selftest\
        run_selftest.py   自测脚本（只用临时目录里的伪造安装树，不碰真实安装）
        REPORT.txt        自测报告
      build.py            一键打包脚本（Python，主力）
      build.ps1           一键打包脚本（PowerShell 封装）
      dist\
        Antigravity-Patcher.exe      onefile 形态
        Restore.exe                  onefile 形态
        onedir\
          Antigravity-Patcher\       onedir 形态（exe + _internal\）
          Restore\                   onedir 形态（exe + _internal\）
      README.md

构建（需要 Python 3.9+ 与 PyInstaller 6.x）：

    python -m pip install --upgrade pyinstaller
    python build.py              # 或 .\build.ps1

`build.py` 会做环境检查、payload 校验（字节数下限 / START、END 标记各 1 次 / 无 BOM / 不含 require( /
关键特征串齐全 / 主翻译表键数下限）、主进程 shim 校验（MAIN 标记各 1 次 / 字节数下限 / 关键特征串），
源码预编译、清理旧产物、PyInstaller 打包（onefile 与 onedir **各打一套**，
并用 `--add-data` 把 `payload\inject.js` 与 `payload\main_shim.js` 都内嵌到产物的 `payload\` 目录），
最后自动跑 `--version` 冒烟（同时核对两段脚本的字节数都能被读到）。

常用开关：

| 开关 | 说明 |
| ---- | ---- |
| `--only onefile` | 只打 onefile 形态 |
| `--only onedir` | 只打 onedir 形态 |
| `--no-smoke` | 跳过打包后的冒烟 |
| `--keep-build` | 保留 build\ 中间目录 |
| `--clean-only` | 只清理中间产物 |

冒烟策略：**onedir 必须能在默认临时目录下直接跑通**（它是受限环境的可用形态，不做任何回退）；
onefile 若因环境限制起不来（`Could not create temporary directory!`），只打印提示、
不判定整体失败。

运行时 payload 的读取顺序：`--payload` 显式指定 → 打包产物内的
`sys._MEIPASS\payload\inject.js`（onedir 形态下即 `_internal\payload\inject.js`）→ 源码目录旁的
`payload\inject.js`。主进程 shim 同理（对应文件名为 `main_shim.js`，可用 `--shim` 显式指定）。

自测：

    python selftest\run_selftest.py

会在本工程目录下建临时伪造安装树跑完整流程（preload.js 注入 → 幂等 → 还原逐字节比对 →
main.js 主进程 shim 注入 / 旧格式迁移 / 无 main.js 时降级 → asar 解包与改名禁用 →
onedir / onefile 两种 exe 端到端），并重写 `selftest\REPORT.txt`（逐条列出每一项断言与结果）。

加 `--real-check` 会额外对**真实安装目录**做一次只读核对（只调用 `--dry-run`）：
校验退出码、核对前后 `preload.js` 的大小 / SHA256 / mtime 完全不变，
并确认“预演要写入的字节数”等于现有文件大小（证明重复运行不会产生字节漂移）：

    python selftest\run_selftest.py --real-check

该模式**全程只读**：只调用 `--dry-run` 打印预计写入的字节数，不写真实安装目录、不建备份、
不解包 asar、不启动或停止 Antigravity 进程（仅以只读方式复制原版 preload 作自测样本）。

---

## 十一、内置汉化脚本版本（payload）

当前内置：**v18**，803,892 字节 / 660,428 字符，主翻译表 **3679 键**。

版本演进：

| 内置版本 | 字节数 | 主翻译表 | 主要变化 |
| -------- | ------ | -------- | -------- |
| v11 | 763,915 | — | 修正 thought-header 相邻兄弟守卫误伤 step-plan-chip（“4/5 steps”徽标） |
| v12 | 768,345 | 3496 键 | 在 v11 基础上扩充词条与动态规则（`__MP_DYNAMIC_RULES__`），实机验证 60/60 通过 |
| v13 | 777,003 | 3566 键 | 新增 70 条真 UI 文案（订阅/语音转录/组织策略/失败提示等）；修复 `aria-label` 路径漏译 Thinking/Thought 思考头；新增 `X. Please try again.` → `X. 请重试.` 通用兜底规则。实机验证 100/100 通过 |
| **v18** | 803,892 | 3679 键 | 补全 Gemini Neon 和编排器的悬浮说明，优化执行任务提示和智能体运行期间的模型、权限读屏标签。 |
| v17 | 803,304 | 3677 键 | 适配 2.43.1，补充设置、插件市场、模型菜单、设备状态和上下文用量。修正用量、剩余空间和模型上新标签。 |
| **v16** | 781,615 | 3596 键 | **修复根因级 bug**：`blockedCacheVersion` 初值为 1 时软屏蔽缓存值 `-1` 与硬屏蔽哨兵撞车，导致 `user-input-step` 及其所有后代的文本与 aria 全部不译（`Expand message` / `Copy` / `Undo to this point` / `N hours ago` 等）。初值改 2。另修：`Worked for 2m · 1 update` 的 `· N update(s)` 后缀、`Agent permissions preset: X, Y` 通用形态、NAV 面包屑 aria、`Zoom` 菜单项、软屏蔽区属性链与相对时间、`You said`/`Agent said` 等 30 条新词条。实机三路由复扫：`/` 与 `/automations` 零真缺口，设置 11 tab 仅剩快捷键名/字体/模型名/邮箱等不译项 |

`python build.py` 与 `Antigravity-Patcher.exe --version` 都会报告 payload 的字节数、字符数、
版本标签与主翻译表键数，方便核对现场装的是不是同一版脚本。

### 主进程原生 UI shim（payload\main_shim.js）

Web 界面的 DOM 注入管不到 Electron 主进程弹出的**原生对话框**（退出确认、打开/保存目录、
更新提示、SSH/WSL 报错）与**原生菜单**，所以从工具 v1.4.0 起额外注入一段主进程 shim：

* 当前版本：**v2**，240,518 字节 / 173,633 字符；
* 做法是运行时 monkey-patch（不修改任何源码字符串）：包住 `electron.dialog` 的
  `showMessageBox(showMessageBoxSync)` / `showOpenDialog(showOpenDialogSync)` / `showSaveDialog(showSaveDialogSync)` /
  `showErrorBox`，翻译 `title` / `message` / `detail` / `buttons`；
  包住 `electron.Menu.buildFromTemplate`，递归翻译菜单项的 `label` / `submenu`（应用菜单与右键菜单共用同一入口）；
* 全部包装都在 `try/catch` 里，并用 `__agcn` 标记位防重复包裹；翻译失败只影响文案，不影响应用启动与功能；
* 5 条正则处理带参数的动态文案（如 Open <路径>、N agents running、WSL/SSH 报错模板）。
* v2 起内嵌官方 zh-CN i18n 目录的菜单 / 对话框映射（`CATALOG`，3,879 条无占位符词条），
  并按渲染层注入词典统一“置顶 / 派生 / 分屏”等术语、补齐官方未译的菜单项——修复对话列表
  右键菜单（Rename / Unpin / Mark Unread / Copy / Fork / Split / Archive / Delete 及子菜单）仍为英文的问题。

---

## 十二、已知限制与免责声明

* 汉化只覆盖界面文案，不影响 Antigravity 的任何功能与网络行为；
* Antigravity 大版本更新后若改动了 preload / main 结构，可能需要更新 `payload\inject.js` 或
  `payload\main_shim.js`（重新打包即可）；
* 本工具会修改应用安装目录下的 `preload.js` 与 `main.js`，请自行评估风险并保留还原手段；
* 仅供个人学习与本地化使用，请遵守 Antigravity 的许可协议。

---

## 十三、来源与致谢

* 内置 Web 界面汉化脚本（`payload\inject.js`）使用的词表与注入引擎，源自开源项目
  [qqxpee/antigravity2-cn](https://github.com/qqxpee/antigravity2-cn)；本项目所用的版本来自它的
  Fork [Silas-02/antigravity-desktop-cn](https://github.com/Silas-02/antigravity-desktop-cn)。
  衷心感谢原作者的开源贡献；
* 本仓库其余部分均为本项目原创：`src\` 中的补丁 / 还原逻辑、`build.py` 打包脚本、
  `selftest\` 自测套件、`payload\main_shim.js` 主进程 shim 以及全部文档；
* 上游项目未附带许可证文件。本工具按“原样”提供，仅供个人学习与本地化使用；
  如需再分发或商用，请先自行确认上游授权。
