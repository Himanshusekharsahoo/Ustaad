import subprocess
import sys

from ustaad.core import Effect, IssueKind, Mode


def test_import():
    assert (
        len(Effect) == 8
        and Mode.PREVIEW == "preview"
        and IssueKind.USER_INTERRUPTED == 130
    )
    script = """
import sys, pkgutil, importlib
def guard(event,args):
    blocked=('socket.', 'subprocess.', 'os.mkdir','os.remove','os.rename')
    if event.startswith(blocked) or (event=='open' and args[2]&3):
        raise RuntimeError(event)
sys.addaudithook(guard)
import ustaad.core as core
for mod in pkgutil.iter_modules(core.__path__):
    importlib.import_module('ustaad.core.'+mod.name)
assert 'typer' not in sys.modules and 'rich' not in sys.modules
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", script], capture_output=True, check=True
    )
    assert not result.stdout and not result.stderr


def test_import_graph():
    import ast
    from pathlib import Path

    import ustaad.core as core

    graph: dict[str, set[str]] = {}
    for path in Path(core.__file__).parent.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf8"))
        graph[path.stem] = {
            node.module
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module
        }

    def check(name: str, stack: tuple[str, ...]) -> None:
        assert name not in stack
        for dep in graph[name]:
            check(dep, (*stack, name))

    for name in graph:
        check(name, ())
