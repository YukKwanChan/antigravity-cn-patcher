/* __ANTIGRAVITY_CHINESE_LOCALIZATION_MAIN_START__ */
/* === Antigravity 主进程原生 UI 汉化（Antigravity CN Patcher 注入） === */
(function () {
  'use strict';
  try {
    var electron = require('electron');
    if (!electron || !electron.dialog) { return; }

    var EXACT = {
      'Confirm Quit': '确认退出',
      'Are you sure you want to quit?': '确定要退出吗？',
      'There may be agents or background tasks running.': '可能仍有智能体或后台任务正在运行。',
      'Cancel': '取消',
      'Quit': '退出',
      'OK': '确定',
      'Check for Updates': '检查更新',
      'No updates available': '当前已是最新版本',
      'Open workspace': '打开工作区',
      'Open workspaces': '打开工作区',
      'Select Download Folder': '选择下载文件夹',
      'Cannot open folder': '无法打开文件夹',
      'Folder is on the Windows filesystem': '文件夹位于 Windows 文件系统上',
      'Connect a device': '连接设备',
      'Choose a Passkey': '选择通行密钥',
      'Select a passkey account to continue:': '请选择要继续使用的通行密钥账号：',
      'WSL distro not found': '未找到 WSL 发行版',
      'WSL setup failed': 'WSL 配置失败',
      'Binary not found': '未找到可执行文件',
      'Startup failed': '启动失败',
      'Antigravity opened on Windows instead.': '已改为在 Windows 上打开 Antigravity。',
      'Choose an SSH config file': '选择 SSH 配置文件',
      'Choose another SSH config file': '选择其他 SSH 配置文件',
      'Choose Another File…': '选择其他文件…',
      'SSH connection failed': 'SSH 连接失败',
      'Could not restart the SSH server': '无法重启 SSH 服务器',
      'Stop Server': '停止服务器',
      'Stop SSH server': '停止 SSH 服务器',
      'Agents running on this host will stop and its window will close. ': '此主机上运行的智能体会停止，其窗口也会关闭。',
      'Reconnect first, then stop its server.': '请先重新连接，再停止其服务器。',
      'Allow': '允许',
      "Don't Allow": '不允许',
      'Microphone access': '麦克风访问权限',
      'Sign In': '登录',
      'Sign in': '登录',
      'Continue only if you just chose to sign in with your organization ': '仅当您刚刚选择使用组织账号登录时才继续。',
      'Continue': '继续',
      'Take Over': '接管',
      'Shared home directory': '共享主目录',
      'Restart': '重启',
      'Later': '稍后',
      'Restart SSH server': '重启 SSH 服务器',
      'Connection info…': '连接信息…',
      'Connection info': '连接信息',
      'Enter an SSH host, for example "devbox" or "user@host".': '请输入 SSH 主机，例如 "devbox" 或 "user@host"。',
      'The connection was closed before it finished.': '连接在完成前被关闭。',
      'Send failed': '发送失败',
      'RPC call failed': 'RPC 调用失败',
      'Capture session failed': '捕获会话失败',
      'Take control failed': '获取控制失败',
      'Browser control action failed': '浏览器控制操作失败',
      'Failed to stop agent browser': '停止智能体浏览器失败',
      'No agents running': '没有正在运行的智能体',
      'New Window': '新建窗口',
      'Docs': '文档',
      'Connect to WSL': '连接到 WSL',
      'Reopen Locally': '在本地重新打开',
      'Zoom In': '放大',
      'Zoom Out': '缩小',
      'Actual Size': '实际大小',
      'Review in Hub': '在 Hub 中查看',
      'Stop all desktop agents': '停止所有桌面智能体'
    };

    var PATTERNS = [
      [/^Open (.+)$/, function (m) { return '打开 ' + m[1]; }],
      [/^The WSL distro "([\s\S]+)" is no longer installed\.$/, function (m) {
        return 'WSL 发行版 "' + m[1] + '" 已不再安装。'; }],
      [/^Failed to install the server into WSL distro "([\s\S]+?)":\n([\s\S]*)$/, function (m) {
        return '把服务安装到 WSL 发行版 "' + m[1] + '" 失败：\n' + m[2]; }],
      [/^language_server binary not found at:\n([\s\S]*?)\n\nPlease build set a valid location\.$/, function (m) {
        return '未找到 language_server 可执行文件，路径：\n' + m[1] + '\n\n请设置一个有效的位置。'; }],
      [/^(\d+) agents? running$/, function (m) { return m[1] + ' 个智能体正在运行'; }]
    ];

    function tr(v) {
      if (typeof v !== 'string' || !v) { return v; }
      if (Object.prototype.hasOwnProperty.call(EXACT, v)) { return EXACT[v]; }
      var t = v.trim();
      if (t !== v && Object.prototype.hasOwnProperty.call(EXACT, t)) {
        return v.replace(t, EXACT[t]);
      }
      for (var i = 0; i < PATTERNS.length; i++) {
        var m = v.match(PATTERNS[i][0]);
        if (m) { return PATTERNS[i][1](m); }
      }
      return v;
    }

    function trOptions(o) {
      if (!o || typeof o !== 'object') { return o; }
      if (typeof o.title === 'string') { o.title = tr(o.title); }
      if (typeof o.message === 'string') { o.message = tr(o.message); }
      if (typeof o.detail === 'string') { o.detail = tr(o.detail); }
      if (Array.isArray(o.buttons)) { o.buttons = o.buttons.map(tr); }
      return o;
    }

    // 关键：BrowserWindow 也有 title 属性，必须先把它排除，
    // 否则 showMessageBox(win, options) 会把窗口对象当成 options 传下去，
    // 真正的文案被丢弃，弹出一个只有「确定」的空对话框。
    function isWindowArg(o) {
      if (!o || typeof o !== 'object') { return false; }
      if (electron.BrowserWindow && o instanceof electron.BrowserWindow) { return true; }
      return !!(o.webContents && typeof o.webContents === 'object' && typeof o.destroy === 'function');
    }

    function isOptions(o) {
      if (!o || typeof o !== 'object' || isWindowArg(o)) { return false; }
      return typeof o.message === 'string' || typeof o.title === 'string' ||
        Array.isArray(o.buttons) || typeof o.detail === 'string';
    }

    var dlg = electron.dialog;
    function wrapDialog(name) {
      var orig = dlg[name];
      if (typeof orig !== 'function' || orig.__agcn) { return; }
      var wrapped = function (a, b) {
        try {
          if (isOptions(a)) { return orig.call(dlg, trOptions(a)); }
          if (isOptions(b)) { return orig.call(dlg, a, trOptions(b)); }
        } catch (e) { /* 汉化失败不应影响原功能 */ }
        return orig.call(dlg, a, b);
      };
      wrapped.__agcn = true;
      dlg[name] = wrapped;
    }
    wrapDialog('showMessageBox');
    wrapDialog('showMessageBoxSync');
    wrapDialog('showOpenDialog');
    wrapDialog('showOpenDialogSync');
    wrapDialog('showSaveDialog');
    wrapDialog('showSaveDialogSync');

    var oErr = dlg.showErrorBox;
    if (typeof oErr === 'function' && !oErr.__agcn) {
      var wErr = function (title, content) {
        try { return oErr.call(dlg, tr(title), tr(content)); }
        catch (e) { return oErr.call(dlg, title, content); }
      };
      wErr.__agcn = true;
      dlg.showErrorBox = wErr;
    }

    var Menu = electron.Menu;
    if (Menu && typeof Menu.buildFromTemplate === 'function' && !Menu.buildFromTemplate.__agcn) {
      var oBuild = Menu.buildFromTemplate;
      var trItems = function (items) {
        if (!Array.isArray(items)) { return items; }
        return items.map(function (it) {
          if (!it || typeof it !== 'object') { return it; }
          if (Menu.MenuItem && it instanceof Menu.MenuItem) { return it; }
          if (typeof it.label === 'string') { it.label = tr(it.label); }
          if (Array.isArray(it.submenu)) { it.submenu = trItems(it.submenu); }
          return it;
        });
      };
      var wBuild = function (template) {
        try { return oBuild.call(Menu, trItems(template)); }
        catch (e) { return oBuild.call(Menu, template); }
      };
      wBuild.__agcn = true;
      Menu.buildFromTemplate = wBuild;
    }
  } catch (e) { /* 汉化失败不应影响应用启动 */ }
})();
/* __ANTIGRAVITY_CHINESE_LOCALIZATION_MAIN_END__ */
