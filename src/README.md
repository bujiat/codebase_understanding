# Codebase Intelligence

面向代码仓库的理解与演进分析工具。

读取源码和 Git 历史，生成带代码证据的项目理解报告与演进报告。重要结论尽量附 `路径:行号` 或 Commit；证据不足时标记为未知。

## 功能

- **项目理解**：分析项目职责、模块、架构、核心流程和设计。
- **项目演进**：分析重要提交，还原变更前后的实现及影响。
- **代码查询**：查看结构、符号定义、引用和 Git 历史。
- **运行追踪**：记录模型调用、工具调用和执行过程。

## 环境

- Python 3.11+
- Git
- 可选：兼容 OpenAI Chat Completions API 的模型服务

## 安装

```
py -3 -m pip install -e .
```

也可直接运行：

```
$env:PYTHONPATH = "src"
py -3 -m codeintel.cli --help
```

## 模型配置

在 `src/codeintel/.env` 中配置：

```
MODEL_NAME=deepseek-chat
MODEL_BASE_URL=https://api.deepseek.com
MODEL_API_KEY=your-api-key
```

也可使用环境变量：

```
CODEINTEL_MODEL_NAME
CODEINTEL_MODEL_BASE_URL
CODEINTEL_MODEL_API_KEY
```

不配置模型时，仍可使用部分静态分析和 Git 分析功能。

## 使用

### 项目理解

```
codeintel analyze-project --repo <仓库路径> --output report.md
```

生成 Markdown 报告、JSON 结果和结构索引。

### 项目演进

```
codeintel analyze-evolution --repo <仓库路径> --output evolution.md
```

指定分析范围：

```
codeintel analyze-evolution --repo <仓库路径> --months 3 --min-commits 10 --output evolution.md
```

不使用模型：

```
codeintel analyze-evolution --repo <仓库路径> --no-llm --output evolution.md
```

分析指定提交：

```
codeintel analyze-evolution --repo <仓库路径> --commit <commit-id> --output evolution.md
```

### 代码查询

```
# 结构盘点
codeintel structure --repo <仓库路径>

# 功能追踪
codeintel trace-feature --repo <仓库路径> --question "DefaultAgent"

# 符号定义
codeintel symbol --repo <仓库路径> --name DefaultAgent

# 符号引用
codeintel references --repo <仓库路径> --name DefaultAgent

# 提交历史
codeintel commits --repo <仓库路径> --limit 20

# 提交比较
codeintel compare --repo <仓库路径> --base <旧提交> --head <新提交>

# 提交分析
codeintel analyze-commit --repo <仓库路径> --commit <commit-id>
```

`--repo` 支持本地仓库路径或 GitHub URL。

## 输出

| 命令                  | 产物                 |
| ------------------- | ------------------ |
| `analyze-project`   | Markdown、JSON、结构索引 |
| `analyze-evolution` | Markdown、JSON      |
| 其他命令                | 终端输出               |

运行记录保存在 `.runs/`。

## 测试

```
$env:PYTHONPATH = "src"
py -3 -m pytest -q
```

## 限制

- Python 是当前支持最完整的语言。
- 静态分析无法覆盖所有动态行为。
- 分析质量受模型、上下文和代码证据影响。
- 模型推断需要结合源码核对。

## 安全

- 默认只读，不修改目标仓库。
- 不要提交 API 密钥、`.env` 或含敏感信息的运行记录。
- 使用模型服务时，源码和分析上下文可能发送至对应服务。
