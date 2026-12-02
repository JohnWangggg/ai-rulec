# Changelog

## [Unreleased]

## [0.28.1] - 2026-12-02

### Fixed

- **失效证据重估：规则演进前入库的噪声候选自动离开审查队列**：归因规则修复（短 alias 点分标签、协议 token 块名单）只影响新观察——此前已入库的噪声候选（真实队列中 7/11，含 count 235 的 `weblog.cdn-go.cn`）仍会永久占位，只能逐一手动 dismiss。现在 `annotate_candidates` 在读取时对纯品牌证据候选做确定性重估：当前规则下证据不可复现的候选标记 `stale_evidence` 并离开活跃队列（与 covered 同一读取时派生哲学）；进程证据与采样时的观察历史绑定、无法诚实重导，不做重估。`learn` CLI、本地控制台、agent-context 三消费面一致分离 stale 计数。真实数据验证：7 个噪声候选全部正确离场，活跃队列 11→3。修正两个不真实测试夹具（品牌候选必须能真实复现品牌证据），新增 3 项重估回归测试。

- **学习归因噪声治理：短 alias 只匹配点分标签，协议通用 token 不作品牌证据**：真实候选队列测量（11 个候选中 8 个噪声）暴露两类系统性误归因。其一，`weblog.cdn-go.cn` / `tam.cdn-go.cn`（count 235/25，队列最高频）因连字符被当作词边界而命中 golang 的 `go` alias——但 `cdn-go` 是 CDN 厂商的复合品牌词，连字符是词的一部分而非边界；短 alias（<5 字符）现在只匹配完整点分标签（`go.example.com` 仍命中，`cdn-go.cn` 不再命中），长 alias 子串规则不受影响。其二，`mcp` 作为 anthropic alias 会把所有厂商的 MCP 服务器子域（`mcp.exa.ai`、`mcp.context7.com` 等）误归到 anthropic——`mcp.*` 是全生态的 MCP 服务约定子域，不携带品牌信号；新增 `_BRAND_EVIDENCE_BLOCKLIST`（与既有 `_PROCESS_ONLY_BLOCKLIST` 同一模式），其中 token 永不作为品牌证据，进程证据不受影响仍可独立归因。`gh.baival.xx.kg` 这类第三方镜像属真实模糊情况，按设计留在队列由人判断。既有候选不 retroactive 清理，可手动 dismiss。新增 4 项真实数据回归测试。


## [0.28.0] - 2026-12-01

### Added

- **配置覆盖第三级位置与文档收尾（AUDIT.md 张力 1/3/4 关闭）**：`defaults.resolve()` 新增 `<用户状态目录>/config/*.yaml` 覆盖位置——此前 pip 安装用户的自定义配置只在恰好处于含 `config/` 的目录运行时才生效，脱离仓库后没有与 CWD 无关的稳定覆盖点。优先级链：显式路径 > 项目目录 `config/`（仓库工作流）> 用户状态目录 > 包内置，四级均有回归测试，测试用 `AI_RULEC_STATE` 隔离防开发机真实配置泄漏。README 新增「自定义服务与 Agent」小节——如实描述整文件替换语义（非增量合并）与复制-编辑流程，最小示例经 `build_catalog` 真实管道端到端验证；标语与定位表述诚实收敛为「FlClash/mihomo 一等公民完整生命周期 + sing-box/Surge/Tower 同源规则编译与补丁」。张力 3（`--redistributable-only` 与许可证元数据）核对为此前已实现，审计文档状态全部同步。

- **平台与打包硬化：`ai-rulec fetch-sources` 内置子命令，消除三份拉源实现与 git/bash 依赖**：此前 pip 用户无完整首跑路径——README 要求运行只存在于仓库的 `scripts/fetch_sources.sh`（bash + git），`install.ps1` 里另有一份需手工保持同步的 PowerShell 镜像实现（AUDIT.md 张力 2 记录的漂移风险）。现在拉取逻辑作为纯 Python 模块 `ai_rulec/fetch_sources.py` 随包分发：5 个上游仓库改用 GitHub tarball 下载（无需 git，commit provenance 从 codeload 重定向 URL 提取并写入 `.ai-rulec-fetch.json`，`lock.json` provenance 链不降级），9 个单文件原子落盘，tarball 解压做路径穿越防护且 top-level 前缀剥离。逐条增量语义保留：已存在的来源（含既有 git clone）跳过，`--force` 重拉。`install.command` / `install.sh` / `install.ps1` 统一改为调用该 CLI，PowerShell 镜像实现整体删除；`scripts/fetch_sources.sh` 转为转发包装器。Windows 前置依赖不再包含 Git for Windows，Linux 不再需要 bash/curl。新增 tarball 提取、provenance marker、跳过/强制语义、路径穿越防护与失败报告回归测试。

## [0.27.0] - 2026-12-01

### Added

- **学习闭环修复：已覆盖候选立即离开审查队列**：此前 `adopt-learned` 采纳或人工手动覆盖的 host 永远留在学习候选队列——UI 仍按 count 展示、agent-context 仍计入 service_counts，只有 snippet 防御性过滤，闭环在审查面上 visibly 泄漏。现在覆盖判定统一为**读取时派生**：`learn.annotate_candidates` 用有效 catalog（curated + adoption overlay 合并，且 overlay 不能发明新 service）在 UI / `learn` CLI / agent-context 读取时实时标注，catalog 变化后已覆盖 host 立即离开活跃队列，不等下一次采样。候选同时携带 `days_since_last_seen` 纯算术事实（是否衰减由人决定，不做自动推断）；UI 审查队列改用证据强度排序（brand+process 优先于 brand-only，brand 优先于 process-only，再按 count），活跃/已覆盖计数分离并在标题栏显示。新增 annotate 单元、UI 覆盖过滤、overlay 闭环集成、证据排序与 agent-context 计数回归测试。

- **per-source 贡献矩阵：来源价值与静默抓取失败审计**：`coverage.json` 新增 `sources` 段，记录每个上游来源的 domain/process/ASN/CIDR 规则贡献、routed/unrouted 拆分与贡献服务列表；矩阵从 `source_meta` 播种，因此文件缺失或上游变空的来源以 `empty: true` 显式出现，而不是从审计中消失（`load_rules` 只在全部来源缺失时才报错，单个来源静默失败此前完全不可见）。`verify` 对零贡献来源按名 warning（来源名是公开上游元数据，无脱敏需要）；build JSON 报告携带完整矩阵，`agent-context` 的 `build.coverage.sources` 暴露紧凑计数，unrouted 高属于来源覆盖宽度的固有属性而不作为问题信号。新增矩阵计算、curated seed 排除、多来源计数、零贡献 warning 与 agent-context 紧凑化回归测试。

## [0.26.0] - 2026-12-01

### Added

