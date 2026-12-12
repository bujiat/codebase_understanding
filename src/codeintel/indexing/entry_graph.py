import ast
from pathlib import Path


def build_entry_graph(repo_path: str, manifest: dict, entry_command: str | None = None) -> dict:
    """从 pyproject scripts 定位入口，再用 AST 取一层本仓库 import。"""
    root = Path(repo_path)
    roots = manifest.get("package_roots") or ["src", "."]
    entries = _script_entries(root, roots, manifest.get("scripts") or {})
    primary, selection_note = _primary_entry(entries, manifest.get("name"), entry_command)

    modules: list[dict] = []
    edges: list[dict] = []
    seen: set[str] = set()
    call_site = None
    calls: list[dict] = []

    if primary and primary.get("path"):
        _add_module(
            modules,
            seen,
            root,
            module=primary["module"],
            path=primary["path"],
            kind="entry",
        )
        _follow_imports(root, roots, primary, modules, edges, seen)
        _follow_string_mappings(root, roots, modules, edges, seen)
        call_site, calls = _entry_calls(root / primary["path"], primary.get("qualname") or "")
        if call_site:
            call_site["path"] = primary["path"]
            _attach_call_targets(root, roots, primary["path"], calls, modules)
        if calls:
            _attach_run_core_loop(root, calls[-1])

    parts = []
    if primary and primary.get("path"):
        parts = _entry_parts(root, roots, primary["path"], primary.get("qualname") or "")

    execution_facts: list[dict] = []
    if calls:
        execution_facts.extend((calls[-1].get("core_loop") or {}).get("facts") or [])
        dotted = _default_class(calls)
        if dotted:
            for item in _class_execution_facts(root, roots, dotted):
                if item["name"].endswith(".execute"):
                    item["role"] = "default_execute"
                execution_facts.append(item)
    model_fallback = _model_fallback(root, roots, calls)
    if model_fallback:
        referenced = _model_method_names(execution_facts)
        for item in _class_execution_facts(root, roots, model_fallback["dotted"], "query", referenced):
            if item["name"].endswith(".query"):
                item["role"] = "default_query"
            execution_facts.append(item)
    _attach_exception_bases(root, roots, execution_facts)
    execution_flow, exception_links = _execution_flow(execution_facts)
    architecture = _architecture(root, roots, primary)

    return {
        "primary_command": primary["command"] if primary else None,
        "selection_note": selection_note,
        "entries": entries,
        "modules": modules,
        "edges": edges,
        "call_site": call_site,
        "calls": calls,
        "parts": parts,
        "execution_facts": execution_facts,
        "execution_flow": execution_flow,
        "exception_links": exception_links,
        "model_fallback": model_fallback,
        "architecture": architecture,
    }


def build_analysis_document(repo_info: dict, graph: dict) -> dict:
    """报告骨架：事实挂证据编号。"""
    evidences: list[dict] = []
    modules_out: list[dict] = []

    for index, module in enumerate(graph["modules"], start=1):
        evidence_id = f"ev-{index}"
        evidences.append(
            {
                "id": evidence_id,
                "kind": "source",
                "path": module["path"],
                "line_start": module["line"],
                "line_end": module["line"],
                "excerpt": module["text"],
            }
        )
        modules_out.append(
            {
                "name": module["label"],
                "module": module["module"],
                "path": module["path"],
                "kind": module["kind"],
                "summary": {
                    "type": module["summary_type"],
                    "text": module["text"],
                    "evidence_ids": [evidence_id],
                },
            }
        )

    return {
        "repository": {
            "path": repo_info["path"],
            "commit_id": repo_info["commit_id"],
            "branch": repo_info["branch"],
        },
        "primary_command": graph["primary_command"],
        "selection_note": graph.get("selection_note"),
        "entries": graph["entries"],
        "edges": graph["edges"],
        "modules": modules_out,
        "evidences": evidences,
        "call_site": graph.get("call_site"),
        "calls": graph.get("calls") or [],
        "parts": graph.get("parts") or [],
        "execution_flow": graph.get("execution_flow") or [],
        "exception_links": graph.get("exception_links") or [],
        "model_fallback": graph.get("model_fallback") or {},
        "architecture": graph.get("architecture") or {},
        "design_changes": graph.get("design_changes") or [],
        "history_events": graph.get("history_events") or [],
        "unknowns": [
            "说明文字是否与源码一致",
            "作者没有写下的设计动机",
            "架构评价",
        ],
    }


def _architecture(root: Path, roots: list[str], primary: dict | None) -> dict:
    """接口、按接口写的构造参数、本项目包之间的引用。只读 class 和 import。"""
    empty = {"interfaces": [], "bindings": [], "implementations": [], "dependencies": [], "author": None}
    if not primary or not primary.get("module"):
        return empty
    top = primary["module"].split(".")[0]
    pkg = resolve_module(root, roots, top)
    if not pkg:
        return empty
    pkg_dir = (root / pkg).parent
    files = [path for path in pkg_dir.rglob("*.py") if path.is_file() and "__pycache__" not in path.parts]
    classes: list[dict] = []
    dependencies: list[dict] = []
    registries: list[dict] = []
    seen_dep: set[tuple[str, str]] = set()
    file_docs: dict[str, dict] = {}
    for file in files:
        rel = file.relative_to(root).as_posix()
        tree = _parse(file)
        if not isinstance(tree, ast.Module):
            continue
        source_pkg = _own_package(top, file, pkg_dir)
        doc = _module_author(tree, rel)
        if doc:
            file_docs[rel] = doc
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                classes.append(_class_shape(node, rel))
            elif isinstance(node, ast.Assign):
                table = _selection_table(tree, node, rel)
                if table:
                    registries.append(table)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                target = _import_package(top, node.module)
                if not target or target == source_pkg or (source_pkg, target) in seen_dep:
                    continue
                seen_dep.add((source_pkg, target))
                dependencies.append(
                    {"source": source_pkg, "target": target, "path": rel, "line": node.lineno}
                )
    names = {item["name"] for item in classes if item["interface"]}
    interfaces = [item for item in classes if item["interface"]]
    author_paths = {item["path"] for item in interfaces}
    author_paths.update(item["path"] for item in registries)
    authors = [file_docs[path] for path in sorted(author_paths) if path in file_docs]
    for table in registries:
        chosen = next((item for item in table["getters"] if item["returns"] in names), table["getters"][0])
        table["function"] = chosen["function"]
        table["returns"] = chosen["returns"]
        table["function_line"] = chosen["line"]
        del table["getters"]
    bindings = []
    implementations = []
    for item in classes:
        if item["interface"]:
            continue
        params = [param for param in item["parameters"] if param["type"] in names]
        if params:
            bindings.append(
                {"class": item["name"], "path": item["path"], "line": item["line"], "parameters": params}
            )
        for base in item["bases"]:
            if base in names:
                implementations.append(
                    {"class": item["name"], "base": base, "path": item["path"], "line": item["line"]}
                )
    return {
        "interfaces": [
            {"name": item["name"], "base": item["kind"], "methods": item["methods"], "path": item["path"], "line": item["line"]}
            for item in interfaces
        ],
        "bindings": bindings,
        "implementations": implementations,
        "registries": registries,
        "dependencies": sorted(dependencies, key=lambda item: (item["source"], item["target"])),
        "authors": authors,
    }


