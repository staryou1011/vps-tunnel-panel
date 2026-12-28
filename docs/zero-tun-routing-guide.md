# 免虚拟网卡（零 TUN）VPS 统一出口配置手册

使用自己的 VPS 和 OpenSSH，在保持 Clash TUN 关闭的情况下，让 Codex、ChatGPT 网页、原生 Gemini 和 Antigravity 通过同一个 SOCKS5 隧道出网。未命中新规则的流量沿用订阅规则。

---

## 1. 整体路由分工

| 组件 | 代理生效关键 | 流量路径 | 是否需要 TUN |
| :--- | :--- | :--- | :---: |
| **Codex 桌面端 / CLI / Orca** | `config.toml` 开启 `respect_system_proxy = true` | Clash `Codex` 组 → `10808` → VPS | 否 |
| **浏览器访问 OpenAI / ChatGPT** | Clash OpenAI 生态域名规则 | Clash `Codex` 组 → `10808` → VPS | 否 |
| **原生 Gemini 桌面端（Windows）** | `sys_preferences.json` 写入 `{"EnableProxyResolver": true}` | Clash `Gemini` 组 → `10808` → VPS | 否 |
| **Antigravity（桌面端 / `agy` CLI）** | Clash `Antigravity` 进程分组（或可选 `--proxy-server` 参数） | Clash `Antigravity` 组 → `10808` → VPS | 否 |
| **独立出口浏览器** | 启动参数 `--proxy-server=socks5://127.0.0.1:10808` | 直连 `10808` → VPS | 否 |
| **本机其他软件 / 普通网页** | 不命中上述规则 | 沿用订阅规则或直连，不占 VPS 带宽 | 否 |

---

## 2. 第一步：建立本地 SSH 三路隧道

### 方式 A：可视化托盘面板（推荐，Windows）
按 [VPS Tunnel Panel 快速开始](../README.md) 配置 OpenSSH。
1. 打开右上角「设置」，填写 SSH 主机或别名、SSH 端口和远端服务端口。预期出口 IP 可留空。
2. 启动隧道，在顶部查看 SOCKS5 的实测出口。关闭窗口可将面板隐藏到托盘。
3. 在「Magpie 快捷入口」打开按本地 Web 端口生成的后台，或复制按本地 API 端口生成的 `/v1` 网关。

### 方式 B：纯命令行（Windows PowerShell 和 Ubuntu）

用自己的 SSH 目标、端口和服务端口替换示例值。

```shell
ssh -N -o BatchMode=yes -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -p 22 -L 127.0.0.1:13425:127.0.0.1:3425 -L 127.0.0.1:13430:127.0.0.1:3430 -D 127.0.0.1:10808 -- user@your-vps-ip
```

Ubuntu 可用 `systemd --user` 托管隧道并设置 `Restart=always`。

---

## 3. 第二步：配置 Clash Verge Rev 全局扩展脚本（跨订阅永久保留）

1. 打开 **Clash Verge Rev → 订阅（Profiles）** → 找到 **全局扩展脚本（`Script.js`）** 右键 **编辑文件**：
   - Windows 路径：`%APPDATA%\io.github.clash-verge-rev.clash-verge-rev\profiles\Script.js`
   - Ubuntu 路径：`~/.local/share/io.github.clash-verge-rev.clash-verge-rev/profiles/Script.js`
2. 粘贴以下脚本，**将 `VPS_IP` 改为建立 SSH 连接所用的 VPS 主机 IP**（若改过本地 SOCKS5 端口同步改 `LOCAL_SOCKS_PORT`）：

