"""CLI-инструмент анализа зависимостей Maven и построения графа."""
from __future__ import annotations

import argparse
import configparser
import json
import re
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from collections import deque
from pathlib import Path


def load_config(path: str) -> dict:
    parser = configparser.ConfigParser()
    if not parser.read(path, encoding="utf-8"):
        raise ValueError(f"Не удалось прочитать конфигурационный файл: {path}")
    if "application" not in parser:
        raise ValueError("В INI отсутствует секция [application]")
    section = parser["application"]
    required = ("package", "repository_url", "test_mode", "output_file", "ascii_tree", "max_depth", "operation")
    missing = [key for key in required if key not in section]
    if missing:
        raise ValueError("Отсутствуют параметры: " + ", ".join(missing))
    cfg = dict(section)
    if not cfg["package"].strip():
        raise ValueError("Параметр package не может быть пустым")
    if cfg["test_mode"].lower() not in ("true", "false"):
        raise ValueError("test_mode должен быть true или false")
    if cfg["ascii_tree"].lower() not in ("true", "false"):
        raise ValueError("ascii_tree должен быть true или false")
    try:
        cfg["max_depth"] = int(cfg["max_depth"])
    except ValueError as exc:
        raise ValueError("max_depth должен быть целым числом") from exc
    if cfg["max_depth"] < 0:
        raise ValueError("max_depth не может быть отрицательным")
    if cfg["operation"] not in ("graph", "direct", "reverse"):
        raise ValueError("operation должен быть graph, direct или reverse")
    if not cfg["repository_url"].strip():
        raise ValueError("repository_url не может быть пустым")
    return cfg


def print_config(cfg: dict) -> None:
    print("Параметры конфигурации:")
    for key, value in cfg.items():
        print(f"{key} = {value}")


def read_test_graph(path: str) -> dict[str, list[str]]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Не удалось прочитать тестовый граф: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError("Тестовый граф должен быть JSON-объектом")
    graph: dict[str, list[str]] = {}
    for node, deps in raw.items():
        if not re.fullmatch(r"[A-Z]+", node) or not isinstance(deps, list):
            raise ValueError("Имена пакетов должны состоять из больших латинских букв, зависимости — списки")
        if any(not isinstance(dep, str) or not re.fullmatch(r"[A-Z]+", dep) for dep in deps):
            raise ValueError(f"Некорректная зависимость пакета {node}")
        graph[node] = deps
    for deps in graph.values():
        for dep in deps:
            graph.setdefault(dep, [])
    return graph


class MavenRepository:
    """Минимальный клиент Maven Central; зависимости извлекаются напрямую из POM."""
    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")
        self.cache: dict[str, list[str]] = {}

    @staticmethod
    def _local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1]

    def _fetch_pom(self, coordinate: str) -> bytes:
        parts = coordinate.split(":")
        if len(parts) != 3:
            raise ValueError("Координата Maven должна иметь вид groupId:artifactId:version")
        group, artifact, version = parts
        path = f"{group.replace('.', '/')}/{artifact}/{version}/{artifact}-{version}.pom"
        url = f"{self.base_url}/{path}"
        request = urllib.request.Request(url, headers={"User-Agent": "DependencyGraphStudent/1.0"})
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return response.read()
        except (urllib.error.URLError, TimeoutError) as exc:
            raise ValueError(f"Не удалось загрузить POM {url}: {exc}") from exc

    def dependencies(self, coordinate: str) -> list[str]:
        if coordinate in self.cache:
            return self.cache[coordinate]
        root = ET.fromstring(self._fetch_pom(coordinate))
        ns = ""  # Namespace-independent поиск ниже.
        def children(element, name):
            return [child for child in list(element) if self._local(child.tag) == name]
        def first_text(element, name, default=""):
            found = children(element, name)
            return (found[0].text or "").strip() if found else default
        props = {}
        properties = next(iter(children(root, "properties")), None)
        if properties is not None:
            props = {self._local(item.tag): (item.text or "").strip() for item in list(properties)}
        group = first_text(root, "groupId") or coordinate.split(":")[0]
        artifact = first_text(root, "artifactId") or coordinate.split(":")[1]
        version = first_text(root, "version") or coordinate.split(":")[2]
        parent = next(iter(children(root, "parent")), None)
        if parent is not None:
            group = first_text(parent, "groupId", group)
            version = first_text(parent, "version", version)
        props.update({"project.groupId": group, "pom.groupId": group,
                      "project.artifactId": artifact, "pom.artifactId": artifact,
                      "project.version": version, "pom.version": version})
        def expand(value: str) -> str:
            for _ in range(10):
                updated = re.sub(r"\$\{([^}]+)\}", lambda m: props.get(m.group(1), m.group(0)), value)
                if updated == value:
                    break
                value = updated
            return value
        result = []
        deps_container = next(iter(children(root, "dependencies")), None)
        if deps_container is not None:
            for dep in children(deps_container, "dependency"):
                dg = expand(first_text(dep, "groupId"))
                da = expand(first_text(dep, "artifactId"))
                dv = expand(first_text(dep, "version"))
                scope = first_text(dep, "scope", "compile")
                optional = first_text(dep, "optional", "false").lower() == "true"
                if dg and da and dv and "${" not in (dg + da + dv) and scope not in ("test", "provided", "system", "import") and not optional:
                    result.append(f"{dg}:{da}:{dv}")
        self.cache[coordinate] = sorted(set(result))
        return self.cache[coordinate]


