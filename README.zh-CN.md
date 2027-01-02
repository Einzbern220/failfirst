# failfirst

[English](README.md) | 简体中文

**新测试应当证明自己的价值：没有这次修复时，它应该会失败。**

`failfirst` 会检查一个 Pull Request 中新增或修改的测试，把它们分别在 base 提交和 head 提交上各跑一遍，告诉你哪些测试**真正证明了修复有效**，哪些测试**本来就能过**。

```
$ python failfirst.py check --base origin/main --head HEAD

merge-base: 8abb77a8  head: 7996a89c
  [OK    ] tests/test_formatting.py::test_wrap_text_keeps_words_whole   (does not pass on base -> passes on head)
  [WEAK  ] tests/test_formatting.py::test_wrap_text_rejects_width_below_one  (already passes on base)
  ...
Summary: 4 proven, 3 weak, 0 broken, 0 error
```

`WEAK` 表示该测试在 base 上就已经通过，因此无法证明本次修复有效。只要发现任意 `weak` 测试，退出码即为 `1`。

## 为什么做这个工具

一个声称“修复了 X”并附带测试的 PR 很容易让人放心，但人工核实成本很高：测试可能测的是原本就能跑通的路径、覆盖偏了、或者断言太弱。在 AI 辅助 PR 越来越多的当下，“没有改动时这个测试会不会挂？”是最便宜、最适合自动化的检查之一。`failfirst` 只专注做好这一件事。

## 使用方法

需要 Python 3.8+ 和 `git`，无任何第三方 Python 依赖。

```bash
git clone https://github.com/OWNER/REPO && cd REPO

# 检查当前 PR（--base 为合入目标分支或提交）
python /path/to/failfirst.py check --base origin/main --head HEAD

# 仅列出检测到的新增/修改测试，不执行
python /path/to/failfirst.py check --base origin/main --head HEAD --dry-run

# 输出机器可读的 JSON（适合 CI 集成）
python /path/to/failfirst.py check --base origin/main --head HEAD --json
```

常用参数：

| 参数 | 说明 |
| --- | --- |
| `--repo` | 仓库路径（默认当前目录） |
| `--base` | 基准版本：分支、Tag 或 SHA（必填） |
| `--head` | 目标版本（默认 `HEAD`） |
| `--max N` | 只评估前 N 个检测到的测试 |
| `--timeout S` | 单个测试超时秒数（默认 120） |
| `--python` | 运行 Python 测试所用的解释器 |
| `--py-runner` | `TestCase` 方法的运行器，可选 `auto`（默认）、`pytest` 或 `unittest` |
| `--js-runner` | `auto`（默认）、`node`、`vitest` 或 `jest` |
| `--dry-run` | 仅列出测试目标，不运行 |
| `--json` | 输出 JSON 格式结果 |
| `--quiet` | 不打印失败测试的输出尾部日志 |
| `--keep` | 保留临时 worktree 便于调试 |

退出码：`0` 表示所有检测到的测试均为 `proven`（或未检测到变更测试，或全部被忽略）；`1` 表示存在至少一个 `weak` 测试；`2` 表示运行异常或存在 head 上未通过的测试。

### 忽略存量行为保护测试

重构和清理类 PR 常会新增本来就应在 base 上通过的测试。可在仓库根目录的 `.failfirstignore` 文件中列出它们，每行一个模式：

```
# 重构前先固定现有行为
tests/test_legacy.py
tests/characterization/
tests/test_parser.py::test_keeps_*
```

- 模式可匹配测试文件，也可匹配单个测试，写作 `path::test`（类中的测试写作 `path::Class::test`）。以 `/` 结尾的模式匹配整个目录。
- 这里使用简单的 glob，而非 `.gitignore` 语法：`*` 也会匹配 `/`，且不支持 `!`。
- 该文件从 head 提交读取，因此 PR 对它的新增或修改会出现在 diff 中。
- 被忽略的测试不会运行，也不影响退出码，但仍会列在输出中，并出现在 `--json` 的 `ignored` 字段里。

## 工作原理

