"""Grouping topics for long histories (#69).

A long history goes to the topics job in batches, and topics from different batches merge only where their names
match. That leaves people with long histories with lists of over a hundred topics, many of them near-duplicates.
This module groups such a list: each topic name is embedded with the embedding model that already embeds the
summaries (bge-m3), and the names are clustered by average-linkage agglomerative clustering on cosine distance.
Pairs closer than the cut-off always merge; past that, the closest clusters keep merging until no more than the
cap are left. The model then only names each group, so which topics merge never depends on its judgement.

The clustering is plain Python (a few hundred names at most, so no numerical library is needed) and gives the same
groups for the same names and vectors every time: ties break by position.
"""
from __future__ import annotations

import heapq
import math
from operator import mul

DEFAULT_MAX_TOPICS = 15        # the same limit as one topics answer, so long and short histories list alike
DEFAULT_DISTANCE = 0.2         # cosine distance under which two topics always merge


def max_topics(c) -> int:
    """analysis.topics_max: the most topics a person keeps before their topics are grouped."""
    try:
        return max(2, int(c.get("analysis.topics_max") or DEFAULT_MAX_TOPICS))
    except (TypeError, ValueError):
        return DEFAULT_MAX_TOPICS


def max_distance(c) -> float:
    """analysis.topics_group_distance: the cosine distance under which topics merge even below the cap."""
    value = c.get("analysis.topics_group_distance")
    try:
        return min(1.0, max(0.0, float(DEFAULT_DISTANCE if value is None else value)))
    except (TypeError, ValueError):
        return DEFAULT_DISTANCE


def _unit(v: list[float]) -> list[float] | None:
    norm = math.sqrt(sum(x * x for x in v))
    return [x / norm for x in v] if norm else None


def cluster(vectors: list[list[float]], distance: float, cap: int) -> list[list[int]]:
    """Groups of positions in vectors: average linkage on cosine distance, merging every pair of clusters closer
    than distance, and the closest ones past that until at most cap are left. A vector of zeros is at distance 1
    from everything. Groups come back sorted, each by position and all by their first position."""
    units = [_unit(v) for v in vectors]
    n = len(units)
    dist: dict[tuple[int, int], float] = {}
    heap: list[tuple[float, int, int]] = []
    for i in range(n):
        for j in range(i + 1, n):
            a, b = units[i], units[j]
            d = 1.0 - sum(map(mul, a, b)) if a is not None and b is not None else 1.0
            dist[i, j] = d
            heap.append((d, i, j))
    heapq.heapify(heap)
    members = {i: [i] for i in range(n)}
    next_id = n
    while heap:
        d, a, b = heapq.heappop(heap)
        if a not in members or b not in members:
            continue  # one side was merged already
        if d > distance and len(members) <= cap:
            break
        ma, mb = members.pop(a), members.pop(b)
        new = next_id
        next_id += 1
        for k in members:  # Lance-Williams update for average linkage
            dk = (len(ma) * dist[min(a, k), max(a, k)] + len(mb) * dist[min(b, k), max(b, k)]) / (len(ma) + len(mb))
            dist[k, new] = dk
            heapq.heappush(heap, (dk, k, new))
        members[new] = ma + mb
    return sorted(sorted(m) for m in members.values())
