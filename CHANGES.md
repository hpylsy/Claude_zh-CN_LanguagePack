# 与上游的差异

本仓库 fork 自 [pheohu-42/Claude_zh-CN_LanguagePack](https://github.com/pheohu-42/Claude_zh-CN_LanguagePack)（Pheo Hu，CC BY-NC-SA 4.0），在此基础上做了以下增强：

## 新增

### Linux 支持（aaddrick `.deb`）

- `LanguagePack.linux.py`：Linux 安装/卸载入口，针对
  `/usr/lib/claude-desktop/node_modules/electron/dist` 这种 deb 包结构
- `安装中文语言包.sh` / `卸载中文语言包.sh`：终端启动器
- `auto_replacements.py`：从前端 SPA 自动提取的 10000+ 条
  `defaultMessage:` 替换对（由 `regen_auto_replacements.py` 离线生成）
- `regen_auto_replacements.py`：替换表的离线生成器，带"已 patch 安装下回退到原始 backup"的容错
- `diag/`：离线静态校验工具集
  - `simulate_patch.py`：在 `/tmp/zhcn-sim/` 沙盒里复跑安装逻辑
  - `check.js`：用 acorn 静态语法校验所有改过的 JS bundle
  - `audit_quotes.py` / `fix_quotes.py`：扫描并修复翻译里破坏 JS 字面量的 ASCII 双引号

Linux 下采用"只 patch `resources/` 子树、绝不动 `app.asar`"的策略，避免触发 `.deb` 包内 frame-fix wrapper 的升级监视进入"弹通知 → 重启"循环。

### 翻译修正

修正 `translated-zh-CN/ion-dist/zh-CN.json` 中 9 条带 ASCII 双引号的翻译，改用中文弯引号（`"…"` / U+201C / U+201D）。这些条目原样注入 `defaultMessage:"..."` JS 字符串字面量时会触发 SyntaxError，导致 Linux 下渲染端模块加载失败、Claude Desktop 启动后白屏。修复后所有前端 bundle 静态语法校验全绿。

### 文档

- `README.md` 增加 Linux 安装/卸载/原理/排错章节
- `diag/README.md`：诊断工具用法与二分排查指引
- 本文件 `CHANGES.md`：与上游的差异清单
- `NOTICE` 更新：明确标注衍生版本的维护者与上游署名

## 沿用

Windows / macOS 的所有功能、`translated-zh-CN/` 下其他翻译资源、`LanguagePack.ps1` / `LanguagePack.mac.py` / `extracted-en-US/` 目录均沿用上游版本，未做修改。

## 协议

本项目沿用上游的 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0) 协议。任何基于本项目的衍生作品也必须以同协议发布，并保留原作者 Pheo Hu 与本仓库维护者 hpylsy 的署名。