def build_bfs(root: str, get_deps, max_depth: int) -> dict[str, list[str]]:
    graph: dict[str, list[str]] = {}
    queue = deque([(root, 0)])
    visited = {root}
    while queue:
        node, depth = queue.popleft()
        deps = sorted(set(get_deps(node))) if depth < max_depth else []
        graph[node] = deps
        for dep in deps:
            graph.setdefault(dep, [])
            if dep not in visited:
                visited.add(dep)
                queue.append((dep, depth + 1))
    return graph


def reverse_dependencies(graph: dict[str, list[str]], target: str) -> list[str]:
    return sorted(node for node, deps in graph.items() if target in deps)


def ascii_tree(graph: dict[str, list[str]], root: str) -> str:
    lines = [root]
    def walk(node, prefix, path):
        deps = graph.get(node, [])
        for index, dep in enumerate(deps):
            last = index == len(deps) - 1
            lines.append(prefix + ("└── " if last else "├── ") + dep + (" (цикл)" if dep in path else ""))
            if dep not in path:
                walk(dep, prefix + ("    " if last else "│   "), path | {dep})
    walk(root, "", {root})
    return "\n".join(lines)


def write_graph(graph: dict[str, list[str]], output_file: str) -> tuple[Path, Path]:
    dot_path = Path(output_file).with_suffix(".dot")
    png_path = Path(output_file).with_suffix(".png")
    dot_path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["digraph dependencies {", '  graph [rankdir="LR"];', '  node [shape="box", style="rounded"];']
    for node in sorted(graph):
        if not graph[node]:
            lines.append(f'  "{node}";')
        for dep in sorted(graph[node]):
            lines.append(f'  "{node}" -> "{dep}";')
    lines.append("}")
    dot_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    import subprocess
    try:
        subprocess.run(["dot", "-Tpng", str(dot_path), "-o", str(png_path)], check=True, capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise ValueError("Не найден Graphviz (команда dot). Установите Graphviz и добавьте dot в PATH.") from exc
    except subprocess.CalledProcessError as exc:
        raise ValueError("Ошибка Graphviz: " + exc.stderr.strip()) from exc
    return dot_path, png_path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Визуализация графа зависимостей Maven")
    parser.add_argument("-c", "--config", default="config.ini", help="путь к INI-конфигурации")
    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config)
        print_config(cfg)
        root = cfg["package"]
        if cfg["test_mode"].lower() == "true":
            full_graph = read_test_graph(cfg["repository_url"])
            if root not in full_graph:
                raise ValueError(f"Пакет {root} отсутствует в тестовом графе")
            if cfg["operation"] == "reverse":
                graph = full_graph
            else:
                graph = build_bfs(root, full_graph.get, cfg["max_depth"])
        else:
            repository = MavenRepository(cfg["repository_url"])
            graph = build_bfs(root, repository.dependencies, cfg["max_depth"])
        if cfg["operation"] == "direct":
            print("Прямые зависимости:", ", ".join(graph.get(root, [])) or "нет")
        elif cfg["operation"] == "reverse":
            print(f"Обратные зависимости для {root}:", ", ".join(reverse_dependencies(graph, root)) or "нет")
        else:
            dot_path, png_path = write_graph(graph, cfg["output_file"])
            print(f"DOT сохранён: {dot_path}\nPNG сохранён: {png_path}")
        if cfg["ascii_tree"].lower() == "true":
            print("\nASCII-дерево:\n" + ascii_tree(graph, root))
        return 0
    except (ValueError, ET.ParseError, OSError) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
