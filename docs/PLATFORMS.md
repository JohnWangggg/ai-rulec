# 系统支持

ai-rulec 的跨平台层集中在 `ai_rulec/platforms.py`：目录约定、客户端配置候选路径、原子替换（含 Windows 文件锁重试）、链接/复制、可执行文件查找、Python 解释器定位，全部由这一处决定，其余模块保持路径无关。脚本只负责检查前置条件并调用 `ai-rulec service`，不自己拼平台细节。

**结论先写：macOS 是参考实现，已实机验证；Linux 已在 Docker 容器（Debian slim，systemd 作 PID 1）里跑通完整安装链路（详见下文「Linux 容器验证」），Windows 的代码路径和后台服务管理器已就位但尚未在真机验证。** 下表中 macOS 列是可复现的事实，标「未在真机验证」的地方表示代码存在、配置可生成，但没有在真实机器上跑过完整链路。

## macOS：为 learn 打通 FlClash external-controller（2026-11 实机验证）

`learn` 采样 mihomo 的 `/connections` API，但 FlClash 默认把 `external-controller` 写成空（它自己走 unix socket 控制核心）。直接改 `config.yaml` 会被 FlClash 下次生成时覆盖，持久做法是改 FlClash 的配置模型（已在本机验证）：

1. 退出 FlClash（`osascript -e 'tell application "FlClash" to quit'`，或菜单退出）——必须先退，否则退出时应用会回写覆盖
2. 备份：`cp ~/Library/Preferences/com.follow.clash.plist /tmp/com.follow.clash.plist.bak`
3. 用 python 编辑 plist 里 `flutter.config`（内嵌 JSON）的 `patchClashConfig`：
   - `external-controller` 设为 `127.0.0.1:9090`
   - `secret` 设一个随机值（`secrets.token_urlsafe(24)`）——不设则本机任意进程可控制核心
4. `killall cfprefsd` 刷新 macOS 偏好缓存，重开 FlClash
5. 验证：生成的 `config.yaml` 应带上 controller；`curl -H "Authorization: Bearer <secret>" http://127.0.0.1:9090/version` 应返回 mihomo 版本

之后的链路是自动的：watch 每轮重读运行时 config.yaml，发现 controller 即开始采样（`learned-domains.json` 权限 0600，secret 不写入任何状态/报告文件）。FlClash 大版本升级若重置设置模型会导致学习重新降级为 unavailable，到时重做一次本小节即可。

注意：FlClash 重启后核心有数秒 flap（端口先听后拒属正常），`openLogs` 关闭时只能凭端口稳定判断就绪。

## 支持矩阵

| 能力 | macOS | Linux | Windows |
|---|---|---|---|
| 构建与产物（`build`，mihomo / sing-box / Surge / Tower / FlClash） | ✓ 已实机验证 | ✓ 容器验证（`--formats all`，含真实 probe） | 已实现，未在真机验证 |
| 探测与健康检查（`probe`、`health`、`status --health`） | ✓ 已实机验证 | ✓ 容器验证（probe 287 域名；`health --list`、`status --latest` 冒烟通过） | 已实现，未在真机验证 |
| `apply` 到 FlClash / mihomo | ✓ 已实机验证（FlClash + 真实流量） | ✓ 容器验证（写入模拟 FlClash profile、备份、AI-Rules 复制均正确）；真实客户端流量未验证 | 未在真机验证 |
| sing-box / Hiddify 补丁（`singbox`、`singbox-watch`） | 已支持；Hiddify 实机写入未启用（副本端到端已验证） | 未在真机验证 | 未在真机验证 |
| 后台服务（`service` 子命令） | ✓ launchd LaunchAgent | ✓ 容器验证：systemd user unit enable 后 active 运行、watch 循环写日志、uninstall 干净移除；无 systemd 时优雅降级 | Task Scheduler，未在真机验证 |
| 一键安装器 | ✓ `install.command`（双击）—— 它串起的各步骤均已在本机跑通，脚本本身未整段复跑 | ✓ `scripts/install.sh` 容器内 8 步完整跑通（含 `--dry-run`、venv、fetch、build、apply、service install） | `scripts/install.ps1`，未在真机验证 |
| 本地 Web 控制台（`ui`） | ✓ 已实机验证 | ✓ 容器冒烟验证（服务启动、无 token 返回 403） | 已实现，未在真机验证 |
| Surge（`surge` 子命令） | 已支持，profile 副本验证通过 | 不适用（无 `surge-cli`） | 不适用（无 `surge-cli`） |
| Tower（`build --formats tower`） | 已用 Tower 自己的 YAML 读取器验证产物 | 产物平台无关 | 产物平台无关 |
| FlClash 覆写脚本（`build --formats flclash`） | `node --check` 通过，只改 `proxy-groups`/`rules` | 产物平台无关 | 产物平台无关 |

