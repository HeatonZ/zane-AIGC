"""Tela 缓存路径可移植性：TELA_CACHE 必须能被透传给 Tela 子进程。

生产把 Tela 缓存从 ~/.cache/tela 迁到 D 盘，靠 watchdog 的 envFile 注入
TELA_CACHE，再由两处受限 env 白名单透传。任一处漏掉都会让 Tela 退回
默认 ~/.cache/tela，导致 C 盘再次被 14GB 模型缓存占满。

契约绑定到真实的 AST 节点（白名单字面量集合），不用整文件子串断言——
注释或不存在的代码路径会制造假绿。用 AST 而非 import 也让本测试不依赖
运行时第三方依赖，任何 python3 都能执行。
"""
from __future__ import annotations

import ast
from pathlib import Path
import unittest


_REPO_ROOT = Path(__file__).resolve().parent.parent


def _string_set_from_assign(source: str, variable: str) -> set[str]:
    """提取 `variable = {...}` 或 `variable = frozenset({...})` 中的字符串字面量。"""
    tree = ast.parse(source)
    result: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(t, ast.Name) and t.id == variable for t in node.targets):
            continue
        value = node.value
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == "frozenset":
            value = value.args[0] if value.args else None
        if isinstance(value, (ast.Set, ast.List, ast.Tuple)):
            for element in value.elts:
                if isinstance(element, ast.Constant) and isinstance(element.value, str):
                    result.add(element.value)
    return result


class TelaCacheEnvAllowlistTests(unittest.TestCase):
    def test_tela_serve_env_allowlist_contains_tela_cache(self) -> None:
        source = (_REPO_ROOT / "backend" / "engine" / "tela_serve.py").read_text(encoding="utf-8")
        allowlist = _string_set_from_assign(source, "_ENV_ALLOWLIST")
        self.assertTrue(allowlist, "未在 tela_serve.py 找到 _ENV_ALLOWLIST 字面量")
        self.assertIn("TELA_CACHE", allowlist)

    def test_command_runner_allowed_env_contains_tela_cache(self) -> None:
        source = (_REPO_ROOT / "backend" / "engine" / "command_runner.py").read_text(encoding="utf-8")
        allowed = _string_set_from_assign(source, "allowed")
        self.assertTrue(allowed, "未在 command_runner.py 找到 allowed 字面量")
        self.assertIn("TELA_CACHE", allowed)

    def test_both_allowlists_are_uppercase_keys(self) -> None:
        # _spawn 用 key.upper() in _ENV_ALLOWLIST 过滤；写成小写 'tela_cache'
        # 会永远匹配不到，属于静默失效。
        for rel in (("backend", "engine", "tela_serve.py"), ("backend", "engine", "command_runner.py")):
            source = (_REPO_ROOT.joinpath(*rel)).read_text(encoding="utf-8")
            allowlist = _string_set_from_assign(source, "_ENV_ALLOWLIST" if "tela_serve" in rel[-1] else "allowed")
            for member in allowlist:
                self.assertEqual(member, member.upper(), f"{rel[-1]} 白名单含非大写项: {member}")


if __name__ == "__main__":
    unittest.main()
