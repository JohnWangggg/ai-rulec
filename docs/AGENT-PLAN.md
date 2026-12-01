# agent-plan：本地 AI 提交计划，ai-rulec 校验并执行

`agent-context` 回答「当前状态是什么」；`agent-plan` 回答「这个本地 AI 提出的变更能不能被证明是形状正确、边界安全、可回滚的」。它不是通用自动化引擎，也不会执行 AI 写出的 shell 命令；v1 只接受一个非常小的、显式建模的动作集合。要把这套约束接入 Claude Code / Codex / Gemini CLI 的常驻上下文，见 [AGENT-INTEGRATION.md](AGENT-INTEGRATION.md)。

## 用法

```bash
ai-rulec agent-plan validate plan.json --latest
ai-rulec agent-plan execute plan.json --latest --dry-run
ai-rulec agent-plan execute plan.json --latest --yes
```

也可以用 `--profile PATH` 代替 `--latest`；`--meta` 默认可从最近 build/out 解析。输出永远是 JSON，适合本地 agent 或 harness 直接消费。

- `validate` 只做静态与目标 profile 校验，不改文件、不做运行时探测；合法时退出码 0，非法时退出码 1。
- `execute` 默认就是 dry-run；`--dry-run` 只是把这个默认写明确。只有显式 `--yes` 才会真实变更。
- `--yes` 与 `--dry-run` 互斥。
- 真实执行失败、或 verified runtime 出现 regression 时退出码为 1；即使自动回滚已经成功，退出码仍为 1，因为这次 AI 方案本身不可接受。

## plan schema v1

```json
{
  "schema_version": 1,
  "kind": "ai-rulec-plan",
  "summary": "pin openai to the manual stable exit",
  "actions": [
    {
      "type": "apply",
      "mapping": {
        "openai": "手动选择"
      },
      "verify_runtime": true,
      "auto_rollback": true
    }
  ]
}
```

顶层只允许 `schema_version`、`kind`、`summary`、`actions`。v1 每张 plan **只能有一个 action**。JSON 对象里的重复 key 会被拒绝，避免人与解析器看到的对象不一致。

### `apply`

允许字段：`type`、`mapping`、`target`、`verify_runtime`、`auto_rollback`。

- `mapping` 是 `service -> egress group`；service 必须存在于当前 `mihomo-meta.yaml` 对应的 build 中，并且必须小写。
- `target` 只给「未出现在 `mapping` 中、且生成组尚不存在或仍是旧 `DIRECT`/空配置」的服务一个默认出口；`mapping` 优先。为了保留人的手工选择，已经存在且有非 `DIRECT` egress 的生成组在 re-apply 时继续保留原 egress，只有显式 `mapping` 才保证覆盖该服务。
- `mapping` 与 `target` 至少要有一个。
- `verify_runtime` 默认且必须为 `true`：真实执行时按 verified apply 做改动前后 canary 对比；显式传 `false` 会被拒绝。如果 operator 明确接受未验证变更，可以人工直接使用 `apply`；agent-plan 不提供这条绕过路径。真实执行还要求本机 `mihomo` 校验二进制可用；缺失时在 probing/backup/mutation 之前直接失败。
- `auto_rollback` 默认 `true`：出现 regression 时优先恢复本次刚创建的备份。
- v1 不允许自定义 runtime canary；默认使用 generate204、普通海外网页、Claude trace、国内网页这组小样本。

egress 校验故意收窄：