图例：✓ = 在本仓库的发布记录里有可复现的实机结果；「未在真机验证」= 代码路径已就绪、单元测试覆盖，但没有真实硬件/真实客户端的端到端证据；「不适用」= 目标程序在该系统上不存在。

单独成文的分平台说明见 [LINUX.md](LINUX.md) 与 [WINDOWS.md](WINDOWS.md)。

## Linux 容器验证（2026-11，Docker）

环境：`python:3.12-slim`（Debian）容器，仓库以副本挂载；一个容器跑 `--privileged` + `/sbin/init`（systemd 作 PID 1，`loginctl enable-linger` 开启），另一个是无 systemd 的默认 slim 镜像用于降级路径。已验证：

- `install.sh --dry-run`：8 步计划完整、不写任何文件；`--project`、`--python` 参数解析正确，错误路径退出码 1 且报错可读。
- `install.sh` 完整真实执行（普通用户，非 root）：venv 创建、pip 装包（含 `-e` 可编辑安装）、`fetch_sources.sh`、build（`--formats all` + 真实 probe，287 域名）、apply 到模拟 FlClash profile（分组/规则/provider 合并、备份、AI-Rules 复制全部正确）、`service install` 写出 unit 并 `enable --now` 成功——`systemctl --user is-active/is-enabled` 均为 active/enabled，watch 循环真实运行并写 JSON 日志，`service status` 正确显示日志尾部，`service uninstall` 停用并删除 unit 干净退出。
- 降级路径：无 systemctl 的 slim 镜像里 `service install` 在写文件之前失败，报错指出替代方案（`ai-rulec watch` 或 tmux），不留半安装状态；`service status`/`uninstall`/`describe` 均给出可操作信息而不是堆栈。
- wheel 安装路径（非可编辑 `pip install`）：控制台脚本、build（配合 `SOURCE_ROOT`）、`health --list`、`service describe` 均正常；包内数据文件随 wheel 分发。
- `health --list`、`status --latest`、`discover`、`watch --once`、`verify`、`ui`（无 token 403）冒烟通过。

未验证：真实 FlClash/mihomo 客户端进程端到端流量（容器里没有客户端）、`mihomo -t` 校验（未装 mihomo）、ssh 会话的总线变量问题、注销后 linger 的长期行为。

## 各层的实现位置

