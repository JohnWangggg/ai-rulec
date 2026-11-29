# ai-rulec

给本地代理客户端自动整理、写入并看护 AI 分流规则的命令行工具。

用 FlClash / Clash、sing-box / Hiddify 或 Surge 访问 Claude、ChatGPT、Gemini、Cursor 时，常见两个麻烦：一是 AI 域名分散在多个开源规则库里，手抄容易漏掉或误伤普通站点；二是每次更新订阅，客户端会直接覆盖配置文件，手动加好的 `AI-*` 策略组和分流规则随之消失。

`ai-rulec` 负责把这两件事自动化：

1. **聚合清洗多个开源规则库**：拉取 v2fly、Loyalsoldier、blackmatrix7 等 7 个开源规则源，剔除共享域名、过宽 ASN 和未知归属的条目，按 OpenAI、Anthropic、Google AI、Cursor 等服务分别整理，并可先探测域名连通性。
2. **生成规则并安全写进客户端**：一份数据同时输出 mihomo / FlClash、sing-box / Hiddify、Surge 和 Tower 规则方案；写入前先用对应内核（`mihomo -t`、`sing-box check`、`surge-cli --check`）校验，自动备份原配置，mihomo 系客户端可用 `rollback` 一键恢复。
3. **订阅更新后自动补回**：后台监控配置文件，一旦更新订阅把 `AI-*` 策略组或规则冲掉，自动重新写入；FlClash 侧还会一并修复 provider 缓存。
4. **顺手检查 AI 工具通不通**：内置 Claude Code、Codex、Gemini CLI 等 7 个常用 AI 工具的连通性检查，也带一个本机网页控制台（`ai-rulec ui`）方便看状态和手动操作。

> **它不是什么**：不是规则仓库（仓库本身不含第三方规则文件），不提供代理节点或订阅，也不托管 API Key 或账号。你照常在代理软件里选节点，它只负责把 AI 分流规则管好。

当前为 **alpha** 版本：主力完整支持 **macOS + FlClash / mihomo**（写入、修缓存、后台防覆盖、本地控制台均已实机验证）；**sing-box / Hiddify**、**Surge** 与 **Tower** 支持同源规则导出和配置补丁；Linux 安装链路已在 systemd 容器内完整验证（含 unit 真实 enable/active），Windows 安装器已在真实 PowerShell 7.4 中验证语法与 dry-run 全流程，但两者都还没在真实桌面系统上跑过。许可证为 **GPL-3.0-or-later**，第三方来源与分发注意事项见 [docs/THIRD_PARTY.md](docs/THIRD_PARTY.md)。

## 系统支持

macOS 是参考实现，链路已在真机跑完整。Linux 的安装器、build/apply、systemd user 后台服务已在 systemd 容器内按真实用户路径验证（见 [docs/PLATFORMS.md](docs/PLATFORMS.md)「Linux 容器验证」）；Windows 安装器已在真实 PowerShell 中验证解析与 `-DryRun` 计划，但 Windows 专属路径（计划任务、NTFS 行为）仍需真机。首次安装先 `--dry-run` / `-DryRun` 看计划，再小步真实写入。

| 平台 | 状态 | 后台服务 | 安装入口 |
|---|---|---|---|
| macOS | ✓ 已实机验证 | LaunchAgent（launchd） | [install.command](install.command) |
| Linux | 未在真机验证 | systemd user unit | [scripts/install.sh](scripts/install.sh) |
| Windows | 未在真机验证 | Task Scheduler | [scripts/install.ps1](scripts/install.ps1) |

## 安装

| 平台 | 命令 | 说明 |
|---|---|---|
| macOS | 双击 [install.command](install.command)，或 `./install.command` | 检查 Python → 建 venv → 装 mihomo（有 brew 时）→ 拉来源 → 编译 → 应用 → 装 LaunchAgent → 开控制台（`1/8`–`8/8`） |
| Linux | `./scripts/install.sh`（POSIX sh，`bash scripts/install.sh` 同效） | 同样的顺序，mihomo 只检查不安装（用发行版包或 GitHub release），服务注册为 systemd user unit |
| Windows | `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\install.ps1` | 同样的顺序，mihomo 只检查不安装（`mihomo.exe` 需自行放入 PATH），服务注册为当前用户的计划任务 |

安装器失败时会停在 Terminal / 窗口里显示具体报错，不静默跳过。三个安装器都支持跳过具体步骤：

