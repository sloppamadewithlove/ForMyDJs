import ast
from pathlib import Path


APP_ROOT = Path(__file__).parents[1] / "app"
LAYERS = {
    "config": 0,
    "tooling": 0,
    "audio_analysis": 1,
    "media": 1,
    "restoration": 1,
    "updates": 1,
    "jobs": 2,
    "http_api": 3,
    "cli": 4,
    "server": 4,
}


def imported_modules(source, filename, modules):
    dependencies = set()
    tree = ast.parse(source, filename=filename)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level and node.module:
                dependency = node.module.split(".", 1)[0]
                if dependency in modules:
                    dependencies.add(dependency)
            elif node.level:
                dependencies.update(alias.name for alias in node.names if alias.name in modules)
            elif node.module == "app":
                dependencies.update(alias.name for alias in node.names if alias.name in modules)
            elif node.module and node.module.startswith("app."):
                dependency = node.module.split(".", 2)[1]
                if dependency in modules:
                    dependencies.add(dependency)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("app."):
                    dependency = alias.name.split(".", 2)[1]
                    if dependency in modules:
                        dependencies.add(dependency)
    return dependencies


def application_imports():
    modules = set(LAYERS)
    graph = {module: set() for module in modules}
    for module in modules:
        path = APP_ROOT / f"{module}.py"
        graph[module] = imported_modules(
            path.read_text(encoding="utf-8"),
            filename=f"app/{module}.py",
            modules=modules,
        )
    return graph


def test_every_application_module_has_a_layer():
    discovered = {
        path.stem
        for path in APP_ROOT.glob("*.py")
        if path.name != "__init__.py"
    }
    assert discovered == set(LAYERS), (
        f"classify new modules in LAYERS; missing={sorted(discovered - set(LAYERS))}, "
        f"stale={sorted(set(LAYERS) - discovered)}"
    )


def test_application_package_stays_flat():
    nested_modules = sorted(
        str(path.relative_to(APP_ROOT))
        for path in APP_ROOT.rglob("*.py")
        if path.parent != APP_ROOT
    )
    assert not nested_modules, (
        "classify nested modules before introducing Python subpackages; "
        f"found={nested_modules}"
    )


def test_package_initializer_has_no_application_dependencies():
    path = APP_ROOT / "__init__.py"
    assert imported_modules(
        path.read_text(encoding="utf-8"),
        filename="app/__init__.py",
        modules=set(LAYERS),
    ) == set()


def test_absolute_and_relative_imports_are_recorded():
    source = """
from . import jobs
from .http_api import main
from app.media import probe_url
import app.updates
"""
    assert imported_modules(source, "example.py", set(LAYERS)) == {
        "http_api", "jobs", "media", "updates",
    }


def test_application_dependencies_point_inward():
    for module, dependencies in application_imports().items():
        for dependency in dependencies:
            assert LAYERS[dependency] < LAYERS[module], (
                f"app.{module} (layer {LAYERS[module]}) must not depend outward on "
                f"app.{dependency} (layer {LAYERS[dependency]})"
            )


def test_application_dependency_graph_is_acyclic():
    graph = application_imports()
    visiting = set()
    visited = set()

    def visit(module, path):
        if module in visiting:
            cycle_start = path.index(module)
            cycle = path[cycle_start:]
            raise AssertionError(f"application dependency cycle: {' -> '.join(cycle)}")
        if module in visited:
            return
        visiting.add(module)
        for dependency in graph[module]:
            visit(dependency, path + [dependency])
        visiting.remove(module)
        visited.add(module)

    for module in graph:
        visit(module, [module])


def test_server_remains_a_thin_http_launcher():
    assert application_imports()["server"] == {"http_api"}