def _own_package(top: str, file: Path, pkg_dir: Path) -> str:
    parts = file.relative_to(pkg_dir).parts[:-1]
    return top if not parts else f"{top}.{parts[0]}"


def _import_package(top: str, module: str) -> str | None:
    if module != top and not module.startswith(top + "."):
        return None
    bits = module.split(".")
    return top if len(bits) == 1 else f"{top}.{bits[1]}"


def _class_shape(node: ast.ClassDef, path: str) -> dict:
    bases = [base.id if isinstance(base, ast.Name) else base.attr for base in node.bases if isinstance(base, (ast.Name, ast.Attribute))]
    methods = []
    parameters = []
    init_line = node.lineno
    for item in node.body:
        if isinstance(item, ast.FunctionDef) and not item.name.startswith("_"):
            methods.append(item.name)
        elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name) and not item.target.id.startswith("_"):
            methods.append(item.target.id)
        elif isinstance(item, ast.FunctionDef) and item.name == "__init__":
            init_line = item.lineno
            for arg in item.args.args:
                if arg.arg != "self" and isinstance(arg.annotation, ast.Name):
                    parameters.append({"name": arg.arg, "type": arg.annotation.id})
    kind = "Protocol" if "Protocol" in bases else "ABC" if "ABC" in bases else ""
    return {
        "name": node.name,
        "bases": bases,
        "interface": bool(kind),
        "kind": kind,
        "methods": methods,
        "parameters": parameters,
        "path": path,
        "line": init_line if parameters else node.lineno,
    }


def _selection_table(tree: ast.Module, node: ast.Assign, path: str) -> dict | None:
    """短名字到实现类路径的字典，并且同文件有函数用它做 .get。"""
    if len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
        return None
    if not isinstance(node.value, ast.Dict):
        return None
    entries = []
    for key, value in zip(node.value.keys, node.value.values):
        if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
            continue
        if not isinstance(value, ast.Constant) or not isinstance(value.value, str):
            continue
        if value.value.count(".") < 2:
            continue
        entries.append({"key": key.value, "value": value.value})
    if len(entries) < 2:
        return None
    name = node.targets[0].id
    getters = _table_getters(tree, name)
    if not getters:
        return None
    return {
        "name": name,
        "path": path,
        "line": node.lineno,
        "entries": entries,
        "getters": getters,
    }


def _table_getters(tree: ast.Module, table: str) -> list[dict]:
    found = []
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        uses = False
        for child in ast.walk(node):
            if (
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Attribute)
                and child.func.attr == "get"
                and isinstance(child.func.value, ast.Name)
                and child.func.value.id == table
            ):
                uses = True
                break
        if not uses:
            continue
        returns = node.returns.id if isinstance(node.returns, ast.Name) else ""
        found.append({"function": node.name, "returns": returns, "line": node.lineno})
    return found


def _module_author(tree: ast.Module, path: str) -> dict | None:
    doc = ast.get_docstring(tree)
    if not doc or not tree.body:
        return None
    text = " ".join(line.strip() for line in doc.splitlines() if line.strip())[:360]
    return {"path": path, "line": tree.body[0].lineno, "text": text}


def _entry_parts(root: Path, roots: list[str], entry_path: str, qualname: str) -> list[dict]:
    """启动函数里赋值得到的对象。职责只用它的类型文档，不读具体实现。"""
    tree = _parse(root / entry_path)
    if tree is None:
        return []
    func = _entry_function(tree, qualname)
    if func is None:
        return []
    bindings = _import_bindings(tree)
    parts = []
    for stmt in func.body:
        if not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1:
            continue
        target = stmt.targets[0]
        if not isinstance(target, ast.Name) or not isinstance(stmt.value, ast.Call):
            continue
        call_name = _call_name(stmt.value)
        if not call_name or "." in call_name:
            continue
        info = _return_class(root, roots, bindings, call_name)
        if not info:
            continue
        parts.append({"name": target.id, "call": call_name, "call_line": stmt.lineno, **info})
    return parts


def _return_class(root: Path, roots: list[str], caller_bindings: dict[str, str], func_name: str) -> dict | None:
    module_name = caller_bindings.get(func_name)
    if not module_name:
        return None
    path = resolve_module(root, roots, module_name)
    if not path:
        return None
    tree = _parse(root / path)
    if tree is None:
        return None
    func = next(
        (
            node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func_name
        ),
        None,
    )
    if func is None or not isinstance(func.returns, ast.Name):
        return None
    type_name = func.returns.id
    type_module = _import_bindings(tree).get(type_name)
    type_path = resolve_module(root, roots, type_module) if type_module else path
    if not type_path:
        return None
    type_tree = _parse(root / type_path)
    if type_tree is None:
        return None
    for node in type_tree.body:
        if not isinstance(node, ast.ClassDef) or node.name != type_name:
            continue
        doc = ast.get_docstring(node)
        module_doc = ast.get_docstring(type_tree) or ""
        methods = [
            item.name
            for item in node.body
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and not item.name.startswith("_")
        ]
        return {
            "type_name": type_name,
            "path": type_path,
            "line": node.lineno,
            "text": doc.strip().splitlines()[0][:200] if doc else "",
            "methods": methods[:6],
            "module_text": " ".join(module_doc.split())[:400] if module_doc else "",
            "module_line": type_tree.body[0].lineno if module_doc and type_tree.body else 1,
        }
    return None