| 关注点 | 实现 | 说明 |
|---|---|---|
| 目录（config / data / state / log） | `ai_rulec/platforms.py` 的 `config_home`、`data_home`、`state_home`、`log_dir` | Unix 走 XDG 并以 `~/.config`、`~/.local/share`、`~/.local/state` 兜底；macOS 另加 `Library/Application Support` 与 `Library/Logs`；Windows 用 `APPDATA` / `LOCALAPPDATA` |
| 客户端配置候选目录 | `platforms.client_roots()` | 返回 `~` 相对字符串，按可能性排序；只是候选，必须由 `discover` 在运行时验证 |
| sing-box / Hiddify 候选配置 | `platforms.singbox_config_roots()` | 同上，含 Hiddify 的 `data/current-config.json` 与独立 sing-box 的 `config.json` |
| 原子写 | `platforms.atomic_replace()` | 底层 `os.replace`；Windows 被客户端占用时按 `retries`/`delay` 退避重试，耗尽后抛 `PermissionError` 并提示关闭占用文件的客户端 |
| 规则文件落地 | `platforms.link_or_copy()` | 优先符号链接，失败退回复制；Windows 无开发者模式时自动走复制（代理内核只读这些文件，语义等价） |
| 可执行文件查找 | `platforms.which_exe()` | `shutil.which` 的包装，Windows 上补试 `.exe` |
| 配置里的路径写法 | `platforms.path_for_config()` | 统一正斜杠、展开 `~`；mihomo / sing-box 在三平台都接受 `/` |
| 服务定义里的解释器 | `platforms.python_executable()` | 始终返回绝对路径，避免服务管理器拿到不同的 venv |

## 目录约定

| 函数 | macOS | Linux | Windows |
|---|---|---|---|
| `config_home()` | `$XDG_CONFIG_HOME` 或 `~/.config` | 同左 | `%APPDATA%`，缺省 `~/AppData/Roaming` |
| `data_home()` | `~/Library/Application Support` | `$XDG_DATA_HOME` 或 `~/.local/share` | `%LOCALAPPDATA%`，缺省 `~/AppData/Local` |
| `state_home()` | `$XDG_STATE_HOME` 或 `~/.local/state` | 同左 | `%LOCALAPPDATA%`，缺省 `~/AppData/Local` |
| `log_dir()` | `~/Library/Logs` | `state_home()/ai-rulec/log` | `%LOCALAPPDATA%\ai-rulec\logs` |

macOS 的 `config_home()` / `state_home()` 仍走 XDG 回退，而不是 `Library/Application Support` —— 这是 `platforms.py` 的现有行为，代理客户端的 Mac 专属目录由 `client_roots()` 单独给出（`~/Library/Application Support/com.follow.clash` 等）。

## 后台服务

三个平台共用同一个入口 `ai-rulec service`，命令语义一致：

```bash
ai-rulec service install     # 注册并启动后台 watch
ai-rulec service status      # 查看是否在跑、最近日志
ai-rulec service describe    # 打印本平台会生成的服务定义
ai-rulec service uninstall   # 停止并移除，不动 profile 和产物
```

选项按动词拆分：`install` / `describe` 接受 `--meta PATH`、`--interval SEC`、`--agents-interval SEC`、`--python PATH`；`install` / `uninstall` 接受 `--dry-run`；`status` 只接受 `--json`；`uninstall` 也接受 `--json`。

三个平台的安装器都只调用这个子命令，自己从不写 unit、也不调 `launchctl` / `systemctl` / `schtasks`。macOS 早期那个单独写 plist 的 `scripts/install_launchagent.sh` 已删除，`ai-rulec service install` 是 watch 的唯一入口。

仓库里还留着 `scripts/install_singbox_agent.sh`：它是**独立的、可选的 sing-box/Hiddify 专用助手**，不属于 `ai-rulec service`，也不会被任何安装器调用。只有当你想让 `ai-rulec singbox-watch` 常驻、又不想用统一的 `service` 子命令时才需要它——它只支持 macOS（LaunchAgent `com.ai-rulec.singbox-watch`），把 `<python> -m ai_rulec singbox-watch <config> --interval N --json` 注册为登录项，plist 写在 `~/Library/LaunchAgents/com.ai-rulec.singbox-watch.plist`，日志写到 `~/Library/Logs/ai-rulec-singbox-watch.log` / `.err.log`。默认配置路径是 Hiddify 的 `~/Library/Application Support/app.hiddify.com/data/current-config.json`；`--print` 只打印 plist，`--install` / `--uninstall` 才动系统。Linux / Windows 没有对应脚本，请用 `ai-rulec service install`（它跑的是 mihomo 的 watch）或自己写 unit / 计划任务。