```javascript
// Clash Verge Rev 全局扩展脚本
// Codex、Gemini 与 Antigravity 使用本地 VPS SOCKS5 隧道。

function main(config, profileName) {
  if (!config || typeof config !== "object") return config;

  var VPS_PROXY_NAME = "VPS直连";
  var CODEX_GROUP_NAME = "Codex";
  var GEMINI_GROUP_NAME = "Gemini";
  var AGY_GROUP_NAME = "Antigravity";
  var VPS_IP = "203.0.113.10";   // ← 替换为 SSH 主机的 IPv4 或 IPv6 地址
  var LOCAL_SOCKS_PORT = 10808;  // ← 与本地 SSH -D 端口保持一致

  // 1. 注册本地 SOCKS5 节点
  if (!Array.isArray(config.proxies)) config.proxies = [];
  config.proxies = config.proxies.filter(function (p) {
    return p && p.name !== VPS_PROXY_NAME;
  });
  config.proxies.unshift({
    name: VPS_PROXY_NAME,
    type: "socks5",
    server: "127.0.0.1",
    port: LOCAL_SOCKS_PORT,
    udp: false
  });

  // 2. 顶置 Codex、Gemini 与 Antigravity 专属分组（默认锁死 VPS直连，需要时可手动切备选组）
  if (!Array.isArray(config["proxy-groups"])) config["proxy-groups"] = [];
  config["proxy-groups"] = config["proxy-groups"].filter(function (g) {
    return g && g.name !== CODEX_GROUP_NAME && g.name !== GEMINI_GROUP_NAME && g.name !== AGY_GROUP_NAME;
  });

  var fallbackGroup = null;
  for (var i = 0; i < config["proxy-groups"].length; i++) {
    var g = config["proxy-groups"][i];
    if (
      g &&
      g.name &&
      g.type === "select" &&
      (g.name.indexOf("手动选择") !== -1 || g.name.indexOf("AI") !== -1)
    ) {
      fallbackGroup = g.name;
      break;
    }
  }

  var groupProxies = [VPS_PROXY_NAME];
  if (fallbackGroup && groupProxies.indexOf(fallbackGroup) === -1) {
    groupProxies.push(fallbackGroup);
  }
  groupProxies.push("DIRECT");

  config["proxy-groups"].unshift(
    { name: CODEX_GROUP_NAME, type: "select", proxies: groupProxies.slice() },
    { name: GEMINI_GROUP_NAME, type: "select", proxies: groupProxies.slice() },
    { name: AGY_GROUP_NAME, type: "select", proxies: groupProxies.slice() }
  );

  // 3. 精准匹配清单（Ubuntu 请将进程名去掉 .exe 后缀）
  var codexMatchers = [
    "PROCESS-NAME,codex.exe",
    "PROCESS-NAME,ChatGPT.exe",
    "PROCESS-NAME,chatgpt-desktop.exe",
    "PROCESS-NAME,codex-computer-use.exe",
    "DOMAIN-SUFFIX,openai.com",
    "DOMAIN-SUFFIX,chatgpt.com",
    "DOMAIN-SUFFIX,oaistatic.com",
    "DOMAIN-SUFFIX,oaiusercontent.com",
    "DOMAIN-SUFFIX,chat.com",
    "DOMAIN-SUFFIX,ai.com",
    "DOMAIN-SUFFIX,sora.com",
    "DOMAIN-SUFFIX,chatgpt.site",
    "DOMAIN-SUFFIX,openai.org",
    "DOMAIN-SUFFIX,oaistatsig.com",
    "DOMAIN-SUFFIX,openai.com.cdn.cloudflare.net",
    "DOMAIN-SUFFIX,chatgpt.livekit.cloud",
    "DOMAIN-SUFFIX,host.livekit.cloud",
    "DOMAIN-SUFFIX,turn.livekit.cloud",
    "DOMAIN-SUFFIX,openai-api.arkoselabs.com",
    "DOMAIN-SUFFIX,client-api.arkoselabs.com",
    "DOMAIN-SUFFIX,openaiapi-site.azureedge.net",
    "DOMAIN-SUFFIX,openaicom.imgix.net",
    "DOMAIN-SUFFIX,production-openaicom-storage.azureedge.net",
    "DOMAIN,openaiassets.blob.core.windows.net",
    "DOMAIN,openaicom-api-bdcpf8c6d2e9atf6.z01.azurefd.net",
    "DOMAIN,openaicomproductionae4b.blob.core.windows.net",
    "DOMAIN,o33249.ingest.sentry.io",
    "DOMAIN,o33249.ingest.us.sentry.io",
    "DOMAIN,openai.qualtrics.com"
  ];

  var geminiAppMatchers = [
    "PROCESS-NAME,Gemini.exe",
    "PROCESS-NAME,GeminiConnector.exe",
    "PROCESS-NAME,GeminiAppLauncher.exe"
  ];

  var agyMatchers = [
    "PROCESS-NAME,Antigravity.exe",
    "PROCESS-NAME,agy.exe"
  ];

  // 4. 回环与 VPS IP 置顶直连 + 拒绝 QUIC UDP/443 + 自动清理下层重复旧规则
  var prependRules = [
    "IP-CIDR,127.0.0.0/8,DIRECT,no-resolve",
    "IP-CIDR6,::1/128,DIRECT,no-resolve",
    "DOMAIN,localhost,DIRECT",
    (VPS_IP.indexOf(":") === -1 ? "IP-CIDR," + VPS_IP + "/32" : "IP-CIDR6," + VPS_IP + "/128") + ",DIRECT,no-resolve",
    "AND,((DOMAIN-SUFFIX,openai.com),(NETWORK,UDP),(DST-PORT,443)),REJECT",
    "AND,((DOMAIN-SUFFIX,chatgpt.com),(NETWORK,UDP),(DST-PORT,443)),REJECT",
    "AND,((DOMAIN-SUFFIX,oaiusercontent.com),(NETWORK,UDP),(DST-PORT,443)),REJECT",
    "AND,((DOMAIN-SUFFIX,oaistatic.com),(NETWORK,UDP),(DST-PORT,443)),REJECT",
    "AND,((DOMAIN-SUFFIX,sora.com),(NETWORK,UDP),(DST-PORT,443)),REJECT",
    "AND,((PROCESS-NAME,Gemini.exe),(NETWORK,UDP),(DST-PORT,443)),REJECT",
    "AND,((PROCESS-NAME,GeminiConnector.exe),(NETWORK,UDP),(DST-PORT,443)),REJECT",
    "AND,((PROCESS-NAME,Antigravity.exe),(NETWORK,UDP),(DST-PORT,443)),REJECT",
    "AND,((PROCESS-NAME,agy.exe),(NETWORK,UDP),(DST-PORT,443)),REJECT"
  ];

  var matcherPrefixSet = {};
  for (var m = 0; m < codexMatchers.length; m++) {
    prependRules.push(codexMatchers[m] + "," + CODEX_GROUP_NAME);
    matcherPrefixSet[codexMatchers[m] + ","] = true;
  }
  for (var k = 0; k < geminiAppMatchers.length; k++) {
    prependRules.push(geminiAppMatchers[k] + "," + GEMINI_GROUP_NAME);
    matcherPrefixSet[geminiAppMatchers[k] + ","] = true;
  }
  for (var a = 0; a < agyMatchers.length; a++) {
    prependRules.push(agyMatchers[a] + "," + AGY_GROUP_NAME);
    matcherPrefixSet[agyMatchers[a] + ","] = true;
  }

  if (!Array.isArray(config.rules)) config.rules = [];
  var exactSeen = {};
  for (var j = 0; j < prependRules.length; j++) exactSeen[prependRules[j]] = true;

  var remaining = config.rules.filter(function (r) {
    if (typeof r !== "string") return true;
    if (exactSeen[r]) return false;
    for (var prefix in matcherPrefixSet) {
      if (r.indexOf(prefix) === 0) return false;
    }
    return true;
  });

  config.rules = prependRules.concat(remaining);
  return config;
}
```