- **catalog curation 自洽性审计：`conflicts.curation`**：`build` 现在对服务目录本身做确定性自洽审计，检测三类无合法解释的 curation bug——`duplicate_known_domains`（同一规范化 host 被多个服务策展，归属静默取决于迭代顺序）、`shared_apex_overclaims`（策展 `sentry.io` 这类共享基础设施 apex，会错误声称所有无关租户）、`alias_collisions`（同一 alias 含服务 id 被多个服务声明，来源匹配结果不确定）。与 copilot/openai 生态基础设施共享造成的 `multi_service` / `hint_domain_mismatch` 固有歧义不同，这些 finding 一定代表策展错误；已知有意重复（如 `git` 进程同属 github/gitlab）不算冲突。审计值写入 `coverage.json` 的 `conflicts.curation`；`verify` 按计数 warning，build JSON 报告与 `agent-context` 的 `build.coverage.curation_conflicts` 只暴露计数，因为 adopted host 可能来自本机流量。agent 接入说明同步要求只报告计数并指向本地 artifact。新增 catalog 检测、规范化、compact 脱敏、verify warning 与 agent-context 回归测试。
- **catalog coverage diff：连续 build 的上游/目录覆盖变化审计**：`build` 在覆盖 `coverage.json` 前自动对比上一版有效 schema v1 coverage，并写出POSIX 平台 0600 的 `coverage-diff.json`；它比较稳定的 `domains` / `processes` / `ip_asns` / `ip_cidrs` / `sources` 集合，不把顺序或时间戳当变化。build JSON 报告、`verify` 与 `agent-context` 只暴露 compact 摘要和 `service_removed` / `service_lost_all_domains` 确定性 alert，不暴露完整 diff 中可能保留的 adopted learned host；完整 artifact 用于本地审计，不作为长期历史数据库或质量评分。新增纯 diff、build 集成、verify warning、agent-context 脱敏摘要与 POSIX 权限回归测试。
- **egress policy v2 首个 hard-verifiable 子集：DIRECT 绕过策略**：服务目录新增 `egress_policy.direct`（`forbid` / `warn` / `allow`），缺省保守为 `forbid`；它会与 `stability` 一起规范化进 coverage 和 `mihomo-meta.yaml`。`agent-plan` 现在拒绝让 `direct: forbid` 的服务显式或隐式落到 DIRECT（包括无 inferred egress 的 fallback 与 adopt-learned re-apply 副作用），`warn` 降级为 warning，`allow` 明确 opt-in；`apply` / `watch` / `status` 对人工配置只告警不硬改写，且只把生成组 proxies 第一项当作主 egress，尾部人工 DIRECT fallback 不误判。`verify` 暴露编译后的 direct schema，但不把 artifact 中 apply 前 solo DIRECT 模板占位符误报为部署违规。`agent-context` 新增 `egress_policy_reasons` 与结构化 `direct_exit_targets`，能在不泄露节点名的前提下区分 `auto-switch` 与 `direct` violation。文档明确 v2 边界：当前 hard rule 只覆盖可静态验证的 stability/direct；住宅/机房、支付风控、延迟预算、DNS/IPv6/timezone、节点 UDP/QUIC 能力等维度在缺乏可靠运行时证据前保持 advisory 或不建模。新增 schema、merge/profile scanner、verify、status、agent-context、agent-plan/adopt 回归测试。

## [0.25.0] - 2026-12-01

本地 AI 控制平面闭环完成：`agent-init` 负责把统一工作流接入 Claude Code / Codex / Gemini CLI，`runtime-trends` 提供 verified apply 的确定性长期记忆，`adopt-learned` 把漏网域名学习候选纳入同一个狭窄 plan、rebuild、verified apply 与 rollback 边界。

### Added

- **`adopt-learned`：漏网域名学习闭环接入 agent-plan**：`agent-plan` 新增第四类窄 action `adopt-learned`，只允许采纳当前 `learned-domains.json` 中仍存在、且与指定 service 归因一致的精确小写 host；禁止 invent 域名、apex widening、共享基础设施 apex、stale/already-covered 候选，每张 plan 最多 20 个域名。真实执行写入 build-local `adopted-domains.json`（POSIX 0600，不编辑 services.yaml/catalog 源文件），按 `lock.json` 新记录的 reproducible build inputs 用 fixed argv rebuild，确认域名进入 generated provider 后走 backup、强制 mihomo 校验、core reload、verified runtime 与 auto-rollback；rebuild/apply/runtime 失败会尽力回滚 adoption overlay 并重建本地产物。`build` 现在自动合并 adoption overlay，agent 接入说明、`agent-context` capabilities/safety rules、隐私文档同步更新。新增 adoption overlay、validation、dry-run/execute audit、成功写入、runtime/rebuild 失败回滚等 14 个回归测试。
- **`agent-init`：本地 AI 控制平面接入层**：新增 `ai-rulec agent-init --for claude-code|codex|gemini-cli|generic`，把 `agent-context → plan JSON → validate → dry-run → 用户批准 → execute --yes` 的强制工作流渲染为 Claude Code / Codex skill、Gemini CLI context 片段或通用 Markdown。生成说明明确禁止 agent 直接编辑 profile/provider/订阅/备份、禁止写具体订阅节点、禁止绕过验证或关闭 verified runtime；`--output` 只写显式指定文件，默认拒绝覆盖，`--force` 才覆盖，Gemini 版本生成待人工合并的 `AI-RULEC-GEMINI.md` 片段而不触碰已有 `GEMINI.md`。新增 9 个渲染/写入/CLI 回归测试；接入细节见 `docs/AGENT-INTEGRATION.md`。
- **`runtime-trends`：verified apply 的确定性长期记忆**：新增 `ai-rulec runtime-trends [--out DIR|--meta PATH] [--limit N] [--json]`，从本机 `runtime-history.jsonl` 尾部聚合最近 verified apply 事实：最新状态、当前连续状态、ok/warning/fail 分布、regression/improvement/changed 计数、重复退化 canary、证据受限事件、auto-rollback 尝试/成功/失败与 manual/agent-plan 来源归因。v1 不做主观评分；窗口有上限、只读文件尾部、忽略非 verified-apply 审计行和损坏 JSONL 行，输出不包含 probe URL。同一趋势摘要进入 `agent-context.runtime.trends`、agent 接入说明和本地控制台运行时面板，让 agent 能区分一次性抖动与反复退化。新增 10 个 runtime trends 测试，并扩展 agent-context / agent-init / UI 回归覆盖。

## [0.24.0] - 2026-12-01

本地 AI 网络控制平面成形：`agent-context` 提供脱敏状态，`agent-plan` 把 AI 提案约束为可验证、可回滚的动作，服务级 egress policy 统一出口稳定性判断。

### Added

- **服务级 egress policy：统一出口稳定性判断模型**：服务目录新增可选 `egress_policy.stability`（`required` / `preferred` / `optional`）与单行 `notes`；缺省保守为 `required`。catalog/coverage 规范化策略，`mihomo-meta.yaml` 通过 `x-ai-rulec-egress-policies` 暴露编译结果（`mihomo-config.yaml` 不携带扩展），`verify` / `apply` / `watch` / `status` / `agent-context` / `agent-plan` 统一按服务判断自动切换出口：`required` 对 agent-plan 是硬拒绝并在人工表面 warning，`preferred` 是 warning，`optional` 明确允许大文件下载类自动切换。显式 target 与隐式推断都按受影响未映射服务的最严格策略判定；内置 dev pack 区分 Git/包仓库/大文件下载，AI pack 按缺省全部为 required。新增 15 个 egress policy 回归测试，并扩展 status/agent-context/agent-plan 覆盖。
- **`agent-context`：面向本地 AI agent 的脱敏控制平面上下文**：新增 `ai-rulec agent-context --latest`，输出稳定 schema v1 JSON（system/profile/build/runtime/health/learn/capabilities/safety_rules）。默认不主动请求外部网络；`--refresh-health` 才探测 agent 端点/CLI。profile 中会结构化重建每个生成服务组的 egress 与 url-test/fallback/load-balance 风险，runtime 汇总 controller/provider cache/watch/backup/verified-apply/agent-plan 审计历史，health 附带 per-CLI 代理行为知识库。标准脱敏边界包括 home 路径折叠、不输出 controller secret/订阅 URL/节点 server 或节点名/完整 processPath/runtime probe URL/backup 路径；learned domains 默认只给计数和服务归因，`--include-learned-domains` 才输出域名与进程 basename。输出明确诚实边界：这不是沙箱，而是给 shell-capable 本地 agent 的一条更安全、可审计、可验证的标准路径。8 个新测试覆盖 schema、节点脱敏、学习域名开关、runtime 摘要、home 折叠、无 profile 健康刷新、代理凭证脱敏与缺规则 fallback。
- **`agent-plan`：本地 AI 提案的狭窄校验/执行边界**：新增 `ai-rulec agent-plan validate PLAN --latest` 与 `agent-plan execute PLAN --latest [--dry-run|--yes]`，把 AI 提出的变更限制为 schema v1 JSON，而不是任意 shell。v1 每张 plan 仅允许一个 `apply` / `doctor` / `rollback` action；严格拒绝未知顶层/action 字段、重复 JSON key、未知服务、不存在的 egress、具体订阅节点、ai-rulec 生成组保留前缀、与服务 egress policy 冲突的 url-test/fallback/load-balance 出口、shell-like/control token，以及缺少 mapping/target 的空 apply。`execute` 默认永远是 dry-run，只有显式 `--yes` 才变更；真实 apply 强制走 backup、mihomo 校验（二进制缺失时拒绝变更）、原子写、core reload 与 verified runtime（`verify_runtime:false` 直接拒绝），auto-rollback 默认开启；每次成功解析的 execute（含 dry-run/validation/action 失败）都会向 0600 的本机 `agent-plan-history.jsonl` 追加 `type: agent-plan` 归因记录，verified apply 详细记录标记 `source: agent-plan` 并携带 plan summary/mapping；UI 运行时面板只渲染 verified-apply 事件，不把归因审计行误显示成空状态。面向 agent 的输出只保留 mutation/runtime 计数与 regression/improvement id，不暴露 backup 路径、精确 rollback shell 或 probe URL；详细 schema 见 `docs/AGENT-PLAN.md`。19 个新测试覆盖合法/自动切换出口与部分映射继承风险、保留前缀、节点与 shell-like 输入拒绝、严格 schema 类型、重复 key、默认 dry-run、validation failure 审计、真实 apply 脱敏摘要、runtime regression 自动回滚、doctor/rollback 校验，以及 YAML/mihomo 错误摘录不回显 profile/节点内容。

