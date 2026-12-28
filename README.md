# VPS Tunnel Panel

VPS Tunnel Panel 是一个 Windows 托盘应用。它用已有的 OpenSSH 登录方式，把 VPS 上的 Magpie API、Web 管理页转发到本机，并提供一个按需使用的 SOCKS5 代理。**不会修改 Windows 全局代理，也不需要安装虚拟网卡。**

## 能做什么

- 在面板里启动、停止或重连 SSH 隧道；意外断线可自动重连。
- 通过五张应用卡片打开 Gemini、Antigravity、Codex、独立 Chrome／Edge 和 Magpie；可复制当前 API 地址及 CLI 脚本路径。
- 检查本地监听和端口占用；通过 SOCKS5 测量真实出口。未设置预期出口时，只显示实测地址，不判断是否匹配。
- 从托盘一键自检：SSH／端口、出口、Gemini／ChatGPT／OpenAI 可达性、Magpie HTTP 和三方目录隔离。隐藏到托盘后暂停定时 RTT 探测。

```text
Windows：VPS Tunnel Panel ── OpenSSH ───────────────────────→ VPS 节点
  应用 → 127.0.0.1:<本地 SOCKS5> ── 动态转发 ──────────────→ 目标站点
  CLI  → 127.0.0.1:<本地 API>   ── 本地转发 ──────────────→ 127.0.0.1:<远端 API>
  浏览器 → 127.0.0.1:<本地 Web> ── 本地转发 ──────────────→ 127.0.0.1:<远端 Web>
```

## 快速开始（3 步）

1. **准备环境。** 使用 Windows 10／11、Python 3.11 或更新版本、Microsoft Edge WebView2 Runtime 及 OpenSSH 客户端。下载并解压工程，在工程根目录的 PowerShell 中运行（命令以 Python 3.12 为例）：
   ```powershell
   py -3.12 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
2. **先确认 SSH 能登录。** 在终端用自己的目标进行交互式 SSH 登录，核对并接受主机指纹；然后确认该目标能通过 `BatchMode=yes` 非交互登录。面板不会弹出登录口令或指纹确认框，也不会关闭主机校验。
   ```powershell
   ssh -p 22 user@your-vps-ip
   ssh -o BatchMode=yes -p 22 user@your-vps-ip exit
   ```
3. **打开面板并配置。** 运行 `Start-Process .\.venv\Scripts\pythonw.exe -ArgumentList 'launch_panel.pyw'`（保持在工程根目录）。点右上角「设置」，填入你的 SSH 目标及端口，保存后「启动隧道」。关闭面板窗口会退到托盘；要关闭 SSH 进程和面板，用托盘菜单的「退出」。

### 一键创建桌面快捷方式

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\create-shortcut.ps1
```

先检查下载的脚本，再执行；此处的策略选项只用于这一次 PowerShell 进程。脚本根据当前工程位置和当前用户桌面路径创建 `VPS Tunnel Panel.lnk`，通过 `pythonw.exe` 启动，不闪命令窗口。可附加 `-Minimized` 以从托盘启动；若已存在，默认不覆盖，确认后用 `-Force`。移动工程目录后请重新创建快捷方式。

## 配置与多人端口

通常用面板设置即可。配置加载顺序：`%LOCALAPPDATA%\vps-tunnel-panel\config.json` → 工程根目录 `config.json` → 内置默认值。若两个文件都不存在，面板提示配置，不会尝试连接示例节点；首次保存写入用户目录，若此前仅使用工程根目录的配置则写回该文件。也可复制 `config.example.json` 为 `config.json` 后编辑。示例地址仅用于文档，务必替换 SSH 目标，预期 IP 可留空。不要把自己的 `config.json` 或认证文件发布出去。

| 字段 | 默认值／说明 |
| --- | --- |
| `server_label` / `region_label` | `VPS 节点` / `自定义地区`；仅用于显示 |
| `ssh_target` / `ssh_port` | 用户自填 SSH 别名、主机或 `user@host`；面板端口默认 `22`，显式覆盖 SSH 别名配置中的 `Port` |
| `expected_exit_ip` | 留空只展示实测出口；可填 IPv4 / IPv6 地址 |
| `remote_api_port` / `remote_web_port` | `3425` / `3430`；服务在 VPS 上实际监听的端口 |
| `local_api_port` / `local_web_port` / `local_socks_port` | `13425` / `13430` / `10808`；本机三个端口必须互不相同 |
| `browser_path` / `gemini_path` / `antigravity_path` / `codex_path` | 可填 Windows 可执行文件的绝对路径，留空则自动检测常见安装位置 |
| `codex_official_dir` / `codex_magpie_dir` | 可填独立目录的绝对路径（支持 `~` 或环境变量），分别默认 `~/.codex` 与 `~/.codex-magpie` |

