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
    egress_policy:             # 可选；缺省等同 stability: required + direct: forbid
      stability: required
      notes: Account, Git and SSH sessions should not change exit IP mid-operation.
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
| `egress_policy` | 否 | 服务级出口策略；缺省为 `stability: required` + `direct: forbid` |
| `probes` | 否 | 出口可达性检查；不参与规则文本生成 |

`known_domains` 仍是人工策展的权威目录。`agent-plan adopt-learned` 不会编辑这些 YAML；它把已验证采纳的精确 host 写入 build 目录的 `adopted-domains.json`，后续 `build` 在内存中把该 overlay 合并进对应现有 service 的 `known_domains`，再按同一条 catalog/emit 链编译。overlay 不能创建新 service/pack，不能放宽到 apex，也不能替代人工审查是否应该长期迁入 YAML。

### curation 自洽性约束

`build` 会对服务目录本身做确定性自洽审计，结果写入 `coverage.json` 的 `conflicts.curation`，`verify` 按计数 warning、build JSON 报告与 `agent-context` 只暴露计数。三类 finding 都没有合法解释（与 copilot/openai 这类生态基础设施共享造成的 `multi_service` / `hint_domain_mismatch` 有本质区别，后者是固有歧义，不作为 curation 违规）：

| finding | 含义 | 为什么一定是 bug |
|---|---|---|
| `duplicate_known_domains` | 同一个规范化 host 出现在多个服务的 `known_domains` | 归属取决于迭代顺序，路由只会命中一个服务，另一条的策展意图静默丢失 |
| `shared_apex_overclaims` | 策展了共享基础设施 apex（如 `sentry.io`） | 会把所有无关租户的流量都划进该服务；租户级 host（如 `o1.ingest.sentry.io`）才是合法策展 |
| `alias_collisions` | 同一个 alias（含服务 id 本身）被多个服务声明 | 来源匹配与用户输入归一化结果不确定 |

已知有意为之的重复不算冲突：同一个进程名可以属于多个服务（`git` 同时服务 github/gitlab），alias 在同一服务内重复无害。curation 值可能包含经 adopt 进入 `known_domains` 的学习 host，因此具体 host/alias 只留在本地 `coverage.json`，agent 面向的表面只给计数。

### 服务级 egress policy

`egress_policy` v2 的原则是：**只把 ai-rulec 能在本地验证的维度变成 hard rule**；无法可靠验证的风险维度只能写成 advisory/notes，不能伪装成已经执行的机器策略。当前 hard-verifiable 子集有两个静态可判定维度：长会话中途换出口 IP（`stability`）与是否允许绕过代理直连（`direct`）。

```yaml
egress_policy:
  stability: required   # required | preferred | optional；缺省 required
  direct: forbid        # forbid | warn | allow；缺省 forbid
  notes: 单行说明，最多 300 字符；会进入 agent-context，不要写秘密
```

| `stability` | 语义 | 自动切换组（`url-test` / `fallback` / `load-balance` / sing-box `urltest`） |
|---|---|---|
| `required` | 默认；长会话/账号/风控敏感服务必须保持出口稳定 | `agent-plan` 拒绝；`apply` / `status` / `verify` 报告违规 warning |
| `preferred` | 可用性可让步，但仍偏向固定出口 | `agent-plan` warning 后允许；人工表面仍 warning |
| `optional` | 明确允许为了可用性自动切换，例如大文件下载 | 不作为危险出口发现；`agent-plan` 允许 |

| `direct` | 语义 | 主 egress 为 `DIRECT` 时 |
|---|---|---|
| `forbid` | 默认；不允许 agent 把服务绕过受管代理路径 | `agent-plan` 拒绝；`apply` / `watch` / `status` 报告 warning |
| `warn` | 直连可能有合理场景，但必须显式审阅 | `agent-plan` warning 后允许；`apply` / `watch` / `status` warning |
| `allow` | 目录作者明确允许该服务直连 | 不作为违规发现；`agent-plan` 允许 |

`direct` 只判断生成服务组的**主 egress**（`proxies` 第一项）。ai-rulec 在每个 selector 尾部保留的人工 `DIRECT` fallback 是显式逃生口，不会仅因为出现在 fallback 列表就被判违规；但如果主 egress 本身就是 `DIRECT`，规则事实上不再走受管代理路径，默认必须拒绝 agent 静默这样配置。

缺省为 `required + forbid` 是保守设计：现有服务与自定义服务不需要迁移，只有明确知道可接受自动切换或直连的服务才应 opt down/opt in。`notes` 是解释性元数据，不影响匹配；它会随编译产物与 `agent-context` 暴露给本地 agent，所以不要写节点名、账号、内网地址或凭证。

编译后，规范化策略会进入 `coverage.json` 的 service summary 与 `mihomo-meta.yaml` 的 `x-ai-rulec-egress-policies` 扩展字段；`mihomo-config.yaml` 不携带该扩展，避免把 ai-rulec 元数据交给核心解析。`verify` 暴露编译后的策略 schema；`apply` / `watch` / `status` / `agent-plan` / `agent-context` 在真实 profile 语义上执行同一模型，而不是各自硬编码“AI 一律不能自动切换/不能直连”。artifact 中 solo `DIRECT` 是 apply 前模板占位符，因此 verify 不把它当作部署违规，否则每个正常 build 都会产生噪音。

v2 的边界也刻意保持明确：

