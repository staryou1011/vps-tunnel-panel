# 免虚拟网卡（零 TUN）VPS 统一出口配置手册

本手册适用于使用自有 VPS 和 OpenSSH 的用户。Codex、ChatGPT 网页、原生 Gemini 桌面端与 Antigravity 可通过本机 SOCKS5 隧道使用同一 VPS 出口。Clash Verge Rev 使用系统代理和规则分流，保持 TUN 关闭。未命中新增规则的请求由现有订阅规则处理。

---

## 1. 整体路由分工

| 组件 | 代理生效关键 | 流量路径 | 是否需要 TUN |
| :--- | :--- | :--- | :---: |
| **Codex 桌面端 / CLI / Orca** | Windows 上在当前生效的 `config.toml` 中启用 `respect_system_proxy = true` | Clash `Codex` 组 → `10808` → VPS | 否 |
| **浏览器访问 OpenAI / ChatGPT** | 浏览器使用系统代理，Clash 按域名分流 | Clash `Codex` 组 → `10808` → VPS | 否 |
| **原生 Gemini 桌面端（Windows）** | `sys_preferences.json` 写入 `{"EnableProxyResolver": true}` | Clash `Gemini` 组 → `10808` → VPS | 否 |
| **Antigravity / 独立出口浏览器** | 启动参数 `--proxy-server=socks5://127.0.0.1:10808` | 直连 `10808` → VPS | 否 |
| **本机其他软件 / 普通网页** | 未命中新增规则 | 按原有订阅规则处理 | 否 |

---

## 2. 第一步：建立本地 SSH 三路隧道

### 方式 A：可视化托盘面板（推荐，Windows）