- 允许目标 profile 中存在的 `select` 组，或内建 `DIRECT`。
- 拒绝不存在的组。
- 拒绝具体订阅节点；AI 应选择一个人工/客户端维护的 `select` 组，而不是把节点名写进计划。
- 对 `url-test` / `fallback` / `load-balance` 组读取服务的 `egress_policy.stability`：`required` 拒绝，`preferred` warning 后允许，`optional` 允许；缺省策略是 `required`。
- 拒绝 ai-rulec 生成组保留前缀（如 `AI`、`AI-openai`），避免自引用或接管生成层。
- 拒绝包含 shell-like/control token 的 service 或 egress 字符串；plan 的任何字段都不会被拼进 shell 执行。
- 如果未显式传 `target` 且会让 ai-rulec 自动推断到自动切换组，按所有实际受影响服务中最严格的策略判断：任一 `required` 受影响则校验失败，只有 `preferred` 则 warning，全部 `optional` 才允许。这里的「实际受影响」不含已经保留非 `DIRECT` 出口的既有生成组。显式 `target` 同样只作用于未 mapping 且会真正继承 target 的服务；因此可以把 required 服务逐项 pin 到手动组，同时让 optional 下载类服务继承自动切换 target。
- 对本次 plan 不改写、但既有生成组已经保留的自动切换出口，校验会按服务策略给出 warning 而不是硬失败：它能提醒 agent 不要把「plan 合法」误读成「profile 完全没有出口风险」，又不会因为无关局部变更强制要求一次修完整份 profile。
- 校验只看目标组本身的类型；如果一个 `select` 组内部又嵌套自动切换组，v1 仍无法静态证明最终出口不会漂移。

### `doctor`

```json
{"type": "doctor", "fix": true}
```

修复 mihomo provider cache。`fix` 默认 `true`；`fix: false` 是只读检查，但在 `execute` 中仍遵循 dry-run/`--yes` 的统一执行模型。

### `rollback`

```json
{"type": "rollback", "restore_rules": true}
```

恢复目标 profile 最近一份 ai-rulec 备份；`restore_rules` 默认 `true`。plan 不接受备份路径，避免 AI 任意选择文件来源；恢复后真实执行会尝试 reload core。

## 执行结果与隐私边界

`execute` 输出是面向 agent 的摘要，不照搬内部 apply/doctor/rollback 原始报告：

- 不输出具体 backup 文件路径，也不输出精确 rollback shell 命令；YAML/mihomo 等多行解析或校验错误只保留首行/位置摘要，不回显可能包含节点名或 secret 的 profile 摘录。
- runtime 只输出状态、regression/improvement id 与计数，不输出 probe URL 或完整样本。
- home 路径折叠为 `~`；非 home 的显式 profile 路径仍可能作为本地操作上下文出现。
- 每次成功解析的 `execute` 调用（包括 dry-run、validation/action 失败与真实执行）都会向本地 `agent-plan-history.jsonl` 追加 `type: agent-plan` 归因记录，包含 plan summary、action、mapping/target、mode 与结果摘要；verified apply 还会另外向 `runtime-history.jsonl` 写入带前后样本的 `type: verified-apply` 记录，并标记 `source: agent-plan`，用于事后归因与趋势分析；`ai-rulec runtime-trends --json` 和 `agent-context` 的 `runtime.trends` 会把这些记录聚合成重复 regression、rollback 结果和来源计数。两个文件都位于 meta 所在目录，POSIX 平台权限为 0600。

这张边界不是沙箱：有 shell 权限的 agent 仍然可以绕过 ai-rulec 直接改文件。`agent-plan` 的价值在于提供一条更窄、可审计、可验证、可回滚的标准路径；harness 或用户也更容易审查一张 JSON plan，而不是审查任意 shell 片段。

## v1 明确不做的事

- 不执行 shell、Python、AppleScript 或任意外部命令。
- 不修改 `services.yaml` / catalog，也不自动采纳 learned domains。
- 不创建、删除或重命名客户端策略组。
- 不允许一张 plan 串多个 mutation；失败事务语义先保持简单。
- 不建模或验证“住宅 IP / 支付出口 / 地区风控”这类当前无法本地证明的属性；egress policy v1 只判断中途换出口 IP 的稳定性要求。
- 不承诺恢复客户端外部状态；rollback 只恢复 ai-rulec 写入的 profile/rules 备份。
- 不做账号安全证明；runtime regression 只是小样本网络回归证据。