| 平台 | 承载方式 | 日志 |
|---|---|---|
| macOS | per-user LaunchAgent（`launchd`，`~/Library/LaunchAgents/com.ai-rulec.watch.plist`） | `~/Library/Logs/ai-rulec-watch.log`、`.err.log` |
| Linux | systemd user unit | `$XDG_STATE_HOME/ai-rulec/log/`（默认 `~/.local/state/ai-rulec/log/`） |
| Windows | 当前用户的 Task Scheduler 任务（`ai-rulec-watch`，`/SC ONLOGON`） | 无持久日志文件（Task Scheduler 丢弃 stdout/stderr），用 `ai-rulec service status` 看状态 |

服务只负责规则 / cache 的生命周期与健康巡检，不会替你启动 FlClash、Hiddify 或 Surge；代理没启动时 `status` 会报 `proxy port ... is not listening`，这是预期行为。

两个平台特有的前提，`service install` 会警告但不会替你改系统：

- **Linux**：systemd user unit 在最后一个 session 结束时停止。要让它常驻，先执行一次 `sudo loginctl enable-linger $USER`；没开 linger 时 `install` / `status` 都会提示。
- **Windows**：计划任务用 `/SC ONLOGON`，即登录后启动；`/SC ONSTART`（开机即跑、早于登录）需要管理员 shell，安装器不会自动提权。

## 安装器

| 平台 | 入口 | 说明 |
|---|---|---|
| macOS | `./install.command`（Finder 双击） | 检查 Python → 建 venv → 装 mihomo（有 brew 时）→ 拉来源 → 构建 → 应用 → `ai-rulec service install`（LaunchAgent）→ 开控制台，编号 `1/8`–`8/8` |
| Linux | `scripts/install.sh` | 同样的 8 步顺序；mihomo 只检查不安装（发行版包或 GitHub release 二进制），服务用 systemd user unit；支持 `--dry-run` |
| Windows | `scripts/install.ps1` | 同样的 8 步顺序；mihomo 只检查不安装（`mihomo.exe` 需自行放进 PATH），服务用 Task Scheduler；支持 `-DryRun` |

安装器失败时都会停在终端/窗口里显示具体报错，不静默跳过。三者的产物位置和命令行为一致，差异只在服务管理器与解释器路径；步骤编号统一为 `1/8`–`8/8`（第 7 步是后台服务，第 8 步是打开控制台，可用 `--no-agent` / `--no-ui` 跳过并显示「已跳过」）。

## 已知缺口

- **Linux 缺真实客户端端到端证据、Windows 未在真机验证**：Linux 的安装链路与 systemd 服务已在容器内验证（见上），但容器里没有真实 FlClash/mihomo 客户端，apply 只写到模拟 profile；Windows 仍只有配置生成、单元测试和纯 Python 逻辑覆盖。首次安装请先 `--dry-run`，再小步真实写入。
- **客户端候选路径是猜测**：`client_roots()` 给的是常见安装位置，客户端的实际数据目录随版本和打包方式变化；以 `ai-rulec discover` 的输出为准，必要时用 `--root` 显式指定。
- **Surge 只在 macOS 有意义**：`surge` 子命令依赖本机 `surge-cli`，命令本身不检查 `os_family()`，只按 `surge.find_surge_cli()` 查找 —— Apple 的 App 内置路径仅在 macOS 上探测，其他平台只认 `PATH` 上的 `surge-cli`；找不到就报错退出，不会硬写。
- **Windows 文件占用**：FlClash 正在运行时可能持有 profile；`atomic_replace` 会重试，仍失败时会提示关闭客户端再重试，不会写半成品。
- **符号链接**：Windows 默认权限下无法创建符号链接，规则文件会退化为复制；两者的路由语义相同，但复制后源文件变化不会自动同步，需要重跑 `apply` / `watch`。
