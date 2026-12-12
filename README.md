# Codebase Intelligence

给陌生仓库生成**可核对**的项目理解报告和项目演进报告。重要结论尽量带 `路径:行号` 或 commit；证据不够写**未知**。

## 环境

- Python 3.11+
- Git
- 可选：DeepSeek 等模型（`src/codeintel/.env` 或环境变量，见 `model_config.py`）

## 安装

```powershell
cd D:\testProject\fullstack\codebase-intelligence
py -3 -m pip install -e .
```

未安装时可在项目目录执行：

```powershell
$env:PYTHONPATH="src"
```

## 常用命令

```powershell
# 项目理解（Markdown + JSON + 结构索引）
py -3 -m codeintel.cli analyze-project --repo <路径或 GitHub URL> --output report.md

# 项目演进（Git 窗口 + 代码证据；配置模型后追加深度解读与 mermaid 关系图）
py -3 -m codeintel.cli analyze-evolution --repo <路径> --output evolution.md
py -3 -m codeintel.cli analyze-evolution --repo <路径> --no-llm --output evolution.md
py -3 -m codeintel.cli analyze-evolution --repo <路径> --months 3 --min-commits 10 --output evolution.md

# 只看某次提交的 .py 片段（可写在演进报告末尾）
py -3 -m codeintel.cli analyze-evolution --repo <路径> --commit 40fa36522015 --output one.md

# 结构盘点（不是理解报告）
py -3 -m codeintel.cli structure --repo <路径>

# 按符号追踪定义与引用
py -3 -m codeintel.cli trace-feature --repo <路径> --question DefaultAgent
```

模型未配置时：理解报告里的模型调查为未知；演进仍有代码证据节，深度解读需模型（可用 `--no-llm` 跳过）。

## 产物

| 命令 | Markdown | JSON |
|------|----------|------|
| analyze-project | `--output` | 同目录 `<stem>.json`、`<stem>-context.json` |
| analyze-evolution | `--output` | 同目录 `<stem>.json` |

上下文日志（模型调查时）：`logs/context-*.jsonl`。

## 测试

```powershell
$env:PYTHONPATH="src"
py -3 tests/test_checks.py
py -3 tests/test_evolution.py
```

## 人工基线

见 [docs/baseline/README.md](docs/baseline/README.md)。对照测试需你先写好基线。

## 安全

默认只读，不修改目标仓库。不要把 API 密钥提交到 Git。