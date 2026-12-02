<div align="center">

# ai-rulec

**AI 分流规则的编译器与看护器** —— 以 FlClash / mihomo 为一等公民提供完整生命周期（编译 → 写入 → 看护 → 审计），并为 sing-box / Surge / Tower 输出同源规则编译与补丁

[![CI](https://github.com/JohnWangggg/ai-rulec/actions/workflows/ci.yml/badge.svg)](https://github.com/JohnWangggg/ai-rulec/actions/workflows/ci.yml)
[![release](https://img.shields.io/github/v/release/JohnWangggg/ai-rulec)](https://github.com/JohnWangggg/ai-rulec/releases)
[![license](https://img.shields.io/badge/license-GPL--3.0--or--later-blue)](LICENSE)
[![python](https://img.shields.io/badge/python-3.10+-blue)](https://www.python.org)
[![platform](https://img.shields.io/badge/platform-macOS%20%C2%B7%20Linux%20%C2%B7%20Windows-lightgrey)](docs/PLATFORMS.md)

<img src="docs/assets/console.png" width="480" alt="ai-rulec 本地控制台">

</div>

## 解决什么问题

用 FlClash / Clash、sing-box / Hiddify 或 Surge 访问 Claude、ChatGPT、Gemini、Cursor 时，三个真实痛点：

1. **订阅一更新，规则全没了** —— 客户端重写配置，手动加的 `AI-*` 策略组和分流规则随之消失，每次都要重抄一遍。
2. **漏一条域名 = 主动制造风控信号** —— `anthropic.auth0.com` 的主域是 `auth0.com`，`DOMAIN-SUFFIX,anthropic.com` 根本盖不住；同一会话出现两个来源 IP 比用机房 IP 更容易触发封号。2026 封号潮的社区共识：**信号自相矛盾比「IP 不纯净」更致命**。
3. **每个 AI CLI 的代理行为都不一样** —— Gemini CLI 不支持 SOCKS、Claude Code 读 `settings.json`……挨个踩坑才知道。

`ai-rulec` 把这些自动化：

- 🔧 **编译**：聚合清洗 7 个开源规则源（v2fly、Loyalsoldier、blackmatrix7…），按服务拆分，一份数据同时输出 mihomo / sing-box / Surge / Tower / FlClash 覆写五套产物
- 🧾 **目录变更审计**：每次 build 自动对比上一版 `coverage.json` 并写入POSIX 平台 0600 的 `coverage-diff.json`；上游或本地目录导致服务消失、域名清零时，`verify` 与 agent-context 能看到确定性 warning/摘要。build 同时审计目录自洽性（重复策展 host、共享基础设施 apex 过度声称、alias 冲突）与 per-source 贡献矩阵——某个上游来源抓取失败、静默贡献零规则时 verify 直接点名
- 🛡️ **看护**：后台监控配置文件，订阅更新冲掉 `AI-*` 组就自动补回；写入前用内核校验（`mihomo -t` / `sing-box check`），自动备份，可一键 `rollback`
- 🩺 **一致性审计**（`health --consistency`）：同一服务多域名分别抓出口 IP，偏离域名直接点名——这是**漏分流规则的铁证**，也是本项目独有的检测（竞对检测工具都是浏览器视角，看不到 CLI agent 的出口）
- 🔍 **漏网学习**（`learn`）：watch 采样 mihomo `/connections`，把走了 DIRECT/MATCH 的疑似 AI 域名攒成候选清单——把「看连接日志手动补域名」这件苦差自动化；候选按证据强度排序，被 adopt 或人工覆盖后立即离开审查队列
- ✅ **可验证 apply**：`--verify-runtime` 在改动前后跑同一组有界联网冒烟检查，输出 regressions/improvements、写入本地历史，必要时可 `--auto-rollback`
- ⚠️ **危险配置检测**：AI 组被改成 url-test/fallback（会话中途换 IP = 流式中断 + 风控）时 verify 检查产物，apply/status 检查客户端 profile 的实际出口并直接告警
- 📚 **per-CLI 代理知识库**：8 个主流 AI CLI 的代理行为坑与正确配法，health 失败时自动提示（[docs/PROXY-BEHAVIOR.md](docs/PROXY-BEHAVIOR.md)）
- 🖥️ **本地控制台**（`ai-rulec ui`）：loopback + 一次性 token 的网页面板，看状态与运行时验证历史、一键 verified apply / 修复 / 回滚
- 🤖 **本地 AI 控制平面**（`agent-init` + `agent-context` + `agent-plan`）：给 Claude Code / Codex / Gemini CLI 生成统一接入说明；agent 读取稳定 schema 的脱敏上下文，再提交狭窄 JSON plan；ai-rulec 校验服务/出口/危险组或 learned-domain 证据后才 dry-run 或执行，不执行 AI 写出的任意 shell

> **它不是什么**：不是规则仓库（仓库不含第三方规则文件），不提供代理节点或订阅，不托管 API Key。你照常在代理软件里选节点，它只负责把 AI 分流规则管好。

## 与同类项目的差异

| | VPSDance/ai-proxy-rules（793★） | 网页版环境检测（claude-check 等） | **ai-rulec** |
|---|---|---|---|
| 规则数据 | 静态聚合，每日同步 | — | 编译时本地聚合 + 清洗 + 探针 |
| 上游/目录覆盖变化审计 | ✗ | ✗ | ✓ 连续 build coverage diff + verify warning |
| 订阅覆盖后补回 | ✗ | ✗ | ✓ watch 自动重放 |
| 多格式产物 | 有，质量参差（见上游 issues） | — | 5 种格式 + 内核校验 + verify 自洽检查 |
| 出口一致性审计 | ✗ | 仅浏览器视角 | ✓ **CLI agent 视角**，按服务逐域比对 |
| 漏网域名学习 | ✗ | ✗ | ✓ 连接采样自动积累候选 |
| 生命周期管理 | ✗ | ✗ | apply / rollback / doctor / 后台服务全链路 |
| 改动前后回归证明 | ✗ | ✗ | ✓ verified apply 冒烟对比 + 本地历史 + 可选自动回滚 |
| 本地 AI 标准上下文 | ✗ | ✗ | ✓ 稳定 schema + 脱敏边界 + 安全规则 |
| AI 提案的受控执行 | ✗ | ✗ | ✓ agent-plan 静态校验 + dry-run 默认 + verified apply/rollback |

## 快速开始

```bash
# macOS：双击 install.command，或一行命令走完全部 8 步（含后台看护注册）
./install.command

# Linux / Windows
./scripts/install.sh        # Linux（POSIX sh）
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\install.ps1   # Windows

# 或者不装服务，手动跑核心链路
python3 -m pip install ai-rulec
ai-rulec fetch-sources                                  # 拉取规则源到 .sources（纯 Python，无需 git）
ai-rulec build --asn-mode drop --probe --probe-proxy auto --formats all
ai-rulec apply --latest --dry-run && ai-rulec apply --latest --verify-runtime
ai-rulec watch --latest --interval 5 --health           # 常驻看护
```

安装器每一步失败都会明确报错，支持 `--no-agent` / `--no-ui` / `--skip-probe` / `--dry-run` 等跳过开关；细节见[安装与平台](#安装与平台)。

常用自查命令：

```bash
ai-rulec status --latest --health    # 一条命令看全链路：profile/缓存/端口/watch/8 个 agent 连通性
ai-rulec health --consistency        # 出口一致性 / IPv6 / DNS / 时区 四项审计
ai-rulec learn                       # 查看自动学到的疑似漏网 AI 域名候选
ai-rulec ui                          # 打开本地网页控制台
```

## 安装与平台

macOS 是参考实现，链路已在真机跑完整。Linux 安装链路已在 systemd 容器内按真实用户路径完整验证（unit 真实 enable/active），Windows 安装器已在真实 PowerShell 7.4 中验证——但两者都还没在真实桌面系统上跑过，首次先 `--dry-run` 看计划。矩阵与目录约定见 [docs/PLATFORMS.md](docs/PLATFORMS.md)。

| 平台 | 状态 | 后台服务 | 安装入口 |
|---|---|---|---|
| macOS | ✅ 已实机验证 | LaunchAgent | [install.command](install.command) |
| Linux | 容器内已验证 | systemd user | [scripts/install.sh](scripts/install.sh) |
| Windows | 安装器已验证 | Task Scheduler | [scripts/install.ps1](scripts/install.ps1) |

配置随 pip 包分发（`ai_rulec/data/*.yaml`），装完即可用；仓库根的 `config/*.yaml`、`sources.yaml` 存在时优先于内置默认值。Windows 命令差异（`python` / `$env:`）见 [docs/WINDOWS.md](docs/WINDOWS.md)。

## 命令一览

| 命令 | 作用 | 关键开关 |
|---|---|---|
| `build` | 生成 catalog、coverage、coverage-diff、每服务 provider、各格式产物 | `--pack ai\|dev\|all`、`--formats`、`--probe`、`--asn-mode` |
| `apply` | 合并进真实 profile：备份、内核验证、原子写 | `--dry-run`、`--verify-runtime`、`--auto-rollback`、`--map openai=手动选择` |
| `watch` | 轮询重放丢失的 AI 组、修 provider 缓存、周期健康检查 | `--once`、`--health`、`--interval` |
| `status` / `doctor` / `rollback` | 只读状态 / 修复缓存 / 一键恢复 | `--health`、`--meta`、`--fix`、`--list` |
| `verify` | 产物自洽校验 + 危险出口组 / coverage diff 检测 | `--out` |
| `health` | agent 连通性；`--consistency` 一致性审计 | `--compare`、`--proxy auto` |
| `learn` | 查看连接采样学到的漏网域名候选 | `--json`、`--snippet` |
| `agent-init` | 生成 Claude Code / Codex / Gemini CLI 的控制平面接入说明 | `--for`、`--output`、`--force` |
| `agent-context` | 给本地 AI agent 的只读脱敏控制平面上下文 | `--latest`、`--refresh-health`、`--include-learned-domains` |
| `agent-plan` | 校验/执行本地 AI 提交的狭窄 JSON 变更计划，含受控 learned-domain 采纳 | `validate`、`execute`、`--dry-run`、`--yes` |
| `runtime-trends` | 汇总 verified apply 历史为确定性的长期运行趋势 | `--out`、`--meta`、`--limit`、`--json` |
| `devprobe` | dev pack 服务端点探测（GitHub/npm/PyPI/Docker/HF…） | `--pack dev` |
| `singbox` / `singbox-watch` / `surge` | 对应客户端的配置补丁与看护 | `--dry-run` |
| `service` | 后台看护服务（launchd / systemd user / 计划任务） | `install` / `status` / `uninstall` |
| `ui` | 本地 Web 控制台 | `--port`、`--no-open` |

`build --formats`：`mihomo`（默认）/ `sing-box` / `surge` / `tower` / `flclash` / `all`。mihomo 产物采用两阶段规则：先评估所有 `<service>-domain` 纯域名集合，再评估 `<service>` classical 集合，避免 broad `PROCESS-NAME` 抢先遮住其他服务的精确域名（例如 `git` 先把 `gitlab.com` 错送进 github）。

### Service Packs

`build` 的输入是可插拔 pack：默认 `--pack ai` 编 AI 服务，`--pack dev` 编开发者出口（GitHub/npm/PyPI/Docker/HuggingFace/GitLab/Crates/Maven/Go/npmjs/RubyGems/Homebrew 共 12 个），`--pack ai,dev` 一次编两组。组名 `<PREFIX>-<service>`（`AI-openai`、`DEV-github`）。详见 [docs/SERVICE-PACKS.md](docs/SERVICE-PACKS.md)。

### 服务级 egress policy

服务目录可声明 `egress_policy.stability`：`required`（缺省，长会话/账号敏感服务不得中途换出口 IP）、`preferred`（倾向固定但可因可用性让步）、`optional`（明确允许自动切换，适合大文件下载）；v2 另增加可静态验证的 `egress_policy.direct`：`forbid`（缺省，禁止 agent 用 DIRECT 绕过受管代理路径）、`warn`（显式审阅后允许）、`allow`（目录作者明确 opt-in）。策略会编译进 `coverage.json` 与 `mihomo-meta.yaml` 的 `x-ai-rulec-egress-policies`；`verify` 暴露编译 schema，`apply` / `status` / `agent-plan` / `agent-context` 在真实 profile 上执行同一模型。内置 dev pack 已区分 Git/包仓库/大文件下载，AI pack 按缺省全部为 `required + forbid`。住宅/机房、支付风控、延迟预算等当前不可可靠验证的维度仍只作为 advisory，不做伪 hard rule。schema 与边界见 [docs/SERVICE-PACKS.md](docs/SERVICE-PACKS.md#服务级-egress-policy)。

### 一致性审计（`health --consistency`）

连通性回答「通不通」，一致性回答「服务端看到的你是不是自相矛盾」。四项审计：

- **exit**：同一服务的多个域名分别抓 Cloudflare `/cdn-cgi/trace` 比对 `ip=`——同一服务出现多个出口 IP，说明有域名漏出分流走了直连，**会点名偏离的域名**；非 Cloudflare 域名跳过，不误判
- **ipv6**：v4/v6 双探，v6 存在且与 v4 出口不同国家 = 泄漏；v6 不可达不算泄漏
- **dns**：解析器位置与出口国家不一致 = 泄漏（warning 级）
- **timezone**：系统时区 vs 出口时区错位 = warning（永不为 fail）

原理与域名取舍（为什么 auth0 后缀安全、为什么不收 statsig/datadog）见 [docs/SIGNAL-CONSISTENCY.md](docs/SIGNAL-CONSISTENCY.md)。

### 可验证 apply（`--verify-runtime`）

普通 apply 证明的是「配置能写、内核能接受」；verified apply 进一步回答「这次改动有没有把网络弄坏」。它会在写入前和 reload 后跑同一小组有界冒烟检查，然后只比较变化：

- 默认 canary：`generate204`、普通海外网页、Claude 的 Cloudflare trace、国内网页；`--runtime-check name=url` 可重复或逗号追加自己的关键 surface（如公司内网、NAS、支付后台）
- 结果分三类：`regressions`（好 → 坏）、`improvements`（坏 → 好）、`changed`（仍成功但状态码变化）；出现 regression 时 `apply` 退出码为 1，即使 `--auto-rollback` 已成功恢复，也便于自动化识别这次方案不可接受
- 默认只 warning 不阻断的情况包括代理端口本来就不可达、after 全部失败但没有明确前后退化、或核心未能 reload / `--no-reload` 导致 after 样本可能没有真正跑到新规则；这类结果说明证据不足，不应假装证明安全
- 默认走目标 profile 的 mixed-port；`--runtime-proxy direct` 或 `http://host:port` 可显式换路。`--runtime-timeout` / `--runtime-wait` 控制单次探测和 reload 后等待
- 历史写入 meta 所在目录的 `runtime-history.jsonl`（通常是 build/out；POSIX 平台 0600），本地控制台显示最近状态趋势；自定义 URL 的 userinfo/query/fragment 会在落盘前脱敏，但 host/path 仍会进入该本地文件，不要把真正敏感的内网地址交给共享机器
- regression 出现时会打印精确 rollback 命令；加 `--auto-rollback` 则优先使用本次刚创建的备份恢复，并再做一次 after-rollback 采样。它只处理 ai-rulec 写入的 profile/rules 备份，不承诺恢复客户端外部状态

这不是账号安全证明，也不是全量网络审计；它是小而快的回归证据层，专门避免「AI/脚本改完配置，当时能开 Claude，回头发现普通网络被搞坏」。

### 运行时趋势（`runtime-trends`）

`runtime-history.jsonl` 是原始证据，`runtime-trends` 把它压缩成确定性的长期记忆：

```bash
ai-rulec runtime-trends
ai-rulec runtime-trends --limit 50 --json
ai-rulec runtime-trends --out /path/to/out
```

v1 不做主观评分，只聚合事实：最近状态与当前连续状态、ok/warning/fail 计数、regression/improvement/changed 总数、重复退化的 canary、证据受限事件、auto-rollback 尝试/成功/失败，以及 manual 与 agent-plan 来源归因。`--limit` 限制在 1-200，历史文件只读取尾部，避免长期运行后无界扫描；输出不包含 probe URL，只保留检查 id。相同趋势也进入 `agent-context.runtime.trends` 和本地控制台运行时面板，供 agent 判断「这次问题是不是反复出现」。

### 本地 AI 控制平面上下文（`agent-context`）

如果你让 Claude Code / Codex / Gemini CLI 参与网络排障，不要让它们各自重新翻订阅、profile、备份和连接日志。`agent-context` 提供一条只读、稳定 schema、默认脱敏的标准入口：

```bash
ai-rulec agent-context --latest
ai-rulec agent-context --latest --refresh-health
ai-rulec agent-context --latest --include-learned-domains
```

默认不主动请求外部网络；`--refresh-health` 才会探测 agent 端点/CLI。schema v1 包含 system/profile/build/runtime/health/learn/capabilities/safety_rules：agent 能看到每个生成服务组当前走哪类出口、编译后的 egress policy、是否存在与策略冲突的 url-test/fallback 风险、watch/provider cache/backup/verified-apply 趋势与 agent-plan 历史摘要，以及各 AI CLI 的代理行为知识库。

脱敏边界是功能的一部分：home 路径折叠为 `~`，不输出 controller secret、订阅 URL、节点 server/节点名、完整 processPath、runtime probe URL 或 backup 路径；学习到的域名属于用户流量元数据，默认只给计数与服务归因，必须显式 `--include-learned-domains` 才输出。

这不是沙箱：ai-rulec 无法阻止有 shell 权限的本地 agent 绕过接口直接改文件。它提供的是更安全、可审计、可验证的标准路径；schema 与安全规则详见 [docs/AGENT-CONTEXT.md](docs/AGENT-CONTEXT.md)。

### 本地 AI 变更计划（`agent-plan`）

只读上下文还不够：如果 agent 根据上下文提出「把 openai pin 到手动出口」，这个提案不应该变成一段任意 shell。`agent-plan` 把提案限制成一张 schema v1 JSON，先校验，再默认 dry-run：

```bash
ai-rulec agent-plan validate plan.json --latest
ai-rulec agent-plan execute plan.json --latest --dry-run
ai-rulec agent-plan execute plan.json --latest --yes
```

v1 有 `apply` / `doctor` / `rollback` / `adopt-learned` 四类动作，每张 plan 一个动作。`apply` 的 service 必须存在于当前 build，egress 必须是存在的 `select` 组、与服务 `stability` 兼容的自动切换组，或服务 `direct` 明确允许的 `DIRECT`：`stability` 按 required/preferred/optional 拒绝、warning 或允许，`direct` 按 forbid/warn/allow 拒绝、warning 或允许。具体订阅节点、生成组保留前缀、未知字段和 shell-like 字符串仍会被拒绝。`adopt-learned` 只能采纳 learner 当前观察到且归因一致的精确 host，写入 build-local `adopted-domains.json`，随后按 lock 记录的输入 rebuild 并走同一条 verified apply 链；失败会尽力回滚 overlay 与本地产物。真实 apply 默认走 backup、强制 mihomo 内核验证、core reload、verified runtime 与 auto-rollback（mihomo 不可用时不探测、不变更）；执行输出只给机器可读摘要，不暴露 backup 路径或 probe URL。完整 schema 与边界见 [docs/AGENT-PLAN.md](docs/AGENT-PLAN.md)。

### 本地 AI 接入层（`agent-init`）

`agent-init` 把上述控制平面工作流渲染成 Claude Code / Codex skill、Gemini CLI context 片段或通用 Markdown，避免每个 agent 各自发明一套排障和改规方法：

```bash
ai-rulec agent-init --for claude-code --output ~/.claude/skills/ai-rulec/SKILL.md
ai-rulec agent-init --for codex --output ~/.codex/skills/ai-rulec/SKILL.md
ai-rulec agent-init --for gemini-cli --output ./AI-RULEC-GEMINI.md
```

生成说明要求 agent 始终按 `agent-context → plan JSON → validate → execute --dry-run → 用户明确批准 → execute --yes` 工作，并把禁止直接编辑 profile、禁止写具体节点、禁止绕过验证、尊重 egress policy 等硬边界写进 harness 自己的上下文。`agent-init` 只写显式 `--output` 指定的文件，不会自动覆盖 Claude/Codex/Gemini 已有 memory 或 skill；安装路径与覆盖时机由用户决定。细节见 [docs/AGENT-INTEGRATION.md](docs/AGENT-INTEGRATION.md)。

### 漏网域名学习（`learn`）

教程都在教「看连接日志手动补域名」。watch 每轮从 mihomo `/connections` 采样，把走了 DIRECT/MATCH 的疑似服务域名累计进 `out/learned-domains.json`——只建议、不改规则，是否采纳由你决定。外控未配置时安静降级。

归因分两层：主机名品牌命中优先；若主机名不含品牌，但连接的可执行名精确命中服务目录的 `known_processes`，进程证据可以把无品牌 CDN 主机归到对应服务。`node` / `python` / `git` 这类共享运行时只作为上下文，不会单独归因，避免把所有 Node 应用都误记成 npm。域名侧同样有噪声纪律：短 alias（<5 字符）只匹配完整点分标签（`cdn-go.cn` 这类连字符复合品牌不会命中 `go`），`mcp` 这类全生态协议约定子域 token 永不作为品牌证据（各厂商的 `mcp.*` 服务器不会被误归到协议创建方）。报告只保留进程 basename，不保留完整 `processPath`；mihomo 没提供进程字段时自动退回品牌证据。

确认候选后有两条路径：推荐给本地 agent 的受控路径是 `agent-plan` 的 `adopt-learned` action——它只允许当前候选里的精确 host，写入 build-local adoption overlay，随后 rebuild + verified apply，失败会回滚；`ai-rulec learn --snippet` 和本地控制台的「复制采纳片段」仍保留为人工 fallback，用来生成可粘贴的 services.yaml 片段。片段注释会带上 `via=brand/process` 与命中进程。`config/services.yaml` 是整文件覆盖语义，手动片段必须合入现有配置，再「重建规则」与重新 apply；apex 是否放宽始终由人判断。进程归因候选也可能是进程规则尚未重建/apply 的信号：若想整进程统一出口，先确认 `known_processes` 已进产物；只有想按主机名精细放行时才采纳域名。

## 自定义服务与 Agent

内置目录保持克制；自己的服务与 agent 通过覆盖配置加入。覆盖是**整文件替换**语义（不是增量合并），所以正确流程是复制内置文件再编辑：

```bash
# 找到内置默认文件（wheel 安装在 site-packages 里）
python3 -c "from ai_rulec import defaults; print(defaults.bundled('services'))"

# 复制后编辑，放到两个位置之一（先命中先生效）：
#   1. 项目目录的 config/services.yaml      —— 仓库工作流，仅在该目录运行时生效
#   2. <用户状态目录>/config/services.yaml   —— 任意目录运行都生效，pip 安装推荐
#      状态目录位置：python3 -c "from ai_rulec import paths; print(paths.state_dir())"
# `agents.yaml` / `packs.yaml` 同理（config/agents.yaml、config/packs.yaml）。
```

最小服务示例（合入复制出来的 `services.yaml`，不要单独成文件）：

```yaml
services:
  myservice:
    display_name: My Service
    aliases: [myservice]
    known_domains:
      - myservice.example.com
    known_processes: [myservice-cli]   # 精确 CLI 可执行名；共享运行时（node/python）谨慎加入
```

agent 健康检查同理加进 `agents.yaml`（`http` URL + expect 状态码，或 `binary` 本地 CLI 探测）。改完跑 `ai-rulec build` 重建并重新 apply 生效；`shared_apex_overclaims` 等目录自洽审计会在 verify 中拦截明显的策展错误。

## 各客户端写入方式

| 客户端 | 子命令 | 方式 |
|---|---|---|
| mihomo / FlClash | `apply` `watch` `doctor` | 改 profile + hashed provider cache，`mihomo -t` 通过后原子写；FlClash 也可用覆写脚本格式（`--formats flclash`），只改组与规则 |
| sing-box / Hiddify | `singbox` `singbox-watch` | 补丁 `route.rules` 与 `AI-*` selector，`sing-box check` 通过后原子写；fork 私有字段只在校验副本里清洗 |
| Surge | `surge` | 定点 patch `[Proxy Group]`/`[Rule]`，`surge-cli --check` 通过才写（`.sgmodule` 不能定义组，所以必须改 profile） |
| Tower | `build --formats tower` | 单文件自包含规则方案（inline provider），Tower「规则 → +」导入；公开每日刷新产物只含 `redistributable` 来源（[publish-tower.yml](.github/workflows/publish-tower.yml)） |

写入行为的通用保证：规则默认插在顶部优先命中、`AI-*` 组幂等替换保留上次出口、备份带时间戳、内核校验不通过绝不写坏配置、拒绝自引用 mapping。各客户端细节展开见 [docs/PLATFORMS.md](docs/PLATFORMS.md) 与各平台文档。

## Agent 健康检查

`health` 是配置驱动的外置检测（不改 FlClash 二进制）：每个 agent 由 `http`（URL + expect 状态码）与 `binary`（本地 CLI 存在性）检查组成；`--compare` 同时跑代理/直连，区分「proxy 断」与「上游断」；传输类错误自动重试。代理端口不在监听时直接跳过并报 `exit 2`，不会回落直连造成误判。检查失败时自动打印该 CLI 的代理行为提示（知识库见 [docs/PROXY-BEHAVIOR.md](docs/PROXY-BEHAVIOR.md)）。

## 来源与许可证

本项目代码采用 **GPL-3.0-or-later**。仓库**不包含**第三方规则数据：`sources.yaml` 只记录上游地址，构建时本地拉取 7 个来源（v2fly、jinxinkai、G4free、ma-wenqian、SukkaW 整仓 + blackmatrix7 / Loyalsoldier 单文件）。对外分发产物前请逐项确认来源许可证（MIT / GPL-3.0 / GPL-2.0 / 无许可证混杂），详见 [docs/LICENSE-ASSESSMENT.md](docs/LICENSE-ASSESSMENT.md) 与 [docs/THIRD_PARTY.md](docs/THIRD_PARTY.md)。

## 已知限制

- **Linux / Windows 未在真机验证**：容器与 PowerShell 层面验证充分，但没有真实桌面客户端的端到端结果；先 `--dry-run` 再小步写入
- 客户端配置目录是候选猜测，以 `discover` 输出为准，必要时 `--root` 指定
- 探针只做 DNS/TLS/HTTP 可达性，不做账号/区域级验证；`mihomo -t` 只验证配置可加载，不验证路由语义。verified apply 的 canary 也是连通性证据，不证明账号、支付或地区风控安全
- 后台服务只管规则和缓存的生命周期，不会替你点 FlClash 的启动按钮
- 真实出口由 `apply` 从 profile 推断（url-test/fallback 优先，其次 selector），推断不出才退回 `DIRECT`；若生成服务组直接引用与其 egress policy 冲突的自动切换组，或主 egress 是 policy 不允许的 DIRECT，`apply` / `status` 会告警但不替你改写订阅组；`optional` / `direct: allow` 服务可显式放宽，嵌套在 selector 里的自动组仍无法静态判定
- `PROCESS-NAME` 是**进程级**而不是目的地级规则：规则被评估到且命中后，不按目的域名再收窄。mihomo 产物已用 domain-first 两阶段让精确域名优先，因此它是域名未覆盖后的进程级兜底；sing-box / Surge / Tower / FlClash 仍按合并规则集顺序评估，跨服务共享进程名不代表精确归因。dev pack 为保持工具链出口一致有意使用它，自定义服务时应优先写精确 CLI 可执行名，谨慎加入共享运行时

## 开发与测试

只有 PyYAML 一个运行时依赖，测试用标准库 unittest：

```bash
python3 scripts/check_secrets.py --history   # 敏感信息扫描（CI 同款）
python3 -m unittest discover -s tests        # 全部单元测试（397）
./scripts/check.sh                           # compileall + unittest 封装
```

CI 三平台矩阵（ubuntu / windows / macos）见 [.github/workflows/ci.yml](.github/workflows/ci.yml)——它证明代码能编译跑测试，不等于真机验证。模块结构与目录树见 [docs/PROJECT.md](docs/PROJECT.md) 与源码注释。

## 文档

- [docs/PROJECT.md](docs/PROJECT.md)：定位、范围、差异点 · [docs/PLATFORMS.md](docs/PLATFORMS.md)：平台矩阵（含 [LINUX.md](docs/LINUX.md)、[WINDOWS.md](docs/WINDOWS.md)）
- [docs/SIGNAL-CONSISTENCY.md](docs/SIGNAL-CONSISTENCY.md)：信号一致性原理 · [docs/PROXY-BEHAVIOR.md](docs/PROXY-BEHAVIOR.md)：各 CLI 代理配法
- [docs/AGENT-CONTEXT.md](docs/AGENT-CONTEXT.md)：本地 AI 只读上下文 · [docs/AGENT-PLAN.md](docs/AGENT-PLAN.md)：本地 AI 变更计划边界
- [docs/SERVICE-PACKS.md](docs/SERVICE-PACKS.md)：pack 模型 · [docs/THIRD_PARTY.md](docs/THIRD_PARTY.md) / [docs/LICENSE-ASSESSMENT.md](docs/LICENSE-ASSESSMENT.md) / [docs/TRADEMARKS.md](docs/TRADEMARKS.md)：合规
- [SECURITY.md](SECURITY.md) · [PRIVACY.md](PRIVACY.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [CHANGELOG.md](CHANGELOG.md)