def _script_entries(root: Path, roots: list[str], scripts: dict) -> list[dict]:
    entries = []
    for command, target in sorted(scripts.items()):
        module, _, qualname = str(target).partition(":")
        if not module:
            continue
        path = resolve_module(root, roots, module)
        entries.append(
            {
                "command": command,
                "module": module,
                "qualname": qualname,
                "path": path,
            }
        )
    return entries


def _primary_entry(
    entries: list[dict], project_name: str | None, entry_command: str | None = None
) -> tuple[dict | None, str]:
    """选出本次要展开的那条启动命令。"""
    if entry_command:
        for item in entries:
            if item["command"] == entry_command:
                if item["path"]:
                    return item, f"按你指定的命令 `{entry_command}` 展开"
                return None, f"命令 `{entry_command}` 在配置里有，但没有对上源文件"
        return None, f"配置里没有名为 `{entry_command}` 的启动命令"
    resolved = [item for item in entries if item["path"]]
    if not resolved:
        return None, "没有找到能对上源文件的启动命令"
    if project_name:
        for item in resolved:
            if item["command"] == project_name:
                return item, f"未指定命令，自动展开与项目名相同的 `{item['command']}`"
    return resolved[0], f"未指定命令，自动展开排序后的第一条 `{resolved[0]['command']}`"


def resolve_module(root: Path, roots: list[str], module: str) -> str | None:
    parts = module.split(".")
    if not parts or not all(parts):
        return None
    for base in roots:
        base_path = root if base in ("", ".") else root / base
        as_file = base_path.joinpath(*parts).with_suffix(".py")
        as_pkg = base_path.joinpath(*parts) / "__init__.py"
        if as_file.is_file():
            return as_file.relative_to(root).as_posix()
        if as_pkg.is_file():
            return as_pkg.relative_to(root).as_posix()
    return None


def _follow_imports(root, roots, primary, modules, edges, seen) -> None:
    tree = _parse(root / primary["path"])
    if tree is None:
        return
    added = 0
    for module_name, line in _top_imports(tree):
        if added >= 8:
            break
        path = resolve_module(root, roots, module_name)
        if not path:
            continue
        added += 1
        edges.append(
            {
                "from": primary["module"],
                "to": module_name,
                "line": line,
                "kind": "import",
            }
        )
        _add_module(modules, seen, root, module=module_name, path=path, kind="import")


def _follow_string_mappings(root, roots, modules, edges, seen) -> None:
    """包入口里用字符串表指向实现文件时，再纳入最多 2 个。"""
    extras = 0
    current = list(modules)
    for module in current:
        if module["kind"] != "import" or extras >= 2:
            continue
        tree = _parse(root / module["path"])
        if tree is None:
            continue
        for target, line in _dict_string_modules(tree):
            if extras >= 2:
                break
            path = resolve_module(root, roots, target)
            if not path or target in seen:
                continue
            extras += 1
            edges.append(
                {
                    "from": module["module"],
                    "to": target,
                    "line": line,
                    "kind": "string_mapping",
                }
            )
            _add_module(modules, seen, root, module=target, path=path, kind="string_mapping")


def _add_module(modules, seen, root: Path, *, module: str, path: str, kind: str) -> None:
    if module in seen:
        return
    seen.add(module)
    text, line, summary_type = _module_summary(root / path)
    label = module.split(".", 1)[1] if "." in module else module
    modules.append(
        {
            "label": label,
            "module": module,
            "path": path,
            "kind": kind,
            "summary_type": summary_type,
            "text": text,
            "line": line,
        }
    )


def _module_summary(file_path: Path) -> tuple[str, int, str]:
    tree = _parse(file_path)
    if tree is None:
        return "文件无法按 UTF-8 解析为 Python", 1, "unknown"
    doc = ast.get_docstring(tree)
    if not doc or not tree.body:
        return "该文件没有模块文档字符串", 1, "unknown"
    first_line = doc.strip().splitlines()[0][:240]
    return first_line, tree.body[0].lineno, "fact"


def _parse(file_path: Path) -> ast.AST | None:
    try:
        source = file_path.read_text(encoding="utf-8")
        return ast.parse(source, filename=str(file_path))
    except (OSError, UnicodeDecodeError, SyntaxError):
        return None


_SKIP_CALLS = {
    "get",
    "pop",
    "items",
    "keys",
    "values",
    "append",
    "update",
    "print",
    "str",
    "int",
    "len",
    "list",
    "dict",
    "isinstance",
}


def _entry_calls(file_path: Path, qualname: str) -> tuple[dict | None, list[dict]]:
    """只看入口函数自己的函数体，不进入它调用的函数。"""
    tree = _parse(file_path)
    if tree is None:
        return None, []
    func = _entry_function(tree, qualname)
    if func is None:
        return None, []
    calls = []
    for stmt in func.body:
        _collect_calls(stmt, calls)
    return {"function": func.name, "line": func.lineno}, calls


def _attach_run_core_loop(root: Path, last_call: dict) -> None:
    """启动链最后是 run 时，只看 while 里 self.step 和 step 的文档。"""
    def_name = last_call.get("def_name") or ""
    rel_path = last_call.get("def_path")
    if not rel_path or not def_name.endswith(".run"):
        return
    loop = _core_loop_from_run(root / rel_path, rel_path, def_name)
    if loop:
        last_call["core_loop"] = loop


