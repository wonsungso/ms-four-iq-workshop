import importlib.util
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("verify_notebooks", ROOT / "infra" / "event" / "verify_notebooks.py")
verify = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verify)


class RetrievalVerificationTests(unittest.TestCase):
    def payload(self):
        return {
            "activity": [
                {"id": 1, "knowledgeSourceName": "hr"},
                {"id": 2, "knowledgeSourceName": "web"},
            ],
            "references": [{"activitySource": 1}, {"activitySource": 2}],
            "response": [{"content": [{"text": "A cited answer."}]}],
        }

    def test_complete_result_is_verified_but_partial_answer_is_not(self):
        payload = self.payload()
        self.assertEqual(verify.verify_retrieval(payload, {"hr", "web"})["reference_count"], 2)
        payload["references"].pop()
        with self.assertRaisesRegex(RuntimeError, "Missing referenced sources"):
            verify.verify_retrieval(payload, {"hr", "web"})

    def test_part2_requires_hr_query_but_not_an_irrelevant_hr_citation(self):
        payload = self.payload()
        payload["activity"].append({"id": 3, "knowledgeSourceName": "health"})
        payload["references"] = [{"activitySource": 2}, {"activitySource": 3}]
        expected = {"health", "web"}
        self.assertEqual(verify.verify_retrieval(payload, expected, also_queried={"hr"})["status"], "passed")
        payload["activity"].pop(0)
        with self.assertRaisesRegex(RuntimeError, "Missing queried sources:.*hr"):
            verify.verify_retrieval(payload, expected, also_queried={"hr"})

    def test_source_error_and_empty_answer_are_failures(self):
        payload = self.payload()
        payload["activity"][1]["error"] = {"message": "Authentication failed"}
        with self.assertRaisesRegex(RuntimeError, "source error"):
            verify.verify_retrieval(payload, {"hr", "web"})
        payload["activity"][1].pop("error")
        payload["response"][0]["content"][0]["text"] = " "
        with self.assertRaisesRegex(RuntimeError, "did not return an answer"):
            verify.verify_retrieval(payload, {"hr", "web"})

    def test_result_assignment_must_actually_call_retrieve(self):
        self.assertTrue(verify.retrieves_result("result = client.retrieve(retrieval_request=request)"))
        self.assertFalse(verify.retrieves_result("result = {'retrieve': 'not evidence'}"))
        self.assertFalse(verify.retrieves_result("print('result = client.retrieve()')"))

    def test_execution_copy_preserves_source_but_skips_optional_ontology_repair(self):
        import copy
        import nbformat

        original = nbformat.v4.new_notebook(cells=[
            nbformat.v4.new_code_cell("result = client.retrieve(retrieval_request=request)"),
            nbformat.v4.new_code_cell("subprocess.run(['python', 'repair.py', '--repair-existing'])"),
        ])
        source = copy.deepcopy(original)
        instrumented = verify.instrument_notebook(copy.deepcopy(original), 3)
        self.assertEqual(original, source)
        self.assertIn("verify_retrieval", instrumented.cells[1].source)
        self.assertIn("skip-execution", instrumented.cells[2].metadata["tags"])

    def test_comparisons_require_all_modes_and_actual_scope_proof(self):
        evidence = {"evidence_count": 1, "citation_count": 1, "source_urls": ["https://learn.microsoft.com/"]}
        self.assertEqual(verify.verify_comparison("scope", {
            "open": evidence, "scoped": {**evidence, "scope_applied": True},
        })["status"], "passed")
        for result in (
            {"open": evidence, "scoped": {**evidence, "scope_applied": False}},
            {"open": evidence, "scoped": {**evidence, "scope_applied": True, "source_urls": []}},
        ):
            with self.assertRaises(RuntimeError):
                verify.verify_comparison("scope", result)
        with self.assertRaises(RuntimeError):
            verify.verify_comparison("auto", {"web": evidence, "lite": evidence})
        with self.assertRaises(RuntimeError):
            verify.verify_comparison("reasoning", [{"effort": "low"}])

    def test_existing_part1_retrievals_cannot_hide_missing_comparison_cells(self):
        import nbformat

        notebook = nbformat.v4.new_notebook(cells=[
            nbformat.v4.new_code_cell("result = file_kb_client.retrieve(retrieval_request=request)"),
            nbformat.v4.new_code_cell("result = client.retrieve(retrieval_request=request)"),
        ])
        with self.assertRaisesRegex(RuntimeError, "Missing required Ignite"):
            verify.instrument_notebook(notebook, 1)


if __name__ == "__main__":
    unittest.main()