| 参数 | 作用 | 可用平台 |
|---|---|---|
| `--no-agent` / `-NoAgent` | 不装后台看护 | 三个都支持 |
| `--no-ui` / `-NoUi` | 结束时不开控制台 | 三个都支持 |
| `--skip-probe` / `-SkipProbe` | 跳过端点探测，构建更快 | 三个都支持 |
| `--no-mihomo` / `-NoMihomo` | 跳过 mihomo 校验器（构建照常，运行时不跑 `mihomo -t`） | 三个都支持 |
| `--python PATH` / `-Python <path>` | 指定解释器 | 仅 Linux / Windows；macOS 用环境变量 `PYTHON=/path/to/python3 ./install.command` |
| `--project DIR` / `-Project <dir>` | 指定仓库根目录 | 仅 Linux / Windows |
| `--dry-run` / `-DryRun` | 只打印将执行的命令，什么都不写 | 仅 Linux / Windows；macOS 的 `install.command` 没有该开关，改用 `ai-rulec <子命令> --dry-run` 逐步确认 |

```bash
./install.command                 # macOS 完整安装
./install.command --no-agent      # macOS 不装后台看护
```

三个平台的产物位置与命令行为一致，差异只在目录约定和后台服务管理器；目录表见 [docs/PLATFORMS.md](docs/PLATFORMS.md)。

## 本地控制台

```bash
ai-rulec ui          # 打开 http://127.0.0.1:8787/?token=...
ai-rulec ui --port 9000 --no-open
```

页面显示 AI 组出口、provider 缓存、代理端口、后台看护和 agent 连通性；四个按钮对应 `apply` / `doctor --fix` / `rollback` / `build`。服务只绑 loopback，每次启动生成一次性 token，跨站请求会被拒绝。

## 快速开始

两种用法：仓库内直接跑（`python3 -m ai_rulec ...`），或用 pip 装（`ai-rulec ...`）。配置默认随包分发（`ai_rulec/data/*.yaml`），装完即可用；仓库根目录的 `config/services.yaml`、`config/agents.yaml`、`config/packs.yaml`、`sources.yaml` 存在时会优先于内置默认值。

下面的命令是 POSIX shell 写法（macOS / Linux）。Windows 上把 `python3` 换成 `python`、`export VAR=...` 换成 `$env:VAR = "..."`；`scripts/fetch_sources.sh` 需要 bash，Windows 上改由 `scripts/install.ps1` 用 `git clone` 拉同样一批来源（需要 Git for Windows），已有 `.sources\` 时不会重复拉取。详见 [docs/WINDOWS.md](docs/WINDOWS.md)。

```bash
# 0. 可选：装成命令。wheel 内置默认配置，不需要仓库
python3 -m pip install ai-rulec
ai-rulec health --list          # 不依赖仓库路径

# 1. 依赖
python3 -m pip install pyyaml

# 2. 拉取来源（git clone + release 文件，约 20MB）
./scripts/fetch_sources.sh
# 装成包、不在仓库目录时用 SOURCE_ROOT 指向来源目录
export SOURCE_ROOT="$PWD/.sources"

# 3. 构建。IP-ASN 需要 ASN.mmdb；没有就 drop，避免 mihomo 启动时下载失败
#    探针默认走本机代理（proxy auto），否则 CN 直连会把可用的 AI 域名判成 tls_fail
ai-rulec build --asn-mode drop --probe --probe-proxy auto

# 一次出齐 mihomo / sing-box / Surge / Tower / FlClash 五套产物
ai-rulec build --asn-mode drop --probe --probe-proxy auto --formats all

# 4. 检查当前 FlClash profile 和 provider cache
ai-rulec discover
ai-rulec status --latest --health
ai-rulec doctor --latest

# 5. 先 dry-run，再真实合并。省略 --target 时自动推断出口组
#    （url-test/fallback 优先，其次「手动选择」这类 selector）
#    从任意目录都能跑：省略 --meta 时用最近一次 build 的输出
ai-rulec apply --latest --dry-run
ai-rulec apply --latest

# 可选：单个服务指定出口
ai-rulec apply --latest --map openai=手动选择

