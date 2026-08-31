"""AppWorld-local public binding and causal-intervention mechanics.

Hard-coded authentication, identity, literal, and app preferences are not
present. Any non-exact name aliases or protected-field policies must be
passed explicitly and reported with the experiment.
"""

from __future__ import annotations

import copy
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .canonical import native_canonical_dumps, object_sha256


STRONG_EDGE_CLASSES = frozenset(
    {"observed_unlock", "required_result_binding", "native_entity_continuation"}
)


class CausalEvidenceError(ValueError):
    """Raised when causal evidence is malformed or internally inconsistent."""


@dataclass(frozen=True)
class BindingPolicy:
    """Explicit, serializable policy for public field-name matching."""

    alias_groups: tuple[tuple[str, ...], ...] = ()
    protected_parts: frozenset[str] = frozenset()
    allow_part_overlap: bool = False
    exact_score: int = 100
    alias_score: int = 90
    overlap_score: int = 20
    result_bonus: int = 15
    same_scope_bonus: int = 10

    def ledger_record(self) -> dict[str, Any]:
        return {
            "alias_groups": [list(group) for group in self.alias_groups],
            "protected_parts": sorted(self.protected_parts),
            "allow_part_overlap": self.allow_part_overlap,
            "exact_score": self.exact_score,
            "alias_score": self.alias_score,
            "overlap_score": self.overlap_score,
            "result_bonus": self.result_bonus,
            "same_scope_bonus": self.same_scope_bonus,
        }


