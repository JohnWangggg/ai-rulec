# Service Packs

**Service Pack 是 ai-rulec 的输入单元，而不是一份“AI 专属规则表”。**

ai-rulec 的定位是编译器与生命周期层：把服务目录编译成多客户端规则、探针证据和可回滚产物。AI 只是第一个被编译的服务集合；开发者出口（GitHub、npm、PyPI、Docker、Hugging Face）是第二个。两者共用同一套目录、探针、门禁、缓存与 watch 逻辑，区别只在**编译哪些服务**和**代理组前缀**。

## 模型分层

| 层 | 位置 | 职责 |
|---|---|---|
| Pack 文件 | `config/packs/<id>.yaml`（内置副本在 `ai_rulec/data/packs/`） | 声明 `pack`、`display_name` 与该 pack 的 `services` |
| 注册表 | `config/packs.yaml` | 把 pack id 映射到显示名、组前缀、父组名和 pack 文件 |
| 编译产物 | `out/` | 仍然只有一套 catalog / coverage / provider / 配置，按 pack 选择服务与组名 |

一个 pack 不引入新的产物类型，也不引入新的应用路径。它只是给 `build` 一个服务集合与一个命名空间。

## Pack 文件

```yaml
pack: dev
display_name: 开发者出口
services:
  github:
    display_name: GitHub
    aliases: [github, gh]
    known_domains:
      - github.com
      - api.github.com
    known_processes: [git, gh]
    probes:                    # 可选；目前只有 dev pack 使用
      - type: http
        url: https://api.github.com/
        expect: [200]
      - type: command
        command: ["git", "ls-remote", "https://github.com/git/git.git", "HEAD"]
        timeout: 15
```

顶层键：

| 键 | 必填 | 含义 |
|---|---|---|
| `pack` | 是 | pack id，必须与注册表键一致 |
| `display_name` | 是 | 人类可读名称，用于报告 |
| `services` | 是 | 服务 id → 服务定义，形状与 `config/services.yaml` 相同 |

服务条目字段与 AI pack 完全一致：

| 字段 | 必填 | 用途 |
|---|---|---|
| `display_name` | 是 | 报告与文档中的名称 |
| `aliases` | 否 | 来源匹配、用户输入归一化 |
| `known_domains` | 是 | 编译为 `DOMAIN-SUFFIX` 规则 |
| `known_processes` | 否 | 编译为 `PROCESS-NAME` 规则（mihomo classical provider） |
| `probes` | 否 | 出口可达性检查；不参与规则文本生成 |

探针只支持两种形态：

| `type` | 键 | 说明 |
|---|---|---|
| `http` | `url`、`expect`（可选，默认 `[200]`） | 请求 URL，状态码命中 `expect` 即通过；`403` 常用来表示“可达但拒绝匿名访问” |
| `command` | `command`（argv 数组）、`timeout`（可选，秒） | 执行本地命令，退出码为 0 即通过；用于 HTTP 之外的协议验证 |

## 注册表：config/packs.yaml

```yaml
packs:
  ai:  {display_name: AI, prefix: AI, parent: AI, services: services.yaml}
  dev: {display_name: 开发者出口, prefix: DEV, parent: DEV, services: packs/dev.yaml}
```

| 键 | 含义 |
|---|---|
| `display_name` | pack 的展示名 |
| `prefix` | 代理组前缀，编译为 `<PREFIX>-<service>` |
| `parent` | 该 pack 唯一的父组名，成员是本 pack 的所有服务组 |
| `services` | pack 文件路径；相对 `config/` 解析 |

注册表的键就是 `--pack` 的取值。未出现在注册表中的名字是错误，不会静默回落到 AI。

## CLI

```bash
ai-rulec build                 # 等价于 --pack ai
ai-rulec build --pack ai       # 只编译 AI 服务
ai-rulec build --pack dev      # 只编译开发者出口
ai-rulec build --pack ai,dev   # 两个 pack 合并编译
```

| 调用 | 参与编译的服务 | 代理组 |
|---|---|---|
| 默认 / `--pack ai` | `config/services.yaml` | `AI-<service>` + 父组 `AI` |
| `--pack dev` | `config/packs/dev.yaml` | `DEV-<service>` + 父组 `DEV` |
| `--pack ai,dev` | 两者并集 | 两套组 + 两个父组 |