# 6. 单次 reconcile（CI/调试）或常驻
ai-rulec watch --latest --once
ai-rulec watch --latest --interval 5 --health
```

FlClash 从订阅重写 profile 后，`AI-*` 组会消失；`watch` 会在下一轮检测到并自动重放。这是本项目存在的主要理由。

## 后台服务

三个平台用同一个子命令，服务管理器按系统自动选择：macOS 用 LaunchAgent，Linux 用 systemd user unit，Windows 用当前用户的计划任务。

```bash
ai-rulec service install --interval 5   # 注册并启动常驻 watch
ai-rulec service status                 # 是否在跑 + 最近日志
ai-rulec service describe               # 只看会生成什么服务定义
ai-rulec service uninstall              # 停止并移除
```

日志：

- macOS：`~/Library/Logs/ai-rulec-watch.log`、`~/Library/Logs/ai-rulec-watch.err.log`
- Linux：`~/.local/state/ai-rulec/log/`
- Windows：**无持久日志文件**（Task Scheduler 会丢弃 stdout/stderr，`--json` 输出不落盘）；用 `ai-rulec service status` 看实时状态

后台服务只负责规则/cache 的生命周期和健康巡检，不会替你点 FlClash 的启动按钮；代理未启动时 `status` 会报 `proxy port ... is not listening`。三个平台的安装器都只调用 `ai-rulec service install`，不再各自写 plist / unit / 计划任务。

## 命令

| 命令 | 作用 | 关键安全开关 |
|---|---|---|
| `build` | 生成 catalog、coverage、每服务 provider、mihomo 配置 | `--pack ai\|dev\|all`、`--asn-mode keep\|drop`、`--raw`、`--probe-proxy` |
| `probe` | 探测 catalog 域名的 DNS/TLS/HTTP 可达性，写 `out/probes.json` | `--timeout`、`--workers`、`--limit`、`--proxy auto\|direct\|URL` |
| `discover` | 找 FlClash profile/config，标记是否已管理 | `--root`、`--json` |
| `status` | 一次性看 profile/缓存/端口/watch/agent 健康 | `--health`、`--json` |
| `doctor` | 检查并可选修复 hashed provider cache | `--fix`、`--dry-run` |
| `apply` | 合并进真实 profile，备份、拷贝 provider、mihomo 验证、原子写 | `--dry-run`、`--rules-last`、`--reset-proxies`、`--no-repair-cache` |
| `watch` | 轮询 config/profile，重放丢失的 AI 组、修 cache、周期健康检查 | `--once`、`--no-reapply`、`--no-fix-cache`、`--health` |
| `verify` | 校验产物与 provider 自洽；AI/DEV 组被改成 url-test 等自动切换类型时告警 | `--out` |
| `rollback` | 恢复 apply 前的 profile/AI-Rules | `--list`、`--dry-run` |
| `merge` | 只合并 base + meta，不碰 FlClash 数据目录 | `--target`、`--map` |
| `surge` | 把 AI 组/规则补丁进现有 Surge profile，`surge-cli --check` 通过后才原子写 | `--dry-run`、`--rules-last`、`--no-backup` |
| `singbox` | 把 AI selector/rule-set 补丁进现有 sing-box/Hiddify config | `--dry-run`、`--map`、`--absolute-paths`、`--no-backup` |
| `singbox-watch` | 订阅刷新后自动重打 Hiddify/sing-box 补丁 | `--once`、`--dry-run`、`--force`、`--interval` |
| `health` | 检查 agent 端点与本地 CLI；`--consistency` 做出口/IPv6/DNS/时区一致性审计 | `--proxy auto\|direct\|URL`、`--compare`、`--agent`、`--consistency` |
| `devprobe` | 按 pack 声明探测服务端点（GitHub/npm/PyPI/Docker/HF） | `--pack dev`、`--service`、`--proxy` |
| `learn` | 查看 watch 从 mihomo `/connections` 学到的疑似漏网 AI 域名候选 | `--json`、`--out` |
| `service` | 注册/查询/移除后台 watch（launchd / systemd user / 计划任务） | `--dry-run`、`--json`、`--interval` |
| `ui` | 本地 Web 控制台，loopback + 一次性 token | `--port`、`--no-open` |

`build --formats` 取值：

| 值 | 产物 | 消费方 |
|---|---|---|
| `mihomo`（默认） | `out/AI-Rules/*.yaml`、`out/mihomo-meta.yaml`、`out/mihomo-config.yaml` | mihomo / FlClash / Clash Verge |
| `sing-box` | `out/singbox/AI-Rules/*.json`（rule-set v3）、`out/singbox/config.json` | sing-box / Hiddify / SFA |
| `surge` | `out/surge/AI-Rules/*.list`、`out/surge/fragment.conf`、`out/surge/profile.conf` | Surge（`.list` 可直接被 `RULE-SET,路径,策略` 引用） |
| `tower` | `out/tower/ai-rules.yaml` | Tower（规则方案导入；单文件、inline provider） |
| `flclash` | `out/flclash/ai-rulec.js` | FlClash 覆写脚本（只改组与规则，节点/provider 透传） |
| `all` | 以上全部 | — |

sing-box 没有 ASN 匹配器，`ip_asn` 会被丢弃（`asn_mode` 对 sing-box 无效）；Surge 的 `.list` 保留 `IP-ASN`。

### Service Packs

`build` 的输入是 pack，不是单一服务表。默认 `--pack ai` 与 0.18.x 完全一致；`--pack dev` 编开发者出口；`--pack ai,dev` 一次编两组：

```bash
ai-rulec build --pack ai,dev --asn-mode drop --probe --probe-proxy auto --formats all
```

- 组名 `<PREFIX>-<service>`，父组名等于 `<PREFIX>`：`AI-openai` → `AI`，`DEV-github` → `DEV`。
- 服务 id 跨 pack 必须唯一（provider 名就是服务 id）。
- pack 文件在 `config/packs/<id>.yaml`，注册表在 `config/packs.yaml`；细节见 [docs/SERVICE-PACKS.md](docs/SERVICE-PACKS.md)。
- `devprobe` 只跑 pack 里声明的探针，例如 `ai-rulec devprobe --pack dev --proxy auto`。

`apply` 默认：

- 规则默认插在**最顶端**，排在用户自己的规则（含 `MATCH` 和原有 `Ai+` 等分组）之前，所以 AI 域名优先命中；加 `--rules-last` 则改为插在 `MATCH` 之前、用户规则之后；
- 限定 `AI-*` 目标组时，`--latest` 优先选 **FlClash 当前选中的 profile**（读偏好设置里的 `currentProfileId`）；读不到激活信息时退回「带 AI 组的已管理 profile」，最后才是文件列表里的第一个——不是按修改时间挑最新的文件；
- 已有 `AI-*` 组幂等替换，未显式 mapping 时保留上次出口；
- 备份 profile 和 `AI-Rules`；
- 只在 mihomo 验证通过后原子替换；
- 拒绝把 target/mapping 指到 `AI`/`AI-*`，避免自引用。

## 其它客户端

| 客户端 | 子命令 | 写入方式 | 平台 |
|---|---|---|---|
| mihomo / FlClash | `apply`、`watch`、`doctor` | 直接改 profile + hashed provider cache，`mihomo -t` 通过后原子写 | macOS 实机已验证；Linux / Windows 未在真机验证 |
| sing-box / Hiddify | `singbox`、`singbox-watch` | 补丁 `route.rules` 与 `AI-*` selector，`sing-box check` 通过后原子写 | macOS 副本端到端验证；Hiddify 实机写入**未启用**（先用 `--dry-run`）；Linux / Windows 未在真机验证 |
| Surge | `surge` | 定点 patch `[Proxy Group]`/`[Rule]`，`.list` 复制到 profile 同目录，`surge-cli --check` 通过后原子写 | macOS 已支持（需本机 `surge-cli`）；Linux / Windows 无该工具，不适用 |
| Tower | `build --formats tower` | 生成单文件规则方案，在 Tower 里「规则 → + → 文件」导入；Tower 沙盒不能读散装 provider 文件 | iOS / iPadOS / macOS |

### Tower

[Tower](https://github.com/pengchujin/tower) 是管理订阅、节点和规则方案的原生 App，自己不建连接。它读 Clash 规则方案的解析器只接受 `type: inline` 的 `rule-providers`：`type: file` + `path` 会直接抛 `unsupportedSyntax`。所以 Tower 产物是**单文件自包含**的，规则内联在 `payload` 里：

```bash
python3 -m ai_rulec build --formats tower --asn-mode drop
# out/tower/ai-rules.yaml
```

导入方式二选一：

- **文件**：Tower → 规则 → `+` → 文件 → 选 `out/tower/ai-rules.yaml`；
- **链接**：Tower → 规则 → `+` → 链接 → 粘贴下面的地址（Tower 只收 HTTPS，网页地址会自动转 raw，上限 8 MB）：

```text
https://github.com/JohnWangggg/ai-rulec/releases/download/tower-latest/ai-rules.yaml
```

这个地址由 [`.github/workflows/publish-tower.yml`](.github/workflows/publish-tower.yml) 每天自动刷新，并且**只使用标记为 `redistributable: true` 的来源**（当前只有 MIT 的 v2fly）。GPL-2.0-only、无许可证、许可证未确认的来源不会进入公开产物；原因见 [docs/LICENSE-ASSESSMENT.md](docs/LICENSE-ASSESSMENT.md)。自己构建完整版仍然是 `python3 -m ai_rulec build --formats tower --asn-mode drop`（不加 `--redistributable-only`）。

行为：

- 每个服务一个 `AI-<service>` select 组，带 `include-all-proxies: true`，导入后自动绑定你在 Tower 里勾选的节点；
- 父组 `AI` 汇总所有服务组，`rules` 是 `RULE-SET,<service>,AI-<service>` 加 `MATCH,AI`；
- `--map openai=某策略` 把该服务的初始成员换成 Tower 里已有的策略名（Tower 导入时校验策略必须存在）；
- `verify` 会检查每个 provider 都是 inline、没有 `url`/`path`/`header`/`exclude-filter`、payload 行前缀合法，并在有 mihomo 时额外跑一遍 `mihomo -t`（同一份文件 mihomo 也认）。

Tower 的沙盒只能读它自己容器里的文件，所以**不要**指望 `apply`/`watch` 这类写客户端配置的命令对它生效；它的接口就是这份 YAML。

### Surge

Surge 没有 provider 文件热插拔：`[Proxy Group]` 和 `[Rule]` 必须写在 profile 里，`.sgmodule` 也不能定义组。因此 `surge` 子命令直接改 profile：

```bash
python3 -m ai_rulec build --formats surge --asn-mode keep
python3 -m ai_rulec surge --dry-run          # 自动找 ~/Library/Application Support/Surge/Profiles
python3 -m ai_rulec surge                    # 备份 + surge-cli --check + 原子写
python3 -m ai_rulec surge --rules-last       # AI 规则放到 FINAL 前，用户规则优先
python3 -m ai_rulec surge --map openai=AIGC  # 单服务指定已有策略
```

行为：

- 目标策略默认从 profile 的 `select` 组推断（`Proxy` / `AIGC` / 第一个含 `DIRECT` 的组）；
- 只替换 `AI`/`AI-<service>` 开头的组和指向它们的 `RULE-SET`，其余原样保留；
- `.list` 复制到 profile 同目录的 `AI-Rules/`，`RULE-SET,AI-Rules/<service>.list,AI-<service>` 用相对路径，Surge 相对 profile 解析；
- 先写 `.ai-rulec-preview-*.conf` 跑 `surge-cli --check`，不通过就丢弃，绝不写坏 profile；
- 打补丁前先校验原始 profile：像 `云梯.conf` 那种靠远端 `#!include` 拉节点的配置，在 Surge 外必然报 `关联配置未就绪`，命令会拒绝盲写并提示先解决订阅；
- 备份为 `<profile>.bak.<YYYYmmdd-HHMMSS>`。

### sing-box

```bash
python3 -m ai_rulec build --formats sing-box --asn-mode drop
sing-box check -D out/singbox -c out/singbox/config.json
```

`out/singbox/config.json` 是可直接跑的骨架（mixed 入站 + `direct` 出站 + `AI-*` selector + rule-set 路由），需要真实节点时替换 `outbounds`。rule-set 是 `version 3` 源格式，`sing-box rule-set compile` 可再压成 `.srs`。

Hiddify 的配置是 sing-box fork，订阅刷新会重写 `current-config.json`。`singbox` 子命令直接给现有配置打补丁：

```bash
python3 -m ai_rulec singbox --dry-run   # 按平台候选目录自动找 Hiddify/sing-box 配置（见 docs/PLATFORMS.md）
python3 -m ai_rulec singbox             # 备份 + sing-box check + 原子写
python3 -m ai_rulec singbox --target select --map openai=select
```

行为：

- 插入 `AI-<service>` selector 和父组 `AI`，并把 `AI-Rules/<service>.json` 复制到 config 同目录；
- 路由规则插到 `route.rules` 顶部，`route.final` 缺省时补成目标出站；
- Hiddify fork 的 `balancer`、`tolerance`、`tls_fragment` 等上游 sing-box 不认识的字段，只在临时校验副本里替换/删除，原文件保留；
- 校验通过才备份并原子替换；`--dry-run` 不写任何文件。

Hiddify 更新订阅会重写 `current-config.json`，可以挂一个 watcher 自动重打：

```bash
python3 -m ai_rulec singbox-watch --once --dry-run   # 先看会不会重打
python3 -m ai_rulec singbox-watch --interval 5       # 常驻，检测到 AI 组/rule-set 丢失才重打
```

watcher 用 `<config dir>/.ai-rulec-singbox-watch.json` 记录状态、用系统临时目录的 lock 文件防并发；配置没变或 AI 组完整时是 no-op。写入后 Hiddify 仍需重载/重启才会使用新配置。

## Agent 健康检查

FlClash 自带的服务检测是 Go 里硬编码的 Google/GitHub/ChatGPT 等 13 项，新增服务要改 Go + Flutter 并重新打包。`health` 是外置的配置驱动版本，不改 FlClash 二进制：

```bash
python3 -m ai_rulec health --list
python3 -m ai_rulec health --proxy auto
python3 -m ai_rulec health --compare   # 同时跑代理/直连，区分 proxy 断与上游断
```

`ai_rulec/data/agents.yaml` 里每个 agent 由 `checks` 组成（仓库里的 `config/agents.yaml` 是同名覆盖）：

- `http`：URL + `expect` 状态码；`required: false` 失败只降级，不判 down。
- `binary`：本地命令 + `--version`；未安装且 optional 时跳过。
- `--compare` 会复用同一组检查跑直连，输出 `proxy_route`、`proxy_down`、`upstream` 等诊断。

- 传输类错误（timeout / TLS / network）自动重试，最多 3 次；HTTP 状态码不重试。`retries: 0` 可关闭。

状态：`ok` / `degraded`（可选检查失败）/ `down`（必选检查失败）/ `skipped`（客户端未运行或可选二进制未安装）。它证明端点可达和本地 CLI 存在，不等价于完整 agent 功能测试。

### 一致性审计（`--consistency`）

连通性回答「通不通」，一致性回答「服务端看到的你是不是自相矛盾」——2026 年封号潮的社区共识是矛盾信号（同会话多个来源 IP、IPv6/DNS 泄漏、时区错位）比「IP 不纯净」更危险。`health --consistency` 做四项审计：

```bash
python3 -m ai_rulec health --consistency            # 全部四项
python3 -m ai_rulec health --consistency exit,dns   # 子集
```

- **exit**：对每个服务的多个 `known_domains` 抓 Cloudflare `/cdn-cgi/trace`，比较 `ip=`——同一服务出现多个出口 IP，说明有域名漏出分流走了直连，会点名偏离的域名；单 IP 但与基准出口不符也会报告。非 Cloudflare 域名跳过，不误判。
- **ipv6**：`api.ipify.org` vs `api6.ipify.org` 双探；v6 存在且与 v4 出口不同国家 = 泄漏。v6 不可达不算泄漏（明确报告「无 v6」）。
- **dns**：`edns.ip-api.com` 取 DNS 解析器位置，与出口国家不一致 = 泄漏（warning 级，DoH/代理内 DNS 可能假阳性）。
- **timezone**：系统时区偏移 vs 出口 IP 时区，不匹配 = warning（这不是代理能解决的问题，永不为 fail）。

退出码：任一 fail 为 1，warning/unknown 不算 fail；`--json` 结构化输出。原理与域名取舍见 [docs/SIGNAL-CONSISTENCY.md](docs/SIGNAL-CONSISTENCY.md)。

`status` 可直接带健康检查，一条命令看全链路：

```bash
python3 -m ai_rulec status --latest --health
# agents:  7 ok, 0 degraded, 0 down  via http://127.0.0.1:7890
```

代理地址默认从 profile/`config.yaml` 的 `mixed-port` 推断；推断不到时才用 `7890`。

代理端口已经解析到、但没有在监听（通常是客户端已退出）时，`health` 与 `status --health` 不再回落直连逐个探测，而是直接跳过本轮：

```bash
python3 -m ai_rulec health --proxy auto
# health:  skipped (http://127.0.0.1:7890 is not listening)
# summary: no checks run; the proxy route is unavailable
echo $?   # 2
```

JSON 形态是 `{"ok": null, "skipped": "<原因>", "agents": [], "summary": {...全 0}}`。显式传 `--proxy direct` 仍会照常检查——直连是用户选的路由，不是回退。`--compare` 需要代理端口处于监听状态，代理关闭时会返回 `compare_skipped: true` 而不是只跑直连。

`watch --health` 会把健康结果按 `--agents-interval`（默认 300s）写进 state，供 `status` 回看。

## 目录

```text
ai_rulec/
  sources.py    # 解析 Clash/Surge/V2Ray/YAML，两阶段过滤
  catalog.py    # 归属、角色、flags、coverage、probe 聚合
  emit.py       # 严格发射、mihomo/sing-box/Surge/Tower 产物、lock
  formats.py    # sing-box rule-set、Surge list/patch、Tower rule scheme 的文本生成
  surge.py      # Surge profile 发现、备份、校验、原子写
  singbox.py    # sing-box/Hiddify config patch、fork 字段清洗、校验
  singbox_watch.py  # 订阅刷新后自动重打 Hiddify 补丁
  probe.py      # DNS/TLS/HTTP 探针，DoH 回退，支持走代理
  merge.py      # base + meta 合并，幂等、规则顺序
  profile.py    # discover/apply/doctor/repair/rollback
  watch.py      # reconcile 状态机与文件锁
  status.py     # 只读状态
  health.py     # agent HTTP/binary 健康检查
  devprobe.py   # dev pack 的 HTTP / 命令探针
  jsformat.py   # FlClash 覆写脚本生成
  models.py     # 规则与服务的 dataclass 定义
  normalize.py  # 域名归一化、共享域名单、排除规则
  verify.py     # 产物校验（含危险出口组检测）
  consistency.py # 出口/IPv6/DNS/时区一致性审计
  learn.py      # mihomo 连接采样与漏网域名学习
  defaults.py   # 内置默认配置解析（内置包 -> 本地覆盖）
  packs.py      # pack 注册表：ai / dev，组前缀与跨 pack 重名检查
  paths.py      # 最近一次 build 的输出、跨目录 --meta、mihomo 定位
  platforms.py  # 跨平台：目录、客户端候选路径、原子写重试、链接/复制、which
  service.py    # 后台服务：launchd / systemd user / 计划任务
  ui.py         # 本地 Web 控制台（loopback + token）
  cli.py
  __init__.py   # 版本号（pyproject 动态读取）
  __main__.py   # python -m ai_rulec 入口
install.command               # macOS 双击安装器
docs/
  PLATFORMS.md  # 三平台支持矩阵与目录约定
  LINUX.md      # Linux 安装与 systemd 说明
  WINDOWS.md    # Windows 安装与计划任务说明
  SERVICE-PACKS.md  # pack 模型、dev pack 与命令
  PROJECT.md    # 定位、范围、目标用户
  RELEASE.md    # 发布清单
  THIRD_PARTY.md  # 来源与归属
  LICENSE-ASSESSMENT.md  # 许可证策略
  AUDIT.md      # 内部审查与整改记录
  SIGNAL-CONSISTENCY.md  # 信号一致性原理与域名取舍
  PROXY-BEHAVIOR.md  # 各 AI CLI 的代理行为对照与配法
  TRADEMARKS.md  # 商标声明
ai_rulec/data/services.yaml   # 内置默认：11 个服务的 known_domains/processes
ai_rulec/data/agents.yaml     # 内置默认：agent -> service/checks
ai_rulec/data/sources.yaml    # 内置默认：7 个来源
ai_rulec/data/packs.yaml      # 内置默认：pack 注册表
ai_rulec/data/packs/dev.yaml  # 内置默认：dev pack 的 12 个服务
config/services.yaml          # 本地覆盖（可选，优先于内置）
config/agents.yaml            # 本地覆盖（可选）
config/packs.yaml             # 本地覆盖（可选）
config/packs/dev.yaml         # 本地覆盖（可选）
sources.yaml                  # 本地覆盖（可选）
scripts/fetch_sources.sh
scripts/install.sh           # Linux 安装器（POSIX sh）
scripts/install.ps1          # Windows 安装器（PowerShell）
scripts/install_singbox_agent.sh  # 可选：仅 macOS 的 sing-box/Hiddify 看护 LaunchAgent（不并入 service）
scripts/check_secrets.py     # 仓库/历史敏感信息扫描
scripts/check.sh             # compileall + unittest 的封装
tests/test_core.py
tests/test_platforms_core.py # 目录 / 原子写 / 链接退化 / 路径渲染
tests/test_service.py        # 三平台服务定义与 CLI 动词
tests/test_install_linux_script.py  # Linux 安装器的参数与顺序
tests/test_install_windows_script.py # Windows 安装器静态检查与源列表防漂移
tests/test_paths_ui.py       # 最近输出解析与本地控制台
tests/test_health.py
tests/test_health_retry.py
tests/test_formats.py
tests/test_singbox.py
tests/test_singbox_watch.py
tests/test_singbox_agent_script.py
tests/test_watch_status.py
tests/test_client_discovery.py
tests/test_defaults.py
tests/test_catalog.py        # 别名锚定 / hint 冲突 / 归属
tests/test_probe.py          # DoH 走代理 / 连接复用
tests/test_packs.py          # service pack 注册表与构建
tests/test_devprobe.py       # dev pack 探针
tests/test_jsformat.py       # FlClash 覆写脚本输出
tests/test_sources_filter.py # redistributable 来源过滤
tests/test_consistency.py    # 一致性审计（mock 全离线）
tests/test_learn.py          # 连接采样学习的判定与聚合
tests/test_verify.py         # 危险出口组检测
tests/test_proxy_behavior.py # 代理行为知识库 schema 与 surfacing
tests/test_check_secrets.py  # 敏感信息扫描器自身的回归
```

产物：

- `out/catalog.json`、`out/coverage.json`、`out/lock.json`（lock 记录 `formats`、来源 SHA、产物 hash）
- mihomo：`out/AI-Rules/<service>.yaml`、`*.domain.yaml`、`out/mihomo-meta.yaml`、`out/mihomo-config.yaml`
- sing-box：`out/singbox/AI-Rules/<service>.json`、`out/singbox/config.json`
- Surge：`out/surge/AI-Rules/<service>.list`、`out/surge/fragment.conf`、`out/surge/profile.conf`

## 来源与许可证

本项目代码采用 **GPL-3.0-or-later**，见 [LICENSE](LICENSE)。选择 GPL 是为了和 mihomo/Clash 生态及 GPL-3.0 规则源保持兼容；你可以按 GPL 使用、修改、分发，包括商业使用，但没有担保。

仓库**不包含**第三方规则数据或生成物：`.sources/`、`out*/` 都在 `.gitignore` 中。`sources.yaml` 只记录上游地址和转换规则，构建时由你本地拉取。`ai_rulec/data/sources.yaml` 内置的默认是 **7 个来源**：5 个整仓 `git clone`（v2fly、jinxinkai、G4free、ma-wenqian、SukkaW）+ 2 个单文件来源（blackmatrix7 的 6 个 AI 规则集、Loyalsoldier 的 `direct`/`proxy`/`reject`，共 9 个文件），与 `scripts/fetch_sources.sh`、`scripts/install.ps1` 完全一致；`MetaCubeX/meta-rules-dat` 不在其中，也不会被拉取。对外分发 `out*/` 产物前，请单独确认每个来源的许可证：

- v2fly/domain-list-community：MIT，最安全。
- Loyalsoldier/clash-rules：GPL-3.0，与本项目代码兼容。
- blackmatrix7/ios_rule_script：GPL-2.0，需确认是否允许升级到 GPL-3.0。
- SukkaW/Surge、jinxinkai/clash-ai-rules、ma-wenqian/ai-proxy-rules：仓库元数据未给出明确/标准许可证，分发前逐项核对。
- G4free/clash-ruleset：无 LICENSE，默认保留所有权利，不建议进入对外分发。

详见 [docs/LICENSE-ASSESSMENT.md](docs/LICENSE-ASSESSMENT.md) 与 [docs/THIRD_PARTY.md](docs/THIRD_PARTY.md)。这不是法律意见。

## 已知限制

- **Linux / Windows 未在真机验证**：跨平台目录、客户端候选路径、原子写和后台服务都已实现并有单元测试，但还没有真实客户端 + 真实流量的端到端结果。先 `--dry-run`，再小步真实写入；矩阵见 [docs/PLATFORMS.md](docs/PLATFORMS.md)。
- 客户端配置目录是**候选猜测**（`platforms.client_roots()`），不是权威答案；以 `ai-rulec discover` 的输出为准，必要时用 `--root` 指定。
- Windows 上客户端占用 profile 时原子替换会重试，仍失败就报错退出并提示关闭客户端，不会写半成品（`platforms.atomic_replace()`）。
- `watch` 不自动点 FlClash 的启动按钮，也不替代 FlClash 的 UI；它只保证规则和 cache 不漂移。
- 探针只做 DNS/TLS/HTTP 可达性，不做账号/区域/模型级验证。
- `mihomo -t` 只验证配置可加载，不验证实际路由语义。
- 真实出口由 `apply` 从 profile 推断（url-test/fallback 优先，其次 selector 组）；只有推断不出时才退回 `DIRECT`。
- FlClash 把 provider 改写成 hashed 绝对路径；重建后缓存比较按 payload 而非整文件，故 `# generated:` 时间戳变化不会误报 mismatch。
- `sing-box check` 不校验 outbound/rule_set 标签引用，`surge-cli --check` 不校验外部 `.list` 是否存在；两处都只能证明语法，语义靠单元测试和运行时冒烟。
- Surge 的 `.sgmodule` 不能定义策略组，所以 Surge 集成必须改 profile；`surge` 子命令只做定点 patch，不合并节点订阅。
- 不提供节点或订阅，也不管 API Key、账号池或 token 计量。