def normalized_parts(value: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[a-z0-9]+", value.lower()))


def field_parts(field: Mapping[str, Any]) -> tuple[str, ...]:
    declared = field.get("name_parts")
    if isinstance(declared, list) and all(isinstance(item, str) for item in declared):
        return tuple(declared)
    path = field.get("path", [])
    leaf = str(path[-1]) if path else ""
    return normalized_parts(leaf)


def field_name(field: Mapping[str, Any]) -> str:
    path = field.get("path", [])
    return str(path[0]) if path else ""


def scalar_type(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int) and not isinstance(value, bool):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if value is None:
        return "null"
    return type(value).__name__


def flatten_scalars(
    value: Any, path: tuple[Any, ...] = ()
) -> Iterable[tuple[tuple[Any, ...], Any]]:
    if isinstance(value, Mapping):
        for key, item in sorted(value.items(), key=lambda pair: str(pair[0])):
            yield from flatten_scalars(item, path + (str(key),))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from flatten_scalars(item, path + (index,))
    elif isinstance(value, (str, int, float, bool)):
        yield path, value


def public_observations(
    *, step: int, api_path: str, source_kind: str, value: Any
) -> list[dict[str, Any]]:
    scope = api_path.split(".", 1)[0]
    return [
        {
            "source_step": step,
            "source_api": api_path,
            "source_scope": scope,
            "source_kind": source_kind,
            "source_path": list(path),
            "name_parts": list(normalized_parts(str(path[-1]) if path else "value")),
            "types": [scalar_type(scalar)],
            "value": scalar,
        }
        for path, scalar in flatten_scalars(value)
    ]


def _base_type(value: str) -> str:
    return "number" if value == "integer" else value


def type_compatibility(
    source_types: Sequence[str], target_types: Sequence[str]
) -> tuple[bool, bool]:
    """Return ``(compatible, singleton_list_wrap_required)``."""

    source = {_base_type(item) for item in source_types}
    target = {_base_type(item) for item in target_types}
    if "any" in source or "any" in target or source & target:
        return True, False
    inner = {
        _base_type(item[5:-1])
        for item in target_types
        if item.startswith("list[") and item.endswith("]")
    }
    if "any" in inner or source & inner:
        return True, True
    return False, False


def name_score(
    source: Mapping[str, Any], target: Mapping[str, Any], policy: BindingPolicy
) -> int:
    source_parts = field_parts(source)
    target_parts = field_parts(target)
    if not source_parts or not target_parts:
        return 0
    if source_parts == target_parts:
        return policy.exact_score
    source_name = "_".join(source_parts)
    target_name = "_".join(target_parts)
    for group in policy.alias_groups:
        if source_name in group and target_name in group:
            return policy.alias_score
    overlap = set(source_parts) & set(target_parts)
    if policy.allow_part_overlap and overlap:
        return policy.overlap_score + len(overlap)
    return 0


def best_binding(
    field: Mapping[str, Any],
    observations: Sequence[Mapping[str, Any]],
    target_scope: str,
    *,
    policy: BindingPolicy,
) -> tuple[Mapping[str, Any], bool] | None:
    ranked: list[tuple[int, str, Mapping[str, Any], bool]] = []
    protected = bool(set(field_parts(field)) & policy.protected_parts)
    for observation in observations:
        compatible, wrap = type_compatibility(
            observation.get("types", []), field.get("types", [])
        )
        if not compatible:
            continue
        score = name_score(observation, field, policy)
        if score <= 0:
            continue
        if protected and observation.get("source_scope") != target_scope:
            continue
        if observation.get("source_kind") == "result":
            score += policy.result_bonus
        if observation.get("source_scope") == target_scope:
            score += policy.same_scope_bonus
        identity = object_sha256(
            {key: value for key, value in observation.items() if key != "value"}
        )
        ranked.append((score, identity, observation, wrap))
    if not ranked:
        return None
    ranked.sort(key=lambda item: (-item[0], item[1]))
    return ranked[0][2], ranked[0][3]


def ground_required_arguments(
    api_path: str,
    schema: Mapping[str, Any],
    observations: Sequence[Mapping[str, Any]],
    *,
    policy: BindingPolicy,
    generated_value: Callable[[Mapping[str, Any], int], Any],
) -> dict[str, Any]:
    """Ground required inputs using public values or an explicit value factory."""

    scope, api = api_path.split(".", 1)
    kwargs: dict[str, Any] = {}
    bindings: list[dict[str, Any]] = []
    generated: list[str] = []
    for index, field in enumerate(schema.get("inputs", [])):
        if not field.get("required"):
            continue
        name = field_name(field)
        if not name:
            raise CausalEvidenceError("required input has no field name")
        match = best_binding(field, observations, scope, policy=policy)
        if match is None:
            kwargs[name] = generated_value(field, index)
            generated.append(name)
            continue
        observation, wrap = match
        kwargs[name] = [observation["value"]] if wrap else observation["value"]
        bindings.append(
            {
                "source_step": int(observation["source_step"]),
                "source_api": str(observation["source_api"]),
                "source_kind": str(observation["source_kind"]),
                "source_path": list(observation["source_path"]),
                "target_path": [name, 0] if wrap else [name],
                "required_argument": True,
                "value": observation["value"],
            }
        )
    return {
        "app": scope,
        "api": api,
        "kwargs": kwargs,
        "bindings": bindings,
        "generated_arguments": generated,
        "binding_policy": policy.ledger_record(),
    }


def _change_row(change: Mapping[str, Any]) -> Mapping[str, Any]:
    if change.get("kind") == "update":
        return change.get("after", {})
    return change.get("row", {})


def native_continuation(
    source_delta: Sequence[Mapping[str, Any]],
    source_result: Any,
    binding_value: Any,
    target_delta: Sequence[Mapping[str, Any]],
) -> bool:
    # The archived comparator used sorted compact ``json.dumps`` here.  Native
    # SQLite/result integers may exceed I-JSON's exact range, so this is not a
    # JCS protocol boundary.
    emitted = {
        native_canonical_dumps(value) for _, value in flatten_scalars(source_result)
    }
    binding = native_canonical_dumps(binding_value)
    if binding not in emitted:
        return False
    created: set[tuple[str, str, str, str]] = set()
    for change in source_delta:
        if change.get("kind") != "add":
            continue
        row = _change_row(change)
        for key in change.get("primary_key", []):
            value = native_canonical_dumps(row.get(key))
            if value == binding:
                created.add(
                    (str(change["database"]), str(change["table"]), str(key), value)
                )
    if not created:
        return False
    for change in target_delta:
        if change.get("kind") not in {"update", "remove"}:
            continue
        row = _change_row(change)
        for database, table, key, value in created:
            if (
                change.get("database") == database
                and change.get("table") == table
                and native_canonical_dumps(row.get(key)) == value
            ):
                return True
    return False


def strong_edges_for_success(
    *,
    target_step: int,
    bindings: Sequence[Mapping[str, Any]],
    records_by_step: Mapping[int, Mapping[str, Any]],
    target_delta: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    edges: dict[tuple[int, int, str], dict[str, Any]] = {}
    for binding in bindings:
        if binding.get("source_kind") != "result" or not binding.get(
            "required_argument"
        ):
            continue
        source_step = int(binding["source_step"])
        if source_step >= target_step:
            continue
        source = records_by_step.get(source_step)
        if source is None or not source.get("success"):
            continue
        edge_class = (
            "native_entity_continuation"
            if native_continuation(
                source.get("_delta", []),
                source.get("_result"),
                binding["value"],
                target_delta,
            )
            else "required_result_binding"
        )
        key = (source_step, target_step, edge_class)
        edges[key] = {
            "source": source_step,
            "target": target_step,
            "class": edge_class,
            "source_path": list(binding["source_path"]),
            "target_path": list(binding["target_path"]),
        }
    return sorted(edges.values(), key=lambda item: (item["source"], item["target"], item["class"]))


def observed_unlock_edge(
    *,
    source_step: int,
    target_step: int,
    failed_before_source: bool,
    succeeded_after_source: bool,
    non_bound_arguments_held_equal: bool,
) -> dict[str, Any] | None:
    """Construct an unlock edge only from explicit before/after evidence."""

    if source_step >= target_step:
        raise CausalEvidenceError("unlock edge must point forward")
    if not (
        failed_before_source
        and succeeded_after_source
        and non_bound_arguments_held_equal
    ):
        return None
    return {
        "source": source_step,
        "target": target_step,
        "class": "observed_unlock",
        "non_bound_arguments_held_equal": True,
    }


def longest_directed_path(
    nodes: Sequence[int], edges: Sequence[Mapping[str, Any]]
) -> list[int]:
    incoming: dict[int, list[int]] = defaultdict(list)
    for edge in edges:
        if edge.get("class") in STRONG_EDGE_CLASSES:
            source, target = int(edge["source"]), int(edge["target"])
            if source >= target:
                raise CausalEvidenceError("strong edges must follow action order")
            incoming[target].append(source)
    paths: dict[int, list[int]] = {}
    for node in sorted(set(int(item) for item in nodes)):
        predecessors = [source for source in incoming.get(node, []) if source in paths]
        if predecessors:
            best = max(
                (paths[source] for source in predecessors),
                key=lambda path: (len(path), tuple(path)),
            )
            paths[node] = best + [node]
        else:
            paths[node] = [node]
    return max(paths.values(), key=lambda path: (len(path), tuple(path)), default=[])


def select_chain(
    records: Sequence[Mapping[str, Any]], edges: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    by_episode: dict[int, list[int]] = defaultdict(list)
    for record in records:
        if record.get("success"):
            by_episode[int(record.get("episode", 1))].append(int(record["step"]))
    candidates: list[tuple[list[int], int]] = []
    for episode, nodes in by_episode.items():
        episode_edges = [
            edge for edge in edges if int(edge.get("episode", 1)) == episode
        ]
        candidates.append((longest_directed_path(nodes, episode_edges), episode))
    if not candidates:
        return {"episode": None, "steps": [], "edges": []}
    path, episode = max(
        candidates, key=lambda item: (len(item[0]), tuple(item[0]), -item[1])
    )
    priority = {
        "native_entity_continuation": 0,
        "required_result_binding": 1,
        "observed_unlock": 2,
    }
    selected_edges: list[dict[str, Any]] = []
    for source, target in zip(path, path[1:]):
        adjacent = [
            edge
            for edge in edges
            if int(edge.get("episode", 1)) == episode
            and int(edge["source"]) == source
            and int(edge["target"]) == target
            and edge.get("class") in STRONG_EDGE_CLASSES
        ]
        if not adjacent:
            raise CausalEvidenceError("selected path contains an unconnected pair")
        selected_edges.append(
            dict(
                min(
                    adjacent,
                    key=lambda edge: (
                        priority[str(edge["class"])],
                        object_sha256(edge),
                    ),
                )
            )
        )
    return {"episode": episode, "steps": path, "edges": selected_edges}


def get_path(value: Any, path: Sequence[Any]) -> Any:
    current = value
    for part in path:
        current = current[part]
    return current


def set_path(value: Any, path: Sequence[Any], replacement: Any) -> None:
    if not path:
        raise CausalEvidenceError("cannot replace an empty target path")
    current = value
    for part in path[:-1]:
        current = current[part]
    current[path[-1]] = replacement


def materialize_replay_action(
    source: Mapping[str, Any], results: Mapping[int, Any]
) -> tuple[dict[str, Any] | None, str | None]:
    action = copy.deepcopy(source["action"])
    for binding in source.get("bindings", []):
        if binding.get("source_kind") != "result":
            continue
        source_step = int(binding["source_step"])
        if source_step not in results:
            return None, "missing_required_public_result"
        try:
            value = get_path(results[source_step], binding["source_path"])
            set_path(action["kwargs"], binding["target_path"], value)
        except (KeyError, IndexError, TypeError) as error:
            raise CausalEvidenceError("replay binding path is invalid") from error
    return action, None


Execution = tuple[bool, Any, str | None, list[dict[str, Any]]]


def predecessor_omission_checks(
    chain: Mapping[str, Any],
    records_by_step: Mapping[int, Mapping[str, Any]],
    *,
    reset: Callable[[], None],
    execute: Callable[[dict[str, Any]], Execution],
) -> list[dict[str, Any]]:
    """Replay each chain while omitting one claimed predecessor.

    A failure before the target is explicitly ``not_reached`` and never
    supports the edge under test.
    """

    checks: list[dict[str, Any]] = []
    path = [int(step) for step in chain.get("steps", [])]
    for edge in chain.get("edges", []):
        source_step, target_step = int(edge["source"]), int(edge["target"])
        if source_step not in path or target_step not in path:
            continue
        reset()
        results: dict[int, Any] = {}
        target_outcome = "not_reached"
        target_delta: list[dict[str, Any]] | None = None
        for step in path[: path.index(target_step) + 1]:
            if step == source_step:
                continue
            original = records_by_step[step]
            action, grounding_error = materialize_replay_action(original, results)
            if action is None:
                if step == target_step:
                    target_outcome = grounding_error or "cannot_ground"
                break
            success, result, _error, delta = execute(action)
            if success:
                results[step] = result
            if step == target_step:
                target_delta = delta
                target_outcome = "native_success" if success else "native_failure"
                break
            if not success:
                break

        original_target = records_by_step[target_step]
        grounding_failed_at_target = target_outcome.startswith("missing_required")
        native_failed_at_target = target_outcome == "native_failure"
        effect_mismatch_at_target = (
            target_outcome == "native_success"
            and native_canonical_dumps(target_delta)
            != native_canonical_dumps(original_target.get("_delta", []))
        )
        checks.append(
            {
                "source": source_step,
                "target": target_step,
                "class": edge["class"],
                "outcome": target_outcome,
                "passed": bool(
                    grounding_failed_at_target
                    or native_failed_at_target
                    or effect_mismatch_at_target
                ),
            }
        )
    return checks