按[快速开始](../README.md#快速开始3-步)验证 OpenSSH 登录，再用面板建立隧道。

1. 打开「设置」，填写 SSH 主机或别名和端口，并核对远端 Magpie API 与 Web 端口。示例使用 `3425` 和 `3430`。按需填写预期出口 IP。
2. 启动隧道，检查监听状态。如果设置了预期出口 IP，在面板中核对实测出口。关闭面板窗口可将其收起至托盘。

### 方式 B：纯命令行（Windows / Ubuntu）

先确认 SSH 别名 `your-vps` 可用，或替换成自己的 SSH 目标。根据部署调整远端端口。与面板选择其中一种方式启动，避免在同一台机器上争用监听端口。

```text
ssh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -L 127.0.0.1:13425:127.0.0.1:3425 -L 127.0.0.1:13430:127.0.0.1:3430 -D 127.0.0.1:10808 your-vps
```

如果 SSH 端口未写入别名配置，可用 `-p` 指定。Ubuntu 可用 `systemd --user` 托管隧道并配置断线重启。

---

## 3. 第二步：配置 Clash Verge Rev 全局扩展脚本

1. 打开 Clash Verge Rev 的「订阅」，右键点击「全局扩展脚本」，选择「编辑文件」。
   - Windows 上通常位于 `%APPDATA%\io.github.clash-verge-rev.clash-verge-rev\profiles\Script.js`。
   - Ubuntu 上通常位于 `~/.local/share/io.github.clash-verge-rev.clash-verge-rev/profiles/Script.js`。
2. 若已有全局扩展脚本，请先备份并合并下列规则。将 `VPS_IP` 改为你的 VPS 公网 IPv4 地址（示例地址专用于文档）。`LOCAL_SOCKS_PORT` 应与面板或 `ssh -D` 的本地监听端口一致。

```javascript
// Clash Verge Rev 全局扩展脚本
// 将匹配的 Codex 与 Gemini 流量发送到本机 VPS SOCKS5 隧道

function main(config, profileName) {
  if (!config || typeof config !== "object") return config;

  var VPS_PROXY_NAME = "VPS直连";
  var CODEX_GROUP_NAME = "Codex";
  var GEMINI_GROUP_NAME = "Gemini";
  var VPS_IP = "203.0.113.10";   // ← 替换为你的 VPS 公网 IP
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

  // 2. 将 VPS直连列为两组的首选节点，允许手动切换
  if (!Array.isArray(config["proxy-groups"])) config["proxy-groups"] = [];
  config["proxy-groups"] = config["proxy-groups"].filter(function (g) {
    return g && g.name !== CODEX_GROUP_NAME && g.name !== GEMINI_GROUP_NAME;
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
    { name: GEMINI_GROUP_NAME, type: "select", proxies: groupProxies.slice() }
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
    "DOMAIN-SUFFIX,sora.com",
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
    "DOMAIN,openai.qualtrics.com"
  ];

  var geminiAppMatchers = [
    "PROCESS-NAME,Gemini.exe",
    "PROCESS-NAME,GeminiConnector.exe",
    "PROCESS-NAME,GeminiAppLauncher.exe"
  ];

  // 4. 回环与 VPS IP 置顶直连 + 拒绝 QUIC UDP/443 + 自动清理下层重复旧规则
  var prependRules = [
    "IP-CIDR,127.0.0.0/8,DIRECT,no-resolve",
    "IP-CIDR6,::1/128,DIRECT,no-resolve",
    "DOMAIN,localhost,DIRECT",
    "IP-CIDR," + VPS_IP + "/32,DIRECT,no-resolve",
    "AND,((DOMAIN-SUFFIX,openai.com),(NETWORK,UDP),(DST-PORT,443)),REJECT",
    "AND,((DOMAIN-SUFFIX,chatgpt.com),(NETWORK,UDP),(DST-PORT,443)),REJECT",
    "AND,((DOMAIN-SUFFIX,oaiusercontent.com),(NETWORK,UDP),(DST-PORT,443)),REJECT",
    "AND,((DOMAIN-SUFFIX,oaistatic.com),(NETWORK,UDP),(DST-PORT,443)),REJECT",
    "AND,((DOMAIN-SUFFIX,sora.com),(NETWORK,UDP),(DST-PORT,443)),REJECT",
    "AND,((PROCESS-NAME,Gemini.exe),(NETWORK,UDP),(DST-PORT,443)),REJECT",
    "AND,((PROCESS-NAME,GeminiConnector.exe),(NETWORK,UDP),(DST-PORT,443)),REJECT"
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

3. 保存脚本后刷新或重新选择当前订阅。将 Clash 切到「规则」模式，开启「系统代理」，并保持 TUN 关闭。确认 `Codex` 和 `Gemini` 两组均选中 `VPS直连`。如果进程规则没有命中，检查内核是否启用了进程识别，以及「连接」页显示的实际进程名。

规则按顺序匹配。SSH 动态转发承载 TCP，示例对部分目标拒绝 QUIC 的 UDP/443 流量。域名清单可以按连接记录补充。[Mihomo 路由规则](https://wiki.metacubex.one/en/config/rules/) · [OpenAI 连接问题排查](https://help.openai.com/en/articles/9247338-network-recommendations-for-chatgpt-errors-on-web-and-apps)

---

## 4. 第三步：配置原生 Gemini 桌面端（Windows）

部分 Windows 版本的原生 Gemini 桌面端在通过系统代理登录时，会因 OAuth 请求未使用代理而超时。如果出现这个问题，可尝试启用应用的代理解析器。

1. 打开 `%LOCALAPPDATA%\Google\Gemini\Config\sys_preferences.json`。如已有文件，先备份，再在现有 JSON 对象中添加 `EnableProxyResolver`。文件不存在时，可用 UTF-8 无 BOM 创建以下内容。

   ```json
   {"EnableProxyResolver": true}
   ```

2. 保持 Clash 的系统代理开启，完全退出 Gemini（包括后台进程），再打开原生应用并登录。
3. 在 Clash「连接」页确认相关请求命中 `Gemini` 组，节点为 `VPS直连`。如需查看登录结果，可在本机检查 `%LOCALAPPDATA%\Google\Gemini\logs\gemini.log`。若当前版本没有命中预期规则，可用第 6 节的独立浏览器打开 Gemini。
4. 要回滚，恢复原文件或移除这次新增的字段。若文件是为本步骤新建的，可删除后重启应用。

---

## 5. 第四步：配置 Codex CLI、桌面端及 Orca

1. 在支持该功能的 Windows 版 Codex 上，打开实际使用的 `~/.codex/config.toml` 或 `$CODEX_HOME/config.toml`，在现有 `[features]` 段内添加下列配置。仅当文件中没有该段时，才添加段标题。[Codex 系统代理文档](https://learn.chatgpt.com/docs/enterprise/managed-configuration)

   ```toml
   [features]
   respect_system_proxy = true
   ```

2. 如果 Orca 使用独立托管的 Codex 账号，请编辑该账号的配置。Windows 上可在 `%APPDATA%\orca\codex-accounts\<account-id>\home\config.toml` 下查找。完全退出并重启使用该配置的应用或会话后，发起新请求，在 Clash「连接」页确认它命中 `Codex` 组且使用 `VPS直连`。
3. 如已启用 CC Switch 的本地代理接管，在 CC Switch 中关闭对相关应用的接管，并将其 Codex 配置目录与官方 Codex 目录分开，例如使用 `~/.codex-ccswitch`。
4. 如需 Magpie，按 [README 的代理与隔离说明](../README.md#代理与隔离)配置独立的 `~/.codex-magpie/config.toml`。示例 API 为 `http://127.0.0.1:13425/v1`，`wire_api = "responses"`。按你的服务要求在隔离目录内配置认证，通过面板或 `scripts\codex-magpie.cmd` 为子进程指定该目录。

---

## 6. 第五步：Antigravity 与独立浏览器直连 SOCKS5

- **Antigravity 桌面端**。先完全退出已运行的实例，再按实际安装路径启动。
  ```powershell
  & "$env:LOCALAPPDATA\Programs\antigravity\Antigravity.exe" `
    --proxy-server="socks5://127.0.0.1:10808" `
    --host-resolver-rules="MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"
  ```
- **独立出口 Chrome / Edge**。使用单独的浏览器目录隔离登录。以下以 Chrome 为例，使用 Edge 时将可执行文件路径换成实际安装位置。
  ```powershell
  & "C:\Program Files\Google\Chrome\Application\chrome.exe" `
    --user-data-dir="$env:LOCALAPPDATA\vps-tunnel-panel\browser-profile" `
    --proxy-server="socks5://127.0.0.1:10808" `
    --host-resolver-rules="MAP * ~NOTFOUND , EXCLUDE 127.0.0.1" `
    --app="https://gemini.google.com/app"
  ```
- **终端 CLI（`gemini` / `agy`）单会话代理**。在同一 PowerShell 会话中设置代理变量并启动 CLI。
  ```powershell
  $env:HTTPS_PROXY = "socks5h://127.0.0.1:10808"
  $env:HTTP_PROXY  = "socks5h://127.0.0.1:10808"
  $env:ALL_PROXY   = "socks5h://127.0.0.1:10808"
  $env:NO_PROXY    = "localhost,127.0.0.1,::1"
  ```

---

## 7. Ubuntu 适配与常见排障

### Ubuntu 适配

1. 按第 2 节命令行方式启动隧道。可为 Ubuntu 单独生成 SSH 密钥，并按 VPS 的登录流程部署公钥。
2. 在 Clash 中打开第 3 节的全局脚本，按实际进程名调整规则。例如 Linux 上的 Codex CLI 可使用 `PROCESS-NAME,codex` 作为匹配条件。
3. 对 Codex CLI，可在当前终端设置 HTTP 代理变量指向 Clash 的本地混合端口。将示例端口换成设置页显示的值，再从同一终端启动 Codex。独立浏览器或 Antigravity 可在启动命令中按第 6 节添加 `--proxy-server`。

   ```bash
   export HTTPS_PROXY=http://127.0.0.1:7897
   export HTTP_PROXY="$HTTPS_PROXY"
   export NO_PROXY=localhost,127.0.0.1,::1
   codex
   ```

### 常见问题

| 现象 | 检查 |
| :--- | :--- |
| Orca 中的 Codex 请求超时 | 确认修改的是当前账号的 `config.toml`。重启会话后，检查 Clash 是否收到请求，以及 WebSocket 是否连通。 |
| Codex 返回 `401 Unauthorized` | 检查当前生效的配置目录、provider 和认证状态。如请求经由 CC Switch 的本地代理，核对其接管选项及实际使用的账号。 |
| 原生 Gemini 登录出现 `curl code 28` 或 `oauth_failed` | 检查 `sys_preferences.json` 是有效的 UTF-8 JSON，再确认 Clash 的系统代理和 `Gemini` 组已生效，完全退出并重新启动应用。 |
| 部分 OpenAI 域名落入其他代理组 | 确认 Clash 使用「规则」模式，并在「连接」页检查命中的规则。按需补充实际缺失的域名规则。 |
| 关闭隧道后应用断连 | 重新建立 SSH 隧道，并确认本机 SOCKS5 监听端口和 Clash 节点一致。手动切换到其他节点会改变出口。 |
