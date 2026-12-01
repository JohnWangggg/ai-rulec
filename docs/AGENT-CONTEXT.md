# agent-context：本地 AI 的控制平面上下文

`ai-rulec agent-context` 是给 Claude Code、Codex、Gemini CLI 等本地 AI agent 读取的**只读、结构化、脱敏**上下文接口。它回答的是「当前 ai-rulec 控制平面看到了什么」，不是让 AI 自己翻 profile、订阅文件、备份和连接日志。

## 用法

```bash
ai-rulec agent-context --latest
ai-rulec agent-context --latest --refresh-health
ai-rulec agent-context --latest --include-learned-domains
```

默认只读本地文件并检查本机端口，**不主动请求外部网络**。只有 `--refresh-health` 会按 agents 目录探测 AI 端点/CLI；`--proxy auto|direct|URL` 控制这次主动探测的线路。

输出永远是 JSON。能成功生成上下文时退出码为 0，即使 profile 本身处于 warning/error 状态；显式传入的 profile 无法读取时才返回非 0。agent 应读取字段判断健康状态，而不是把非零健康状态当作上下文缺失。

## schema v1

顶层字段：

| 字段 | 内容 |
|---|---|
| `schema_version` / `kind` | 固定为 `1` / `ai-rulec-agent-context` |
| `system` | OS、架构、Python 版本 |
| `profile` | 当前 profile 的计数、client、生成服务组、每服务 egress、危险出口、warning/error |
| `build` | 当前 build/out、catalog/coverage/meta 的存在性、时间、服务列表和计数；`coverage_diff` 是连续 build 覆盖变化的紧凑摘要 |
| `runtime` | mixed-port、controller 可用性、provider cache、watch 活性、backup 计数、verified-apply 历史/趋势与 agent-plan 审计摘要 |
| `health` | 静态 per-CLI 代理行为知识库；`--refresh-health` 时附探测结果摘要 |
| `learn` | 活跃学习候选计数、服务归因和采样统计；域名默认隐藏；已被覆盖的候选不计入活跃数 |
| `capabilities` | 当前版本支持的只读/变更命令能力，包括 `agent-init` 接入模板、`agent-plan` 的 validate/execute 入口与可用 action 类型（含 `adopt-learned`） |
| `safety_rules` | agent 必须遵守的边界与安全规则 |

`profile.services` 是 agent 做出口判断的主要入口：

```json
{
  "openai": {
    "group": "AI-openai",
    "prefix": "AI",
    "egress": {"type": "group", "name": "手动选择", "group_type": "select", "auto_switch": false},
    "fallbacks": [{"type": "builtin", "name": "DIRECT"}],
    "egress_policy": {"stability": "required", "direct": "forbid"},
    "auto_switch_risk": false,
    "egress_policy_reasons": [],
    "egress_policy_violation": false
  }
}
```

如果 egress 是具体订阅节点，输出只会是 `{"type":"proxy-node","redacted":true}`，不会暴露节点名。`available_egress_groups` 只列客户端组及其类型，不列节点清单。`dangerous_exit_targets` 与 `direct_exit_targets` 分别给出自动切换和主 DIRECT 的结构化发现；它们只包含生成组、服务、内置 target、policy/enforcement 与目录 notes，不包含订阅节点名。

`egress_policy` 来自服务目录编译结果：`stability` 为 `required` 表示默认的稳定性硬要求，`preferred` 表示倾向固定出口，`optional` 表示明确允许自动切换；`direct` 为 `forbid` 表示默认禁止用 DIRECT 绕过受管代理路径，`warn` 只允许 warning 后显式直连，`allow` 是目录作者的明确 opt-in。`auto_switch_risk` 是事实层面信号：当前直接 egress/fallback 是否引用自动切换组；`egress_policy_reasons` 给出机器可读原因（当前为 `auto-switch` / `direct`），`egress_policy_violation` 是这些原因是否非空的策略判断。因此 optional 服务可能同时是 `auto_switch_risk: true` 与 `egress_policy_violation: false`；主 egress 为 DIRECT 的服务则通常会有 `direct` violation，除非目录明确允许。`build.meta.egress_policies` 同时给出本次 build 编译出的完整服务策略表。agent 应该用这些字段选择 `agent-plan` 的 mapping/target，而不是重新发明一套硬编码规则。

`build.coverage_diff` 是连续两次 build 的目录覆盖变化摘要：baseline 状态、服务新增/删除/变化计数、各服务 domain/process/ASN/CIDR/source 增删计数（不含具体值），以及 `service_removed` / `service_lost_all_domains` 这类确定性 alert。它故意不包含具体域名、进程、ASN 或 CIDR；完整 `coverage-diff.json` 可能保留曾被 adopt 的学习 host，属于POSIX 平台 0600 审计 artifact，agent 不应绕过这个 compact 字段直接读取，除非用户明确同意暴露详细目录变化数据。

`build.coverage.curation_conflicts` 是目录自洽审计的纯计数摘要：`duplicate_known_domains`（同一 host 被多个服务策展）、`shared_apex_overclaims`（策展共享基础设施 apex）、`alias_collisions`（alias 被多个服务声明）。三类都是确定性 bug，agent 应把计数报告给用户并指向本地 `coverage.json` 的 `conflicts.curation`；具体 host/alias 值不要贴进对话，除非用户明确要求，因为 adopted host 可能来自本机流量。

