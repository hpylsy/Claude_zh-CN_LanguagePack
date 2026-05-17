# Linux 诊断工具

针对 `LanguagePack.linux.py` 的离线静态校验工具集，**不会**触碰 live install。

## 解决了什么问题

最早一次安装跑完后，Claude Desktop 启动后只剩白屏。`launcher.log` 里看不到 JS 错误，DevTools 也来不及挂上。把 patcher 的逻辑在沙盒里复跑一遍，用 acorn 解析每个 bundle，立刻暴露出根因：两条 `defaultMessage` 翻译里夹了未转义的 ASCII `"`，把外层 JS 字符串字面量提前闭合了。

## 文件

| 文件 | 作用 |
|---|---|
| `simulate_patch.py` | 从最旧的 backup 拉取 ion-dist 到 `/tmp/zhcn-sim/ion-dist`，按 patcher 完全相同的逻辑跑一遍。`--no-auto` / `--no-hardcoded` / `--no-whitelist` 用于二分定位。 |
| `check.js` | 用 acorn 以 ES module 模式解析每个 `*.js`，报错带文件名 + 偏移量 + 80 字节上下文。 |
| `audit_quotes.py` | 扫描 `translated-zh-CN/ion-dist/zh-CN.json`，列出含未转义 ASCII `"` 的翻译。 |
| `fix_quotes.py` | 一键把上述翻译里的 ASCII `"` 改成中文弯引号 `"…"`（U+201C / U+201D），交替分配开闭。 |

## 用法

```bash
# 0. 安装 acorn（一次性，约 100KB）
cd diag && npm install acorn && cd ..

# 1. 体检翻译 catalog
python3 diag/audit_quotes.py
# 如有报告 → python3 diag/fix_quotes.py 自动修复

# 2. 重新生成 auto_replacements.py（catalog 改过后必跑）
python3 regen_auto_replacements.py

# 3. 在沙盒里跑一遍 patcher
python3 diag/simulate_patch.py

# 4. 静态语法校验
node diag/check.js /tmp/zhcn-sim/ion-dist
```

干净的输出最后一行是 `Total: N checked, 0 failed`。任何 `FAIL:` 都意味着装上去会白屏，要根据 context 反推哪条替换出了问题。

## 二分排查

某次 patch 后 Claude 又起不来，`check.js` 全绿但仍白屏：

```bash
python3 diag/simulate_patch.py --no-hardcoded   # 只保留 auto_replacements
node diag/check.js /tmp/zhcn-sim/ion-dist

python3 diag/simulate_patch.py --no-auto        # 只保留 HARDCODED
node diag/check.js /tmp/zhcn-sim/ion-dist
```

哪一半失败就深挖哪一半。如果两半都能 parse 但运行时仍然白屏，那大概率不是 JS 语法问题，而是 i18n catalog 里的 ICU plural / select 结构（react-intl 解析阶段出错），需要挂上 DevTools 看运行时报错。
