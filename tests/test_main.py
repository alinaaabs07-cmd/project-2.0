import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from main import build_bfs, reverse_dependencies, ascii_tree, load_config, read_test_graph


class GraphTests(unittest.TestCase):
    def test_bfs_depth_and_cycle(self):
        data = {"A": ["B"], "B": ["C"], "C": ["A"]}
        graph = build_bfs("A", data.get, 2)
        self.assertEqual(graph, {"A": ["B"], "B": ["C"], "C": []})

    def test_reverse_dependencies(self):
        self.assertEqual(reverse_dependencies({"A": ["B"], "C": ["B"], "B": []}, "B"), ["A", "C"])

    def test_ascii_cycle(self):
        tree = ascii_tree({"A": ["B"], "B": ["A"]}, "A")
        self.assertIn("(цикл)", tree)

    def test_test_graph(self):
        path = Path(__file__).resolve().parents[1] / "examples" / "test_graph.json"
        graph = read_test_graph(str(path))
        self.assertIn("G", graph)

    def test_config(self):
        path = Path(__file__).resolve().parents[1] / "config.ini"
        cfg = load_config(str(path))
        self.assertEqual(cfg["package"], "A")
        self.assertEqual(cfg["max_depth"], 10)


if __name__ == "__main__":
    unittest.main()