`build.coverage.sources` 是每个上游规则源的贡献矩阵紧凑版：`domain_rules` / `routed_domains` / `unrouted_domains` / `empty`。全部来自公开上游元数据，不含 host 或流量内容，agent 可以直接引用。`empty: true` 的来源意味着抓取失败或上游文件为空——这是确定性事实，值得报告给用户；`unrouted_domains` 高是来源覆盖宽度的固有属性（如 Loyalsoldier category-ai 包含共享基础设施），不是问题信号。完整的 per-source services 列表在 `coverage.json`，同样可以自由读取。

## runtime.trends

`runtime.trends` 是对 `runtime-history.jsonl` 的确定性聚合，schema 与 `ai-rulec runtime-trends` 相同。它只汇总最近有界窗口内的 `verified-apply` 事实，不做主观评分：

- `latest` / `status_counts` / `current_streak`：最近一次结果、窗口内状态分布、当前连续状态；
- `regressions` / `improvements` / `changed`：事件数、条目总数和按检查 id 的计数；`regressions.repeated` 列出重复退化的 canary id；
- `limitations`：核心未 reload、reload 被禁用等“证据不足”事件计数；
- `auto_rollback`：尝试、恢复成功、失败次数；
- `sources`：`manual` 与 `agent-plan` 来源归因；
- `alerts`：面向 agent 的短事实提示，例如最新失败、重复退化、回滚失败或证据不足比例过高。

趋势不包含 probe URL，只保留检查 id。agent 应把它当长期记忆使用：重复 regression 比单次成功/失败更能说明方案风险。需要不同窗口时可用只读命令 `ai-rulec runtime-trends --limit N --json`，不要直接读取或解析原始 history 文件。

## 脱敏边界

标准输出承诺：

- home 路径折叠为 `~`
- 不输出 external-controller secret
- 不输出订阅 URL、节点 server、具体节点名
- 不输出完整 `processPath`
- 不输出 runtime probe URL 或 backup 文件路径
- learned domain 属于用户流量元数据，默认只给计数和服务归因；明确 `--include-learned-domains` 才输出域名与进程 basename
- `coverage_diff` 只输出计数与 service alert，不输出完整 diff 中可能保留的域名/进程值
- `egress_policy.notes` 是服务目录作者写入的单行说明；它会原样进入上下文，目录中不应写节点名、账号、内网地址或凭证
- proxy URL 中如含 userinfo，输出前会脱敏

仍然可能包含的本地操作信息：profile 文件名、客户端策略组名、服务归属、计数、warning/error 文本、AI CLI 代理行为知识库。不要把输出原样转发给不可信第三方。

## 安全模型

这不是沙箱。ai-rulec 无法在技术上阻止一个有 shell 权限的本地 agent 绕过接口直接编辑文件；它提供的是一条更安全、可审计、可验证的标准路径。

agent 应遵守输出中的 `safety_rules`：

1. 不直接编辑 profile、provider、订阅、备份、services.yaml/catalog、adoption overlay 或 ai-rulec state。
2. 变更优先表达为 `agent-plan` JSON，并经 `agent-plan validate/execute` 走 backup、内核验证与 verified runtime；不要为了绕过校验直接编辑或执行任意 shell。learned-domain 采纳只能使用 `adopt-learned` action 中的精确已观察 host。
3. 不把 `url-test` / `fallback` / `load-balance` 当作长会话 AI 服务的最终出口，除非用户明确接受中途换 IP。
4. 不把上下文、原始 profile、订阅、controller secret、节点名或学习到的流量元数据发给第三方。

## 与其他命令的关系

- `status` 面向人，输出本地路径和诊断细节；`agent-context` 面向 agent，字段稳定且脱敏。
- `health` 是主动探测命令；`agent-context` 默认不主动联网，`--refresh-health` 才把健康结果纳入同一上下文。
- `learn` 面向人工审阅；`agent-context` 默认只暴露学习候选统计，避免 AI 无意识地扩散用户流量元数据。
- 学习候选的覆盖判定是读取时派生：catalog 因 adopt/人工编辑/rebuild 变化后，已覆盖 host 立即离开活跃队列（`candidate_count` / `service_counts` 只统计活跃候选，`covered_count` 单独计数），不等下一次采样。`days_since_last_seen` 是对观测时间戳的纯算术，不是衰减判断——旧候选是否仍然重要由人决定。
- `agent-plan` 是变更入口；`agent-context` 本身保持只读。两者配套时，AI 先读脱敏状态，再提交狭窄 JSON plan，由 ai-rulec 校验和执行。详见 [AGENT-PLAN.md](AGENT-PLAN.md)。
- `runtime-trends` 是同一趋势摘要的独立只读入口；`agent-context` 默认带最近 20 次窗口，standalone 命令适合调整 `--limit` 或指定 `--out`/`--meta`。
- `agent-init` 是接入入口：它把这套 context/plan 工作流渲染成 Claude Code / Codex skill、Gemini CLI context 片段或通用说明，避免每个 harness 各自重写安全边界。详见 [AGENT-INTEGRATION.md](AGENT-INTEGRATION.md)。
