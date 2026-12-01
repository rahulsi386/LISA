"""Undirected, insertion-ordered visibility graph and weighted A* search."""

from heapq import heappop, heappush
from itertools import count


class NoPath(Exception):
    pass


class Graph(dict):
    def add_edge(self, first, last, *, weight):
        self.setdefault(first, {})[last] = weight
        self.setdefault(last, {})[first] = weight


def astar_path(graph, source, target, *, heuristic, weight):
    if source not in graph or target not in graph:
        raise NoPath(f"Missing route endpoint: {source} or {target}")
    # Equal estimates are popped in discovery order, not by point or axis.
    order = count()
    queue = [(0, next(order), 0, source)]
    best = {source: 0}
    parent = {}
    while queue:
        _, _, distance, node = heappop(queue)
        if distance != best[node]:
            continue
        if node == target:
            path = [node]
            while node != source:
                node = parent[node]
                path.append(node)
            path.reverse()
            return path
        for neighbor, base in graph[node].items():
            candidate = distance + weight(node, neighbor, base)
            if neighbor in best and best[neighbor] <= candidate:
                continue
            best[neighbor] = candidate
            parent[neighbor] = node
            heappush(queue, (candidate + heuristic(neighbor, target), next(order), candidate, neighbor))
    raise NoPath(f"No route from {source} to {target}")
