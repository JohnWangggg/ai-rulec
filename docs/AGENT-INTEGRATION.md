# agent-init：把 ai-rulec 控制平面接入本地 AI agent

`agent-context` 和 `agent-plan` 已经提供控制平面能力；`agent-init` 解决的是接入层问题：给 Claude Code、Codex、Gemini CLI 或其他本地 agent 生成一份明确的操作说明，让它们知道必须走「context → plan → validate → dry-run → 用户批准 → execute」这条路径，而不是自己翻订阅、编辑 profile 或执行任意 shell。

`agent-init` 只生成说明文件。它不会猜测当前项目是否可信，也不会自动覆盖各 harness 已有的 memory / skill 文件；把文件放到哪里仍由用户显式决定。

## 用法

```bash
# 打印到 stdout，适合检查内容或接入自己的 harness
ai-rulec agent-init --for generic

# Claude Code skill
ai-rulec agent-init --for claude-code --output ~/.claude/skills/ai-rulec/SKILL.md

# Codex skill
ai-rulec agent-init --for codex --output ~/.codex/skills/ai-rulec/SKILL.md

# Gemini CLI context fragment
ai-rulec agent-init --for gemini-cli --output ./AI-RULEC-GEMINI.md

# 已存在时显式覆盖
ai-rulec agent-init --for claude-code --output ~/.claude/skills/ai-rulec/SKILL.md --force
```

`--output` 可以是文件路径；如果它是已存在目录，或以路径分隔符结尾，则使用目标默认文件名：

| target | 默认文件名 | 形态 |
|---|---|---|
| `claude-code` | `SKILL.md` | 带 Claude skill frontmatter |
| `codex` | `SKILL.md` | 带 Codex skill frontmatter |
| `gemini-cli` | `AI-RULEC-GEMINI.md` | Gemini context 片段 |
| `generic` | `AI-RULEC.md` | 通用 Markdown 说明 |

`--json` 会在写文件模式输出机器可读的报告；stdout 渲染模式始终只输出说明文档本身，方便管道和重定向。

## Claude Code

用户级安装：

```bash
ai-rulec agent-init --for claude-code \
  --output ~/.claude/skills/ai-rulec/SKILL.md
```

项目级安装：

```bash
ai-rulec agent-init --for claude-code \
  --output .claude/skills/ai-rulec/SKILL.md
```

生成文件包含 `name` / `description` frontmatter，并把 ai-rulec 的 workflow 与硬边界写进 skill 正文。它故意不设置 `allowed-tools` 预授权：即使只读 context 也可能包含本地流量元数据，而 `--yes` mutation 必须同时经过 Claude Code 正常权限提示与用户的明确批准。

## Codex

用户级安装：

```bash
ai-rulec agent-init --for codex \
  --output ~/.codex/skills/ai-rulec/SKILL.md
```

Codex 版本正文工作流保持一致，也同样不预授权任何 shell 工具；是否允许命令执行由 Codex 自身权限机制控制。

## Gemini CLI

Gemini CLI 使用层级化的 `GEMINI.md` context 文件（全局 `~/.gemini/GEMINI.md`、项目/父目录/子目录 `GEMINI.md`）。ai-rulec 不会自动合并或覆盖这些文件，因为它们是用户已有记忆入口。

先生成片段：

```bash
ai-rulec agent-init --for gemini-cli --output ./AI-RULEC-GEMINI.md
```

然后人工把片段合并进项目 `GEMINI.md` 或 `~/.gemini/GEMINI.md`。是否合并、合并到哪一层由用户决定。

## 生成的 agent 必须遵守的核心流程

生成的说明要求 agent：

1. 先运行 `ai-rulec agent-context --latest` 读取脱敏上下文。
2. 使用 `runtime.trends` 作为长期记忆；需要不同窗口时可用只读 `ai-rulec runtime-trends --json`，不要直接读取原始 history。使用 `build.coverage_diff` 判断连续 build 的目录覆盖变化，不要直接读取完整 `coverage-diff.json`，除非用户明确同意暴露详细目录变化数据。`build.coverage.curation_conflicts` 只给 curation bug 计数；具体 host/alias 值在本地 `coverage.json` 的 `conflicts.curation`，不要贴进对话，除非用户明确要求。
3. 需要主动网络健康证据时才使用 `--refresh-health`。
4. 不默认使用 `--include-learned-domains`，因为学习域名属于用户流量元数据。
5. 变更必须写成 schema v1 `ai-rulec-plan` JSON。
6. 只能使用当前 context 中存在的服务名与出口组；不能写具体订阅节点；`DIRECT` 只在服务 `egress_policy.direct` 明确允许时可用。
7. 必须先 `agent-plan validate`。
8. 必须再 `agent-plan execute --dry-run` 预览。
9. 只有用户明确批准同一张 plan 后，才能 `execute --yes`。
10. validation 失败只能修改 plan，不能绕过 ai-rulec 直接编辑文件或执行自造 shell。
11. 不关闭 verified runtime 或 auto-rollback。
12. learned-domain 闭环只能使用 `adopt-learned`：域名必须是 learner 当前观察到的精确 host，不能 invent、不能 apex widening、不能手动编辑 services.yaml/catalog/overlay。

## 边界

这层集成不是沙箱，也不能阻止有 shell 权限的 agent 无视说明。它的价值在于：

- 给 agent 一条明确、稳定、可审计的标准路径；
- 让用户和 harness 能审查一张 JSON plan，而不是审查任意 shell；
- 把验证、备份、reload、runtime regression 与 rollback 统一到 ai-rulec；
- 避免每个 agent 各自发明一套网络修复方法。

因此它适合与 Claude Code / Codex / Gemini CLI 自己的权限确认机制一起使用，而不是替代这些机制。
