import json
from pathlib import Path
import unittest
from unittest.mock import patch

from azure.core.credentials import AzureKeyCredential
from azure.core.pipeline.transport import HttpResponse, HttpTransport
from azure.search.documents.indexes import SearchIndexClient
from azure.search.documents.knowledgebases import KnowledgeBaseRetrievalClient
from azure.search.documents.indexes.models import AzureOpenAIVectorizerParameters


ROOT = Path(__file__).resolve().parents[2]
NOTEBOOK = ROOT / "labs" / "01-foundry-iq" / "part1-standard-foundry-iq-kb.ipynb"


class JsonResponse(HttpResponse):
    def __init__(self, request, payload):
        super().__init__(request, None)
        self.status_code = 200
        self.headers = {"Content-Type": "application/json"}
        self.content_type = "application/json"
        self._body = json.dumps(payload).encode()

    def body(self):
        return self._body

    def json(self):
        return json.loads(self._body)


class RecordingTransport(HttpTransport):
    def __init__(self):
        self.requests = []

    def open(self):
        pass

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def send(self, request, **kwargs):
        self.requests.append(request)
        if "/files?" in request.url:
            response = JsonResponse(request, {"fileId": "test-file", "fileName": "test.pdf", "fileSizeBytes": 10})
            response.status_code = 201
            return response
        if "/retrieve" in request.url:
            return JsonResponse(request, {
                "response": [{"role": "assistant", "content": [{"type": "text", "text": "Test answer"}]}],
                "activity": [], "references": [],
            })
        body = json.loads(request.body)
        return JsonResponse(request, body)


class Part1StableApiTests(unittest.TestCase):
    def test_actual_notebook_clients_use_stable_api_on_the_wire(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cells = {cell.get("id"): "".join(cell["source"]) for cell in notebook["cells"]
                 if cell["cell_type"] == "code"}
        setup = next("".join(cell["source"]) for cell in notebook["cells"]
                     if cell["cell_type"] == "code" and 'AZURE_SEARCH_API_VERSION =' in "".join(cell["source"]))
        version_line = next(line for line in setup.splitlines() if line.startswith("AZURE_SEARCH_API_VERSION ="))
        transport = RecordingTransport()
        namespace = {
            "AZURE_SEARCH_SERVICE_ENDPOINT": "https://example.search.windows.net",
            "AZURE_OPENAI_ENDPOINT": "https://example.openai.azure.com",
            "AZURE_OPENAI_EMBEDDING_DEPLOYMENT": "text-embedding-3-large",
            "AZURE_OPENAI_EMBEDDING_MODEL": "text-embedding-3-large",
            "AZURE_OPENAI_CHATGPT_DEPLOYMENT": "gpt-5.4",
            "AZURE_OPENAI_CHATGPT_MODEL_NAME": "gpt-5.4",
            "search_credential": AzureKeyCredential("fictional-test-key"),
            "repository_root": ROOT,
            "json": json,
            "AzureOpenAIVectorizerParameters": AzureOpenAIVectorizerParameters,
        }
        exec(version_line, namespace)

        def indexes(*args, **kwargs):
            return SearchIndexClient(*args, transport=transport, **kwargs)

        def retrieval(*args, **kwargs):
            return KnowledgeBaseRetrievalClient(*args, transport=transport, **kwargs)

        with patch("azure.search.documents.indexes.SearchIndexClient", side_effect=indexes), \
             patch("azure.search.documents.knowledgebases.KnowledgeBaseRetrievalClient", side_effect=retrieval), \
             patch("IPython.display.display"), patch("builtins.print"):
            for identity in ("5d4fc541", "4336f88b", "a0fdb584", "970a9e34"):
                exec(compile(cells[identity], f"Part1:{identity}", "exec"), namespace)
        self.assertEqual(len(transport.requests), 4)
        for request in transport.requests:
            self.assertIn("api-version=2026-10-01", request.url)
            self.assertNotIn("preview", request.url)
        multipart = transport.requests[1].files
        self.assertEqual(set(multipart), {"metadata", "content"})
        self.assertEqual(json.loads(multipart["metadata"][1])["fileName"], multipart["content"][0])
        self.assertEqual(multipart["metadata"][2], "application/json")
        self.assertEqual(multipart["content"][2], "application/pdf")
        self.assertNotIn("_overload=uploadFile", transport.requests[1].url)
        knowledge_base = json.loads(transport.requests[2].body)
        self.assertEqual(knowledge_base["retrievalReasoningEffort"], {"kind": "low"})
        self.assertEqual(knowledge_base["outputMode"], "answerSynthesis")
        query = json.loads(transport.requests[3].body)
        self.assertTrue(query["messages"])
        self.assertEqual(query["knowledgeSourceParams"][0]["kind"], "file")


if __name__ == "__main__":
    unittest.main()
