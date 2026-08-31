from __future__ import annotations

import unittest
from typing import Any

from rollouts.appworld.causal import (
    BindingPolicy,
    ground_required_arguments,
    observed_unlock_edge,
    predecessor_omission_checks,
    public_observations,
    select_chain,
    strong_edges_for_success,
)


class BindingAndEdgeTests(unittest.TestCase):
    def test_scalar_to_list_binding(self) -> None:
        observations = public_observations(
            step=1,
            api_path="alpha.source",
            source_kind="result",
            value={"email": "person@example.com"},
        )
        schema = {
            "inputs": [
                {
                    "path": ["email"],
                    "name_parts": ["email"],
                    "types": ["list[string]"],
                    "required": True,
                }
            ]
        }

        def no_generation(_field: dict[str, Any], _index: int) -> Any:
            self.fail("matching public scalar should not invoke value generation")

        grounded = ground_required_arguments(
            "alpha.consume",
            schema,
            observations,
            policy=BindingPolicy(),
            generated_value=no_generation,
        )
        self.assertEqual(grounded["kwargs"], {"email": ["person@example.com"]})
        self.assertEqual(grounded["bindings"][0]["target_path"], ["email", 0])

    def test_empty_string_is_public_evidence_not_a_hidden_filter(self) -> None:
        observations = public_observations(
            step=1,
            api_path="alpha.source",
            source_kind="result",
            value={"label": ""},
        )
        self.assertEqual(observations[0]["value"], "")

    def test_equal_values_and_foreign_keys_are_not_causal_edges(self) -> None:
        records = {
            1: {
                "success": True,
                "_result": {"message": "same"},
                "_delta": [
                    {
                        "database": "a",
                        "table": "parents",
                        "kind": "add",
                        "primary_key": ["id"],
                        "row": {"id": 1},
                    }
                ],
            }
        }
        target_delta = [
            {
                "database": "a",
                "table": "children",
                "kind": "add",
                "primary_key": ["id"],
                "foreign_keys": [
                    {"from": "parent_id", "target_table": "parents", "target_column": "id"}
                ],
                "row": {"id": 1, "parent_id": 1, "message": "same"},
            }
        ]
        self.assertEqual(
            strong_edges_for_success(
                target_step=2,
                bindings=[],
                records_by_step=records,
                target_delta=target_delta,
            ),
            [],
        )

    def test_all_three_strong_edge_classes_and_path_selection(self) -> None:
        source_delta = [
            {
                "database": "a",
                "table": "items",
                "kind": "add",
                "primary_key": ["id"],
                "row": {"id": 7},
            }
        ]
        records_by_step = {
            1: {"success": True, "_result": {"item_id": 7}, "_delta": source_delta}
        }
        binding = {
            "source_step": 1,
            "source_kind": "result",
            "source_path": ["item_id"],
            "target_path": ["item_id"],
            "required_argument": True,
            "value": 7,
        }
        continuation = strong_edges_for_success(
            target_step=2,
            bindings=[binding],
            records_by_step=records_by_step,
            target_delta=[
                {
                    "database": "a",
                    "table": "items",
                    "kind": "update",
                    "primary_key": ["id"],
                    "before": {"id": 7, "name": "x"},
                    "after": {"id": 7, "name": "y"},
                }
            ],
        )[0]
        required = strong_edges_for_success(
            target_step=3,
            bindings=[binding],
            records_by_step=records_by_step,
            target_delta=[],
        )[0]
        required["source"] = 2
        required["target"] = 3
        unlock = observed_unlock_edge(
            source_step=3,
            target_step=4,
            failed_before_source=True,
            succeeded_after_source=True,
            non_bound_arguments_held_equal=True,
        )
        self.assertIsNotNone(unlock)
        edges = [continuation, required, unlock]
        self.assertEqual(
            {edge["class"] for edge in edges},
            {"native_entity_continuation", "required_result_binding", "observed_unlock"},
        )
        for edge in edges:
            edge["episode"] = 1
        records = [
            {"step": step, "episode": 1, "success": True} for step in range(1, 5)
        ]
        selected = select_chain(records, edges)
        self.assertEqual(selected["steps"], [1, 2, 3, 4])


class PredecessorTests(unittest.TestCase):
    def test_early_prefix_failure_does_not_pass_predecessor_check(self) -> None:
        records = {
            1: {
                "step": 1,
                "action": {"app": "a", "api": "source", "kwargs": {}},
                "bindings": [],
                "_delta": [{"kind": "add"}],
            },
            2: {
                "step": 2,
                "action": {"app": "a", "api": "prefix", "kwargs": {}},
                "bindings": [],
                "_delta": [],
            },
            3: {
                "step": 3,
                "action": {"app": "a", "api": "target", "kwargs": {}},
                "bindings": [],
                "_delta": [{"kind": "update"}],
            },
        }
        chain = {
            "steps": [1, 2, 3],
            "edges": [{"source": 1, "target": 3, "class": "observed_unlock"}],
        }
        executed: list[str] = []

        def execute(action: dict[str, Any]):
            executed.append(action["api"])
            if action["api"] == "prefix":
                return False, None, "prefix failed", []
            return True, {}, None, [{"kind": "update"}]

        checks = predecessor_omission_checks(
            chain, records, reset=lambda: None, execute=execute
        )
        self.assertEqual(executed, ["prefix"])
        self.assertEqual(checks[0]["outcome"], "not_reached")
        self.assertFalse(checks[0]["passed"])

    def test_direct_missing_binding_at_target_passes(self) -> None:
        records = {
            1: {
                "step": 1,
                "action": {"app": "a", "api": "source", "kwargs": {}},
                "bindings": [],
                "_delta": [{"kind": "add"}],
            },
            2: {
                "step": 2,
                "action": {"app": "a", "api": "target", "kwargs": {"item_id": 7}},
                "bindings": [
                    {
                        "source_step": 1,
                        "source_kind": "result",
                        "source_path": ["item_id"],
                        "target_path": ["item_id"],
                    }
                ],
                "_delta": [{"kind": "update"}],
            },
        }
        chain = {
            "steps": [1, 2],
            "edges": [{"source": 1, "target": 2, "class": "required_result_binding"}],
        }
        checks = predecessor_omission_checks(
            chain,
            records,
            reset=lambda: None,
            execute=lambda _action: self.fail("ungroundable target must not execute"),
        )
        self.assertEqual(checks[0]["outcome"], "missing_required_public_result")
        self.assertTrue(checks[0]["passed"])

    def test_exact_delta_mismatch_at_reached_target_passes(self) -> None:
        records = {
            1: {
                "step": 1,
                "action": {"app": "a", "api": "source", "kwargs": {}},
                "bindings": [],
                "_delta": [{"kind": "add", "row": {"id": 1}}],
            },
            2: {
                "step": 2,
                "action": {"app": "a", "api": "target", "kwargs": {}},
                "bindings": [],
                "_delta": [{"kind": "update", "after": {"value": "expected"}}],
            },
        }
        chain = {
            "steps": [1, 2],
            "edges": [{"source": 1, "target": 2, "class": "observed_unlock"}],
        }

        checks = predecessor_omission_checks(
            chain,
            records,
            reset=lambda: None,
            execute=lambda _action: (
                True,
                {},
                None,
                [{"kind": "update", "after": {"value": "different"}}],
            ),
        )
        self.assertEqual(checks[0]["outcome"], "native_success")
        self.assertTrue(checks[0]["passed"])


if __name__ == "__main__":
    unittest.main()
