# 发布清单

发布前逐项确认；每项都要有可复现的命令或证据，不靠记忆。

## 1. 名称与定位

- [x] 名称：`ai-rulec`（PyPI / GitHub / CLI 三者一致；PyPI `ai-rulec` 未被占用）
- [x] 定位：AI 服务规则的编译器与生命周期层（见 [PROJECT.md](PROJECT.md)）
- [x] 边界写清：不是节点商、不是 key 池、不是 MITM 产品、不是规则库

当前准备发布版本：**0.25.0**（`ai_rulec/__init__.py` 的 `__version__`，`pyproject.toml` 动态读取）。最新已发布 tag 以 `git tag --sort=-creatordate` 与 GitHub Releases 为准。每次发布前先把本文的版本号、wheel 名和测试数与实际对齐。

## 2. 文档

- [x] `README.md`：定位、快速开始（仓库内 + pip 安装两种）、15 组文档化子命令的命令表、客户端矩阵、后台服务、已知限制、开发与测试
- [x] `docs/PROJECT.md`：名称、定位、不做什么、目标用户、差异点
- [x] `docs/PLATFORMS.md`、`docs/LINUX.md`、`docs/WINDOWS.md`：三平台支持矩阵、目录约定、安装与后台服务
- [x] `docs/THIRD_PARTY.md`：7 个来源 + PyYAML 的归属与分发注意
- [x] `docs/LICENSE-ASSESSMENT.md`：许可证策略与逐来源结论
- [x] `docs/TRADEMARKS.md`：商标声明
- [x] `SECURITY.md`、`PRIVACY.md`
- [x] `CONTRIBUTING.md`、`CHANGELOG.md`
- [x] `LICENSE`：GPL-3.0 全文，`pyproject.toml` 用 SPDX `GPL-3.0-or-later`

## 3. 敏感数据

```bash
python3 scripts/check_secrets.py --history     # 必须 0 命中
git status --short                             # 不应出现 .sources/、out*/、profile、日志
```

- [x] 跟踪文件扫描：0 命中
- [x] git 历史扫描：0 命中
- [x] 无 `.env`/`.pem`/`.key`/`.p12`/`id_rsa`/credential 文件
- [x] 无绝对家目录路径、个人邮箱、订阅 URI、真实 profile id（测试夹具已中性化）
- [x] `.sources/`（~19MB）与 `out*/` 在 `.gitignore`
- [x] CI 内置该扫描，防止回归

## 4. 打包与可安装性

```bash
python3 -m pip wheel . --no-deps -w /tmp/wheel
python3 -m venv /tmp/venv && /tmp/venv/bin/pip install /tmp/wheel/*.whl
cd /tmp && /tmp/venv/bin/ai-rulec health --list
```

- [x] wheel 构建通过（`ai_rulec-0.25.0-py3-none-any.whl`）
- [x] 元数据含 `License: GPL-3.0-or-later`、`Project-URL`、`License-File`（`license = { text = ... }` 走的是 setuptools 65 兼容路径；要 `License-Expression` 需把构建要求提到 setuptools>=77）
- [x] 内置 `ai_rulec/data/{services,agents,sources}.yaml`，脱离仓库可运行
- [x] 仓库外的 `build` 给出可操作的 `SOURCE_ROOT` 提示（不是 traceback）

## 5. 测试与校验

```bash
./scripts/check.sh          # compileall + unittest
```

- [x] 全部单元测试通过（`unittest discover -s tests` 共发现 **430** 个用例（本地 **428 通过、2 跳过**）；macOS 上少量用例由 `skipUnless` 跳过，Linux / Windows 专属用例在三平台 CI 矩阵各自执行）
- [x] 真实 FlClash：AI 组与规则已合并进在用的订阅 profile（组数/规则数随订阅变化，实测 15 组 / 565 规则 / 22 providers 与 29 组 / 161 规则 / 60 providers 两种订阅均通过）、cache 全绿、`status --health` 7/7
- [x] sing-box / Hiddify、Surge 在配置副本上端到端验证
- [x] 三平台 CI 矩阵（`ubuntu-latest` / `windows-latest` / `macos-latest`，Python 3.11）：敏感信息扫描、`compileall`、`--help` 冒烟、`service describe --json`、`unittest discover`
- [x] `scripts/install.sh` 的参数解析、非 Linux 退出与 `--dry-run` 计划有单元测试，且已在 systemd 容器内跑通完整八步（unit active/enabled）；`install.command` 有 `bash -n` 语法检查；`scripts/install.ps1` 有静态回归套件，并已在真实 PowerShell 7.4（容器）中通过 PSParser 解析与 `-DryRun` 全流程——仍未在 Windows 真机跑过

## 6. 声明

- [x] 代码 GPL-3.0-or-later；仓库不含第三方数据与生成物
- [x] 无遥测、无账号、无上传
- [x] 商标：不隶属、未获背书；名称仅用于兼容性描述
- [x] 安全：私密报告渠道、支持范围、范围内/外分类
- [x] 免责：alpha；不担保；网络/出口/许可证由使用者自行确认

## 7. 发布动作（需人工确认）

每次发布执行以下动作；执行结果以 git tag、GitHub Releases 与 PyPI 的实际状态为准，不在本文手工维护一份容易过时的记录：

1. 确认本节前面的扫描、测试、wheel 与干净 venv smoke 全部通过。
2. `git tag v<version>` 并推送 tag。
3. 创建 GitHub Release，附 wheel 与源码包。
4. 确认 `publish-pypi.yml` 通过 trusted publishing 发布成功（OIDC，无需本地 token）；一次性环境配置见该 workflow 注释。
5. 确认 PyPI 页面版本、GitHub Release 与 `ai_rulec.__version__` 三者一致。