## 开发与测试

只有 PyYAML 一个运行时依赖，测试用标准库 `unittest`，不需要 pytest：

```bash
python3 -m pip install PyYAML
python3 scripts/check_secrets.py --history              # 敏感信息扫描（CI 同款）
python3 -m compileall -q ai_rulec                      # 语法检查（CI 同款）
python3 -m unittest discover -s tests -v               # 全部单元测试
./scripts/check.sh                                     # 上面两步的封装
python3 -m pip wheel . --no-deps -w /tmp/ai-rulec-wheel  # 验证可打包出 wheel
python3 -m ai_rulec --help                             # 验证 CLI 入口可用
```

CI 在 `.github/workflows/ci.yml`：push / PR / 手动 `workflow_dispatch` 触发，`ubuntu-latest` / `windows-latest` / `macos-latest` 三平台矩阵，Python 3.11，依次跑敏感信息扫描、`compileall`、`--help` 冒烟、`service describe --json`、`unittest discover`。矩阵只证明代码在三平台能导入、编译和跑测试；它不注册真实服务、也不连真实客户端，所以不等于真机验证（见 [docs/PLATFORMS.md](docs/PLATFORMS.md)）。

## 项目文档

- [docs/PROJECT.md](docs/PROJECT.md)：名称、定位、范围、目标用户、差异点
- [docs/PLATFORMS.md](docs/PLATFORMS.md)：macOS / Linux / Windows 支持矩阵与目录约定（含 [LINUX.md](docs/LINUX.md)、[WINDOWS.md](docs/WINDOWS.md)）
- [docs/THIRD_PARTY.md](docs/THIRD_PARTY.md)：来源与归属
- [docs/LICENSE-ASSESSMENT.md](docs/LICENSE-ASSESSMENT.md)：许可证策略
- [docs/TRADEMARKS.md](docs/TRADEMARKS.md)：商标声明
- [docs/RELEASE.md](docs/RELEASE.md)：发布清单
- [SECURITY.md](SECURITY.md)、[PRIVACY.md](PRIVACY.md)：安全与隐私
- [CONTRIBUTING.md](CONTRIBUTING.md)、[CHANGELOG.md](CHANGELOG.md)