### Fixed

- **agent-plan 推断出口不再误判既有手工选择**：执行端本来就以 `preserve_existing_proxies=True` re-apply；校验端此前却把 profile 中只要存在 url-test/fallback 组就当作所有未 mapping 服务都会继承它，导致已有手动出口的局部变更被过度拒绝。现在只有生成组缺失、或仍是旧 `DIRECT`/空配置并会被 merge 迁移的服务才参与 inferred/explicit target 的最严格策略判定；已有非 `DIRECT` 选择继续保留，只有显式 mapping 才覆盖；若被保留的既有组本身仍暴露自动切换风险，校验给 warning 但不把无关局部变更硬阻断。新增保留组、DIRECT-only 迁移、preserved-risk warning 与 hyphenated pack prefix 四组 agent-plan 回归测试；merge 的 hyphenated prefix 服务归属/父组生成也由 egress policy 测试覆盖。
- **敏感信息扫描继续降低文档夹具误报**：RFC 保留 `.example` TLD 与 `.test` 一样不再作为 email 命中；路径边界注释改用 `/home/<user>` 形式的扫描安全占位，真实 `/home/` 用户路径仍命中；已提交历史里仅有的 `user/user2` 对比说明行保留极窄上下文豁免，不豁免普通路径。absolute-home 正则不再把引号当成用户名字符，避免拆字符串写法的 scanner 自夹具误报。新增回归测试。

### Verification

- 全套单元测试 **397 个通过，2 个跳过**；egress-policy 集成提交的三平台 CI（Ubuntu / Windows / macOS）通过。
- 临时目录真实 `build --pack ai,dev` smoke：24 个服务策略进入 `mihomo-meta.yaml`，`mihomo-config.yaml` 不携带扩展，48 providers / 49 rules，`mihomo -t` 通过；realistic `agent-plan` smoke 验证 docker optional 可在其他服务保持手动出口时使用自动切换。
- wheel 构建与干净 venv 安装 smoke 通过；`python3 scripts/check_secrets.py --history` 0 命中；UI 内嵌 JavaScript 通过 `node --check`。

## [0.23.4] - 2026-11-30

verified apply 让配置改动具备前后运行时回归证据；mihomo domain provider 语义与优先级修正；学习闭环、进程证据、CodeBuddy 与出口风险检测同步落地。

### Added

- **verified apply：改动前后运行时回归证据与可选自动回滚**：`apply --verify-runtime` 在写入前与核心 reload 后并行执行同一组有界 canary（generate204、海外网页、Claude trace、国内网页；`--runtime-check name=url` 可追加内网/关键业务 surface），输出 regressions / improvements / changed，出现明确 regression 时退出码为 1 并打印本次备份对应的精确 rollback 命令。`--auto-rollback` 隐含启用验证，regression 时优先恢复本次刚创建的 profile/rules 备份、reload 并采样 after-rollback。每次验证追加 meta 所在目录的 `runtime-history.jsonl`（通常是 build/out；POSIX 平台 0600），包含前后样本；probe/proxy URL 的 userinfo/query/fragment 落盘前脱敏，POSIX 平台权限限定用户本人；`--runtime-proxy` 支持 profile mixed-port / direct / 显式代理，`--runtime-timeout` 与 `--runtime-wait` 控制边界；核心未 reload 或 `--no-reload` 时结果降为 warning 并记录 limitation，因为 after 样本未必跑到新规则。UI 的「重新应用」现在默认走 verified apply，并新增运行时验证历史面板；`/api/runtime` 只返回摘要，不把自定义 probe URL 暴露给页面。新增 12 个单元/API 测试。
- **控制台学习候选可一键复制采纳片段**：新增 `/api/learn/snippet`，按当前未忽略候选实时渲染与 `learn --snippet` 相同的 services.yaml 片段；UI 增加「复制采纳片段」按钮，复制成功后提示必须手动合入现有 `config/services.yaml`（整文件覆盖语义）再重建。片段区域同时展示，clipboard 不可用时也能手动复制。3 个端到端 API 测试。
- **apply / watch reapply 实时告警自动切换出口目标**：合并 profile 时检查生成的 AI/DEV 组直接引用的出口；若包含客户端侧 `url-test` / `fallback` / `load-balance` 组（包括 `--map` 指定、自动推断、以及 re-apply 时保留的旧出口），报告中新增 `dangerous_exit_targets` 并在人类输出打印 warning；watch 自动重放时同步提升到顶层 warnings。覆盖的是 artifact 级 `verify` 看不见的客户端目标组；只检查生成组直接列出的引用，嵌套在 selector 内的自动组仍无法静态判定。4 个回归测试。
- **status 现在检查既有 profile 的自动切换出口风险**：`inspect_profile` 从现有 `RULE-SET,<service>,<prefix>-<service>` 反推生成 service 组（支持自定义 pack 前缀；规则缺失时回退内置 AI/DEV 命名），复用 merge 的出口类型检测；`status` / UI 读取同一 `profile_info.dangerous_exit_targets`，无需重新 apply 也能发现此前保留下来的 url-test/fallback/load-balance 引用。warning 文案与 apply/watch 完全复用，避免三处漂移。3 个回归测试。
- **learn 现在利用 mihomo 进程证据归因无品牌主机**：`/connections` 的 `process` / `processPath` 会还原为可执行名 basename 并与服务目录 `known_processes` 精确匹配（大小写不敏感、`.exe` 视作平台差异）；主机名品牌命中仍优先，只有无品牌命中时进程证据才独立归因，`node` / `python` / `git` 等共享运行时不单独归因以免污染候选。候选与 snippet 注释新增 `evidence` / `process_matches` / `via` / `proc` 证据，UI 学习候选新增「证据」列；完整 `processPath` 永不落盘，mihomo 未提供进程字段时自动退回原品牌逻辑。8 个新测试（含隐私、Windows 路径、品牌优先、共享运行时、CLI 与 UI 证据展示）。
- **Tencent CodeBuddy 纳入内置服务与 agent 目录**：新增 `codebuddy` 服务（中国版 `copilot.tencent.com` / `copilot-invite.tencent.com`、国际版 `codebuddy.ai`、文档站 `codebuddy.cn`、企业专享示例后缀 `copilot.qq.com` 与官方静态资源 host；共享的微信登录域名明确不纳入）与 `codebuddy` agent 健康检查。代理行为按官方文档入库：`HTTP_PROXY` / `HTTPS_PROXY` / `NO_PROXY` 大小写均读，也可写入 `~/.codebuddy/settings.json` 的 `env` 块；socks5 未核实；中国版通常还需 `CODEBUDDY_INTERNET_ENVIRONMENT=internal`。健康检查以国际站为 required，国内站/OpenAPI/CLI 为 optional，避免把中国版可达性误当全球出口故障。