3. 保存后，在 **订阅页** 刷新/重选当前订阅（或 **设置 → 重启内核**），仅开启普通 **「系统代理」**（保持 **TUN 关闭**），在 **代理页** 确认 `Codex`、`Gemini` 和 `Antigravity` 均选中 `VPS直连`，并在「连接」中检查实际命中的分组。

---

## 4. 第三步：原生 Gemini 桌面端（Windows）免 TUN 解锁

1. 创建或编辑 `%LOCALAPPDATA%\Google\Gemini\Config\sys_preferences.json`，保留文件中已有的其他设置，并加入以下布尔字段。
   ```json
   {"EnableProxyResolver": true}
   ```
2. 完全退出并重新打开 Gemini。
3. 在面板「免 TUN 与隔离就绪核验」刷新 Gemini 状态，再到 Clash「连接」检查 Gemini 请求实际命中 `Gemini → VPS直连`。如需撤销，恢复此前的字段值，或移除此次添加的字段后重启 Gemini。

---

## 5. 第四步：Codex 桌面端 / CLI / Orca 免 TUN 与防冲突隔离

1. 在 `~/.codex/config.toml` 的 `[features]` 段加入 `respect_system_proxy = true`。已有该段时，在原段中添加或更新此项。
   ```toml
   [features]
   respect_system_proxy = true
   ```
