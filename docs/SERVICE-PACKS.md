# Service Packs

**Service Pack 是 ai-rulec 的输入单元，而不是一份“AI 专属规则表”。**

ai-rulec 的定位是编译器与生命周期层：把服务目录编译成多客户端规则、探针证据和可回滚产物。AI 只是第一个被编译的服务集合；开发者出口（GitHub、GitLab、npm、PyPI、Docker、Hugging Face、crates.io、Maven Central、Go Module Proxy、NuGet、RubyGems、Homebrew）是第二个。两者共用同一套目录、探针、门禁、缓存与 watch 逻辑，区别只在**编译哪些服务**和**代理组前缀**。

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
| `known_processes` | 否 | 编译为 `PROCESS-NAME` 规则（mihomo classical provider）；同时作为 `learn` 的进程归因证据 |
| `probes` | 否 | 出口可达性检查；不参与规则文本生成 |

`PROCESS-NAME` 是进程级规则，不按目的域名收窄：可执行名命中后，该进程的所有连接都会按对应规则组处理。dev pack 为保持同一工具链出口一致有意使用它；自定义服务应优先写精确 CLI 可执行名，谨慎加入 `node` 这类共享运行时。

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
| `gitlab` | GitLab | `gitlab.com` | `http`（`/api/v4/version`，期望 **401**：匿名可达即正确）+ `command`（`git ls-remote`，可选） |
| `npm` | npm | `registry.npmjs.org`、`nodejs.org`、`registry.yarnpkg.com` | `http`（registry ping，期望 200） |
| `pypi` | PyPI | `pypi.org`、`files.pythonhosted.org` | `http`（`/pypi/pip/json`，期望 200） |
| `docker` | Docker Hub | `registry-1.docker.io`、`auth.docker.io`、`hub.docker.com` | `http`（`/v2/`，期望 **401**：匿名可达即正确） |
| `huggingface` | Hugging Face | `huggingface.co`、`cdn-lfs.huggingface.co`、`hf.co` | `http`（`/api/models?limit=1`，期望 200） |
| `crates` | crates.io / Rust | `crates.io`、`static.crates.io`、`index.crates.io`、`static.rust-lang.org` | `http`（sparse index `config.json`，期望 200）+ `http`（rustup channel manifest）+ `command`（`cargo search`，可选） |
| `maven` | Maven Central | `repo.maven.apache.org`、`repo1.maven.org`、`plugins.gradle.org` | `http`（`/maven2/` 目录页，期望 200） |
| `goproxy` | Go Module Proxy | `proxy.golang.org`、`sum.golang.org`、`go.dev`、`golang.org` | `http`（`proxy.golang.org/.../@latest`，期望 200） |
| `nuget` | NuGet | `nuget.org`、`api.nuget.org`、`globalcdn.nuget.org` | `http`（`/v3/index.json`，期望 200） |
| `rubygems` | RubyGems | `rubygems.org`、`index.rubygems.org` | `http`（`/api/v1/gems/rake.json`，期望 200） |
| `homebrew` | Homebrew | `formulae.brew.sh`、`ghcr.io` | `http`（formula JSON API，期望 200）+ `http`（`ghcr.io/v2/`，期望 **401**） |

### 域名归属取舍

- **`ghcr.io` 归 `homebrew`，不归 `github`**：ghcr.io 是 GitHub Container Registry，但 brew 的 bottle 全部经 ghcr.io 分发，是开发机上最高频的 ghcr 流量来源；而 `github` 服务的定位是 git/网页/API 出口。把 `ghcr.io` 放进任一方都会造成“另一半”流量漏出，选择 homebrew 是因为 docker 用户拉取 ghcr 镜像时通常已有自己的 registry 出口策略。域名只能归属一个服务（重复会生成重复规则），这是刻意的单选。
- **`git` 进程同时出现在 `github` 与 `gitlab`**：进程规则无法按目的地区分，`git` 操作无论连哪个托管方都走同一出口语义，重复是有意的；`PROCESS-NAME,git` 在合并编译时会出现在两个 provider 中，客户端匹配结果一致（都走 DEV 父组之下的出口），不构成冲突。
- **`plugins.gradle.org` 归 `maven`**：它是 Gradle Plugin Portal 而非 Maven Central，但 Gradle 构建对两者的依赖解析是同一个出口语义，进程名单里又有 `gradle`，因此并入 `maven` 服务而不是单建服务。
- **mirrors 不在范围**：`crates`/`maven`/`homebrew` 等均未纳入各地区镜像（如 tuna、aliyun），镜像由用户本地环境选择，不属于“主流工具链官方出口”。
- `golang.org` 同时是 Go 官网与 `golang.org/x/...` 模块的 meta-import 主机，归入 `goproxy`；`go.dev` 是官方下载与文档域。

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