### Fixed

- **敏感信息扫描区分文档域名夹具**：`example.com/net/org` 与 `.test` 是 RFC 保留文档域名，不再作为 email 命中；真实可投递域名仍命中。runtime redaction 测试夹具同步拆字符串，避免扫描器把测试数据当泄露，也避免为了绕过扫描而削弱真实凭证检测。
- **mihomo domain provider 语法与规则优先级修正**：此前 `*.domain.yaml` 把 `DOMAIN-SUFFIX,...` classical 文本写进 behavior=domain provider；mihomo 的 domain-set 并不按 rule 文本解析，这类条目永远不会匹配真实域名。现在纯域名 provider 使用 `+.example.com`（exact + subdomain，等价于 `DOMAIN-SUFFIX` 语义）。生成的 mihomo 规则也改为两阶段：先评估所有 `<service>-domain`，再评估 `<service>` classical——broad `PROCESS-NAME` 不能再抢先遮住其他服务的精确域名（真实例子：`git` 进程访问 `gitlab.com` 先被 github provider 抢走）；仅含进程、没有域名的服务跳过空的 domain 阶段。`apply` 幂等清理与 `status` 风险扫描同步识别 `<service>-domain` 规则，`verify` 会拒绝 domain behavior 中的 classical 文本。新增 6 个回归测试。
- **curated `known_processes` 现在真正进入 catalog 与 classical provider**：此前 `known_processes` 只用于给上游进程规则做归属，若上游源没有对应 `PROCESS-NAME` 条目，服务目录里显式 pin 的进程名会被整条流水线静默丢弃，和 `SERVICE-PACKS.md` 承诺的编译语义不一致。现在 curated 进程名以 `source: curated` 播种（同一服务/进程不重复；跨服务有意重叠仍保留），进入 coverage、严格模式摘要、mihomo classical provider、sing-box/Surge/Tower 输出；domain-only provider 仍不含进程规则。新增 4 个回归测试（含端到端 emit 断言）。
- **curated `known_domains` 现在优先于品牌别名归属**：此前 `_owner_from_domain()` 先匹配 aliases，`copilot.tencent.com` 会因第一个 label 撞上 GitHub Copilot 的 bare alias `copilot` 而被误归属，即使它已明确 pin 在 CodeBuddy 的 `known_domains`；现在显式 curated suffix 先赢，再退到品牌别名。修复 v0.23.2 真实案例中的腾讯 CodeBuddy / GitHub Copilot 撞名假阳性，并保留 bare alias 首 label 锚定防误伤语义。新增归属优先级回归测试，并在 AI pack 目录测试中断言 CodeBuddy 不复用 `copilot` alias。

### Verification

- 全套单元测试 **351 个通过，2 个跳过**；三平台 CI（Ubuntu / Windows / macOS）通过。
- 临时目录真实 `apply --verify-runtime` 端到端 smoke：备份、前后采样、runtime warning limitation、`runtime-history.jsonl` 写入均符合预期。
- `python3 scripts/check_secrets.py --history`：0 命中；UI 内嵌 JavaScript 通过 `node --check`。

## [0.23.3] - 2026-11-30

apply / watch reapply 后自动重载 mihomo 核心，新规则立即生效。

### Added

- **核心自动重载**（`reload_core_for_profile`）：apply 写入成功后，若运行时 config.yaml 配置了 external-controller，自动 `PUT /configs?force=true`——核心重新读取 provider 文件，新采纳的域名立即生效，不再需要等客户端手动重载。watch 的无人值守 reapply 同样接入（这正是它最需要的场景：恢复规则不重载等于没恢复）。已有连接不受 reload 影响。降级路径完备：无 runtime config / 无 controller / 连接拒绝 / HTTP 错误全部安静降级为输出提示，绝不影响 apply 本身；`apply --no-reload` 可关闭。实机验证：`core: reloaded via http://127.0.0.1:9090`，重载后 westus3 连接当场切换 `RuleSet copilot → AI-copilot` 链。4 个新测试。
- 边界如实说明：runtime config.yaml 本身缺 AI 组时（首次 apply 或客户端刚用未打补丁的 profile 重新生成）reload 帮不上——只有客户端能重新生成 config.yaml，该路径仍由 watch 的 `waiting_for_config` 状态覆盖。


## [0.23.2] - 2026-11-30

修复 learn → adopt 闭环的断裂：净新域名采纳进 services.yaml 后不会出现在产物里。

### Fixed

- **curated 域名现在作为种子进入 catalog**（`catalog.py`）：此前 catalog 只从上游规则源的条目构建，`known_domains` 仅用于归属标注——`learn --snippet` 指引用户粘贴的净新域名（上游源没有，正是学习器存在的意义）会被整条流水线静默丢弃。现在 `services.yaml` 里 pin 的域名若不在任何来源中，以 `source: curated` 进入 catalog，走同一个 probe/emit 管道。已有来源覆盖的域名不受影响（不重复、不覆盖原 source）。2 个回归测试。
- 首个真实战果：本机学习器发现 `production-copilot-host-westus3.webpubsub.azure.com`（catalog 只有 westus，实际连接是 westus3——GitHub Copilot 按地区变体部署），采纳后已进入 copilot provider 并应用到真实 profile。同案例中的 `copilot.tencent.com`（腾讯云代码助手，撞名假阳性）演示了 dismiss 机制的必要性。


## [0.23.1] - 2026-11-29

learn 候选可以直接生成粘贴即用的 services.yaml 片段；PyPI 发布流水线就绪。

### Added

- **`learn --snippet`**：把候选域名渲染成分组好的 YAML 片段（按候选服务分组、verbatim 观察主机、注释带 count/last/apex/also_matches 证据），并印出粘贴指引——`config/services.yaml` 是整文件覆盖式替换，必须合入各服务现有 `known_domains`；apex 是否放宽由人判断（共享 CDN apex 永不应放宽，这正是学习器存在的理由）。已被 known_domains 覆盖的候选防御性去重。`render_snippet()` 4 个新测试。
- **PyPI trusted publishing 工作流**（`.github/workflows/publish-pypi.yml`）：Release 发布或手动触发时构建 + twine check + OIDC 发布，任何环节都不存长期 token。一次性配置步骤写在 workflow 注释与 `docs/RELEASE.md` 第 7 节。


## [0.23.0] - 2026-11-29

控制台能审阅漏网域名候选；一致性审计提速 2.5-3.5 倍；README 全面重写。

### Added

- **控制台「学习候选」审阅区块**（`ui`）：表格展示 watch 学到的疑似漏网域名（域名/候选服务/次数/首末见时间），每行带「忽略」按钮——忽略持久化到 `<out>/learned-dismissed.json`（独立于每次重建都会被覆盖的报告文件），learner 写报告时与 UI 读取时双层过滤，`ai-rulec learn` CLI 同步受益。空态/无文件态/学习器不可用态分别提示；确认弹窗说明恢复方式（手动删 JSON 条目）。`/api/learn` GET、`/api/learn/dismiss` POST，鉴权完全复用现有 token 机制。提示文案明确「本控制台不提供一键加规则」——是否采纳仍由你手动编辑 services.yaml 决定。

### Performance

- **`health --consistency` 从 ~17s 降到 ~5s**（实测 4.7-6.8s，网络波动）：baseline 与各项探测从串行管线改为 t=0 全部并行（probe/evaluate 两阶段重构，仅比较阶段等 baseline）；单探测超时上限 2s（urllib timeout 是每次 socket 操作级，黑洞域名 CONNECT+read 两阶段实际烧 2×timeout，正常 echo 端点 <1s）；每服务探测域名 8 → 3 且优先不同 apex（同服务域名基本同规则组同出口，3 个不同 apex 几乎不损失偏离检出能力，fanout 65 → 31）；fanout 改为一任务一线程（CPython 阻塞 IO 释放 GIL，实测 16→40 workers 近线性加速）；exit 报告的 geo 预取并行化。语义变化已写入代码注释：`--timeout` 传更大值不再生效于单个探测，传更小值仍生效。原 17 个测试全部未改动通过，新增 6 个测试覆盖 cap/apex 多样性/截断行为。

