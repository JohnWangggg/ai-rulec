# 项目名称与定位

## 名称

**ai-rulec**（仓库名、Python 包名、CLI 命令一致）。

`rulec` = rule compiler。保留这个名字，不为了品牌再改一次包名/入口；对外展示也用 `ai-rulec`，不另起别名。

## 一句话

**AI 服务规则的编译器与生命周期层。**

把「哪些 AI 服务、哪些域名/进程/ASN、走哪个出口」从手写 YAML 变成可编译、可验证、可回滚、可自愈的配置。这里的「可验证」不仅是静态校验，也包括 apply 前后的小样本运行时回归对比；对本地 AI agent，则提供脱敏的控制平面上下文和狭窄 plan 执行边界，而不是让它们各自翻原始订阅、profile 或执行任意 shell。

## 它解决什么

1. AI 服务域名变化快，手写 `DOMAIN-SUFFIX` 跟不上，且没人知道某条规则为什么在。
2. FlClash/mihomo 订阅刷新会覆盖 profile；provider cache 与 config 的 hashed 路径会不同步。
3. 规则语法正确不等于能用：出口组选错、ASN 过宽、共享域误伤、探针直连被墙，都会造成“配置没错但工具不通”。
4. 多客户端格式重复劳动：mihomo、sing-box/Hiddify、Surge 各写一遍。

## 它不做什么

- **不是节点/订阅提供商**：不卖节点，不生成节点。
- **不是账号/token 池**：不托管 API key，不做多账号调度；这些是 L2/L3。
- **不是 MITM/DLP 产品**：不默认解密流量，不做内容审查。
- **不是又一个规则库**：规则库是输入；本项目做目录、编译、验证和生命周期。
- **不替代客户端**：不接管 FlClash/Surge/Hiddify 的 UI、启动和节点选择。

## 目标用户

- 同时使用多个 AI CLI/客户端的开发者（Claude Code、Codex、Gemini CLI、CodeBuddy、Cursor、Windsurf、Antigravity、Muse 等）。
- 用 FlClash/mihomo 做主代理，但被订阅刷新、规则覆盖、缓存不同步困扰的人。
- 需要把 AI 分流规则落到 sing-box/Hiddify 或 Surge 的小团队。
- 想审计“这条规则从哪来、为什么留、什么时候失效”的安全/运维人员。

## 差异点

| 常见做法 | ai-rulec |
|---|---|
| 几千行平铺域名 | 服务目录 + 角色 + 来源 + 置信度 |
| 上游同步后不知道少了什么 | 连续 build 的 coverage diff：服务/域名/进程/ASN/CIDR/来源变化可审计，服务消失或域名清零进入 verify warning 与 agent-context 摘要 |
| 来源抓取失败无人发现 | per-source 贡献矩阵：每个来源的 domain/process/ASN/CIDR 贡献与路由率写入 coverage.json，零贡献来源进入 verify warning |
| 只生成规则文件 | 生成 + 校验 + 幂等 apply + rollback + watch |
| 各客户端各写一套 | 一份 catalog 编译 mihomo / sing-box / Surge |
| 规则正确就认为可用 | probe + agent health + 出口推断 + apply 前后运行时回归证据 + runtime-trends 长期记忆 |
| 订阅刷新后人工修 | 检测 profile 重写并自动重放 |
| 本地 AI 自己翻原始配置/执行 shell | agent-init 生成统一接入说明，agent-context 提供脱敏状态，agent-plan 校验并受控执行出口调整与 learned-domain 采纳 |
| “AI 服务一律不能自动切换/直连”的硬编码启发式 | 服务级 egress policy：stability 与 direct 两个可验证维度统一驱动 apply/status/agent-plan/agent-context |

## 阶段

当前发布版本 **0.27.0**（以 `ai_rulec/__init__.py` 为准）。macOS + FlClash 上已完成真实 apply、订阅重写恢复和流量验证；sing-box/Hiddify 已做 live 配置副本的端到端验证，Surge 已做 profile 副本验证。0.14–0.17 增加了 `ui` 本地控制台、`service` 后台服务（launchd / systemd user / 计划任务）和 macOS / Linux / Windows 三个安装器；0.20 在 systemd 容器内完整跑通了 Linux 安装链路（install.sh 八步 + systemd user unit 真实 enable/active），Windows 安装器在真实 PowerShell 7.4 中通过语法解析与 `-DryRun` 全流程——两者仍未在真实 Linux/Windows 桌面机上验证（见 [PLATFORMS.md](PLATFORMS.md)）。没有接真实节点池，也没有做 token/账号托管；agent 控制平面只约束本地配置变更路径，不做账号安全判断。

## 发布原则

- 代码 GPL-3.0-or-later；仓库不包含第三方规则数据或 `out*/` 生成物。
- 默认不收集遥测；所有配置和日志留在本机。
- 新来源先过许可证审查；GPL-2.0-only、无 LICENSE、自定义许可证不进入默认分发路径。