`--pack` 只影响本次构建的服务集合与组命名；它不新增输出目录，也不改变现有 `--out`、`--probe*`、`--formats` 等参数的语义。

## Dev pack 内置服务

| 服务 id | 显示名 | 主要域名 | 探针 |
|---|---|---|---|
| `github` | GitHub | `github.com`、`api.github.com`、`raw.githubusercontent.com` | `http`（`https://api.github.com/`，期望 200）+ `command`（`git ls-remote`） |
| `npm` | npm | `registry.npmjs.org`、`nodejs.org`、`registry.yarnpkg.com` | `http`（registry ping，期望 200） |
| `pypi` | PyPI | `pypi.org`、`files.pythonhosted.org` | `http`（`/pypi/pip/json`，期望 200） |
| `docker` | Docker Hub | `registry-1.docker.io`、`auth.docker.io`、`hub.docker.com` | `http`（`/v2/`，期望 **401**：匿名可达即正确） |
| `huggingface` | Hugging Face | `huggingface.co`、`cdn-lfs.huggingface.co`、`hf.co` | `http`（`/api/models?limit=1`，期望 200） |

探针是“这个出口能不能到”的证据，不是规则：规则文本仍来自 `known_domains` / `known_processes`，探针只用于服务级可达性检查。

## 合并编译的产物形状

`ai-rulec build --pack ai,dev` 的 `mihomo-config.yaml` 片段：

```yaml
proxy-groups:
  - name: AI-openai
    type: select
    proxies: [DIRECT]
  - name: AI-anthropic
    type: select
    proxies: [DIRECT]
  # … 其余 AI 服务组
  - name: AI
    type: select
    proxies: [AI-openai, AI-anthropic, DIRECT]
  - name: DEV-github
    type: select
    proxies: [DIRECT]
  - name: DEV-npm
    type: select
    proxies: [DIRECT]
  # … 其余 dev 服务组
  - name: DEV
    type: select
    proxies: [DEV-github, DEV-npm, DIRECT]

rules:
  - RULE-SET,openai,AI-openai
  - RULE-SET,anthropic,AI-anthropic
  - RULE-SET,github,DEV-github
  - RULE-SET,npm,DEV-npm
  - MATCH,DIRECT
```

每个服务仍然对应一组 provider（域名 + classical/进程），provider 名就是服务 id；`RULE-SET,<service>,<PREFIX>-<service>` 把 provider 接到服务组，父组把服务组收拢成一个可整体切换的出口。合并时先列 AI 组，再列 dev 组，最后是各自父组。

## Pack 不改变什么

- **不改变 apply 语义**：仍然是整份 profile 的写入/备份/回滚流程。
- **不改变缓存语义**：provider 缓存与 hashed 路径的同步逻辑不变。
- **不改变 watch 语义**：watch 比较的仍是同一份产物集合。
- **不改变门禁与格式**：探针门禁、strict/raw、mihomo/sing-box/Surge 输出规则不变。

它改变的只有两件事：本次编译哪些 service，以及组名前缀与父组名。

## 限制

| 限制 | 后果 | 规避 |
|---|---|---|
| 服务 id 全局唯一 | `ai` 与 `dev` 不能各有一个 `github`；后加载者冲突即报错 | 合并前重命名，或只在单 pack 中使用该 id |
| provider 名 = 服务 id | 不能在 pack 内单独改 provider 名 | 改服务 id，而不是加别名 |
| 一个 pack 一个父组 | 无法在 pack 内做二级分组 | 需要更细的出口策略时拆成两个 pack |
| 混合 pack 增加组数 | 组数 = 服务数 + pack 数；客户端 UI 变长 | 只编译实际使用的 pack |

## 相关文件

- `config/services.yaml`：AI pack 的服务目录。
- `config/packs/dev.yaml`：dev pack 的服务目录与探针。
- `config/packs.yaml`：pack 注册表。
- `ai_rulec/data/packs/`：随包分发的内置 pack 副本。