### Changed

- **README 全面重写**（489 → 170 行）：首屏改为 badges + 控制台截图 + 痛点/卖点结构，新增与同类项目（VPSDance/ai-proxy-rules、网页版检测工具）的差异对照表；细节内容下沉到后半或指向 docs。参考 clash-verge-rev / mihomo-party 等头部项目的组织方式。修正一处事实错误：ai-rulec 尚未上 PyPI，安装命令改为 `pip install git+https://...`。
- 新增 `docs/assets/console.png` 控制台实机截图（含学习候选区块）。
- `cli.py` 的 consistency timeout clamp 4.0 → 2.0，与模块内部实际上限一致（语义诚实）。

### Verification

- 全套单元测试 **299 个通过**（skip 2），含 UI learn 11 个新测试（真实 HTTP server 端到端：403/忽略持久化/非法域名拒绝）与 consistency 6 个新测试。
- 真实环境 `health --consistency` 6.8s 完成（原 17.2s），正确检出 anthropic 出口偏离的真阳性。
- 敏感信息扫描 0 命中。


## [0.22.1] - 2026-11-29

修复 0.22.0 的 CI 扫描失败：敏感信息扫描器把「处理凭证的代码」误判为「提交的凭证」。

### Fixed

- **`check_secrets.py` 精度修正**：`credential-assignment` 不再命中右值为代码表达式的赋值（`secret = data.get("secret")`、`secret=controller.get(...)`——真实泄露的凭证是裸 token，永远不会含括号）；新增精确占位值豁免（`test-secret` 等测试 fixture，真实凭证不会自称 test）。yaml 无引号字面量、引号字面量等真实泄露形态**仍会命中**（`tests/test_check_secrets.py` 新增 5 个正反回归，fixture 按惯例拆分字符串避免自指）。
- 背景：0.22.0 引入 mihomo controller secret 的运行时处理后，扫描器在三平台 CI 全红；本地扫描漏报的原因是扫描器只查 `git ls-files` 跟踪文件，未提交的新文件不可见。

## [0.22.0] - 2026-11-29

watch 学会发现漏网域名；verify 会拦截危险的自动切换出口组；每个 AI CLI 的代理行为有了知识库。

### Added

- **`learn` 子命令与 watch 采样学习**（`ai_rulec/learn.py`）：watch 每轮从 mihomo external-controller 的 `/connections` 采样活动连接，命中 `DIRECT`/`MATCH` 兜底但含服务品牌关键词（aliases 自动生成，长别名子串匹配、短别名完整 token 防误报）的域名累计进 `out/learned-domains.json`——含出现次数、首见/末见时间、样本链路。`ai-rulec learn`（`--json`）查看候选。只建议不改规则；`external-controller` 为空（FlClash 默认）时安静降级；secret 不写入建议文件。`watch --no-learn` 关闭。
- **verify 危险出口组检测**：产物中 `AI-*`/`DEV-*` 组（含父组）若为 `url-test`/`fallback`/`load-balance`（sing-box 为 `urltest`）则 warning，点名文件与组名并给出修法——自动切换组会在长会话中途换出口 IP，导致流式中断与风控信号矛盾。pack 前缀从 `packs.yaml` 动态读取。限制：apply `--map` 指向的客户端侧目标组类型在产物层面不可见，已在代码注释说明。
- **agents.yaml 新增 `proxy_behavior` 知识库**：每个 agent 的代理行为五元组（`env_vars`/`socks5`/`config_file`/`read_timing`/`notes`），全部经官方文档/源码/issue 核实，核实不到标 `null`（如 muse 全部 unknown）。关键结论：Claude Code 不支持 socks5 且忽略 ALL_PROXY；Codex 大写变量优先（与 curl 相反）、`.env` 遗留死代理是 `os error 61` 常见根因；Gemini CLI 的 undici 只接受 http(s)://；Cursor 的 AI 流量走独立 HTTP/2 传输需 HTTP Compatibility Mode。
- **health 失败时自动给出代理行为提示**：agent 状态非 ok 且目录中有 `proxy_behavior.notes` 时，输出 `hint:` 行（JSON 报告亦携带 `proxy_behavior` 块）——在「为什么不通」的现场直接告诉用户这个 CLI 的代理坑。
- `docs/PROXY-BEHAVIOR.md`：各 CLI 代理行为对照表、「终端不走系统代理」原理、TUN 替代解法、每 CLI 的具体配置方法。

### Verification

- learn 经真实本地 HTTP server + `reconcile_once()` 端到端 smoke：controller 发现、采样、聚合、建议文件 schema 全部正确。
- verify 新检查在真实 `out/` 产物上无误报。
- 全套单元测试 277 个通过。

## [0.21.0] - 2026-11-29

`health --consistency` 一致性审计：回答的不是「通不通」，而是「服务端看到的你是不是自相矛盾」。服务目录补齐认证/遥测/CDN 链路域。

### Added

- **`health --consistency [子集]`**：四项一致性审计，针对 2026 封号潮社区公认的「信号矛盾」风险。
  - **exit**：对每个服务的多个 `known_domains` 抓 Cloudflare `/cdn-cgi/trace` 比对 `ip=`——同服务出现多个出口即有域名漏出分流，点名偏离域名；非 Cloudflare 域名跳过不误判。
  - **ipv6**：v4/v6 双探，v6 出口与 v4 不同国家 = 泄漏；v6 不可达明确报告「无 v6」而非误判。
  - **dns**：`edns.ip-api.com` 取解析器位置与出口国家比对（warning 级，DoH 可能假阳性）。
  - **timezone**：系统时区 vs 出口时区（warning 级，代理解决不了的问题永不为 fail）。
  - `--json` 结构化输出；fail 退出码 1，warning/unknown 不算。原理见 `docs/SIGNAL-CONSISTENCY.md`。
- **anthropic 服务补 13 个域**：`anthropic.auth0.com`（auth0 子域，后缀匹配不拖入 auth0.com apex）、`anthropic.com.cdn.cloudflare.net`、`servd-anthropic-website.b-cdn.net`、`claudemcpclient.com`/`claudemcpcontent.com`（MCP）、`chatbotclaude.com`、`claude.app`、`claude.new` 等品牌域、org 专属遥测 `o1158394.ingest.us.sentry.io`。
- **openai 服务补 6 个域**：org 专属 `o33249.ingest.(us.)?sentry.io`、Azure 链路 `openaicom-api-*.z01.azurefd.net`、`openaiassets.blob.core.windows.net` 等。
- catalog curated 逃生舱：显式列入 `known_domains` 的主机不再被 `shared_generic` 误杀（apex 本身仍排除，auth0.com/sentry.io 不会被拖入）。
- `docs/SIGNAL-CONSISTENCY.md`：信号一致性原理、非品牌 apex 陷阱表、withpersona/datadog/statsig 等共享基础设施不加的原因。
- `tests/test_consistency.py` 17 个离线 mock 测试；`tests/test_catalog.py` 新增 6 个归属/排除回归。

### Fixed

- **v2fly 遥测条目静默丢失**：`parse_rule_string` 遇到行尾 `@telemetry`/`@ads` 属性时因空格拒收整行，上游遥测域全部流失；现在域名类规则剥离行尾属性再解析。

### Verification

- 一致性审计在本机真实环境检出真阳性：anthropic 部分域名出口偏离同服务其他域名（代理池化轮换的真实信号），timezone 的 +8h/-8h 错位正确触发 warning。
- 全套单元测试 247 个通过。

## [0.20.0] - 2026-11-29

dev pack 扩到 12 个开发者出口；Linux 安装链路在 systemd 容器内完整跑通；Windows 安装器在真实 PowerShell 中验证。

### Added