def _core_loop_from_run(file_path: Path, rel_path: str, def_name: str) -> dict | None:
    class_name, method = def_name.rsplit(".", 1)
    if method != "run":
        return None
    tree = _parse(file_path)
    if tree is None:
        return None
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name != class_name:
            continue
        run_func = None
        step_func = None
        for item in node.body:
            if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if item.name == "run":
                run_func = item
            if item.name == "step":
                step_func = item
        if run_func is None:
            return None
        methods = {
            item.name: item
            for item in node.body
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        while_calls = _while_self_calls(run_func)
        step_fact = None
        step_calls = []
        if step_func:
            step_fact = _definition_fact(step_func, rel_path, f"{class_name}.step")
            seen: set[str] = set()
            found: list[dict] = []
            _collect_calls(step_func, found)
            for call in found:
                name = call["name"]
                if not name.startswith("self."):
                    continue
                method = name.split(".", 1)[1]
                if method in seen or method not in methods:
                    continue
                seen.add(method)
                text, summary_type = _doc_text(methods[method])
                step_calls.append(
                    {
                        "name": method,
                        "line": methods[method].lineno,
                        "text": text,
                        "summary_type": summary_type,
                        "path": rel_path,
                        "call_line": call["line"],
                    }
                )
            step_calls = _inner_first(step_calls)
        facts = []
        seen_methods = []
        for method_name in ["__init__", "run", "step", *[item["name"] for item in step_calls]]:
            if method_name in seen_methods or method_name not in methods:
                continue
            seen_methods.append(method_name)
        for method_name in list(seen_methods):
            found: list[dict] = []
            _collect_calls(methods[method_name], found)
            for call in found:
                callee = call["name"][5:] if call["name"].startswith("self.") else ""
                if callee and callee in methods and callee not in seen_methods:
                    seen_methods.append(callee)
        for method_name in seen_methods[:9]:
            item = _code_facts(methods[method_name])
            item["name"] = f"{class_name}.{method_name}"
            item["path"] = rel_path
            item["line"] = methods[method_name].lineno
            item["end"] = getattr(methods[method_name], "end_lineno", None) or item["line"]
            if method_name == "run":
                item["continue"] = [
                    call["name"].split(".", 1)[1]
                    for call in while_calls
                    if call["name"].startswith("self.") and call["name"].count(".") == 1
                ]
            facts.append(item)
        return {"while_calls": while_calls, "step": step_fact, "step_calls": step_calls, "facts": facts}
    return None


def _inner_first(calls: list[dict]) -> list[dict]:
    """同一行上先写内层调用。`f(g())` 会先执行 g。"""
    ordered: list[dict] = []
    index = 0
    while index < len(calls):
        end = index + 1
        while end < len(calls) and calls[end]["call_line"] == calls[index]["call_line"]:
            end += 1
        ordered.extend(reversed(calls[index:end]))
        index = end
    return ordered


def _while_self_calls(func: ast.AST) -> list[dict]:
    found: list[dict] = []
    seen: set[str] = set()
    for node in ast.walk(func):
        if not isinstance(node, ast.While):
            continue
        statements: list[ast.AST] = []
        for stmt in node.body:
            if isinstance(stmt, ast.Try):
                statements.extend(stmt.body)
            else:
                statements.append(stmt)
        for stmt in statements:
            for inner in ast.walk(stmt):
                if not isinstance(inner, ast.Call):
                    continue
                attr = inner.func
                if not isinstance(attr, ast.Attribute):
                    continue
                if not isinstance(attr.value, ast.Name) or attr.value.id != "self":
                    continue
                name = f"self.{attr.attr}"
                if name in seen:
                    continue
                seen.add(name)
                found.append({"name": name, "line": inner.lineno})
    return found


def _attach_call_targets(root: Path, roots: list[str], entry_path: str, calls: list[dict], modules: list[dict]) -> None:
    """顺着 import 找到函数定义，摘下文档字符串。找不到就标 Unknown。"""
    tree = _parse(root / entry_path)
    bindings = _import_bindings(tree) if tree else {}
    method_files = [item["path"] for item in modules if item["kind"] == "string_mapping"]
    for call in calls:
        name = call["name"]
        if "." not in name:
            module_name = bindings.get(name)
            if module_name:
                found = _lookup_function(root, roots, module_name, name)
            else:
                found = _lookup_in_file(root / entry_path, entry_path, name)
        else:
            found = _lookup_method(root, method_files, name.split(".", 1)[1])
        if found:
            call.update(found)
            for table in call.get("tables") or []:
                for row in table["rows"]:
                    doc = _mapped_doc(root, roots, row["value"])
                    if doc:
                        row.update(doc)
        else:
            call["summary_type"] = "unknown"
            call["text"] = "未能定位到这个调用的定义"


def _mapped_doc(root: Path, roots: list[str], dotted: str) -> dict | None:
    """类有文档就用类的第一句，否则用所在文件开头的第一句。"""
    module_name, sep, class_name = dotted.rpartition(".")
    if not sep:
        return None
    path = resolve_module(root, roots, module_name)
    if not path:
        return None
    tree = _parse(root / path)
    if tree is None:
        return None
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            doc = ast.get_docstring(node)
            if doc:
                return {
                    "text": doc.strip().splitlines()[0][:200],
                    "doc_path": path,
                    "doc_line": node.lineno,
                }
    doc = ast.get_docstring(tree)
    if not doc or not tree.body:
        return None
    return {
        "text": doc.strip().splitlines()[0][:200],
        "doc_path": path,
        "doc_line": tree.body[0].lineno,
    }


def _import_bindings(tree: ast.AST) -> dict[str, str]:
    bindings: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for alias in node.names:
                bindings[alias.asname or alias.name] = node.module
    return bindings


def _lookup_function(root: Path, roots: list[str], module_name: str | None, func_name: str) -> dict | None:
    if not module_name:
        return None
    path = resolve_module(root, roots, module_name)
    if not path:
        return None
    return _lookup_in_file(root / path, path, func_name)


def _lookup_in_file(file_path: Path, rel_path: str, func_name: str) -> dict | None:
    tree = _parse(file_path)
    if tree is None:
        return None
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func_name:
            found = _definition_fact(node, rel_path, func_name)
            tables = _string_tables(tree)
            if tables:
                found["tables"] = tables
            return found
    return None


def _lookup_method(root: Path, files: list[str], method_name: str) -> dict | None:
    chosen = None
    for path in files:
        tree = _parse(root / path)
        if tree is None:
            continue
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            for item in node.body:
                if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) or item.name != method_name:
                    continue
                summary_type = _doc_text(item)[1]
                chosen = _definition_fact(item, path, f"{node.name}.{method_name}")
                if summary_type == "fact":
                    return chosen
    return chosen


