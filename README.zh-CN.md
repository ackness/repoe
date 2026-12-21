# RePoE

[English](README.md) | **简体中文**

RePoE 为《流放之路》工具开发者提供游戏数据。本纯 Python 分支维护面向 [PoBR](https://github.com/ackness/pobr) 与 [poe2-zh-cn-stats](https://github.com/ackness/poe2-zh-cn-stats) 的 PoE2 客户端获取、解码与中立事实发布流水线，同时保留上游的 PoE1 与 PoE2 解析器。

RePoE 读取客户端资源，保留其物理身份与相互关系，并打包为确定性的版本化归档（`facts/<patch>-<n>`、`art/<patch>-<n>` 与 `china-text/<patch>-<n>`）。每个归档都记录其来源 pin、导出回执与验证范围。

## 从这里开始

| 你想要…… | 阅读 |
| --- | --- |
| 使用已发布的事实归档 | tag 为 `facts/<patch>-<n>` 的 [GitHub Releases](https://github.com/ackness/repoe/releases)（[Release 包含什么](RELEASING.md#publish)） |
| 搭建导出器环境或在本地提取 | 下文的[开发](#开发)与[导出数据](#导出数据) |
| 提取并发布新的 PoE2 补丁（0 PR） | [RELEASING.md](RELEASING.md)（`facts:extract` → `facts:publish` 或 `publish-facts.yml`） |
| 查看客户端资源及其来源 | [客户端获取](RePoE/docs/client/client-sources.md)与[资源查找](RePoE/docs/client/client-index.md) |
| 查找原生契约或归档结构 | 下文的[数据契约](#数据契约)与[文档索引](RePoE/docs/README.md) |
| 在这里修改代码或 schema | [AGENTS.md](AGENTS.md)（规则、目录结构、验证）与 [CONTRIBUTING.md](CONTRIBUTING.md) |

## 在 PoBR 生态中的角色

RePoE 负责客户端获取、解码、中立事实包（`facts/<patch>-<n>`、衍生 WebP 视觉图集 `art/<patch>-<n>` 以及异步的 `china-text/<patch>-<n>`）与独立 `trade2` 交易目录快照；[poe2-zh-cn-stats](https://github.com/ackness/poe2-zh-cn-stats) 负责翻译与 `locale/<patch>-<n>`；[PoBR](https://github.com/ackness/pobr) 负责常青领域规则、`pobr-pack` 编译、计算引擎与 Web 应用。三仓本地联调与跨仓提 PR 流程见 PoBR 的[跨仓贡献指南](https://github.com/ackness/pobr/blob/master/docs/cross-repo-guide.zh-CN.md)。

## 提供什么

| 层 | 内容 | 使用者 |
| --- | --- | --- |
| 客户端输入 | 明确选定的客户端资源、固定 schema 版本、获取回执与资源摘要 | 导出器与来源校验 |
| 中立事实（`facts/<patch>-<n>`） | 单一确定性归档 `repoe-facts-<patch>.zip`，包含 F77 DAT/PSG 事实、制作事实、动态 `.it` 继承闭包、角色元数据（`.ot` 闭包）、补充 DAT 表、CSD 分支闭包、官方天赋树参考与英文／繁体中文展示表 | PoBR（`pobr-pack`）与 `poe2-zh-cn-stats` |
| 视觉图集（`art/<patch>-<n>`） | 衍生 WebP 精灵图集（`repoe-art-<patch>.zip`，`repoe-art-manifest/v1`），覆盖装备、传奇、珠宝、天赋树、技能／宝石图标与 PoE2 界面框体 | PoBR Web（`web/art.lock.json`） |
| 国服文本（`china-text/<patch>-<n>`） | 异步发布的国服衍生简体中文 CSD 与展示表（不含任何原始客户端文件） | `poe2-zh-cn-stats` |
| 交易目录快照（独立） | 固定的只读 PoE2 `trade2` items/stats 快照（`client:trade`）与离线确定性传奇／词条目录候选（`trade:candidate`），来源回执记于 `sources/trade-catalog-receipt.json`，独立于 `facts/<patch>-<n>` 与 `sources/sources.lock.json` | PoBR 与离线目录校验 |
| 旧版导出 | 属性、词缀、基底物品、宝石、职业、制作及其他上游 JSON 格式 | 现有 PoE 工具 |

各个包的范围不同。事实导出成功不代表游戏语义完整。本地化文本不代表国际服与国服数值相同。

## 使用已发布的包

每个事实版本都是一个 GitHub Release `facts/<patch>-<n>`，包含两个附件：`repoe-facts-<patch>.zip`（根 `manifest.json` 采用 `repoe-release-input/v1`）与 `SHA256SUMS`。异步国服衍生文本以 `china-text/<patch>-<n>` 发布，包含 `repoe-china-text-<patch>.zip` 与 `SHA256SUMS`。下游消费者不需要 Python、客户端安装或本仓库的 checkout。

历史上的 `game/*`、`inputs/*` 与 `handoff/*` tag 保持不可变（[原因](AGENTS.md#never-move-or-rewrite)），以保留旧消费者与来源追溯记录。

## 开发

安装 [mise](https://mise.jdx.dev/)，在仓库根目录运行：

```sh
mise trust
mise install --locked
mise bootstrap --only packages
mise run setup
mise run check
```

`mise.lock` 固定 Python 和 uv 的版本，`uv.lock` 固定 Python 依赖，包括 PyPoE 的完整 Git revision。`setup` 用 `uv sync --locked` 创建 `.venv`。首次安装需要联网；Linux 上声明的软件包是 C 编译器，用来构建只发布源码包的依赖。

`check` 校验依赖锁和 schema 校验和，运行 Ruff 与离线回归测试（含 Markdown 链接校验），并检查 CLI。它不下载客户端，也不发布数据。只想做更窄的检查时用 `mise run test` 或 `mise run lint`。

CI 对每个 PR 和 `master` 推送运行 `verify.yml`；常规补丁发布通过 `master` 上的 `publish-facts.yml` 一键触发（见 [AGENTS.md](AGENTS.md#ci)）。

## 导出数据

单命令提取与发布 PoE2 中立事实包：

```sh
mise run facts:extract -- --patch latest                    # 从官方 CDN 提取最新补丁至 .cache/release/facts-<patch>/
mise run facts:extract -- --patch 1.0.0.4.3 --client-ggpk /path/to/PoE2
mise run facts:publish -- --patch latest                    # 演练：提取、校验、暂存并打印发布命令
mise run facts:publish -- --patch latest --yes              # 在干净的 master 上发布 facts/<patch>-<n>
```

上游旧版导出器通过 `repoe` CLI 运行：

```sh
mise exec -- repoe --help
mise exec -- repoe --version poe2 -o RePoE/data/poe2
```

单项原生导出器（`facts:candidate`、`facts:validate`、`tables:candidate`、`descriptions:candidate`、`facts:player`）、独立 `trade2` 交易目录快照任务（`client:trade`、`trade:candidate`，独立于 `facts/*` 与 `sources/sources.lock.json`，来源回执记于 `sources/trade-catalog-receipt.json`）以及 schema 校验任务（`schema:check`、`schema:candidate`）仍在 `mise.toml` 中保留。[`schema/`](schema/README.md) 说明固定 dat-schema 的更新流程。

## 目录结构

```text
RePoE/parser/                 上游 PoE1 与 PoE2 导出器（repoe CLI 是 RePoE/run_parser.py）
RePoE/poe/                    上游 PyPoE 文件格式扩展
RePoE/schema/, RePoE/model/   上游旧版 JSON schema 及其生成的模型
RePoE/client/                 补丁观测、获取、草稿、资源查找、本地捕获、交易目录快照与导出回执
RePoE/native/                 原生事实、表、描述、继承、元数据、制作、玩家上下文与交易目录导出器
RePoE/release/                单包事实提取、发布与国服衍生文本打包
RePoE/trade_snapshot.py       stat_translations 使用的离线交易文本快照读取器
RePoE/docs/                   格式与契约，按代码分组（索引：RePoE/docs/README.md）
schema/                       pin 住的 dat-schema 及其来源
sources/                      原始材料来源台账（sources.lock.json）、trade-catalog-receipt.json 与保留的来源元数据
tests/                        离线 Python 回归测试：client/、native/、release/、parser/、test_docs.py
scripts/                      维护脚本（复现 PyPoE pin）
.github/workflows/            verify.yml 与 publish-facts.yml
.cache/                       本地候选、CDN 范围缓存与发布暂存；Git 忽略
RePoE/data/                   旧版导出的默认目录；Git 忽略
```

哪些路径来自上游、新代码放在哪里、哪些文件必须保持字节不变：见 [AGENTS.md](AGENTS.md#layout)。

## 数据契约

| 主题 | 文档 |
| --- | --- |
| 事实与图集发布流水线 | [事实提取与发布流水线](RePoE/docs/release/facts-pipeline.md)、[视觉图集流水线](RePoE/docs/release/art-pipeline.md)与 [RELEASING.md](RELEASING.md) |
| 客户端获取与补丁观测 | [来源](RePoE/docs/client/client-sources.md)、[版本](RePoE/docs/client/client-version.md)、[草稿](RePoE/docs/client/client-source-draft.md)、[查找](RePoE/docs/client/client-index.md)、[校验](RePoE/docs/client/source-rebinding.md)、[本地捕获](RePoE/docs/client/client-capture.md)、[交易目录快照](RePoE/docs/client/client-trade-catalog.md) |
| 原生技能与宝石 | [基础事实](RePoE/docs/native/native_facts.md)、[核心技能](RePoE/docs/native/native_core_skills.md)、[宝石约束](RePoE/docs/native/native_gems.md) |
| 物品、角色与制作 | [物品／角色事实](RePoE/docs/native/native_items_actors.md)、[物品继承](RePoE/docs/native/native_item_inheritance.md)、[玩家上下文](RePoE/docs/native/native_player_context.md)、[制作事实](RePoE/docs/native/native_crafting_facts.md)、[交易目录导出](RePoE/docs/native/native_trade_catalog.md) |
| 描述与语言 | [CSD 分支](RePoE/docs/native/native_descriptions.md)、[补充／本地化表](RePoE/docs/native/native_tables.md)、[描述关系](RePoE/docs/native/description_relations.md) |
| 旧版 JSON 格式 | [属性](RePoE/docs/stats.md)、[词缀](RePoE/docs/mods.md)、[物品](RePoE/docs/base_items.md)、[宝石](RePoE/docs/gems.md)、[增幅物（augments）](RePoE/docs/augments.md)，以及[其他领域文件](RePoE/docs/README.md#legacy-json-formats-repoeparser) |

除本页外，文档均为英文。

## 上游与致谢

本仓库从保留的上游 fork 快照开始。一次性的历史裁剪、提交映射和已有 checkout 的迁移见[历史与克隆大小](RePoE/docs/history.md)。

本 fork 源自 [repoe-fork/RePoE](https://github.com/repoe-fork/RePoE) 和 [brather1ng/RePoE](https://github.com/brather1ng/RePoE)，最初为 PoESkillTree 开发。客户端解析使用 [PyPoE](https://github.com/Project-Path-of-Exile-Wiki/PyPoE) 和 [poe-tool-dev DAT schema](https://github.com/poe-tool-dev/dat-schema)。

代码许可见 [LICENSE.md](LICENSE.md)；schema 的署名见 [schema/](schema/README.md)。《流放之路》游戏数据归 Grinding Gear Games 所有。发布的来源与生成的数据保留各自上游的权利。
