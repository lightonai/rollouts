from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from rollouts.appworld.artifact_refs import (
    ArtifactReferenceError,
    audit_typed_references,
    resolve_artifact_reference,
)
from rollouts.appworld.canonical import (
    CanonicalizationError,
    jcs_dumps,
    object_sha256,
)
from rollouts.appworld.ownership import (
    OwnershipError,
    assert_no_owned_cache_keys,
    remove_owned_tree,
    reset_owned_cache_entries,
)


class CanonicalTests(unittest.TestCase):
    def test_jcs_number_and_utf16_key_rules(self) -> None:
        self.assertEqual(
            jcs_dumps([333333333.33333329, 1e30, 4.50, 2e-3, 1e-27, -0.0]),
            "[333333333.3333333,1e+30,4.5,0.002,1e-27,0]",
        )
        self.assertEqual(
            jcs_dumps([1e-6, 9.999999999999997e-7, 1e20, 1e21, float(2**68)]),
            "[0.000001,9.999999999999997e-7,100000000000000000000,1e+21,295147905179352830000]",
        )
        # UTF-16 ordering puts the surrogate pair for U+1F600 before U+E000.
        self.assertEqual(jcs_dumps({"\ue000": 1, "😀": 2}), '{"😀":2,"\ue000":1}')
        self.assertEqual(object_sha256({"b": 2, "a": 1}), object_sha256({"a": 1, "b": 2}))

    def test_jcs_rejects_nonfinite_and_inexact_integer(self) -> None:
        with self.assertRaises(CanonicalizationError):
            jcs_dumps(float("nan"))
        with self.assertRaises(CanonicalizationError):
            jcs_dumps(1 << 60)


class OwnershipTests(unittest.TestCase):
    def test_prefix_collision_and_unrelated_cache_entries_survive(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "runtime"
            runtime.mkdir()
            owned = str(runtime / "alpha.db")
            prefix_collision = str(root / "runtime-2" / "beta.db")
            unrelated = str(root / "elsewhere" / "gamma.db")
            cache = {owned: "owned", prefix_collision: "prefix", unrelated: "other"}
            closed: list[tuple[str, str]] = []

            selected = reset_owned_cache_entries(
                cache, runtime, lambda key, value: closed.append((key, value))
            )

            self.assertEqual(selected, (owned,))
            self.assertEqual(closed, [(owned, "owned")])
            self.assertEqual(cache, {prefix_collision: "prefix", unrelated: "other"})
            assert_no_owned_cache_keys(cache, runtime)

    def test_fail_closed_cache_closer_leaves_entry_auditable(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary) / "runtime"
            runtime.mkdir()
            owned = str(runtime / "alpha.db")
            cache = {owned: object()}

            def fail(_key: str, _value: object) -> None:
                raise RuntimeError("close failed")

            with self.assertRaisesRegex(RuntimeError, "close failed"):
                reset_owned_cache_entries(cache, runtime, fail)
            self.assertIn(owned, cache)

    def test_owned_removal_rejects_root_sibling_and_symlink_escape(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "owner"
            root.mkdir()
            runtime = root / "runtime"
            runtime.mkdir()
            (runtime / "state").write_text("x", encoding="utf-8")
            removed = remove_owned_tree(runtime, root)
            self.assertFalse(removed.exists())

            with self.assertRaises(OwnershipError):
                remove_owned_tree(root, root)
            sibling = Path(temporary) / "sibling"
            sibling.mkdir()
            with self.assertRaises(OwnershipError):
                remove_owned_tree(sibling, root)
            link = root / "escape-link"
            link.symlink_to(sibling, target_is_directory=True)
            with self.assertRaises(OwnershipError):
                remove_owned_tree(link, root)

    def test_cache_key_symlink_escape_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "runtime"
            outside = root / "outside"
            runtime.mkdir()
            outside.mkdir()
            (runtime / "link").symlink_to(outside, target_is_directory=True)
            escaped_key = str(runtime / "link" / "state.db")
            with self.assertRaises(OwnershipError):
                reset_owned_cache_entries(
                    {escaped_key: object()}, runtime, lambda _key, _entry: None
                )


class ArtifactReferenceTests(unittest.TestCase):
    def test_typed_reference_ignores_semantic_value_ref(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            evidence = root / "evidence" / "state.json"
            evidence.parent.mkdir()
            evidence.write_text("{}", encoding="utf-8")
            audit = audit_typed_references(
                root,
                [{"evidence_ref": "evidence/state.json", "value_ref": "v1"}],
                scalar_fields=frozenset({"evidence_ref"}),
                required_references={"evidence/state.json"},
            )
            self.assertTrue(audit["passed"], audit)
            self.assertEqual(audit["references"], ["evidence/state.json"])

    def test_reference_path_escape_absolute_missing_and_wrong_type_fail(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "artifact"
            root.mkdir()
            outside = Path(temporary) / "outside.json"
            outside.write_text("{}", encoding="utf-8")
            (root / "link.json").symlink_to(outside)

            for reference in (
                "../outside.json",
                str(outside),
                "link.json",
                "missing.json",
                "nested//not-normalized.json",
            ):
                with self.subTest(reference=reference), self.assertRaises(ArtifactReferenceError):
                    resolve_artifact_reference(root, reference)

            (root / "required.json").write_text("{}", encoding="utf-8")
            audit = audit_typed_references(
                root,
                [{"evidence_ref": ["not", "a", "string"]}],
                scalar_fields=frozenset({"evidence_ref"}),
                required_references={"required.json"},
            )
            self.assertFalse(audit["passed"])
            self.assertEqual(
                {failure["reason"] for failure in audit["failures"]},
                {"wrong_reference_type", "unreferenced_required_evidence"},
            )


if __name__ == "__main__":
    unittest.main()