def _string_tables(tree: ast.AST) -> list[dict]:
    """文件最外层的「简称 → 类路径」字典。"""
    tables = []
    for node in tree.body:
        if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Dict):
            continue
        target = node.targets[0] if node.targets else None
        if not isinstance(target, ast.Name):
            continue
        rows = []
        for key, value in zip(node.value.keys, node.value.values):
            if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                continue
            if not isinstance(value, ast.Constant) or not isinstance(value.value, str):
                continue
            if "." not in value.value:
                continue
            rows.append({"key": key.value, "value": value.value, "line": value.lineno})
        if rows:
            tables.append({"name": target.id, "line": node.lineno, "rows": rows[:12]})
    return tables


def _definition_fact(node: ast.AST, path: str, def_name: str) -> dict:
    text, summary_type = _doc_text(node)
    found = {
        "summary_type": summary_type,
        "text": text,
        "def_path": path,
        "def_line": node.lineno,
        "def_name": def_name,
    }
    if summary_type == "unknown":
        found["body_calls"] = _body_call_names(node)
    return found


def _body_call_names(func: ast.AST) -> list[dict]:
    """没有文档字符串时，只列出函数体内直接写出的函数名。"""
    found: list[dict] = []
    for stmt in func.body:
        _collect_calls(stmt, found)
    assigned = {
        target.id
        for node in ast.walk(func)
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    kept: list[dict] = []
    seen: set[str] = set()
    for item in found:
        name = item["name"]
        if "." in name or name[:1].isupper() or name in seen or name in assigned:
            continue
        seen.add(name)
        kept.append(item)
        if len(kept) == 4:
            break
    return kept


def _doc_text(node: ast.AST) -> tuple[str, str]:
    doc = ast.get_docstring(node)
    if not doc:
        return "该函数没有文档字符串", "unknown"
    return doc.strip().splitlines()[0][:240], "fact"


def _entry_function(tree: ast.AST, qualname: str) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    functions = [
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    for node in functions:
        if node.name == qualname:
            return node
    for node in functions:
        if node.decorator_list:
            return node
    for node in functions:
        if node.name == "main":
            return node
    return None


def _collect_calls(node: ast.AST, found: list[dict], resolve=None) -> None:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(child, ast.Call):
            name = _call_name(child)
            if name:
                item = {"name": name, "line": child.lineno}
                keywords = _const_keywords(child)
                if resolve:
                    keywords.update(resolve(child))
                if keywords:
                    item["keywords"] = keywords
                arg = _self_arg(child)
                if arg:
                    item["arg"] = arg
                found.append(item)
        _collect_calls(child, found, resolve)


def _self_arg(node: ast.Call) -> str:
    """调用的第一个参数如果是 self.某字段，返回字段名。"""
    if not node.args:
        return ""
    value = node.args[0]
    if isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name) and value.value.id == "self":
        return value.attr
    return ""


def _call_name(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Name):
        if func.id in _SKIP_CALLS:
            return None
        return func.id
    parts: list[str] = []
    current: ast.AST = func
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Name) or not parts or len(parts) > 3:
        return None
    parts.append(current.id)
    parts.reverse()
    if parts[-1] in _SKIP_CALLS:
        return None
    return ".".join(parts)


def _const_keywords(node: ast.Call) -> dict:
    found = {}
    for keyword in node.keywords:
        if keyword.arg and isinstance(keyword.value, ast.Constant):
            if isinstance(keyword.value.value, (str, int, bool)):
                found[keyword.arg] = keyword.value.value
    return found


def _default_class(calls: list[dict]) -> str:
    """启动函数用 default_type 指定了哪个实现，就返回那个类的路径。"""
    for call in calls:
        chosen = (call.get("keywords") or {}).get("default_type")
        if not isinstance(chosen, str):
            continue
        for table in call.get("tables") or []:
            for row in table["rows"]:
                if row.get("key") == chosen and isinstance(row.get("value"), str):
                    return row["value"]
    return ""


