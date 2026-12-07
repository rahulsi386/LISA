import sys
import unittest

from designer_package import DESIGNER

sys.path.insert(0, str(DESIGNER / "scripts"))
from mini_graph import Graph, NoPath, astar_path


class RoutingSearchTests(unittest.TestCase):
    def test_equal_cost_follows_edge_insertion_order_until_a_lane_is_penalized(self):
        graph = Graph()
        for lane in ("west", "east"):
            graph.add_edge("start", lane, weight=1)
            graph.add_edge("end", lane, weight=1)
        def route(penalty):
            return astar_path(graph, "start", "end", heuristic=lambda a, b: 0,
                              weight=lambda a, b, cost: cost + (penalty if b == "west" else 0))
        self.assertEqual(route(0), ["start", "west", "end"])
        self.assertEqual(route(5), ["start", "east", "end"])

    def test_cheaper_detour_replaces_previous_parent(self):
        graph = Graph()
        for first, last, cost in (("s", "a", 9), ("s", "b", 1), ("b", "a", 1), ("a", "t", 10)):
            graph.add_edge(first, last, weight=cost)
        result = astar_path(graph, "s", "t", heuristic=lambda a, b: 0, weight=lambda a, b, cost: cost)
        self.assertEqual(result, ["s", "b", "a", "t"])

    def test_missing_and_disconnected_ports_report_no_path(self):
        graph = Graph()
        graph.add_edge("s", "a", weight=1)
        graph.add_edge("b", "t", weight=1)
        for source, target in (("s", "t"), ("missing", "t"), ("s", "missing")):
            with self.subTest(source=source, target=target), self.assertRaises(NoPath):
                astar_path(graph, source, target, heuristic=lambda a, b: 0, weight=lambda a, b, cost: cost)