- **hard-verifiable**：当前只有 `stability` 与 `direct`，因为两者都能从本地生成组/profile 静态判定，并能对 agent-plan 做一致的 hard reject。
- **advisory-only**：住宅/机房 IP、支付或账号风控敏感度、服务实际容忍度、延迟/带宽预算等目前没有可靠、隐私安全且可复现的本地判定证据；只能写在 `notes` 或文档中，不参与 hard reject。
- **本里程碑不建模**：DNS 泄露、IPv6 泄露、timezone/locale 一致性、跨服务同出口/隔离、节点 UDP/QUIC 能力、多域名 exit consistency。它们是真实风险，但多数是全局网络卫生或需要运行时 probe/controller 证据；在证据链接入 verified runtime 前，不把字段塞进 per-service egress policy 假装已经执行。

内置 dev pack 的初版取向：`github` / `gitlab` 为 `required`；多数包仓库为 `preferred`；`docker` / `huggingface` 的大文件下载为 `optional`。AI pack 未逐项重复声明，因此全部按缺省 `required + forbid` 编译。

### coverage diff：连续 build 的覆盖变化审计

`build` 在覆盖写入新的 `coverage.json` 前，会先读取同一个 out 目录里上一版有效 schema v1 coverage，并写出 `coverage-diff.json`。第一次 build 的 baseline 是 `missing`；coverage 缺失、 malformed 或 schema 不支持时是 `invalid`。diff 只比较稳定的集合字段：`domains`、`processes`、`ip_asns`、`ip_cidrs`、`sources`，顺序和 `generated_at` 不算变化。

完整 diff artifact 包含每个新增、删除或已修改服务的 added/removed 值，用于本地审计上游或目录输入到底删掉了什么；`totals.services.changed` 只统计前后都存在的修改服务，新增/删除服务分别计数。它可能保留曾经被 `adopt-learned` 采纳、后来又移除的学习 host，因此在 POSIX 平台权限为 0600。`build` JSON 报告、`verify` 与 `agent-context` 只暴露 compact 摘要（总量与各服务计数、baseline、service alert），不暴露这些值。

v1 只有两个确定性 alert：`service_removed`（服务从 catalog 消失）与 `service_lost_all_domains`（服务此前有域名、现在一个都没有）。它不发明质量评分，也不把一次大比例增删武断判成错误；是否接受变化仍取决于来源审查与人工/agent 判断。baseline 为 `invalid` 时 `verify` 会 warning，因为这次无法证明覆盖没有倒退。`coverage-diff.json` 每次 build 都会被下一次对比覆盖，因此它回答的是“这次 build 相对上一版发生了什么”，不是长期历史数据库。

`PROCESS-NAME` 本身是进程级规则，不按目的域名收窄：一旦规则被评估到且可执行名命中，该连接就按对应规则组处理。ai-rulec 的 mihomo 产物刻意让所有服务的精确域名先评估，因此进程规则实际表现为“域名未覆盖后的进程级兜底”；在这个兜底范围内，该进程去往未知目的地的所有连接都会命中。dev pack 为保持同一工具链出口一致有意使用它；自定义服务应优先写精确 CLI 可执行名，谨慎加入 `node` 这类共享运行时。

mihomo 的进程匹配还有两个容易误解的语义：`PROCESS-NAME` 使用大小写不敏感的精确匹配；`strict` 模式不是启动时静态扫描规则表，而是**进程规则被实际评估到时才查询进程**，且每条连接只尝试一次。sing-box 与 Surge 的 `process_name` / `PROCESS-NAME` 都是大小写敏感精确匹配，因此同一份目录里有意义地保留 `ChatGPT` / `chatgpt` / `.exe` 变体；不要为了 mihomo 的 EqualFold 提前去重。ai-rulec 的 mihomo 产物先把所有服务的 domain provider 评估完，再评估 classical provider（其中含进程/ASN/CIDR），所以已被域名精确覆盖的连接可能根本没有 `process` 字段；继续下坠的未知连接反而会触发查询，正好为 `learn` 提供漏网证据。`find-process-mode: off` 会让进程规则与进程证据都失效，`always` 更完整但有额外查询成本。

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
- **`git` 进程同时出现在 `github` 与 `gitlab`**：这是面向“未知 git 主机也保持 DEV 出口语义”的宽松兜底，不是精确服务归因。mihomo 产物现在先评估所有域名、再评估进程规则，因此 `gitlab.com` 会先命中 `gitlab-domain`，不会再被排在前面的 `PROCESS-NAME,git` / `github` 抢走；但若目的地不在任何服务域名表内，进程规则仍按 provider 顺序命中，不能把先命中的 github/gitlab 当作真实托管方证据。sing-box、Surge、Tower 与 FlClash 输出目前仍是合并 classical 规则集顺序评估，跨服务共享进程名时尤其不要依赖先后顺序表达精确语义。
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
  # 第一阶段：所有服务的域名集合，避免后续 broad 进程规则抢占精确域名
  - RULE-SET,openai-domain,AI-openai
  - RULE-SET,anthropic-domain,AI-anthropic
  - RULE-SET,github-domain,DEV-github
  - RULE-SET,npm-domain,DEV-npm
  # 第二阶段：classical 集合（域名 + PROCESS-NAME + ASN/CIDR）
  - RULE-SET,openai,AI-openai
  - RULE-SET,anthropic,AI-anthropic
  - RULE-SET,github,DEV-github
  - RULE-SET,npm,DEV-npm
  - MATCH,DIRECT
```

每个服务对应两个 mihomo provider：`<service>-domain` 是 behavior=domain 的纯域名集合，`<service>` 是 behavior=classical 的完整集合。两阶段顺序让更具体的域名证据先赢；只有域名全部未命中时才进入进程/ASN/CIDR 兜底。父组把服务组收拢成一个可整体切换的出口。合并时先列 AI 组，再列 dev 组，最后是各自父组。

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