def _model_fallback(root: Path, roots: list[str], calls: list[dict]) -> dict:
    """启动函数没有写死模型类时，看选择函数的空参数分支返回了哪个类。"""
    call = next((item for item in calls if item.get("name") == "get_model" and item.get("def_path")), None)
    if not call:
        return {}
    tree = _parse(root / call["def_path"])
    if tree is None:
        return {}
    functions = {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    start = functions.get("get_model")
    if start is None:
        return {}
    names = ["get_model"]
    found: list[dict] = []
    _collect_calls(start, found)
    for item in found:
        if item["name"] in functions and item["name"] not in names:
            names.append(item["name"])
    for name in names:
        dotted, line = _fallback_return(functions[name])
        if dotted:
            return {
                "dotted": dotted,
                "class_name": dotted.rsplit(".", 1)[-1],
                "line": line,
                "function": name,
                "path": call["def_path"],
            }
    return {}


def _fallback_return(func: ast.AST) -> tuple[str, int]:
    """if 后面直接 import 并 return 的类，视为该参数为空时的实现。"""
    statements = getattr(func, "body", [])
    for index, stmt in enumerate(statements):
        if not isinstance(stmt, ast.If):
            continue
        following = list(stmt.orelse) + list(statements[index + 1 :])
        imported: dict[str, str] = {}
        for later in following:
            if isinstance(later, ast.ImportFrom) and later.module:
                for alias in later.names:
                    imported[alias.asname or alias.name] = f"{later.module}.{alias.name}"
            if isinstance(later, ast.Return) and isinstance(later.value, ast.Name):
                dotted = imported.get(later.value.id, "")
                if dotted:
                    return dotted, later.lineno
                break
    return "", 0


def _model_method_names(facts: list[dict]) -> list[str]:
    """主循环函数里写成 self.model.某方法 的名字。"""
    names = []
    for fact in facts:
        if fact["name"].rsplit(".", 1)[-1] not in {"run", "step", "query", "execute_actions"}:
            continue
        for call in fact.get("calls") or []:
            name = call["name"]
            if name.startswith("self.model.") and name.count(".") == 2:
                method = name.rsplit(".", 1)[1]
                if method not in names:
                    names.append(method)
    return names


def _role_write(node: ast.AST) -> str | None:
    """函数体里写死的 role 字符串。来自赋值或字典，不是比较。"""
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        target = node.targets[0]
        if (
            isinstance(target, ast.Subscript)
            and isinstance(target.slice, ast.Constant)
            and target.slice.value == "role"
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            return node.value.value
    return None


def _class_execution_facts(
    root: Path,
    roots: list[str],
    dotted: str,
    entry_method: str = "execute",
    extra_methods: list[str] | None = None,
) -> list[dict]:
    """打开默认实现的入口方法，并带上它直接调用的同文件函数。"""
    module_name, sep, class_name = dotted.rpartition(".")
    if not sep:
        return []
    path = resolve_module(root, roots, module_name)
    if not path:
        return []
    tree = _parse(root / path)
    if tree is None:
        return []
    class_node = next(
        (node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name),
        None,
    )
    if class_node is None:
        return []
    methods = {
        item.name: item
        for item in class_node.body
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    functions = {
        item.name: item
        for item in tree.body
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    if entry_method not in methods:
        return []
    ordered = [entry_method]
    for name in list(ordered):
        func = methods.get(name) or functions.get(name)
        if func is None:
            continue
        found: list[dict] = []
        _collect_calls(func, found)
        for call in found:
            callee = call["name"][5:] if call["name"].startswith("self.") else call["name"]
            if callee in methods and callee not in ordered:
                ordered.append(callee)
            elif "." not in callee and callee in functions and callee not in ordered:
                ordered.append(callee)
    extra_set = {name for name in (extra_methods or []) if name in methods and name != entry_method}
    core = [name for name in ordered if name not in extra_set]
    covered = core[:6] + [name for name in extra_methods or [] if name in methods and name not in core[:6]]
    bindings = _import_bindings(tree)
    cache: dict[str, str] = {}

    def resolve(call: ast.Call) -> dict:
        return _name_keywords(call, root, roots, tree, bindings, cache)

    facts = []
    for name in covered:
        func = methods.get(name) or functions.get(name)
        if func is None:
            continue
        item = _code_facts(func, resolve)
        item["name"] = f"{class_name}.{name}" if name in methods else name
        item["path"] = path
        item["line"] = func.lineno
        item["end"] = getattr(func, "end_lineno", None) or func.lineno
        facts.append(item)
    seen_imports: set[str] = set()
    for name in covered:
        func = methods.get(name) or functions.get(name)
        if func is None:
            continue
        found: list[dict] = []
        _collect_calls(func, found)
        imported = []
        for call in found:
            callee = call["name"]
            if "." in callee or callee in seen_imports or callee in imported:
                continue
            if bindings.get(callee):
                imported.append(callee)
        if len(imported) != 1:
            continue
        callee = imported[0]
        target = _function_in_module(root, roots, bindings[callee], callee)
        if target is None:
            continue
        item = _code_facts(target["func"])
        if not item["raises"] and not item["writes"] and not name.startswith("format_"):
            continue
        seen_imports.add(callee)
        item["name"] = callee
        item["path"] = target["path"]
        item["line"] = target["func"].lineno
        facts.append(item)
    return facts


def _function_in_module(root: Path, roots: list[str], module: str, name: str) -> dict | None:
    path = resolve_module(root, roots, module)
    if not path:
        return None
    tree = _parse(root / path)
    if tree is None:
        return None
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return {"path": path, "func": node}
    return None


def _name_keywords(call: ast.Call, root: Path, roots: list[str], tree: ast.AST, bindings: dict, cache: dict) -> dict:
    """参数写成一个名字时，取这个名字指向的字典里的 name。"""
    found = {}
    for keyword in call.keywords:
        if not keyword.arg:
            continue
        value = keyword.value
        if isinstance(value, ast.List) and len(value.elts) == 1:
            value = value.elts[0]
        if not isinstance(value, ast.Name):
            continue
        text = _assigned_name(root, roots, tree, bindings, cache, value.id)
        if text:
            found[keyword.arg] = text
    return found


def _assigned_name(root: Path, roots: list[str], tree: ast.AST, bindings: dict, cache: dict, name: str) -> str:
    if name in cache:
        return cache[name]
    text = _dict_name(_assignment(tree, name))
    if not text and bindings.get(name):
        path = resolve_module(root, roots, bindings[name])
        other = _parse(root / path) if path else None
        text = _dict_name(_assignment(other, name)) if other else ""
    cache[name] = text or ""
    return cache[name]


def _assignment(tree: ast.AST, name: str) -> ast.AST | None:
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == name for target in node.targets):
            return node.value
    return None


def _dict_name(node: ast.AST | None) -> str:
    if not isinstance(node, ast.Dict):
        return ""
    for key, value in zip(node.keys, node.values):
        if isinstance(key, ast.Constant) and key.value == "name" and isinstance(value, ast.Constant) and isinstance(value.value, str):
            return value.value
        found = _dict_name(value)
        if found:
            return found
    return ""


_STATE_FIELDS = {"messages", "cost", "n_calls", "_start_time"}


def _code_facts(func: ast.AST, resolve=None) -> dict:
    """一个函数体里写明的调用、状态读写、退出条件和 raise。raise 的构造不算调用。"""
    calls: list[dict] = []
    _collect_calls(func, calls, resolve)
    raises = []
    catches = []
    strings = []
    writes = []
    seen_strings: set[str] = set()
    seen_writes: set[str] = set()
    for node in ast.walk(func):
        written = _role_write(node)
        if written and written not in seen_writes:
            seen_writes.add(written)
            writes.append({"key": "role", "text": written, "line": node.lineno})
        if isinstance(node, ast.Raise) and node.exc is not None:
            exc = node.exc
            name = None
            if isinstance(exc, ast.Name) and exc.id[:1].isupper():
                name = exc.id
            elif isinstance(exc, ast.Call):
                name = _call_name(exc)
            if name:
                raises.append({"name": name, "line": node.lineno})
        if isinstance(node, ast.ExceptHandler) and isinstance(node.type, ast.Name):
            catches.append({"name": node.type.id, "line": node.lineno})
        if not isinstance(node, ast.Compare):
            continue
        for part in (node.left, *node.comparators):
            if not isinstance(part, ast.Constant) or not isinstance(part.value, str):
                continue
            text = part.value.strip()
            if not text or text in seen_strings:
                continue
            seen_strings.add(text)
            strings.append({"text": text[:80], "line": part.lineno})
    raised = {(item["name"], item["line"]) for item in raises}
    calls = [item for item in calls if (item["name"], item["line"]) not in raised]
    notes = _loop_notes(func, calls)
    return {
        "calls": calls[:12],
        "raises": raises[:6],
        "catches": catches[:6],
        "strings": strings[:4],
        "writes": writes[:2],
        **notes,
    }


def _loop_notes(func: ast.AST, calls: list[dict]) -> dict:
    """只记录源码里写明的 messages、cost、n_calls、返回值和退出条件。"""
    inputs: list[dict] = []
    outputs: list[dict] = []
    changes: list[dict] = []
    conditions: list[dict] = []
    seen_in: set[tuple] = set()
    seen_change: set[tuple] = set()

    def add_input(name: str, line: int, how: str) -> None:
        key = (name, line, how)
        if name and key not in seen_in:
            seen_in.add(key)
            inputs.append({"name": name, "line": line, "how": how})

    def add_change(name: str, op: str, line: int) -> None:
        key = (name, op, line)
        if name and key not in seen_change:
            seen_change.add(key)
            changes.append({"name": name, "op": op, "line": line})

    for node in ast.walk(func):
        if isinstance(node, ast.AugAssign):
            name = _state_name(node.target)
            if name:
                add_change(name, _op_text(node.op), node.lineno)
                add_input(name, node.lineno, "read")
        elif isinstance(node, ast.AnnAssign):
            name = _state_name(node.target)
            if name:
                add_change(name, "=", node.lineno)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                name = _state_name(target)
                if name:
                    add_change(name, "=", node.lineno)
            if isinstance(node.value, ast.Call):
                call_name = _call_name(node.value) or ""
                target_name = next((item.id for item in node.targets if isinstance(item, ast.Name)), "")
                if target_name and any(part in call_name for part in ("query", "execute", "parse", "format_")):
                    outputs.append({"name": target_name, "from": call_name, "line": node.lineno})
        elif isinstance(node, ast.Attribute) and isinstance(getattr(node, "ctx", None), ast.Load):
            name = _state_name(node)
            if name:
                add_input(name, node.lineno, "read")
        elif isinstance(node, ast.Return) and node.value is not None:
            outputs.append({"text": ast.unparse(node.value)[:120], "line": node.lineno})
        elif isinstance(node, (ast.If, ast.While)):
            text = ast.unparse(node.test)[:160]
            if any(word in text for word in ("n_calls", "cost", "step_limit", "cost_limit", "exit", "messages", "_start_time")):
                kind = "while" if isinstance(node, ast.While) else "if"
                conditions.append({"kind": kind, "text": text, "line": node.lineno})
        elif isinstance(node, ast.Break):
            conditions.append({"kind": "break", "text": "break", "line": node.lineno})
    for call in calls:
        if call["name"].endswith("add_messages") or call["name"].endswith(".extend"):
            add_change("self.messages", "extend", call["line"])
        if call.get("arg") in _STATE_FIELDS:
            add_input(f"self.{call['arg']}", call["line"], "passed")
    return {
        "inputs": inputs[:8],
        "outputs": outputs[:6],
        "state_changes": changes[:8],
        "conditions": conditions[:6],
    }


def _state_name(node: ast.AST) -> str:
    if isinstance(node, ast.Subscript):
        return _state_name(node.value)
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
        and node.attr in _STATE_FIELDS
    ):
        return f"self.{node.attr}"
    return ""


def _op_text(op: ast.AST) -> str:
    return {"Add": "+=", "Sub": "-="}.get(type(op).__name__, type(op).__name__)


def _attach_exception_bases(root: Path, roots: list[str], facts: list[dict]) -> None:
    """给抛出的异常补上父类名字。父类来自 class 语句，不是推测。"""
    for fact in facts:
        tree = _parse(root / fact["path"])
        if tree is None:
            continue
        bindings = _import_bindings(tree)
        for item in fact.get("raises") or []:
            bases = _ancestor_names(root, roots, tree, bindings, item["name"])
            if bases:
                item["bases"] = bases


def _ancestor_names(root: Path, roots: list[str], tree: ast.AST, bindings: dict[str, str], name: str) -> list[str]:
    ancestors = []
    seen = {name}
    current_tree: ast.AST | None = tree
    current_bindings = bindings
    current = name
    for _ in range(3):
        node = _find_class(current_tree, current)
        if node is None:
            module = current_bindings.get(current)
            path = resolve_module(root, roots, module) if module else None
            current_tree = _parse(root / path) if path else None
            if current_tree is None:
                break
            current_bindings = _import_bindings(current_tree)
            node = _find_class(current_tree, current)
        if node is None:
            break
        parent = next((base.id for base in node.bases if isinstance(base, ast.Name)), "")
        if not parent or parent in seen or parent == "Exception":
            break
        ancestors.append(parent)
        seen.add(parent)
        current = parent
    return ancestors


def _find_class(tree: ast.AST | None, name: str) -> ast.ClassDef | None:
    if tree is None:
        return None
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == name:
            return node
    return None


def _execution_flow(facts: list[dict]) -> tuple[list[dict], list[str]]:
    """从 run 的循环出发，只沿已经提取到的函数往下走。"""
    start = next((fact for fact in facts if fact["name"].endswith(".run")), None)
    default_execute = next((fact for fact in facts if fact.get("role") == "default_execute"), None)
    default_query = next((fact for fact in facts if fact.get("role") == "default_query"), None)
    steps: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def walk(fact: dict) -> None:
        key = (fact["path"], fact["name"])
        if key in seen or len(steps) >= 24:
            return
        seen.add(key)
        steps.append(
            {
                "name": fact["name"],
                "text": _flow_text(fact),
                "path": fact["path"],
                "line": fact["line"],
                "end": fact.get("end") or fact["line"],
                "strings": fact.get("strings") or [],
                "calls": [
                    {"name": item["name"], "line": item["line"], **({"arg": item["arg"]} if item.get("arg") else {})}
                    for item in (fact.get("calls") or [])[:12]
                ],
                "inputs": fact.get("inputs") or [],
                "outputs": fact.get("outputs") or [],
                "state_changes": fact.get("state_changes") or [],
                "conditions": fact.get("conditions") or [],
                "raises": [
                    {
                        "name": item["name"],
                        "line": item["line"],
                        **({"bases": item["bases"]} if item.get("bases") else {}),
                    }
                    for item in (fact.get("raises") or [])[:4]
                ],
                "catches": [
                    {"name": item["name"], "line": item["line"]}
                    for item in (fact.get("catches") or [])[:4]
                ],
                "evidence": {"path": fact["path"], "line": fact["line"]},
            }
        )
        if fact.get("continue"):
            for name in fact["continue"]:
                nxt = _lookup_fact(fact, name, facts)
                if nxt:
                    walk(nxt)
            for call in fact.get("calls") or []:
                name = call["name"]
                if name.startswith("self.model.") and default_query:
                    nxt = _lookup_fact(default_query, name.rsplit(".", 1)[1], facts)
                    if nxt:
                        walk(nxt)
                elif name.count(".") == 1 and name.startswith("self."):
                    method = name.split(".", 1)[1]
                    if method in fact["continue"]:
                        continue
                    nxt = _lookup_fact(fact, method, facts)
                    if nxt and _continues(nxt):
                        walk(nxt)
            return
        ordered = _inner_first([{**call, "call_line": call["line"]} for call in fact.get("calls") or []])
        for call in ordered:
            name = call["name"]
            if name.startswith("self.model.") and default_query:
                nxt = _lookup_fact(default_query, name.rsplit(".", 1)[1], facts)
                if nxt:
                    walk(nxt)
            elif name == "self.env.execute" and default_execute:
                walk(default_execute)
            elif name.count(".") == 1 and name.startswith("self."):
                nxt = _lookup_fact(fact, name.split(".", 1)[1], facts)
                if nxt and _continues(nxt):
                    walk(nxt)
            elif "." not in name:
                nxt = _lookup_fact(fact, name, facts)
                if nxt and _continues(nxt):
                    walk(nxt)

    if start:
        owner = start["name"].rsplit(".", 1)[0]
        init = next((fact for fact in facts if fact["name"] == f"{owner}.__init__"), None)
        if init:
            walk(init)
        walk(start)
    return steps, _exception_links(facts)


def _lookup_fact(fact: dict, method_name: str, facts: list[dict]) -> dict | None:
    if "." in fact["name"]:
        prefix = fact["name"].rsplit(".", 1)[0]
        for item in facts:
            if item["name"] == f"{prefix}.{method_name}":
                return item
    for item in facts:
        if item["name"] == method_name:
            return item
    return None


def _continues(fact: dict) -> bool:
    if fact.get("raises") or fact.get("strings") or fact.get("catches") or fact.get("writes"):
        return True
    for call in fact.get("calls") or []:
        name = call["name"]
        if name == "self.env.execute" or (name.startswith("self.") and name.count(".") == 1):
            return True
        if name.startswith("self.") and name.endswith(".extend"):
            return True
        if "." in name and not name.startswith("self."):
            return True
        if "." not in name and name[:1].islower():
            return True
    return False


def _flow_text(fact: dict) -> str:
    bits = []
    if fact.get("continue"):
        bits.append("循环调用 " + "、".join(f"`self.{name}`" for name in fact["continue"]))
    else:
        names = []
        ordered = _inner_first([{**call, "call_line": call["line"]} for call in fact.get("calls") or []])
        for call in ordered:
            label = f"`{call['name']}`"
            keywords = call.get("keywords") or {}
            if keywords:
                key, value = next(iter(keywords.items()))
                label += f"（{key}={value!r}）"
            if call.get("arg"):
                label += f"（传入 `self.{call['arg']}`）"
            names.append(label)
            if len(names) == 4:
                break
        if names:
            bits.append("调用 " + "、".join(names))
    if fact.get("raises"):
        shown = []
        for item in fact["raises"]:
            label = f"`{item['name']}`"
            bases = [base for base in item.get("bases") or [] if base != "Exception"]
            if bases:
                label += "（父类 " + "、".join(f"`{base}`" for base in bases[:2]) + "）"
            shown.append(label)
        bits.append("抛出 " + "、".join(shown))
    if fact.get("catches"):
        bits.append("捕获 " + "、".join(f"`{item['name']}`" for item in fact["catches"]))
    if fact.get("strings"):
        bits.append("比较 " + "、".join(f"`{item['text']}`" for item in fact["strings"][:2]))
    if fact.get("writes"):
        bits.append("写入 " + "、".join(f"`{item['key']}` 为 `{item['text']}`" for item in fact["writes"][:2]))
    body = "；".join(bits)
    prefix = f"`{fact['name']}`"
    return f"{prefix}：{body}" if body else prefix


def _exception_links(facts: list[dict]) -> list[str]:
    catchers = []
    for fact in facts:
        for item in fact.get("catches") or []:
            if item["name"] != "Exception":
                catchers.append((item["name"], fact, item["line"]))
    links = []
    for fact in facts:
        for item in fact.get("raises") or []:
            ancestors = [item["name"], *[base for base in item.get("bases") or [] if base != "Exception"]]
            for caught, catcher, line in catchers:
                if caught in ancestors and catcher["name"] != fact["name"]:
                    links.append(
                        f"`{fact['name']}` 抛出 `{item['name']}`，`{catcher['name']}` 捕获 `{caught}`（`{catcher['path']}:{line}`）。"
                    )
                    break
    unique = []
    seen: set[str] = set()
    for link in links:
        if link not in seen:
            seen.add(link)
            unique.append(link)
    return unique[:6]


def _top_imports(tree: ast.AST) -> list[tuple[str, int]]:
    found: list[tuple[str, int]] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((alias.name, node.lineno))
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.append((node.module, node.lineno))
    return found


def _dict_string_modules(tree: ast.AST) -> list[tuple[str, int]]:
    found: list[tuple[str, int]] = []
    for node in tree.body:
        value = node.value if isinstance(node, ast.Assign) else None
        if not isinstance(value, ast.Dict):
            continue
        for item in value.values:
            if not isinstance(item, ast.Constant) or not isinstance(item.value, str):
                continue
            if "." not in item.value:
                continue
            found.append((item.value.rsplit(".", 1)[0], item.lineno))
    return found