不同用户若在 VPS 上运行不同实例，应按分配修改**远端** API／Web 端口，例如 `3426`／`3431`、`3427`／`3432`、`3428`／`3433`、`3429`／`3434`。不同电脑可以沿用相同的本地端口；同一台电脑上运行其他转发程序，则应为本面板分配不冲突的端口。面板每个用户会话仅运行一个实例。保存 SSH 或端口变化会停止仍在运行的旧隧道，需要按提示重新连接并重新打开使用旧端口的应用；启动后的 CLI 只接收本次启动时的设置。

## 代理与隔离

- **Gemini：** 推荐「出口 App 窗口」，用独立 Chrome／Edge Profile 与指定的 SOCKS5。原生桌面端只接收进程环境代理，不保证 Chromium 部分经 SOCKS5；一些版本会拒绝 Chromium 代理启动参数。
- **Antigravity：** 桌面端接收 SOCKS5 参数和进程环境；如已在运行，先完全退出，避免复用原进程。`scripts\agy-proxy.cmd` 和 `scripts\gemini-proxy.cmd` 启动相应 CLI 并注入进程级 SOCKS5H（远端解析 DNS）；是否采纳环境变量取决于 CLI 版本。两者查找 `PATH` 并尝试常见安装位置。
- **Codex 桌面端：** 使用 MSIX 执行别名时，Chromium UI 可经 SOCKS5，但 `app-server` 可能仍沿用系统代理；回退到 AppsFolder 时无法注入代理参数或自定义官方目录，仍由应用管理。支持注入的启动方式会清除上级进程的 `CODEX_HOME`，仅在配置了官方目录覆盖时设置它。面板不会向官方登录目录写入文件。
- **Codex Magpie CLI：** `scripts\codex-magpie.cmd` 只为子进程指定 Magpie `CODEX_HOME`，不接管官方登录。先在隔离目录按你所用的 Codex／Magpie 版本配置 `config.toml`，选定自定义 provider，让它的 `base_url` 指向面板复制的本地 `/v1` 地址，并设置 `wire_api = "responses"`。认证请按你的服务要求自行设置在隔离目录内，不通过面板输入；切换本地 API 端口时要同步更新隔离配置。面板只检查必要的认证结构或文件存在性，不显示凭据内容。
- **CC Switch：** 面板以只读方式检查启用状态和目录。若发现接管，请在 CC Switch 内临时关闭对 Codex／Gemini／Antigravity 的代理接管，并将其 Codex 目录与官方目录分开。
- **临时 PowerShell 代理：** `. .\scripts\vps-proxy-env.ps1` 应用于当前会话（及其后续子进程）；加 `-Verify` 可主动请求出口服务，加 `-Clear` 清除当前会话中的代理变量。它不修改系统或持久用户设置。

## 常见排障

[免 TUN 的 VPS 统一出口配置手册](docs/zero-tun-routing-guide.md)介绍如何开启 Clash 的系统代理与规则模式，为 Gemini、Codex 等应用使用面板的 SOCKS5 出口。

- **Windows 原生 Gemini** 登录超时时，可在 `%LOCALAPPDATA%\Google\Gemini\Config\sys_preferences.json` 中设置 `"EnableProxyResolver": true`，再完全退出并重新打开应用。
- **Codex** 在支持系统代理的版本上，可在当前生效的 `config.toml` 的 `[features]` 段中设置 `respect_system_proxy = true`，然后重启应用或会话。

| 现象 | 检查 |
| --- | --- |
| 面板提示未配置或配置无效 | 打开「设置」重新保存；如果编辑 JSON，数字端口请不要写成字符串。 |
| SSH 报 `Host key verification failed` 或 `Permission denied` | 在终端使用相同目标和端口，核对指纹、检查 SSH 登录和 `ssh-agent` 状态，确保 `BatchMode=yes` 可用。不要绕过主机校验。 |
| 本地端口被占用 | 将鼠标悬停在端口标签，查看监听进程。关闭确认不再需要的旧转发，或更换本地端口。 |
| 三路本地端口在线，Magpie 却不响应 | SSH 监听成功不代表远端服务在线。确认 VPS 上的 Magpie 绑定地址与远端端口正确，检查服务自身状态。 |
| 出口不符或 RTT 显示 `--` | 预期 IP 应填实际公网出口（可能不同于 SSH 地址）。RTT 是对 SSH 主机的 TCP 握手估算；Jump Host / ProxyCommand 路线不显示该估算。自检会通过代理访问公开 IP 与目标站点。 |
| 启动应用后仍使用旧代理 | 完全退出该应用（包括后台进程），重连隧道后从面板重新打开。对 Gemini 推荐独立 App 窗口。 |

运行自动化测试（无需真实 SSH 登录）：

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

许可证：MIT（见 `LICENSE`）。