1. 计算 `git merge-base base head` 并做 diff，筛选出新增或修改的测试文件。
2. 定位与新增行相交的测试函数：Python 通过 `ast` 解析测试函数/类，JavaScript 匹配 `test()` / `it()` 块范围。
3. 创建两个临时的 detached git worktree（分别位于 merge-base 和 head），将 head 版本的变更测试文件覆盖到 base worktree 上。
4. 在两个 worktree 中分别运行每个目标测试并分类：

| 结果 | 含义 |
| --- | --- |
| `proven` | base 上不通过，head 上通过（有效回归测试） |
| `weak` | base 上已经通过（未能证明本次修复） |
| `broken` | head 上未通过 |
| `error` | 无法评估（如环境/运行器错误、超时、未收集到测试） |

5. 清理临时 worktree 并返回对应退出码。

## 当前支持

- **Python (`pytest`)**：已有完整测试套件与真实仓库试点验证。
- **Python (`unittest`)**：支持 `unittest.TestCase` 和 `IsolatedAsyncioTestCase` 的测试方法，包括同一文件中定义的子类。`auto` 模式下，如果指定的解释器能导入 pytest，就优先使用 pytest，否则使用 `python -m unittest`。其他 Python 测试始终使用 pytest。
- **Node.js 内置测试**可通过 `--js-runner node` 指定。`auto` 模式下，使用 `import` 或 `require` 引入 `node:test` 的文件会用 Node 运行。其他文件按顺序检查根目录 `package.json` 中调用 `node --test` 的 `test` 脚本、Vitest 或 Jest 依赖，以及调用 `node --test` 的其他脚本。工具直接运行 `node --test`，按完整测试名筛选并读取 TAP 报告，不执行包内脚本。
- **JavaScript / TypeScript (`vitest` / `jest`)**：从 `package.json` 自动识别，并自动将仓库根目录的 `node_modules` 链接进临时 worktree。

环境依赖由调用方自行准备（解释器中需已安装测试运行器与项目依赖；读取自身包元数据的项目请先 `pip install -e .`）。当出现缺包、缺 pytest 插件、缺 `node_modules` 或 `filterwarnings = ["error"]` 等问题时，会归类为 `error`/`broken`（绝不会误判为 `proven`），并在 `Environment hints:` 与 `--json` 的 `hints` 字段给出诊断提示。

## 局限性

- **unittest 使用点分模块名**：例如，在仓库根目录下必须能以 `tests.test_calc` 导入 `tests/test_calc.py`。跳过的测试会被标记为 `error`。

- **聚焦单一目标**：只检查“在 base 上是否已通过”，不是变异测试工具，也不替代代码审查。
- **非修复类测试也会被标为 `weak`**：重构或新特性 PR 中合理的存量行为保护测试（characterization tests）在 base 上本来就会通过，需要结合 PR 语境解读，或将其列入 [`.failfirstignore`](#忽略存量行为保护测试)。
- **默认基准为 `merge-base`**：如需精确指定基准提交，请直接向 `--base` 传入对应 SHA。
- **Node.js 测试应使用唯一的字符串字面量名称**。Node 版本需支持 `--test-name-pattern` 和 `--test-reporter=tap`。未匹配、跳过、标记为 TODO 或无法唯一判定的测试会归为 `error`。动态名称和嵌套测试套件可能无法匹配。内置测试运行器本身不需要 npm 包或 `node_modules`；仅需安装被测项目自身的依赖。不支持的 Node 参数或模块加载错误会给出 Node 相关提示，而不是 Jest 或 Vitest 配置建议。

## 试点验证与案例报告

我们在 `pallets/click`、`tqdm/tqdm`、`pallets/jinja`、`pallets/werkzeug` 的 18 个变更集上做了小规模试点：**70 个测试 → 43 proven, 27 weak**。
- 完整数据与复现命令见 [docs/study.md](docs/study.md)
- 全部 5 个含 `weak` 的 `fix` 类 PR（共 10 个 `weak` 用例）的人工逐条核对报告见 [docs/cases.md](docs/cases.md)

## 开发与贡献

```bash
python -m pytest tests -q
python failfirst.py --help
```

核心实现刻意保持为单文件、仅依赖 Python 标准库的 `failfirst.py`。欢迎提 PR，详见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## License

MIT — 详见 [LICENSE](LICENSE)。
