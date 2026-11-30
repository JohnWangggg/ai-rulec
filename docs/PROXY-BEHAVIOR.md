# 各 AI CLI / IDE 的代理行为对照

本文整理 ai-rulec catalog 中各 agent 的代理（proxy）行为，数据与 `config/agents.yaml`
中每个 agent 的 `proxy_behavior` 字段保持一致。结论均标注来源；核实不到的项一律标
unknown，欢迎补充证据。

## 为什么终端 CLI 不走系统代理

macOS / Windows 的「系统代理」是为浏览器和遵循系统 API 的 GUI 应用准备的。终端里的
CLI 程序（Node、Python、Go 写的都一样）**不会自动读系统代理**，它们只认环境变量
`HTTPS_PROXY` / `HTTP_PROXY` 等。于是出现经典矛盾：浏览器走代理、CLI 直连，同一个
账号在两个来源 IP 之间跳，触发风控甚至封号。

**替代解法：TUN 模式**。Clash Verge、sing-box 等代理客户端的 TUN 模式在网络层
（虚拟网卡）接管整台机器的流量，终端流量也被接管，不需要设任何环境变量。如果你
开了 TUN 模式，下面的环境变量配置大多可以省略（除非工具与 TUN 有兼容问题）。

## 对照表

| 工具 | 读哪些环境变量 | socks5 | 配置文件内代理设置 | 何时读取 |
| --- | --- | --- | --- | --- |
| Claude Code | `HTTPS_PROXY` `HTTP_PROXY` `NO_PROXY`（大小写均读） | ❌ 不支持 | `~/.claude/settings.json` 的 `env` 块 | 启动时 |
| Codex CLI | `HTTPS_PROXY`（主）`ALL_PROXY`（回退）`NO_PROXY` | ⚠️ 不一致，建议用 http | `~/.codex/.env` | 启动时 |
| Gemini CLI | `HTTPS_PROXY` `HTTP_PROXY` `NO_PROXY` | ❌ 写了直接报错 | 无 | 启动时 |
| CodeBuddy Code | `HTTP_PROXY` `HTTPS_PROXY` `NO_PROXY`（大小写均读） | unknown | `~/.codebuddy/settings.json` 的 `env` 块 | 启动时 |
| Antigravity | `HTTPS_PROXY` `HTTP_PROXY` `NO_PROXY`（agent 进程） | unknown | `http.proxy`（IDE，VS Code 式） | 启动时 |
| Cursor | CLI: `HTTP_PROXY` `HTTPS_PROXY`（需 `NODE_USE_ENV_PROXY=1`） | unknown | `http.proxy`（编辑器） | 启动时 |
| Windsurf | `HTTP_PROXY` `HTTPS_PROXY` | unknown | `http.proxy` / `codeium.proxy` | 启动时 |
| Meta Muse | unknown | unknown | unknown | unknown |

## 各工具配置方法

### Claude Code

环境变量（推荐 `http://` 或 `https://` 代理 URL）：

```bash
export HTTPS_PROXY=http://127.0.0.1:7890
export HTTP_PROXY=http://127.0.0.1:7890
export NO_PROXY="localhost,127.0.0.1"
```

