"""Exact integer-cent optimization with rational marginal scores."""

from dataclasses import dataclass
from fractions import Fraction


@dataclass(frozen=True)
class Lot:
    key: tuple[str, str]  # (scope_id, ad_id)
    ceiling: int
    score: Fraction


@dataclass
class Edge:
    target: int
    reverse: int
    room: int
    cost: Fraction


def optimize(lots: list[Lot], budget: int, scopes: dict[str, int],
             groups: dict[frozenset[str], int], minimum: int = 0) -> dict[tuple[str, str], int]:
    ranked = sorted((lot for lot in lots if lot.ceiling > 0 and lot.score > 0),
                    key=lambda lot: (-lot.score, lot.key))
    if not groups:
        spent = {}
        room = scopes.copy()
        for lot in ranked:
            scope, _ = lot.key
            take = min(budget, lot.ceiling, room[scope])
            if take > 0:
                spent[lot.key] = take
                budget -= take
                room[scope] -= take
        return spent if sum(spent.values()) >= minimum else {}

    # Each lot connects its scope and a shared group. Successive shortest
    # augmenting paths can move an earlier booking when a shared cap binds.
    # Keep capacities integral and compare path costs as exact fractions.
    selected_groups = []
    for group in sorted(groups, key=lambda g: tuple(sorted(g))):
        if not any(group & used for used in selected_groups):
            selected_groups.append(group)
    residual_groups = {g: cap for g, cap in groups.items() if g not in selected_groups}
    initial = tuple(lot.ceiling for lot in ranked)
    best_score, best = Fraction(0), {}
    pending = [((0,) * len(ranked), initial)]
    while pending:
        lower, upper = pending.pop()
        candidate = _flow(ranked, lower, upper, budget, scopes, {g: groups[g] for g in selected_groups}, minimum)
        if candidate is None:
            continue
        value = sum((lot.score * candidate.get(lot.key, 0) for lot in ranked), Fraction(0))
        if value <= best_score:
            continue
        for group, cap in residual_groups.items():
            used = sum(amount for (_, ad_id), amount in candidate.items() if ad_id in group)
            if used <= cap:
                continue
            # At least one adjustable lot must absorb this much reduction.
            adjustable = [(i, candidate.get(lot.key, 0)) for i, lot in enumerate(ranked)
                          if lot.key[1] in group and candidate.get(lot.key, 0) > lower[i]]
            if not adjustable:
                break
            reduction = (used - cap + len(adjustable) - 1) // len(adjustable)
            prefix = list(lower)
            children = []
            for index, amount in adjustable:
                if amount - reduction >= lower[index]:
                    bounded = list(upper)
                    bounded[index] = amount - reduction
                    children.append((tuple(prefix), tuple(bounded)))
                    prefix[index] = amount - reduction + 1
            pending.extend(reversed(children))
            break
        else:
            best_score, best = value, candidate
    return best


def _flow(lots: list[Lot], lower: tuple[int, ...], upper: tuple[int, ...], budget: int,
          scopes: dict[str, int], groups: dict[frozenset[str], int],
          minimum: int) -> dict[tuple[str, str], int] | None:
    graph: list[list[Edge]] = [[], [], []]
    source, sink, budget_node = 0, 1, 2

    def node() -> int:
        graph.append([])
        return len(graph) - 1

    def connect(start: int, end: int, capacity: int, cost: Fraction = Fraction(0)) -> Edge:
        edge = Edge(end, len(graph[end]), capacity, cost)
        graph[end].append(Edge(start, len(graph[start]), 0, -cost))
        graph[start].append(edge)
        return edge

    scope_room = scopes.copy()
    group_room = groups.copy()
    group_by_ad = {ad_id: group for group in groups for ad_id in group}
    for lot, base in zip(lots, lower):
        scope, ad_id = lot.key
        budget -= base
        scope_room[scope] -= base
        if ad_id in group_by_ad:
            group_room[group_by_ad[ad_id]] -= base
    if min([budget, *scope_room.values(), *group_room.values()]) < 0:
        return None
    connect(source, budget_node, budget)
    scope_nodes = {scope: node() for scope in sorted(scopes)}
    group_nodes = {group: node() for group in groups}
    for scope, index in scope_nodes.items():
        connect(budget_node, index, scope_room[scope])
    for group, index in group_nodes.items():
        connect(index, sink, group_room[group])
    edges = []
    for lot, base, ceiling in zip(lots, lower, upper):
        scope, ad_id = lot.key
        edges.append(connect(scope_nodes[scope], group_nodes.get(group_by_ad.get(ad_id), sink),
                             ceiling - base, -lot.score))

    total = sum(lower)
    while True:
        distances = {source: Fraction(0)}
        predecessor = {}
        for _ in range(len(graph) - 1):
            changed = False
            for start, outgoing in enumerate(graph):
                if start not in distances:
                    continue
                for edge in outgoing:
                    distance = distances[start] + edge.cost
                    if edge.room and (edge.target not in distances or distance < distances[edge.target]):
                        distances[edge.target] = distance
                        predecessor[edge.target] = (start, edge)
                        changed = True
            if not changed:
                break
        if sink not in distances or (distances[sink] >= 0 and total >= minimum):
            break
        current, path = sink, []
        while current != source:
            current, edge = predecessor[current]
            path.append(edge)
        delta = min(edge.room for edge in path)
        if distances[sink] >= 0:
            delta = min(delta, minimum - total)
        for edge in path:
            edge.room -= delta
            graph[edge.target][edge.reverse].room += delta
        total += delta
    if total < minimum:
        return None
    return {lot.key: ceiling - edge.room for lot, ceiling, edge in zip(lots, upper, edges)
            if ceiling > edge.room}
