# Privacy

ai-rulec 是本地优先工具，不做账号体系，不收集遥测。

## 会发起哪些网络请求

- `scripts/fetch_sources.sh`（macOS / Linux）：从 GitHub / raw.githubusercontent.com 拉取规则源和 release 文件。
- `scripts/install.ps1`（Windows）：同样拉取 5 个仓库（`git clone --depth 1`，需要 Git for Windows）和 9 个单文件（`Invoke-WebRequest`），只是不经过 bash 脚本。
- `build --probe` / `probe`：对服务域名做 DNS/TLS/HTTP 探测；`--probe-proxy auto`（默认）时会经本机 mixed-port。
- `health` / `status --health` / `agent-context --refresh-health`：对 agents 配置（内置 `ai_rulec/data/agents.yaml`，可被 `config/agents.yaml` 覆盖）中的端点做请求，并可经本机代理。`agent-context` 不加该开关时只读本地文件/检查本机端口，不主动请求外部网络。
- `devprobe`：按 pack 声明请求 GitHub / npm / PyPI / Docker Hub / Hugging Face，GitHub 还会执行本机 `git ls-remote`；`--proxy auto` 时经本机代理。
- `apply --verify-runtime` / `--auto-rollback`：对少量固定 canary 和用户显式追加的 `--runtime-check` URL 做 HTTP 冒烟请求，默认经目标 profile 的 mixed-port。
- `agent-plan execute` 中的 `apply` action：真实执行时必须运行 verified runtime canary；plan 本身是本地 JSON，`validate` 不主动请求外部网络。
- `verify`：调用本机 `mihomo`、`sing-box`、`surge-cli`，不主动上传配置。
- `ui`：只绑定 `127.0.0.1`（可用 `--port` 换端口），每次启动生成随机 token 并作为 URL 参数打印到终端；token 不写盘，也不对外暴露。

这些请求会让目标站点看到你的出口 IP、User-Agent 和请求的域名；行为与浏览器/客户端直接访问类似。

## 会写哪些本地数据

- `.sources/`：上游仓库副本（已 gitignore）。
- `out*/`：catalog、coverage、规则产物、lock（已 gitignore）。lock 还会记录可复现 build 所需的本地 config/source snapshot 路径；home 内路径以 `~` 折叠，但它们仍是本机布局信息。学习报告 `learned-domains.json` 还会包含候选域名、命中次数/时间、示例链路和进程可执行名 basename；完整 `processPath`（可能含用户目录）不会被写入。受控采纳后，`adopted-domains.json` 会记录已采纳的精确域名、时间与来源，POSIX 平台权限为 0600。`runtime-history.jsonl` 位于 meta 所在目录（通常是 build/out），记录 verified apply 的时间、profile/backup 路径、脱敏后的 probe URL（userinfo/query/fragment 不落盘）、状态码/错误与前后对比，POSIX 平台文件权限会设为 0600；如用 `--runtime-check` 添加内网地址，该地址也会留在本机历史中。
- FlClash/Hiddify/Surge 配置目录中的备份、`AI-Rules/`、watch state、日志。
- **状态目录**（`AI_RULEC_STATE` 可覆盖，否则 `ai-rulec/` 位于平台状态根下）：
  - macOS：`~/.local/state/ai-rulec/`（遵循 `XDG_STATE_HOME`）
  - Linux：`~/.local/state/ai-rulec/`
  - Windows：`%LOCALAPPDATA%\ai-rulec\`
  里面有 `last-build.json`（最近一次构建的 `out` 路径与元信息）、watch 的 state/events 等。
- **日志**：
  - macOS：`~/Library/Logs/ai-rulec-watch.log`、`~/Library/Logs/ai-rulec-watch.err.log`（`service` 装的 LaunchAgent）
  - Linux：`~/.local/state/ai-rulec/log/ai-rulec-watch.log`、`ai-rulec-watch.err.log`（systemd user unit）
  - Windows：`%LOCALAPPDATA%\ai-rulec\logs\` 是路径约定，但计划任务会丢弃 stdout/stderr，所以 `service install` 装的任务**不产生持久日志**；实时状态用 `ai-rulec service status`。前台手动跑 `watch` 时输出只到终端，除非你自己重定向。

日志可能包含本机路径、域名、状态码和错误文本；默认不记录 API key、Cookie、订阅 URL。分享日志前仍建议脱敏。

`agent-context` 本身不写文件，但会把脱敏后的本地控制平面状态打印到 stdout；调用它的 AI harness/终端可能自行记录。输出会折叠 home 路径，并排除 controller secret、订阅 URL、节点 server/节点名、完整 processPath、runtime probe URL 与 backup 路径；learned domains 默认隐藏，只有显式 `--include-learned-domains` 才输出。它仍可能包含 profile 文件名、策略组名、服务归属、计数、warning/error 文本，以及服务目录作者写入的 `egress_policy.notes`；不要在 notes 中放节点名、账号、内网地址或凭证，也不要把输出原样转发给不可信第三方。

`agent-plan validate` 只读 plan/profile/build meta/learned candidates，不写文件。`agent-plan execute` 的真实 apply/rollback/doctor/adopt-learned 会执行对应本地 mutation；其 stdout 是面向 agent 的摘要，不输出 backup 文件路径、精确 rollback shell 或 probe URL，但可能包含 profile 路径、服务名、策略组名和本次明确采纳的域名。verified apply 部分仍会把脱敏 probe 结果写入本机 `runtime-history.jsonl`，并标记 `source: agent-plan`；每次成功解析的 execute 调用还会向本机 `agent-plan-history.jsonl` 追加 `type: agent-plan` 归因记录，包含 plan summary/action/mode 与结果摘要；adopt-learned 的 audit 会记录 service 与 exact domains，因为这是事后复查采纳证据所必需的最小信息。

## 不会做什么

- 不收集遥测、不嵌入分析 SDK、不要求登录。
- 不上传 profile、规则产物或 agent 配置。
- 不读取 agents 配置之外的凭据；本项目不管理 API key。
- 不把 `.sources/`、`out*/` 提交到仓库。

## 第三方

规则来源、代理客户端和 AI 服务各有自己的隐私政策；本项目的网络请求会经过它们。详见 `docs/THIRD_PARTY.md`。
