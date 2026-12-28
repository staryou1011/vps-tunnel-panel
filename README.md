# VPS Tunnel Panel

VPS Tunnel Panel 是一个 Windows 托盘应用。它用已有的 OpenSSH 登录方式，把 VPS 上的 Magpie API、Web 管理页转发到本机，并提供一个按需使用的 SOCKS5 代理。**不会修改 Windows 全局代理，也不需要安装虚拟网卡。**

## 能做什么

- 在面板里启动、停止或重连 SSH 隧道；意外断线可自动重连。
- 从 Magpie 卡片打开本地 Web 后台，一键复制当前的 `/v1` API 网关地址。
- 在独立的 Chrome／Edge Profile 中使用配置的 SOCKS5 出口，快速打开 Gemini 或 ChatGPT。
- 检查本地监听和端口占用；通过 SOCKS5 测量真实出口。未设置预期出口时，只显示实测地址，不判断是否匹配。
- 从面板或托盘运行全面自检，查看端口、出口、Gemini／ChatGPT／OpenAI 可达性、Magpie HTTP 和免 TUN 配置。隐藏到托盘后暂停定时 RTT 探测。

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
| `browser_path` | Chrome／Edge 可执行文件的绝对路径。留空则自动检测常见安装位置 |

不同用户若在 VPS 上运行不同实例，应按分配修改**远端** API／Web 端口，例如 `3426`／`3431`、`3427`／`3432`、`3428`／`3433`、`3429`／`3434`。不同电脑可以沿用相同的本地端口；同一台电脑上运行其他转发程序，则应为本面板分配不冲突的端口。面板每个用户会话仅运行一个实例。保存 SSH 或端口变化会停止仍在运行的旧隧道，需要按提示重新连接并重新打开使用旧端口的应用；启动后的 CLI 只接收本次启动时的设置。

## 免 TUN 与隔离

[免 TUN 的 VPS 统一出口配置手册](docs/zero-tun-routing-guide.md)介绍如何使用 Clash 系统代理和规则模式，为 Gemini、Codex 与 Antigravity 分组使用同一个 VPS 出口。

面板底部的「免 TUN 与隔离就绪核验」会检查以下本机配置。实际流量所命中的分组可在 Clash 的「连接」页核对。

- **Gemini** 检查 `%LOCALAPPDATA%\Google\Gemini\Config\sys_preferences.json` 中的 `EnableProxyResolver` 是否为 `true`。
- **Codex** 检查 `~/.codex/config.toml` 的 `[features]` 是否启用 `respect_system_proxy`，以及 `~/.codex/auth.json` 的 `auth_mode` 是否为 `chatgpt`。核验仅解析指定状态字段。
- **CC Switch** 仅查询 Codex、Gemini、Antigravity 的代理接管开关，并确认 CC Switch 指定的 Codex 路径与官方及 Magpie 目录物理隔离。
- **Magpie（可选）** 报告 `~/.codex-magpie` 的独立目录和配置文件状态。认证文件仅检查是否存在。

### 可选的命令行入口

- `scripts\gemini-proxy.cmd` 和 `scripts\agy-proxy.cmd` 为相应 CLI 子进程设置 SOCKS5H 环境变量。
- `scripts\codex-magpie.cmd` 用独立的 `~/.codex-magpie` 启动 Codex CLI。将其 provider 的 `base_url` 指向面板复制的 `/v1` 网关，设置 `wire_api = "responses"`，认证按服务要求在该目录内配置。
- `. .\scripts\vps-proxy-env.ps1` 为当前 PowerShell 会话设置代理变量。`-Verify` 可测量实际出口，`-Clear` 可清除会话内的代理变量。

## 常见排障

| 现象 | 检查 |
| --- | --- |
| 面板提示未配置或配置无效 | 打开「设置」重新保存；如果编辑 JSON，数字端口请不要写成字符串。 |
| SSH 报 `Host key verification failed` 或 `Permission denied` | 在终端使用相同目标和端口，核对指纹、检查 SSH 登录和 `ssh-agent` 状态，确保 `BatchMode=yes` 可用。不要绕过主机校验。 |
| 本地端口被占用 | 将鼠标悬停在端口标签，查看监听进程。关闭确认不再需要的旧转发，或更换本地端口。 |
| 三路本地端口在线，Magpie 却不响应 | SSH 监听成功不代表远端服务在线。确认 VPS 上的 Magpie 绑定地址与远端端口正确，检查服务自身状态。 |
| 出口不符或 RTT 显示 `--` | 预期 IP 应填实际公网出口（可能不同于 SSH 地址）。RTT 是对 SSH 主机的 TCP 握手估算；Jump Host / ProxyCommand 路线不显示该估算。自检会通过代理访问公开 IP 与目标站点。 |
| 修改本地 SOCKS5 端口后，独立浏览器仍使用旧端口 | 完全退出独立 Profile 的浏览器进程，重连隧道，再通过面板打开浏览器。Clash 的相关配置也应同步修改。 |

运行自动化测试（无需真实 SSH 登录）：

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

许可证：MIT（见 `LICENSE`）。