- **dev pack 新增 7 个服务**：`gitlab`、`crates`（含 rustup 的 static.rust-lang.org）、`maven`（含 plugins.gradle.org）、`goproxy`、`nuget`、`rubygems`、`homebrew`（含 ghcr.io bottle 分发）。每个服务带 http 探针（端点均经实测，gitlab/ghcr 以 401 为「能连上」的证据），gitlab/crates 另有 command 探针。dev pack 现共 12 个服务。
- `tests/test_packs.py` 新增防回归：dev 服务 id 不与 ai pack 冲突、每服务至少一个探针、command 探针必带 timeout、域名跨服务无重复。
- `tests/test_install_windows_script.py`：install.ps1 的静态回归——步骤编号顺序、参数表、禁止直接调 schtasks、`-DryRun` 退出点先于任何写入、pip 的 pypi.org 回退、`Get-Sources` 与 `fetch_sources.sh` 的源列表防漂移；有 pwsh 时加跑真实 PSParser 解析。

### Fixed

- **无 systemctl 的机器上 `service install` 不再留下半安装状态**：原先先写 unit 文件再调 systemctl，容器/最小化镜像里没有 systemctl 时 unit 已落盘，`status` 误报 installed。现在在写文件前预检，缺失即失败并提示替代方案（`ai-rulec watch` 或 tmux）。
- **`status --latest` 同一条错误不再打印两次**：runtime config.yaml 缺失时 `runtime config.yaml not found` 只出现一次。

### Verification

- **Linux 容器验证**（`docs/PLATFORMS.md` 新增小节）：`python:3.12-slim` + systemd 特权容器内以普通用户跑 `install.sh` 完整默认流程——venv、pip editable、fetch_sources 实网下载、build `--formats all` + 真实 probe（287 域名）、apply 到模拟 profile（+12 组/+11 规则/+22 provider）、`service install` 后 `systemctl --user` 显示 **active/enabled**，watch 循环真实写日志；`service status`/`uninstall` 干净退出。无 systemd 容器验证优雅降级。wheel 非 editable 安装路径同步验证。
- **Windows 安装器**：真实 PowerShell 7.4（Docker `mcr.microsoft.com/powershell`）中 PSParser 解析零错误，`-DryRun` 全流程跑通（参数绑定、Python 探测、版本检查、八步计划打印）。Windows 专属路径（计划任务、NTFS、`Scripts\python.exe` 布局）仍需真机。

### Docs

- `SERVICE-PACKS.md` 补「域名归属取舍」：ghcr.io 归 homebrew 的理由、`git` 进程跨 github/gitlab 的有意重叠、plugins.gradle.org 并入 maven。
- README/PROJECT/RELEASE 同步验证状态与版本；README 目录树补 `AUDIT.md` 与全部测试文件；`docs/AUDIT.md` 的 D-7/R-7 收尾勾销。
- `docs/LINUX.md` 排错新增 `systemctl not found` 与 `Failed to connect to bus` 两条。

## [0.19.0] - 2026-11-29

把「AI 规则」扩展成可插拔的 Service Packs：同一套编译器可以编 AI 服务，也可以编开发者出口。

### Added

- **Service Packs**：`config/packs.yaml` 注册表 + `config/packs/<id>.yaml` 服务文件；`build --pack ai|dev|ai,dev|all`（默认 `ai`，行为不变）。组名统一为 `<PREFIX>-<service>`，父组名等于 `<PREFIX>`（`AI`、`DEV`）。
- **Dev pack**：GitHub、npm、PyPI、Docker、Hugging Face 五个开发者出口，带 HTTP/命令探针；配套 `ai-rulec devprobe --pack dev`。
- **FlClash 覆写脚本**：`build --formats flclash` 产出 `out/flclash/ai-rulec.js`；只改 `proxy-groups` 与 `rules`，节点、provider、DNS、TUN 原样透传，按名称幂等重写。
- `lock.json` 记录 `packs`（id、prefix、display_name）；`--formats all` 现在包含 `flclash`。

### Changed

- `emit`/`merge`/`apply` 的组名从固定的 `AI-<service>` 改为按 pack 前缀生成；单 pack（默认 `ai`）输出与 0.18.x 完全一致。
- `tower` / `surge` / `sing-box` 的父组同样按 pack 生成，多 pack 时不再把所有服务塞进一个 `AI` 组。

### Fixed

- `--pack ai,dev` 时服务 id 跨 pack 冲突会明确报错（provider 名 = 服务 id）。

## [0.18.1] - 2026-11-23

把 Tower 产物发布成固定 HTTPS 地址，同时不越过数据许可证边界。

### Added

- **`build --redistributable-only`**：只使用 `sources.yaml` 里 `redistributable: true` 的来源；被排除的来源写进 `lock.json` 的 `excluded_sources`，每个来源的 `license` 与 `redistributable` 也进入 lock。
- **`publish-tower` 工作流**：每天 03:17 UTC 与手动触发，抓取来源、构建、`verify`，然后把 `ai-rules.yaml` 上传到固定 release 标签 `tower-latest`。Tower 里粘贴 `https://github.com/JohnWangggg/ai-rulec/releases/download/tower-latest/ai-rules.yaml` 即可。
- 公开产物当前只含 **MIT 的 v2fly**。GPL-2.0-only（bm7）、无许可证（G4free）、许可证未确认（Sukka / jinx / ma-wenqian）与 GPL-3.0 聚合源（Loyalsoldier）都不进入公开文件；本地完整构建不受影响。

### Docs

- README 的 Tower 段补「链接导入」与固定地址；`docs/LICENSE-ASSESSMENT.md` 增加公开产物开关的约束。

## [0.18.0] - 2026-11-23

新增 `tower` 格式：一份自包含的 Clash 规则方案，直接导入 Tower。

### Added

- **`build --formats tower`**：生成 `out/tower/ai-rules.yaml`。每个服务一个 `AI-<service>` select 组（`include-all-proxies: true`），父组 `AI` 汇总，规则为 `RULE-SET,<service>,AI-<service>` + `MATCH,AI`。`--map <service>=<policy>` 可把初始成员换成已有策略；`--asn-mode drop` 生效。
- **Tower 产物是单文件**：Tower 的 Clash 解析器只接受 `type: inline` 的 `rule-providers`，`type: file` + `path` 会抛 `unsupportedSyntax`；因此规则内联进 `payload`，不产出散装 provider 文件，也不依赖任何本地路径。
- **`verify` 校验 Tower 产物**：每个 provider 必须是 `inline`、不得含 `url`/`path`/`header`/`headers`/`exclude-filter`、payload 行前缀合法、`RULE-SET` 的 provider 与目标组都存在、裸规则只允许 `MATCH`/`FINAL`；有 mihomo 时再跑一遍 `mihomo -t`（同一份文件 mihomo 也认）。
- 用 Tower 自己的 `SchemeYAMLReader`（`parser.swift` 内实现）实测读取生成物：12 组 / 11 provider / 12 条规则全部解析成功。

### Docs

- README 增「Tower」客户端行与 `### Tower` 段：导入步骤（规则 → `+` → 文件，或 HTTPS 链接）、`include-all-proxies` 行为、`--map` 用法、沙盒限制。

## [0.17.2] - 2026-11-23

跨平台 CI 从「三平台全红」修到「三平台全绿」。功能不变，修的是可移植性与测试隔离。

### Fixed

