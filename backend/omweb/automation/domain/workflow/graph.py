# backend/omweb/automation/domain/workflow/graph.py

"""Pure graph algorithms for workflow validation.

The functions here treat a list of `WorkflowStep` as a directed graph
and answer structural questions used by the validator:

  * Which step is the entry point?
  * Which steps are reachable from the entry?
  * Does the graph contain a cycle?
  * Does every step have a path to an END step?

All functions are deterministic, side-effect free, and do NOT raise
unless a structural invariant is broken that makes analysis impossible
(e.g. duplicate step IDs). Business-rule enforcement lives in
`validator.py`.

Complexity:
  * `build_adjacency`         — O(N + E)
  * `find_entry`              — O(N)
  * `find_cycles` (DFS)       — O(N + E)
  * `find_reachable`          — O(N + E)
  * `find_steps_without_end`  — O(N + E)

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from omweb.automation.domain.workflow.step import StepType, WorkflowStep
from omweb.automation.shared.errors import ValidationError


# ---------------------------------------------------------------------------
# Adjacency
# ---------------------------------------------------------------------------


def build_adjacency(
    steps: list[WorkflowStep] | tuple[WorkflowStep, ...],
) -> dict[str, set[str]]:
    """Return adjacency map: step_id -> set of outgoing target IDs.

    Raises:
        ValidationError: if any step ID is duplicated.
    """
    seen: set[str] = set()
    adj: dict[str, set[str]] = {}
    for step in steps:
        if step.id in seen:
            raise ValidationError(
                f"Duplicate step ID in workflow: '{step.id}'."
            )
        seen.add(step.id)
        adj[step.id] = step.outgoing_targets()
    return adj


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def find_entry(steps: list[WorkflowStep] | tuple[WorkflowStep, ...]) -> WorkflowStep:
    """Return the unique TRIGGER step.

    Raises:
        ValidationError: if zero or more than one TRIGGER step exists.
    """
    triggers = [s for s in steps if s.type == StepType.TRIGGER]
    if not triggers:
        raise ValidationError(
            "Workflow has no trigger step (StepType.TRIGGER)."
        )
    if len(triggers) > 1:
        raise ValidationError(
            f"Workflow has {len(triggers)} trigger steps; exactly one is required."
        )
    return triggers[0]


# ---------------------------------------------------------------------------
# Reachability
# ---------------------------------------------------------------------------


def find_reachable(
    adj: dict[str, set[str]],
    start: str,
) -> set[str]:
    """Return the set of step IDs reachable from `start` (inclusive)."""
    if start not in adj:
        return set()
    reached: set[str] = set()
    stack: list[str] = [start]
    while stack:
        node = stack.pop()
        if node in reached:
            continue
        reached.add(node)
        for nxt in adj.get(node, ()):
            if nxt not in reached:
                stack.append(nxt)
    return reached


def find_unreachable(
    adj: dict[str, set[str]],
    entry: str,
) -> set[str]:
    """Return step IDs NOT reachable from the entry (excluding entry)."""
    reachable = find_reachable(adj, entry)
    return set(adj.keys()) - reachable


# ---------------------------------------------------------------------------
# Cycle detection
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Cycle:
    """A detected cycle path, from the first repeating node."""

    path: tuple[str, ...]


def find_cycles(adj: dict[str, set[str]]) -> list[Cycle]:
    """Detect all simple cycles using iterative DFS with three colors.

    Colors:
        WHITE (unvisited), GRAY (in stack), BLACK (finished).

    Returns:
        A list of cycles; each cycle is a path where the first and last
        elements are the same node (e.g. ('a','b','c','a')).
    """
    WHITE, GRAY, BLACK = 0, 1, 2
    color: dict[str, int] = {node: WHITE for node in adj}
    parent: dict[str, str | None] = {node: None for node in adj}
    cycles: list[Cycle] = []

    for root in adj:
        if color[root] != WHITE:
            continue
        stack: list[tuple[str, iter]] = [(root, iter(adj.get(root, ())))]
        color[root] = GRAY
        path_stack: list[str] = [root]

        while stack:
            node, it = stack[-1]
            advanced = False
            for nxt in it:
                if nxt not in adj:
                    # Unknown target — validator raises on this separately;
                    # graph walk simply skips.
                    continue
                if color[nxt] == GRAY:
                    # Back edge: reconstruct cycle path.
                    try:
                        start_idx = path_stack.index(nxt)
                    except ValueError:
                        # Defensive fallback — should not happen.
                        start_idx = 0
                    cycle_nodes = tuple(path_stack[start_idx:]) + (nxt,)
                    cycles.append(Cycle(path=cycle_nodes))
                elif color[nxt] == WHITE:
                    color[nxt] = GRAY
                    parent[nxt] = node
                    path_stack.append(nxt)
                    stack.append((nxt, iter(adj.get(nxt, ()))))
                    advanced = True
                    break
            if not advanced:
                color[node] = BLACK
                path_stack.pop()
                stack.pop()

    return cycles


# ---------------------------------------------------------------------------
# Path to terminal
# ---------------------------------------------------------------------------


def find_steps_without_end(
    adj: dict[str, set[str]],
    end_ids: set[str],
) -> set[str]:
    """Return step IDs that cannot reach any END step.

    Every step in a valid workflow must have at least one path leading
    to a terminal END step (plan §4.4 rule 3: "منع الدورات غير المنتهية").

    Algorithm: reverse BFS from all END ids over the reversed graph.
    """
    if not end_ids:
        # No END step exists — every step fails.
        return set(adj.keys())

    # Build reverse adjacency once.
    reverse: dict[str, set[str]] = defaultdict(set)
    for src, targets in adj.items():
        for tgt in targets:
            reverse[tgt].add(src)

    # BFS from END ids.
    reachable_to_end: set[str] = set(end_ids)
    queue: list[str] = list(end_ids)
    while queue:
        node = queue.pop()
        for prev in reverse.get(node, ()):
            if prev not in reachable_to_end:
                reachable_to_end.add(prev)
                queue.append(prev)

    return set(adj.keys()) - reachable_to_end


# ---------------------------------------------------------------------------
# Convenience wrapper
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GraphAnalysis:
    """Precomputed structural facts about a workflow."""

    adj: dict[str, set[str]]
    entry_id: str
    reachable: set[str]
    unreachable: set[str]
    cycles: tuple[Cycle, ...]
    no_path_to_end: set[str]


def analyze(steps: list[WorkflowStep] | tuple[WorkflowStep, ...]) -> GraphAnalysis:
    """Build a full structural analysis of the given steps.

    Raises:
        ValidationError: if step IDs are duplicated or no trigger exists.
    """
    adj = build_adjacency(steps)
    entry = find_entry(steps)
    reachable = find_reachable(adj, entry.id)
    unreachable = set(adj.keys()) - reachable
    cycles = tuple(find_cycles(adj))
    end_ids = {s.id for s in steps if s.type == StepType.END}
    no_path_to_end = find_steps_without_end(adj, end_ids)
    return GraphAnalysis(
        adj=adj,
        entry_id=entry.id,
        reachable=reachable,
        unreachable=unreachable,
        cycles=cycles,
        no_path_to_end=no_path_to_end,
    )
