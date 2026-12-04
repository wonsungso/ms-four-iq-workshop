import importlib.util
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from azure.search.documents.knowledgebases.models import (
    KnowledgeBaseMessage,
    KnowledgeBaseMessageTextContent,
    KnowledgeBaseRetrievalRequest,
)


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "retrieval_comparison", ROOT / "workshop-support" / "retrieval_comparison.py",
)
comparison = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(comparison)


def payload():
    return {
        "activity": [
            {"id": 0, "type": "modelQueryPlanning", "inputTokens": 10, "outputTokens": 5},
            {"id": 1, "type": "searchIndex", "knowledgeSourceName": "hr",
             "searchIndexArguments": {"search": "leave policy"}, "count": 20},
            {"id": 2, "type": "searchIndex", "knowledgeSourceName": "health",
             "searchIndexArguments": {"search": "mental health"}, "count": 30},
            {"id": 3, "type": "modelAnswerSynthesis", "inputTokens": 50, "outputTokens": 10},
            {"id": 4, "type": "agenticReasoning", "reasoningTokens": 42},
        ],
        "references": [{"activitySource": 1}, {"activitySource": 2}],
        "response": [{"content": [{"type": "text", "text": "Answer [ref:0] [ref:1]"}]}],
    }


class ReasoningComparisonTests(unittest.TestCase):
    def test_same_question_and_sources_are_preserved_without_mutating_base_request(self):
        request = KnowledgeBaseRetrievalRequest(
            messages=[KnowledgeBaseMessage(role="user", content=[KnowledgeBaseMessageTextContent(text="Question")])],
            max_runtime_in_seconds=120,
        )
        original = request.as_dict()
        client = Mock()
        client.retrieve.return_value.as_dict.return_value = payload()
        with patch.object(comparison, "perf_counter", side_effect=[1.0, 1.1, 2.0, 2.3]):
            rows = comparison.compare_reasoning(client, request)
        self.assertEqual(request.as_dict(), original)
        calls = [call.kwargs["retrieval_request"].as_dict() for call in client.retrieve.call_args_list]
        self.assertEqual([call.pop("retrievalReasoningEffort") for call in calls],
                         [{"kind": "low"}, {"kind": "medium"}])
        self.assertEqual(calls[0], calls[1])
        self.assertEqual([row["elapsed_ms"] for row in rows], [100.0, 300.0])
        self.assertEqual(rows[0]["search_activity_count"], 2)
        self.assertEqual(rows[0]["model_usage"][0]["input_tokens"], 10)
        self.assertEqual(rows[0]["agentic_reasoning_tokens"], [42])

    def test_missing_usage_is_not_fabricated_and_document_count_is_not_query_count(self):
        result = payload()
        del result["activity"][0]["inputTokens"]
        row = comparison.summarize_retrieval(result, 10)
        self.assertIsNone(row["model_usage"][0]["input_tokens"])
        self.assertEqual(row["search_activity_count"], 2)

    def test_partial_failures_and_missing_evidence_are_rejected(self):
        for field in ("activity", "references", "response"):
            result = payload()
            result[field] = []
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                comparison.summarize_retrieval(result, 10)
        result = payload()
        result["activity"][1]["error"] = {"message": "Forbidden"}
        with self.assertRaisesRegex(RuntimeError, "오류"):
            comparison.summarize_retrieval(result, 10)


if __name__ == "__main__":
    unittest.main()
