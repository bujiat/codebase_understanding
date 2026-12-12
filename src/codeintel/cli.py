import argparse
import sys
from pathlib import Path

from codeintel.application.project_analysis import run_project_analysis, write_project_outputs
from codeintel.observe.trace import finish_run, start_run
from codeintel.application.project_evolution import run_project_evolution, write_evolution_outputs
from codeintel.indexing.project_summary import analyze_project_structure, format_structure_report
from codeintel.tools.read_file import ToolError
from codeintel.tools.symbol_lookup import find_references, get_symbol_definition, trace_feature
from codeintel.repository.git_client import (
    GitError,
    compare_revisions,
    get_commit_diff,
    get_commit_info,
    get_file_at_commit,
    get_file_history,
    get_repository_info,
    list_commits,
    prepare_repo,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="codeintel")
    subcommands = parser.add_subparsers(dest="command", required=True)

    project = subcommands.add_parser("analyze-project", help="分析仓库结构和核心模块")
    project.add_argument("--repo", required=True, help="本地路径或 GitHub 链接")
    project.add_argument(
        "--output",
        help="用户版 Markdown 报告路径。省略则打印到终端",
    )
    project.add_argument(
        "--context",
        help="Agent 用结构索引 JSON。默认：与 --output 同目录下的 <stem>-context.json",
    )
    project.add_argument(
        "--entry-command",
        help="要展开的启动命令名（pyproject scripts 左边那个词）。省略则自动选",
    )

    evolution = subcommands.add_parser("analyze-evolution", help="生成项目演进报告")
    evolution.add_argument("--repo", required=True, help="本地路径或 GitHub 链接")
    evolution.add_argument("--output", help="Markdown 路径。省略则打印到终端")
    evolution.add_argument(
        "--commit",
        help="在报告末尾追加这一提交的变更（可选）",
    )
    evolution.add_argument(
        "--entry-command",
        help="与 analyze-project 相同，用于解析替换表",
    )
    evolution.add_argument(
        "--months",
        type=int,
        default=3,
        help="演进分析时间窗（月），默认 3",
    )
    evolution.add_argument(
        "--min-commits",
        type=int,
        default=10,
        help="时间窗内提交不足时，至少分析最近多少条，默认 10",
    )
    evolution.add_argument(
        "--no-llm",
        action="store_true",
        help="不做模型深度解读（仅代码证据节）",
    )

    symbol = subcommands.add_parser("symbol", help="按名字查看函数或类的定义")
    symbol.add_argument("--repo", required=True, help="本地路径或 GitHub 链接")
    symbol.add_argument("--name", required=True, help="函数或类的名字")

    inventory = subcommands.add_parser("structure", help="输出结构盘点，不是项目理解报告")
    inventory.add_argument("--repo", required=True, help="本地路径或 GitHub 链接")
    inventory.add_argument("--output", help="Markdown 路径。省略则打印到终端")

    feature = subcommands.add_parser("trace-feature", help="追踪一个功能的实现")
    feature.add_argument("--repo", required=True, help="本地路径或 GitHub 链接")
    feature.add_argument("--question", required=True, help="要理解的功能或问题")

    references = subcommands.add_parser("references", help="查找符号出现的位置，不含定义行")
    references.add_argument("--repo", required=True, help="本地路径或 GitHub 链接")
    references.add_argument("--name", required=True, help="要查找的名字")

    commits = subcommands.add_parser("commits", help="列出从新到旧的提交")
    commits.add_argument("--repo", required=True, help="本地路径或 GitHub 链接")
    commits.add_argument("--limit", type=int, default=20, help="最多列出多少条，默认 20")

    compare = subcommands.add_parser("compare", help="比较两个提交改了哪些文件")
    compare.add_argument("--repo", required=True, help="本地路径或 GitHub 链接")
    compare.add_argument("--base", required=True, help="较旧的提交")
    compare.add_argument("--head", required=True, help="较新的提交")

    commit = subcommands.add_parser("analyze-commit", help="分析一次提交的变更和影响")
    commit.add_argument("--repo", required=True, help="本地路径或 GitHub 链接")
    commit.add_argument("--commit", default="HEAD", help="Commit ID，省略时分析当前分支的最新提交")
    commit.add_argument("--path", help="仓库内的文件路径。提供时列出历史，并显示它在该提交中的内容")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    status = "ok"
    error = ""
    output = str(getattr(args, "output", "") or "")
    try:
        repo_path = prepare_repo(args.repo)
        start_run(args.command, repo_path)
        if args.command == "analyze-commit":
            info = get_commit_info(repo_path, args.commit)
            print(info["commit_id"])
            print(info["subject"])
            print(f"{info['author']}  {info['date']}")
            diff = get_commit_diff(repo_path, args.commit)
            for item in diff["files"]:
                if "old_path" in item:
                    print(f"{item['status']}\t{item['old_path']} -> {item['path']}")
                else:
                    print(f"{item['status']}\t{item['path']}")
            print(diff["patch"], end="")
            if args.path:
                history = get_file_history(repo_path, args.path)
                print(f"文件历史  {history['path']}")
                for item in history["commits"]:
                    print(item["commit_id"])
                    print(item["subject"])
                    print(f"{item['author']}  {item['date']}")
                content = get_file_at_commit(repo_path, args.path, args.commit)
                print(f"文件内容  {content['commit_id']}  {content['path']}")
                print(content["content"], end="")
            return 0

        if args.command == "references":
            result = find_references(repo_path, args.name)
            print(result["commit_id"])
            if not result["matches"]:
                print(f"没有找到 {args.name}")
                return 0
            for item in result["matches"]:
                print(f"{item['path']}:{item['line']}  {item['text']}")
            if result["truncated"]:
                print("结果已截断")
            return 0

        if args.command == "commits":
            result = list_commits(repo_path, args.limit)
            print(result["commit_id"])
            for item in result["commits"]:
                print(f"{item['commit_id']}  {item['subject']}")
            if result["truncated"]:
                print("结果已截断")
            return 0

        if args.command == "compare":
            result = compare_revisions(repo_path, args.base, args.head)
            print(f"{result['base']}  {result['head']}")
            for item in result["files"]:
                if "old_path" in item:
                    print(f"{item['status']}\t{item['old_path']} -> {item['path']}")
                else:
                    print(f"{item['status']}\t{item['path']}")
            if result["truncated"]:
                print("结果已截断")
            return 0

        if args.command == "symbol":
            result = get_symbol_definition(repo_path, args.name)
            if not result["matches"]:
                print(f"没有找到 {args.name}")
                return 0
            for item in result["matches"]:
                print(f"{item['kind']}  {item['path']}:{item['line']}")
                print(item["text"])
                print()
            return 0

        if args.command == "structure":
            info = get_repository_info(repo_path)
            text = format_structure_report(info, analyze_project_structure(repo_path))
            if args.output:
                Path(args.output).write_text(text, encoding="utf-8")
                print(f"结构盘点已写入  {args.output}")
            else:
                print(text, end="")
            return 0

        if args.command == "analyze-project":
            info = get_repository_info(repo_path)
            result = run_project_analysis(repo_path, info, args.entry_command)
            if args.output:
                ctx = Path(args.context) if args.context else None
                document_path, ctx_path = write_project_outputs(Path(args.output), result, ctx)
                print(f"报告已写入  {args.output}")
                print(f"结构化结果已写入  {document_path}")
                print(f"索引已写入  {ctx_path}（供 Agent，非面向用户）")
            else:
                print(result["markdown"], end="")
            return 0

        if args.command == "analyze-evolution":
            info = get_repository_info(repo_path)
            result = run_project_evolution(
                repo_path,
                info,
                args.entry_command,
                commit=args.commit,
                months=args.months,
                min_commits=args.min_commits,
                use_llm=not args.no_llm,
            )
            if args.output:
                md_path, json_path = write_evolution_outputs(Path(args.output), result)
                print(f"演进报告已写入  {md_path}")
                print(f"结构化结果已写入  {json_path}")
            else:
                print(result["markdown"], end="")
            return 0

        if args.command == "trace-feature":
            print(trace_feature(repo_path, args.question), end="")
            return 0

        print("尚未实现")
        return 0
    except (GitError, ToolError) as exc:
        status = "error"
        error = str(exc)
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        status = "error"
        error = str(exc)
        raise
    finally:
        recorded = finish_run(status, final_output=output, error=error)
        if recorded:
            print(f"运行记录  {recorded}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