2. 使用官方登录的 Codex 账户时，在应用内确认登录并重启会话。面板只检查默认目录中的 `auth_mode` 是否为 `chatgpt` 与代理开关是否启用。若在 Orca 使用独立托管账号，同样将开关加入该账号实际使用的 `config.toml`，并重启对应会话。
3. 在 CC Switch 的目录设置中，将 Codex 配置目录迁至独立路径，例如 `~/.codex-ccswitch`，并关闭 Codex、Gemini 和 Antigravity 的代理接管。
4. 如使用 Magpie，请将 provider 设在独立的 `~/.codex-magpie/config.toml`，将 `base_url` 设为面板复制的 API 网关并设置 `wire_api = "responses"`。按服务要求配置认证，通过 `scripts\codex-magpie.cmd` 或单进程的 `CODEX_HOME` 启动，保留默认官方会话的目录设置。

---

## 6. 第五步：验证 Antigravity 与打开独立浏览器

- 从原入口打开 Antigravity，确认 Clash「连接」中的桌面端或 `agy` CLI 请求命中 `Antigravity → VPS直连`。若要独立使用 SOCKS5，可先退出 Antigravity，再按实际安装路径启动。
  ```powershell
  & "$env:LOCALAPPDATA\Programs\antigravity\Antigravity.exe" `
    --proxy-server="socks5://127.0.0.1:10808" `
    --host-resolver-rules="MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"
  ```
- 在面板的「独立 VPS 出口浏览器」卡片可以直接打开 Gemini 或 ChatGPT。手动启动时可参考以下 Chrome 命令。
  ```powershell
  & "C:\Program Files\Google\Chrome\Application\chrome.exe" `
    --user-data-dir="$env:LOCALAPPDATA\vps-tunnel-panel\browser-profile" `
    --proxy-server="socks5://127.0.0.1:10808" `
    --host-resolver-rules="MAP * ~NOTFOUND , EXCLUDE 127.0.0.1" `
    "https://gemini.google.com"
  ```
- 需要对单个终端会话显式设置代理时，可使用以下环境变量。
  ```powershell
  $env:HTTPS_PROXY = "socks5h://127.0.0.1:10808"
  $env:HTTP_PROXY  = "socks5h://127.0.0.1:10808"
  $env:ALL_PROXY   = "socks5h://127.0.0.1:10808"
  $env:NO_PROXY    = "localhost,127.0.0.1,::1"
  ```

---

## 7. 双系统 Ubuntu 24.04 适配与排障速查

### Ubuntu 24.04 主要差异
1. 在 Ubuntu 新生成独立 SSH 密钥并追加公钥到 VPS，用 `systemd --user` 保活三路隧道；
2. Clash `Script.js` 位于 `~/.local/share/io.github.clash-verge-rev.clash-verge-rev/profiles/Script.js`，**进程名去掉 `.exe` 后缀**（如 `PROCESS-NAME,codex,Codex`）；
3. `~/.codex/config.toml` 同样开启 `[features] respect_system_proxy = true`；独立浏览器 / Antigravity 用 `.desktop` 快捷方式带 `--proxy-server` 参数启动。

### 常见问题排障

| 现象 | 常见原因 | 解决方法 |
| :--- | :--- | :--- |
| Codex 在 Orca 中一直转圈 / 15s 超时 | `config.toml` 未开启 `respect_system_proxy = true`，或旧会话进程未重启 | 确认当前激活账号的 `config.toml` 已开启该项，并新开/重启 Codex 会话 |
| Codex 报 `401 Unauthorized` / `127.0.0.1:15721` | CC Switch 改写了 `~/.codex/config.toml` | 将 CC Switch 的 Codex 目录迁至独立目录，关闭其代理接管，核对默认 Codex 配置中的本地代理地址 |
| 原生 Gemini 桌面端报 `curl code 28` / `oauth_failed` | 未配置 `sys_preferences.json` 或 Clash 未加载 `Gemini` 分组 | 检查 `sys_preferences.json` 内容为 `{"EnableProxyResolver": true}`，刷新 Clash 并完全重启 `Gemini.exe` |
| Clash「连接」页里部分 GPT 域名落入 `AI` 组 | OpenAI 配套域名未覆盖 | 使用第 3 节完整版 `Script.js` 并刷新订阅 |
| Codex、Gemini 或 Antigravity 无法联网 | SSH 隧道停止，或分组使用了错误的本地端口 | 在面板确认本地 SOCKS5 端口已监听，并与脚本的 `LOCAL_SOCKS_PORT` 一致。 |
| Antigravity 没有命中指定分组 | Clash 未刷新脚本，或连接来自不同的进程名 | 刷新订阅并在「连接」核对进程名和 `Antigravity` 分组。 |