- **`xml_escape` 在 bash 5.2+ 丢掉转义**：`${value//&/\&amp;}` 在 `patsub_replacement` 开启时把 `\&` 当字面量，产出 `a\&amp;b`，`install_singbox_agent.sh --print` 生成的 plist 会带反斜杠。现在先 `shopt -u patsub_replacement` 再替换，bash 3.2 / 5.3 输出一致。
- **`find_surge_cli` 在 Windows 上漏掉 app bundle**：原用 `os.path.sep` 判断「绝对路径」，Windows 的 `\` 让 `/Applications/Surge.app/...` 被当成裸命令名过滤。改为判断 `"/"`。
- **Windows 检出可能带 CRLF，`bash -n` 直接失败**：新增 `.gitattributes`，`*.sh` / `*.command` 固定 LF，`*.ps1` 固定 CRLF，图片标 binary。
- **`LinuxInstallTests` 读宿主 linger 状态**：`/var/lib/systemd/linger/$USER` 在 CI runner 上存在、在笔记本上通常不存在，导致 `test_linger_warning_when_disabled` 时红时绿。`PlatformHarness` 现在默认 patch `_linger_enabled=False`，警告路径确定；systemd 单测改为断言 `_systemd_arg()` 渲染后的词，Windows 路径不再因 `\` 双写而失败。
- **脚本测试在 Windows 上假绿**：`install.command`（macOS）、`scripts/install.sh`（Linux）、`scripts/install_singbox_agent.sh`（launchd）在三平台 runner 上都会因 git-bash 的 `bash -n` 行为不同而失败。按 `os.name` / `sys.platform` 跳过，不再依赖 PATH 上碰巧存在的 bash。

### Docs

- `PROJECT.md` / `RELEASE.md` 同步 0.17.2、最新 tag `v0.17.1`、170 个用例与 wheel 名。

## [0.17.1] - 2026-11-23

客户端关闭时不再用假失败换取假信号。

### Fixed

- **`status --health` / `health` 不再静默改走直连**：`--proxy auto` 解析到代理端口后，若端口未监听，原先会回落直连逐个 agent 探测。7 个 agent × 多端点 × 重试耗时 72 秒，最终报 5 个 `down` —— 这些失败只说明客户端没运行。现在直接跳过本轮并说明原因（`agents: skipped (<url> is not listening)`），实测 0.5 秒返回；`health` 的 `--json` 输出 `{"ok": null, "skipped": ...}`，退出码 2。
- 显式 `--proxy direct` 仍然照常检查：直连是用户指定的路由，不是回退。
- `watch` 的 agent 扫描同样跳过，结果行显示 `agents=skipped`，不再把直连超时写成 `down=`。
- 网页控制台在跳过时显示「客户端未运行」而不是「0 ok / 0 降级 / 5 断开」。
- **`service describe` 在首次构建前不再失败**：`_plan()` 增加 `require_meta`，`describe()` 允许 meta 尚不存在（报 `meta_exists: false`）；三平台 CI 空目录下退出码为 0。测试改用 `_default_meta` 隔离，不再依赖仓库里碰巧存在的 `out/`。
- **后台服务工作目录回到仓库根**：`_work_dir()` 在 `meta` 位于 `<repo>/out/` 且上级含 `pyproject.toml` / `config/` / `.sources` 时返回仓库根，避免 `No module named ai_rulec` 与本地 `config/agents.yaml` 被忽略；wheel 场景仍用 meta 所在目录。
- **Windows 文件锁偏移**：`FileLock.acquire()` 在 `msvcrt.locking` 前补 `seek(0)`，与 `release()` 的解锁位置一致；锁文件非空时不再锁错字节。
- **`watch --once --health` 输出补 `skipped` / `pending`**；`health --compare` 在代理关闭时返回 `compare_skipped: true` 并说明需要可监听代理。
- **`check_secrets.py` 扫描 annotated tag 的 `tagger`**；`v0.13.0` 与 `v0.16.1` 已用 GitHub noreply 身份重建，历史检查 0 命中。

### Docs

- `PROJECT.md` / `RELEASE.md` 同步 0.17.1 与 169 个用例；README 目录树补 `test_catalog.py` / `test_probe.py` / `test_check_secrets.py`，Agent 健康检查段补跳过契约；`service` 子命令按动作拆分选项；两个安装器的 `--no-ui` 均打印「已跳过」。

## [0.17.0] - 2026-11-23

按内部审查报告整改。三条 P0 都是真实的阻断问题，全部已修。

### Fixed

- **跨平台文件锁**：`singbox_watch.py` 顶层 `import fcntl` 在 Windows 上直接 `ModuleNotFoundError`，而 `unittest discover`（CI 的 windows-latest）会连带失败。新增 `platforms.FileLock`（Unix `fcntl.flock`、Windows `msvcrt.locking`，均非阻塞），`watch` 与 `singbox-watch` 共用；`watch` 原先在 Windows 上捕获 `ImportError` 后静默不加锁，现在两条路径都有互斥。
- **激活 profile 读取不再中断发现**：`_flclash_active_id()` 的 `plist.is_file()` 曾在 `try` 之外，沙盒或权限受限时 `PermissionError` 会打断整个 `discover_profiles()`。读取移入 `try`，异常一律降级为「未知激活项」。对应测试改为 mock `_active_hints()`，不再依赖宿主机真实 plist，并新增不可读 plist 的降级用例。
- **`apply` 不再把校验副本写进生产 profile**：`apply_profile()` 原先把注入 `geodata-mode` 的 validation 副本覆盖写回同一临时文件，再原子替换到目标 —— 用户 profile 会实际带上校验期的键。现在校验在独立 `TemporaryDirectory` 里完成，失败的 profile 一个字节都不动。
- **`apply` 的顺序**：拷贝规则与缓存修复原先都在 `mihomo -t` 校验之前，校验失败会留下已改动的 `AI-Rules`。现在顺序是「合并 → 校验 → 备份 → 拷规则 → 修缓存 → 原子替换」，任一环节失败即中止且不写 profile。
- **`provider cache repair` 失败会中止 apply**：运行中的 config 仍指向旧哈希路径，修不好就替换 profile 等于制造一个加载不出 provider 的配置。
- `python_executable()` 不再 `resolve()`：符号链接的 venv 会被解析成系统解释器，注册出去的服务跑在错误的环境里。
- 安装器补装 `setuptools`：Python 3.12+ 的 venv 不再预装，`pip install --no-build-isolation -e .` 会直接 `ModuleNotFoundError`。
- `service install` 在 Linux 安装器里显式传 `--python`，与 macOS/Windows 一致。
- `service._default_meta()` 改用 `paths.resolve_meta()`：原先指向 `site-packages/out/mihomo-meta.yaml`，wheel 安装后不存在；`WorkingDirectory` 一并改为 meta 所在目录（无仓库时回落到项目目录）。
- `service describe` 不再静默忽略 `--meta` / `--interval` / `--agents-interval` / `--python`，也不再为了打印而真的起子进程。
- **`probe` 的 DoH 走代理**：`--probe-proxy auto` 原先只代理目标连接，DoH 解析仍直连；在只能经代理出网的网络里，解析失败会被记成 `dns_fail`，再被默认的 `--probe-gate both` 整条剔除。现在 DoH 与目标连接同一出口。
- **`catalog` 死代码**：`hint_domain_mismatch` 因 `owner = hint_key or ...` 恒不触发；domain 级 `ip_asns` / `ip_cidrs` 从未写入，`broad_asn` 与置信度扣分永不生效。裸品牌别名（`meta`、`ai`）原先用 `endswith` 会误配到无关 TLD，改为锚定首段标签。
- **中文 Windows 的计划任务状态**：`schtasks /Query /FO LIST` 输出本地化（`状态: 正在运行`），英文匹配恒 False。改为优先读 `Get-ScheduledTask` 的状态枚举，文本匹配补中英文关键词。
- `health --attempts` 报的是实际上限而非实际次数，改为 `attempts`（实际）+ `attempts_limit`（上限）。
- `health --proxy auto` 在端口未监听时不再逐次烧超时，改为与 watcher 一致地切直连并提示。
- `ui` 的 AI 组过滤改用 `name == "AI" or name.startswith("AI-")`，不再把 `AIGC` / `AirPlay` 当 AI 组；页面补渲染 `warnings` / `errors`；子进程环境保留原 `PYTHONPATH`，未设 `SOURCE_ROOT` 时自动定位 `.sources`。
- `paths.path_for_config()` 真正展开 `~`（此前 docstring 与文档都声称展开）。
- `shutil.which` 全部收敛到 `platforms.which_exe`；`verify` 不再硬编码 `/Applications/Surge.app`，改用 `surge.find_surge_cli()`。
- `build` 未显式 `--out` 时固定写 `./out`（此前会跟随 `last-build.json` 写到旧目录），读取侧统一 `paths.resolve_out()`。

### Security

- `scripts/check_secrets.py --history` 原先用 `--format=` 清空提交头，只扫 diff 正文，漏掉 author/committer 邮箱。新增 `scan_identities()`，历史扫描会检查提交身份，并跳过 GitHub noreply 地址。
- 本仓库历史中的提交身份已重写为 noreply 地址（`git filter-branch`，标签同步重指）。

## [0.16.1] - 2026-11-23

### Fixed

- `watch --health` 不再把 agent 健康扫描塞进轮询循环：一次扫描要 9–15 秒（7 个 agent × 多端点 × 重试），是 5 秒轮询间隔的两三倍，导致 `last_seen` 停滞、`status` 误报 `watch is stale`。现在扫描在后台线程跑，本轮先返回 `pending`，下一轮收结果；`_HEALTH_JOBS` 按 state 文件键控，同一时刻只有一个在飞。
- `waiting_for_config` 的日志去重标记带上 `waiting_cycles`，升级为「重启客户端」提示时仍会打印一次，之后不再每轮刷屏。

## [0.16.0] - 2026-11-23

`--latest` 现在指「客户端正在用的那份」，不再是「磁盘上最新落盘的那份」。

### Fixed

- `--latest`（`status` / `apply` / `rollback` / `doctor` / `watch` / `ui` / health 的代理推断）改为读取 FlClash 的 `currentProfileId`：新增 `profile.pick_profile()`，按「激活中 → 已纳管且带 AI 组 → 最新 mtime」三级回退。此前 FlClash 每次拉取订阅都会落盘新 profile，`--latest` 会静默指向一个未纳管的订阅（实测 `status --latest` 报 `ok False`、`groups 3`）。
- `watch --latest` 新增 `follow_active`：每轮重解析客户端当前 profile，用户在 FlClash 里换订阅后 watcher 跟着走，不再被启动时的路径钉死。
- `waiting_for_config` 不再无限等待：连续 `WAITING_LIMIT`(3) 轮看到「profile 已重放、config 仍无 AI provider」后升级为明确提示「重启客户端以加载 AI 规则」，并在 state 里记录 `waiting_cycles`；配置一旦被重载即清零。
- `status` 在 config 尚无 AI provider 条目时，不再误报 `provider cache incomplete: 0 missing, 0 mismatch`，改为 `runtime config has no AI providers; the client has not reloaded the profile yet`，并补上 `other` 计数。

### Changed

- `status` / `doctor` / `apply` / `rollback` / `watch` 统一走 `cli._latest_profile()`，没有可用 profile 时报 `<command>: no profiles discovered`，而不是抛 `IndexError`。
- `discover` 输出用 `[profile active managed]` 标注选中项，避免再靠 mtime 猜测。

## [0.15.0] - 2026-11-23

跨平台：同一份代码在 macOS、Linux、Windows 上走同一套路径与生命周期。

### Added

- 新增 `ai_rulec/platforms.py`：把 OS 差异收敛到一处 —— config/data/state/log 目录、代理客户端候选目录、sing-box/Hiddify 候选配置、`which_exe`（Windows 补 `.exe`）、`path_for_config`（配置内统一正斜杠）、`link_or_copy`（无符号链接权限时退回复制）。
- 原子写统一走 `platforms.atomic_replace()`：底层 `os.replace`，Windows 上客户端占用目标文件时按退避重试，耗尽后抛 `PermissionError` 并提示关闭占用文件的客户端，绝不写半成品。
- 新增 `service` 子命令（`install` / `status` / `describe` / `uninstall`，支持 `--meta`、`--interval`、`--agents-interval`、`--python`、`--dry-run`、`--json`）：macOS 注册 LaunchAgent，Linux 注册 systemd user unit，Windows 注册当前用户的计划任务；`describe` 只打印本平台会生成的定义，不落盘、不起进程。
- 新增 Linux 安装器 `scripts/install.sh` 与 Windows 安装器 `scripts/install.ps1`：与 `install.command` 同样的顺序（venv → mihomo → 来源 → 构建 → 应用 → 后台服务 → 控制台），服务注册一律交给 `ai-rulec service install`，脚本不直接调 `systemctl` / `schtasks`。两者都支持只打印不落盘的 `--dry-run` / `-DryRun`。
- CI 改为 `ubuntu-latest` / `windows-latest` / `macos-latest` 三平台矩阵（Python 3.11，`fail-fast: false`），并增加 `python -m ai_rulec --help` 与 `service describe --json` 冒烟；CI 不注册真实服务，也不连真实客户端。
- 新增文档 `docs/PLATFORMS.md`（支持矩阵、目录约定、服务承载方式、已知缺口）、`docs/LINUX.md`、`docs/WINDOWS.md`。
- 新增测试 `tests/test_platforms_core.py`、`tests/test_service.py`。

### Known limitations

- Linux 与 Windows 是**代码完成、未在真机验证**：目录解析、候选路径、原子写、服务定义都有单元测试，但没有真实 FlClash/Hiddify 客户端与真实流量的端到端结果。请先 `--dry-run` 再小步真实写入。
- 客户端配置目录是候选猜测，必须由 `discover` 在运行时验证；版本或打包方式不同就可能找不到。
- Surge 仍只在 macOS 有意义（依赖本机 `surge-cli`）；Hiddify 的真实写入仍未启用。

## 0.14.0 — 2026-11-22

日常使用不再需要记命令。

- `ai-rulec ui`：本地 Web 控制台，显示 AI 组出口、provider 缓存、代理端口、后台看护和 agent 连通性；按钮执行 `apply` / `doctor --fix` / `rollback` / `build`。仅绑 loopback，一次性 token，拒绝跨站请求。
- `install.command`：macOS 双击安装，串起 venv、mihomo、来源、构建、应用、LaunchAgent 和控制台。
- 路径解析不再依赖当前目录：`build` 记录最近输出，`apply` / `watch` / `merge` 省略 `--meta` 时自动找到它。
- mihomo 缺失不再静默跳过：`apply` / `merge` / `verify` 返回可操作的安装提示。
- `--version` 统一由 `ai_rulec.__version__` 驱动。

## 0.13.0 — 2026-11-22

首个公开 alpha。

- 服务目录：11 个 AI 服务（OpenAI/Anthropic/Gemini/Meta/Copilot/Cursor/Windsurf/xAI/Perplexity/Groq/OpenRouter），带角色、来源、置信度与质量 flags。
- 编译产物：mihomo YAML、sing-box rule-set v3、Surge `.list`；`build --formats all` 一次出齐，`verify` 实跑 `mihomo -t` / `sing-box check` / `surge-cli --check`。
- FlClash/mihomo：`apply` 幂等合并、`doctor` 修 hashed provider cache、`watch` 在订阅重写后自动重放、`rollback` 从备份恢复。
- sing-box/Hiddify：`singbox` 打补丁、`singbox-watch` 订阅重写后自动重打；Hiddify fork 字段只在临时校验副本里清洗。
- Surge：`surge` 定点 patch，校验失败不盲写；`.sgmodule` 不能加策略组，因此只做 profile patch。
- Agent 健康：`health` / `status --health` 检查 7 个 AI 工具的端点与 CLI；`watch --health` 按间隔汇总。
- 可靠性：probe 支持代理；缓存比较按 payload 忽略生成时间戳；watch 写 `last_seen`，`status` 报告 `stale`；health 默认重试 2 次。
- 许可证：代码 GPL-3.0-or-later；仓库不包含第三方规则数据或 `out*/` 生成物。

### 发布准备

- 新增 `docs/PROJECT.md`（名称、定位、范围、目标用户、差异点）、`SECURITY.md`、`PRIVACY.md`、`docs/TRADEMARKS.md`。
- 新增 `scripts/check_secrets.py`：扫描跟踪文件与 git 历史中的密钥、订阅 URI、绝对家目录、邮箱；已接入 CI。
- 扫描结果：0 命中；仓库与历史均无密钥、订阅 URI、真实 profile；测试夹具改用中性 profile id。
- 版本号统一到 `ai_rulec/__init__.py:__version__`，CLI `--version` 从包读取。