大小写都读，优先级 `https_proxy` > `HTTPS_PROXY` > `http_proxy` > `HTTP_PROXY`。
**不支持 socks5**——把变量设成 `socks5://` 会直接崩溃
（[anthropics/claude-code#3387](https://github.com/anthropics/claude-code/issues/3387)），
`ALL_PROXY` 被忽略。也可以写进 `~/.claude/settings.json`，对无论怎么启动的会话都生效：

```json
{
  "env": {
    "HTTPS_PROXY": "http://127.0.0.1:7890",
    "NO_PROXY": "localhost,127.0.0.1"
  }
}
```

注意：shell 导出的变量和 settings.json 都在**启动时读一次**，改完要重启 claude。
（来源：[官方文档](https://code.claude.com/docs/en/network-config)、
[env-vars](https://code.claude.com/docs/en/env-vars)）

### Codex CLI

Codex 在启动时读环境变量，也会读 `~/.codex/.env`（即使 shell 里没设）：

```bash
# ~/.codex/.env
https_proxy=http://127.0.0.1:7890
http_proxy=http://127.0.0.1:7890
no_proxy=localhost,127.0.0.1,::1
```

要点：

- `HTTPS_PROXY` 是关键变量；未设时回退 `ALL_PROXY`。大小写都读，**大写优先**（和 curl 相反）。
- socks5 行为不一致：HTTP 客户端不带 socks 支持，WebSocket 客户端却接受 `socks5://`，
  社区报告的问题在换成 `http://` 代理后消失——**建议统一用 http://**。
- `.env` 里遗留指向已关闭代理的变量是 `Connection refused (os error 61)` 的常见根因
  （[openai/codex#38885](https://github.com/openai/codex/issues/38885)）。不用代理时记得清掉。
- `respect_system_proxy` 开关仍在开发中、默认关闭，**不要指望系统代理**。
- 桌面 app（ChatGPT.app 内嵌 codex binary）与终端 CLI 的环境继承存在差异报告；
  桌面端出问题时可尝试写 `~/.codex/.env` 并重启 app
  （[openai/codex#18462](https://github.com/openai/codex/issues/18462) 中有成功案例）。

### Gemini CLI

只认环境变量，`settings.json` **没有**代理配置项：

```bash
export HTTPS_PROXY=http://127.0.0.1:7890   # 必须 http:// 或 https://
gemini
```

按 `HTTPS_PROXY` > `https_proxy` > `HTTP_PROXY` > `http_proxy` 顺序取第一个有值的。
底层是 Node undici，**写 `socks5://` 会在启动时报
`Invalid URL protocol: the URL must start with http: or https:`**
（[google-gemini/gemini-cli#6822](https://github.com/google-gemini/gemini-cli/issues/6822)）。
只有 socks5 代理的话，用 Privoxy / http-proxy-to-socks 之类桥接成本地 HTTP 代理再指给它。

### CodeBuddy Code（腾讯）

官方明确支持 `HTTP_PROXY` / `HTTPS_PROXY` / `NO_PROXY`，大小写都读；也可以写进
`~/.codebuddy/settings.json` 的 `env` 块，让每个会话自动带上：

```json
{
  "env": {
    "HTTPS_PROXY": "http://127.0.0.1:7890",
    "NO_PROXY": "localhost,127.0.0.1,::1"
  }
}
```

排障时先确认自己用的是哪个端点：海外版是 `codebuddy.ai`，中国版是
`copilot.tencent.com` 且通常要设 `CODEBUDDY_INTERNET_ENVIRONMENT=internal`，
iOA / 专享版 / 私有化部署另有环境值或企业 endpoint。端点选错时，代理本身正常也会
认证失败。socks5 支持未核实，仍建议用 `http://` 代理 URL。
（来源：[env-vars](https://www.codebuddy.cn/docs/cli/env-vars)、
[settings](https://www.codebuddy.cn/docs/cli/settings)、
[IAM](https://www.codebuddy.cn/docs/cli/iam)）

### Antigravity（Google）

IDE 是 VS Code fork，流量分两层，**两处都要配**：

1. 编辑器界面层：VS Code 式设置里的 `Http: Proxy`（`settings.json` 的 `http.proxy`）。
2. agent 语言服务进程：读环境变量 `HTTPS_PROXY` / `HTTP_PROXY` / `NO_PROXY`。

登录走系统浏览器，浏览器和 IDE 代理不一致时登录会先失败。CLI 的 `sandboxProxy`
设置只管沙箱内终端命令的流量，不管模型 API 流量
（[官方 settings 文档](https://antigravity.google/docs/settings.md)）。socks5 支持未核实。

### Cursor

编辑器（VS Code fork）：`settings.json` 里

```json
{
  "http.proxy": "http://127.0.0.1:7890",
  "http.proxySupport": "override"
}
```

关键坑：AI 功能（Chat/Agent/Tab）走独立的 HTTP/2 传输，可能绕过 `http.proxy`。
如果设了代理还是连不上，开 **Cursor Settings → Network → HTTP Compatibility Mode →
HTTP/1.1**（即 `cursor.general.disableHttp2`），然后完全退出重启（Reload Window 不够）。
（来源：[官方 network 文档](https://cursor.com/docs/enterprise/network-configuration)、
[forum#177352](https://forum.cursor.com/t/unified-proxy-support-across-all-cursor-components/177352)）

Cursor CLI（`cursor-agent`）：读 `HTTP_PROXY` / `HTTPS_PROXY`，但**必须额外**：

```bash
export NODE_USE_ENV_PROXY=1
```

否则 Node fetch 不看代理变量
（[官方 CLI 配置文档](https://cursor.com/docs/cli/reference/configuration)）。

### Windsurf

同为 VS Code fork。两种配法：

1. `Http: Proxy` 手动填 `http://host:port`（`settings.json` 的 `http.proxy`，另有
   `codeium.proxy` 键）；
2. 打开 **Detect proxy** 开关跟随系统代理（含 PAC）。

改完重启编辑器。Node 侧进程对环境变量的遵循程度未完全核实，socks5 未知。
Windsurf 的 JetBrains 插件没有自己的代理设置，只能跟随 IDE 的 HTTP Proxy 配置。

### Meta Muse

未找到可核实的公开文档或源码，代理行为全部 unknown。

## 通用建议

1. 代理 URL 一律用 `http://`（哪怕代理本身是本地 socks5 入口，也用桥接后的 http 端口）；
   不要写 `socks5://`，多数 CLI 不支持。
2. `NO_PROXY` 里加上 `localhost,127.0.0.1,::1`，避免本地服务被绕进代理。
3. 变量在**启动时**读一次：改了变量要重启 CLI/IDE，已运行的会话不会自动生效。
4. 嫌逐个配置麻烦，直接开 TUN 模式，一劳永逸。
5. 浏览器和 CLI 走不同出口 IP 是封号风控的高发诱因，排障时先确认两边一致。
