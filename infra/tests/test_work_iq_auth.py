import ast
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from azure.core.exceptions import ClientAuthenticationError
from azure.search.documents.indexes.models import WorkIQKnowledgeSource
from azure.search.documents.knowledgebases.models import (
    KnowledgeBaseRetrievalRequest,
    KnowledgeBaseRetrievalResponse,
    KnowledgeRetrievalSemanticIntent,
)


ROOT = Path(__file__).resolve().parents[2]
NOTEBOOK_PATHS = {
    1: ROOT / "labs" / "01-foundry-iq" / "part1-standard-foundry-iq-kb.ipynb",
    2: ROOT / "labs" / "02-web-iq" / "part2-search-mcp-kb.ipynb",
    3: ROOT / "labs" / "03-fabric-iq" / "part3-fabric-iq-to-kb.ipynb",
    4: ROOT / "labs" / "04-work-iq" / "part4-work-iq-to-kb.ipynb",
    5: ROOT / "labs" / "05-combined-iq" / "part5-except-workiq-kb.ipynb",
    6: ROOT / "labs" / "06-all-iq" / "part6-work-iq-fabric-iq-to-kb.ipynb",
}
spec = importlib.util.spec_from_file_location("work_iq_auth", ROOT / "workshop-support" / "work_iq_auth.py")
auth = importlib.util.module_from_spec(spec)
spec.loader.exec_module(auth)
APP_ID = "11111111-1111-1111-1111-111111111111"
TENANT_ID = "22222222-2222-2222-2222-222222222222"
CLIENT_ID = "33333333-3333-3333-3333-333333333333"
CREDENTIAL_ID = "44444444-4444-4444-4444-444444444444"


class WorkIQAuthTests(unittest.TestCase):
    def setUp(self):
        self.factory = patch.object(auth.msal, "PublicClientApplication")
        self.app = self.factory.start().return_value
        self.addCleanup(self.factory.stop)
        self.app.get_accounts.return_value = []
        self.app.initiate_device_flow.return_value = {
            "verification_uri": "https://microsoft.com/devicelogin",
            "user_code": "ABC123", "device_code": "private-device-code", "expires_at": 123,
        }
        self.app.acquire_token_by_device_flow.return_value = {"access_token": "assertion"}
        self.credential = auth.WorkIQUserCredential(
            tenant_id=TENANT_ID, client_id=CLIENT_ID, application_id=APP_ID,
        )

    def test_required_guid_rejects_missing_and_placeholders(self):
        for value in ("", "your-client-id", "<GUID>"):
            with patch.dict(auth.os.environ, {"WORK_IQ_CLIENT_ID": value}):
                with self.assertRaisesRegex(ValueError, "WORK_IQ_CLIENT_ID"):
                    auth.required_guid("WORK_IQ_CLIENT_ID")
        with patch.dict(auth.os.environ, {"WORK_IQ_CLIENT_ID": CLIENT_ID}):
            self.assertEqual(auth.required_guid("WORK_IQ_CLIENT_ID"), CLIENT_ID)

    def test_device_flow_uses_customer_scope_and_does_not_print_secrets(self):
        with patch("builtins.print") as output:
            self.assertEqual(self.credential.get_assertion(), "assertion")
        self.app.initiate_device_flow.assert_called_once_with(
            scopes=[f"api://{APP_ID}/access_as_user"],
        )
        self.app.acquire_token_by_device_flow.assert_called_once_with(
            self.app.initiate_device_flow.return_value,
        )
        self.assertNotIn("assertion", str(output.call_args_list))
        self.assertNotIn("private-device-code", str(output.call_args_list))
        self.assertNotIn("localhost", str(output.call_args_list))
        self.assertIn("코드 ABC123", str(output.call_args_list))
        self.app.initiate_auth_code_flow.assert_not_called()

    def test_cached_token_is_refreshed_before_another_login(self):
        self.app.get_accounts.return_value = [{"home_account_id": "test"}]
        self.app.acquire_token_silent_with_error.return_value = {"access_token": "renewed"}
        self.assertEqual(self.credential.get_assertion(), "renewed")
        self.app.initiate_device_flow.assert_not_called()

    def test_silent_error_requires_reauthentication(self):
        self.app.get_accounts.return_value = [{"home_account_id": "test"}]
        self.app.acquire_token_silent_with_error.return_value = {"error": "interaction_required"}
        with patch("builtins.print"):
            self.assertEqual(self.credential.get_assertion(), "assertion")

    def test_device_flow_start_errors_stop_before_polling(self):
        self.app.initiate_device_flow.return_value = {
            "error": "invalid_client", "error_description": "App not found",
        }
        with patch("builtins.print"):
            with self.assertRaisesRegex(RuntimeError, "invalid_client"):
                self.credential.get_assertion()
        self.app.acquire_token_by_device_flow.assert_not_called()

    def test_incomplete_device_flow_is_rejected(self):
        self.app.initiate_device_flow.return_value = {"user_code": "ABC123"}
        with self.assertRaisesRegex(RuntimeError, "invalid_device_flow"):
            self.credential.get_assertion()
        self.app.acquire_token_by_device_flow.assert_not_called()

    def test_device_flow_expiry_denial_and_public_client_errors_are_not_success(self):
        for error in ("expired_token", "authorization_declined", "invalid_client"):
            self.app.acquire_token_by_device_flow.return_value = {
                "error": error, "error_description": "Detailed provider error",
            }
            with self.subTest(error=error), patch("builtins.print"):
                with self.assertRaisesRegex(RuntimeError, error):
                    self.credential.get_assertion()

    def test_polling_exception_is_not_swallowed(self):
        self.app.acquire_token_by_device_flow.side_effect = RuntimeError("network failed")
        with patch("builtins.print"):
            with self.assertRaisesRegex(RuntimeError, "network failed"):
                self.credential.get_assertion()

    def test_consent_error_is_not_success(self):
        self.app.acquire_token_by_device_flow.return_value = {
            "error": "access_denied", "error_description": "Admin consent required",
        }
        with patch("builtins.print"):
            with self.assertRaisesRegex(RuntimeError, "access_denied"):
                self.credential.get_assertion()


class NotebookWorkIQTests(unittest.TestCase):
    def source(self, part, cell_id):
        nb = json.loads(NOTEBOOK_PATHS[part].read_text(encoding="utf-8"))
        return "".join(next(c["source"] for c in nb["cells"] if c.get("id") == cell_id))

    def context(self):
        return {
            "AZURE_SEARCH_SERVICE_ENDPOINT": "https://test.search.windows.net",
            "AZURE_SEARCH_API_VERSION": "2026-08-01-preview",
            "search_credential": Mock(), "WORK_IQ_APPLICATION_ID": APP_ID,
            "WORK_IQ_FEDERATED_CREDENTIAL_ID": CREDENTIAL_ID, "WORK_IQ_TENANT_ID": TENANT_ID,
            "HRDOCS_INDEX": "hrdocs", "HEALTHDOCS_INDEX": "healthdocs",
            "FABRIC_WORKSPACE_ID": TENANT_ID, "FABRIC_ONTOLOGY_ID": APP_ID, "WEB_IQ_KEY": "test",
        }

    def test_login_cells_call_shared_cli_login_for_both_parts(self):
        for part, cell_id in ((4, "a4c11f01"), (6, "a6c11f01")):
            with self.subTest(part=part), patch.dict("sys.modules", {"work_iq_auth": auth}), \
                 patch("importlib.reload", return_value=auth) as reload, \
                 patch.object(auth, "login_azure_cli") as login:
                exec(self.source(part, cell_id), {})
                reload.assert_called_once_with(auth)
                login.assert_called_once_with("")

    def test_login_cells_refresh_stale_module_before_using_new_function(self):
        for part, cell_id in ((4, "a4c11f01"), (6, "a6c11f01")):
            stale = SimpleNamespace()
            login = Mock()

            def refresh(module):
                self.assertIs(module, stale)
                module.login_azure_cli = login
                return module

            with self.subTest(part=part), patch.dict("sys.modules", {"work_iq_auth": stale}), \
                 patch("importlib.reload", side_effect=refresh):
                exec(self.source(part, cell_id), {})
            login.assert_called_once_with("")

    def test_login_cells_explain_outdated_file_after_reload(self):
        for part, cell_id in ((4, "a4c11f01"), (6, "a6c11f01")):
            stale = SimpleNamespace()
            with self.subTest(part=part), patch.dict("sys.modules", {"work_iq_auth": stale}), \
                 patch("importlib.reload", return_value=stale):
                with self.assertRaisesRegex(RuntimeError, "git pull --ff-only"):
                    exec(self.source(part, cell_id), {})

    def test_event_login_cells_reuse_cli_for_the_deployed_subscription(self):
        for part, cell_id in ((4, "a4c11f01"), (6, "a6c11f01")):
            with self.subTest(part=part), patch.dict("sys.modules", {"work_iq_auth": auth}), \
                 patch.dict(os.environ, {"AZURE_TOKEN_CREDENTIALS": "AzureCliCredential"}), \
                 patch("importlib.reload", return_value=auth), \
                 patch("dotenv.dotenv_values", return_value={"AZURE_SUBSCRIPTION_ID": "deployed"}), \
                 patch.object(auth.shutil, "which", return_value="az"), \
                 patch.object(auth.subprocess, "run") as run, \
                 patch.object(auth.subprocess, "Popen") as interactive, patch("builtins.print"):
                context = {"repository_root": ROOT}
                exec(self.source(part, cell_id), context)
                self.assertIn("deployed", run.call_args_list[0].args[0])
                self.assertEqual(run.call_args.args[0], ["az", "account", "set", "--subscription", "deployed"])
                run.reset_mock()
                run.side_effect = auth.subprocess.CalledProcessError(1, "az")
                with self.assertRaisesRegex(RuntimeError, "az login --use-device-code"):
                    exec(self.source(part, cell_id), context)
                run.assert_called_once()
                interactive.assert_not_called()

    def test_fabric_device_login_uses_korean_prompt(self):
        credential = Mock()
        context = {"WORK_IQ_TENANT_ID": TENANT_ID, "WORK_IQ_CLIENT_ID": CLIENT_ID,
                   "WORK_IQ_APPLICATION_ID": APP_ID, "AZURE_TENANT_ID": TENANT_ID,
                   "WorkIQUserCredential": Mock(return_value=credential), "os": os}
        with patch.dict("sys.modules", {"work_iq_auth": auth}), \
             patch.dict(os.environ, clear=True), \
             patch("azure.identity.DeviceCodeCredential") as factory, patch("builtins.print"):
            exec(self.source(6, "60e73b50"), context)
        self.assertIs(factory.call_args.kwargs["prompt_callback"], auth.device_code_prompt)
        factory.return_value.get_token.assert_called_once_with("https://search.azure.com/.default")

    def test_part6_event_fabric_uses_cli_but_work_iq_keeps_its_assertion(self):
        work_iq = Mock()
        context = {"WORK_IQ_TENANT_ID": TENANT_ID, "WORK_IQ_CLIENT_ID": CLIENT_ID,
                   "WORK_IQ_APPLICATION_ID": APP_ID, "AZURE_TENANT_ID": TENANT_ID,
                   "WorkIQUserCredential": Mock(return_value=work_iq), "os": os}
        with patch.dict("sys.modules", {"work_iq_auth": auth}), \
             patch.dict(os.environ, {"AZURE_TOKEN_CREDENTIALS": "AzureCliCredential"}), \
             patch("azure.identity.AzureCliCredential") as cli, \
             patch("azure.identity.DeviceCodeCredential") as device, patch("builtins.print"):
            exec(self.source(6, "60e73b50"), context)
        cli.assert_called_once_with(tenant_id=TENANT_ID)
        cli.return_value.get_token.assert_called_once_with("https://search.azure.com/.default")
        work_iq.get_assertion.assert_called_once_with()
        device.assert_not_called()

    def test_self_paced_fabric_parts_keep_korean_device_prompt(self):
        for part, cell_id in ((3, "b26670fa"), (5, "0359e3aa")):
            with self.subTest(part=part), patch.dict("sys.modules", {"work_iq_auth": auth}), \
                 patch.dict(os.environ, clear=True), patch("azure.identity.AzureCliCredential") as cli, \
                 patch("azure.identity.DeviceCodeCredential") as factory, patch("builtins.print"):
                exec(self.source(part, cell_id), {"os": os, "AZURE_TENANT_ID": TENANT_ID})
            cli.assert_not_called()
            self.assertIs(factory.call_args.kwargs["prompt_callback"], auth.device_code_prompt)
            factory.return_value.get_token.assert_called_once_with("https://search.azure.com/.default")

    def test_event_fabric_parts_reuse_cli_login_without_device_prompt(self):
        for part, cell_id in ((3, "b26670fa"), (5, "0359e3aa")):
            context = {"os": os, "AZURE_TENANT_ID": TENANT_ID}
            with self.subTest(part=part), patch.dict(os.environ, {"AZURE_TOKEN_CREDENTIALS": "AzureCliCredential"}), \
                 patch("azure.identity.AzureCliCredential") as cli, \
                 patch("azure.identity.DeviceCodeCredential") as device, patch("builtins.print") as output:
                cli.return_value.get_token.return_value = SimpleNamespace(token="test-delegated-token")
                source = self.source(part, cell_id)
                exec(source, context)
                exec(source, context)
                self.assertEqual(context["user_token"], "test-delegated-token")
                self.assertEqual(cli.call_count, 2)
                cli.assert_called_with(tenant_id=TENANT_ID)
                cli.return_value.get_token.assert_called_with("https://search.azure.com/.default")

                output.reset_mock()
                cli.return_value.get_token.side_effect = ClientAuthenticationError("Login required")
                with self.assertRaisesRegex(RuntimeError, "az login --use-device-code"):
                    exec(source, context)
                output.assert_not_called()
                device.assert_not_called()

    def test_work_iq_login_cells_use_shared_device_flow_credential(self):
        for part, cell_id in ((4, "01889729"), (6, "60e73b50")):
            context = {
                "WORK_IQ_TENANT_ID": TENANT_ID, "WORK_IQ_CLIENT_ID": CLIENT_ID,
                "WORK_IQ_APPLICATION_ID": APP_ID, "AZURE_TENANT_ID": TENANT_ID,
                "WorkIQUserCredential": Mock(return_value=Mock()), "os": os,
            }
            with self.subTest(part=part), patch.dict("sys.modules", {"work_iq_auth": auth}), \
                 patch("azure.identity.DeviceCodeCredential"), patch("builtins.print"):
                exec(self.source(part, cell_id), context)
            context["WorkIQUserCredential"].assert_called_once_with(
                tenant_id=TENANT_ID, client_id=CLIENT_ID, application_id=APP_ID,
            )
            context["WorkIQUserCredential"].return_value.get_assertion.assert_called_once_with()

    def test_demo_email_login_preserves_graph_client_and_uses_korean_prompt(self):
        tree = ast.parse(self.source(4, "46755bcf"))
        assignment = next(
            node for node in tree.body if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "graph_credential"
                    for target in node.targets)
        )
        factory = Mock()
        exec(compile(ast.Module(body=[assignment], type_ignores=[]), "<email-login>", "exec"), {
            "DeviceCodeCredential": factory, "AZURE_TENANT_ID": TENANT_ID,
            "device_code_prompt": auth.device_code_prompt,
        })
        factory.assert_called_once_with(
            tenant_id=TENANT_ID, prompt_callback=auth.device_code_prompt,
            client_id="14d82eec-204b-4c2f-b7e8-296a70dab67e",
        )

    def test_source_configuration_roundtrip_for_both_parts(self):
        for part, cell_id in ((4, "9504b339"), (6, "f27502fc")):
            with self.subTest(part=part), \
                 patch("azure.search.documents.indexes.SearchIndexClient") as factory, \
                 patch("builtins.print"):
                client = factory.return_value
                client.get_knowledge_source.side_effect = lambda name: next(
                    call.kwargs["knowledge_source"] for call in client.create_or_update_knowledge_source.call_args_list
                    if call.kwargs["knowledge_source"].name == name
                )
                context = self.context()
                exec(self.source(part, cell_id), context)
                wire = context["work_knowledge_source"].as_dict()
                self.assertEqual(wire["workIQParameters"]["entraAppAuthentication"], {
                    "applicationId": APP_ID, "federatedCredentialId": CREDENTIAL_ID, "tenantId": TENANT_ID,
                })
                self.assertEqual(WorkIQKnowledgeSource(wire).as_dict(), wire)
                self.assertEqual(factory.call_args.kwargs["api_version"], "2026-08-01-preview")

    def test_retrieval_uses_dedicated_headers_and_single_part6_request(self):
        for part, source_id, retrieval_id in (
            (4, "9504b339", "ac01b5b5"), (6, "f27502fc", "115e8899"),
        ):
            with self.subTest(part=part), \
                 patch("azure.search.documents.indexes.SearchIndexClient") as index_factory, \
                 patch("azure.search.documents.knowledgebases.KnowledgeBaseRetrievalClient") as factory, \
                 patch("IPython.display.display"), patch("builtins.print"):
                index = index_factory.return_value
                index.get_knowledge_source.side_effect = lambda name: next(
                    c.kwargs["knowledge_source"] for c in index.create_or_update_knowledge_source.call_args_list
                    if c.kwargs["knowledge_source"].name == name
                )
                context = self.context()
                exec(self.source(part, source_id), context)
                context.update(
                    KNOWLEDGE_BASE_NAME="test-kb", work_iq_credential=Mock(),
                    fabric_user_credential=Mock(),
                )
                context["work_iq_credential"].get_assertion.return_value = "work-token"
                context["fabric_user_credential"].get_token.return_value.token = "fabric-token"
                def result(kind, names):
                    return SimpleNamespace(
                        activity=[SimpleNamespace(
                            type=kind, error=None,
                            as_dict=lambda i=i, name=name: {
                                "type": kind, "id": i, "knowledgeSourceName": name,
                            },
                        ) for i, name in enumerate(names)],
                        references=[SimpleNamespace(type=kind, activity_source=i) for i in range(len(names))],
                        response=[SimpleNamespace(content=[SimpleNamespace(type="text", text="answer")])],
                    )
                response = (
                    self.part6_response() if part == 6
                    else result("workIQ", [context["WORK_KNOWLEDGE_SOURCE_NAME"]])
                )
                factory.return_value.retrieve.return_value = response
                exec(self.source(part, retrieval_id), context)
                self.assertEqual(factory.call_args.kwargs["api_version"], "2026-08-01-preview")
                calls = factory.return_value.retrieve.call_args_list
                self.assertEqual(len(calls), 1)
                work_call = calls[0]
                self.assertEqual(work_call.kwargs["query_work_iq_source_authorization"], "work-token")
                work_wire = work_call.kwargs["retrieval_request"].as_dict()
                for call in calls:
                    for param in call.kwargs["retrieval_request"].as_dict()["knowledgeSourceParams"]:
                        self.assertIn(param["kind"], {"searchIndex", "workIQ", "fabricOntology", "mcpServer"})
                if part == 6:
                    self.assertEqual(work_call.kwargs["query_source_authorization"], "fabric-token")
                    self.assertNotIn("intents", work_wire)
                    self.assertEqual(work_wire["messages"], [{
                        "role": "user", "content": [{"type": "text", "text": context["question"]}],
                    }])
                    params = work_wire["knowledgeSourceParams"]
                    self.assertEqual({p["knowledgeSourceName"] for p in params}, set(context["KNOWLEDGE_SOURCE_NAMES"]))
                    for param in params:
                        self.assertFalse(param.get("neverQuerySource", False))
                        self.assertFalse(param.get("alwaysQuerySource", False))
                        self.assertTrue(param["includeReferences"])
                    self.assertIs(context["result"], response)
                    self.assertEqual(context["answer_text"], "server-synthesized answer")
                    self.assertEqual(len(context["result"].references), 5)
                else:
                    self.assertNotIn("query_source_authorization", work_call.kwargs)
                    self.assertIn("intents", work_wire)
                    self.assertNotIn("messages", work_wire)

    @staticmethod
    def part6_response():
        sources = [
            ("fabricOntology", "fabric-ontology-knowledge-source"),
            ("workIQ", "workiq-knowledge-source"),
            ("searchIndex", "hrdocs-knowledge-source"),
            ("searchIndex", "healthdocs-knowledge-source"),
            ("mcpServer", "web-knowledge-source"),
        ]
        # Real SDK models catch invalid field lookups that permissive mocks hide.
        return KnowledgeBaseRetrievalResponse({
            "activity": [{"id": 0, "type": "modelQueryPlanning"}] + [
                {"type": kind, "id": i * 3, "knowledgeSourceName": name, "count": 1}
                for i, (kind, name) in enumerate(sources, 1)
            ],
            "references": [
                {"type": kind, "id": str(i), "activitySource": i * 3}
                for i, (kind, _) in enumerate(sources, 1)
            ],
            "response": [{"role": "assistant", "content": [
                {"type": "text", "text": "server-synthesized answer"},
            ]}],
        })

    def test_part6_rejects_source_errors_missing_references_and_wrong_source(self):
        cases = (
            "work-only", "missing-work-reference", "missing-web-reference", "wrong-web-source",
            "web-error", "missing-health", "dangling-reference", "empty-answer",
        )
        for case in cases:
            with self.subTest(case=case), \
                 patch("azure.search.documents.knowledgebases.KnowledgeBaseRetrievalClient") as factory, \
                 patch("IPython.display.display") as display, patch("builtins.print") as output:
                response = self.part6_response().as_dict()
                if case == "work-only":
                    response["activity"] = [a for a in response["activity"] if a["type"] == "workIQ"]
                    response["references"] = [r for r in response["references"] if r["type"] == "workIQ"]
                elif case in {"missing-work-reference", "missing-web-reference"}:
                    kind = "workIQ" if case == "missing-work-reference" else "mcpServer"
                    response["references"] = [r for r in response["references"] if r["type"] != kind]
                elif case == "wrong-web-source":
                    response["activity"][-1]["knowledgeSourceName"] = "unexpected-source"
                elif case == "web-error":
                    response["activity"][-1]["error"] = {"code": "Unauthorized", "message": "web error"}
                elif case == "missing-health":
                    response["activity"] = [
                        a for a in response["activity"] if a.get("knowledgeSourceName") != "healthdocs-knowledge-source"
                    ]
                elif case == "dangling-reference":
                    response["references"][1]["activitySource"] = 99
                elif case == "empty-answer":
                    response["response"] = []
                factory.return_value.retrieve.return_value = KnowledgeBaseRetrievalResponse(response)
                context = self.context()
                context.update(json=json, KNOWLEDGE_BASE_NAME="test-kb",
                               work_iq_credential=Mock(), fabric_user_credential=Mock())
                for key, name in (
                    ("HR", "hrdocs"), ("HEALTH", "healthdocs"), ("WORK", "workiq"),
                    ("FABRIC", "fabric-ontology"), ("WEB", "web"),
                ):
                    context[f"{key}_KNOWLEDGE_SOURCE_NAME"] = f"{name}-knowledge-source"
                with self.assertRaisesRegex(RuntimeError, "조회 검증 실패"):
                    exec(self.source(6, "115e8899"), context)
                factory.return_value.retrieve.assert_called_once()
                display.assert_not_called()
                self.assertTrue(output.called)

    def test_work_iq_reference_uses_activity_id_not_source_name(self):
        response = self.part6_response()
        reference = next(ref for ref in response.references if ref.type == "workIQ")
        self.assertFalse(hasattr(reference, "knowledge_source_name"))
        self.assertEqual(reference.as_dict()["activitySource"], reference.activity_source)
        activity_sources = {a.id: a.as_dict().get("knowledgeSourceName") for a in response.activity}
        self.assertEqual(activity_sources[reference.activity_source], "workiq-knowledge-source")
        old_lookup = {getattr(ref, "knowledge_source_name", None) for ref in response.references}
        self.assertEqual(old_lookup, {None})

    def test_part5_uses_single_request_and_server_synthesis(self):
        with patch("azure.search.documents.indexes.SearchIndexClient") as index_factory, \
             patch("azure.search.documents.knowledgebases.KnowledgeBaseRetrievalClient") as factory, \
             patch("IPython.display.display") as display, patch("builtins.print"):
            context = self.context()
            exec(self.source(5, "a03e1755"), context)
            self.assertEqual(index_factory.call_args.kwargs["api_version"], context["AZURE_SEARCH_API_VERSION"])
            wire = self.part6_response().as_dict()
            wire["activity"] = [a for a in wire["activity"] if a["type"] != "workIQ"]
            wire["references"] = [r for r in wire["references"] if r["type"] != "workIQ"]
            response = KnowledgeBaseRetrievalResponse(wire)
            factory.return_value.retrieve.return_value = response
            context.update(KNOWLEDGE_BASE_NAME="test-kb", user_token="fabric-token", json=json)
            exec(self.source(5, "c638792b"), context)
            factory.return_value.retrieve.assert_called_once()
            call = factory.return_value.retrieve.call_args
            self.assertEqual(call.kwargs["query_source_authorization"], "fabric-token")
            self.assertNotIn("query_work_iq_source_authorization", call.kwargs)
            request = call.kwargs["retrieval_request"].as_dict()
            self.assertNotIn("intents", request)
            self.assertEqual(request["messages"][0]["content"][0]["text"], context["question"])
            params = request["knowledgeSourceParams"]
            self.assertEqual({p["knowledgeSourceName"] for p in params}, set(context["KNOWLEDGE_SOURCE_NAMES"]))
            for param in params:
                self.assertTrue(param["includeReferences"])
                self.assertFalse(param.get("alwaysQuerySource", False))
                self.assertFalse(param.get("neverQuerySource", False))
            self.assertIs(context["result"], response)
            self.assertEqual(context["answer_text"], "server-synthesized answer")
            display.assert_called_once()
            self.assertEqual(factory.call_args.kwargs["api_version"], context["AZURE_SEARCH_API_VERSION"])

    def test_part5_rejects_incomplete_or_failed_retrieval(self):
        for case in ("missing-fabric", "missing-web-reference", "source-error", "empty-answer"):
            with self.subTest(case=case), \
                 patch("azure.search.documents.knowledgebases.KnowledgeBaseRetrievalClient") as factory, \
                 patch("IPython.display.display") as display, patch("builtins.print") as output:
                wire = self.part6_response().as_dict()
                wire["activity"] = [a for a in wire["activity"] if a["type"] != "workIQ"]
                wire["references"] = [r for r in wire["references"] if r["type"] != "workIQ"]
                if case == "missing-fabric":
                    wire["activity"] = [a for a in wire["activity"] if a["type"] != "fabricOntology"]
                elif case == "missing-web-reference":
                    wire["references"] = [r for r in wire["references"] if r["type"] != "mcpServer"]
                elif case == "source-error":
                    wire["activity"][-1]["error"] = {"code": "Unauthorized", "message": "web error"}
                else:
                    wire["response"] = []
                factory.return_value.retrieve.return_value = KnowledgeBaseRetrievalResponse(wire)
                context = self.context()
                context.update(KNOWLEDGE_BASE_NAME="test-kb", user_token="fabric-token", json=json)
                for key, name in (("HR", "hrdocs"), ("HEALTH", "healthdocs"), ("FABRIC", "fabric-ontology"), ("WEB", "web")):
                    context[f"{key}_KNOWLEDGE_SOURCE_NAME"] = f"{name}-knowledge-source"
                with self.assertRaisesRegex(RuntimeError, "통합 조회 검증 실패"):
                    exec(self.source(5, "c638792b"), context)
                factory.return_value.retrieve.assert_called_once()
                display.assert_not_called()
                self.assertTrue(output.called)

    def test_part6_planner_instructions_cover_each_source(self):
        instructions = next(
            keyword.value for node in ast.walk(ast.parse(self.source(6, "9a3991dd")))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "KnowledgeBase"
            for keyword in node.keywords if keyword.arg == "retrieval_instructions"
        )
        text = ast.literal_eval(instructions)
        for name in ("fabric-ontology", "workiq", "hrdocs", "healthdocs", "web"):
            self.assertIn(f"{name}-knowledge-source", text)
        self.assertIn("Do not send the entire composite question", text)

    def test_notebooks_parse_and_have_no_saved_outputs(self):
        self.assertEqual(
            set((ROOT / "labs").glob("*/*.ipynb")),
            set(NOTEBOOK_PATHS.values()),
        )
        for path in NOTEBOOK_PATHS.values():
            nb = json.loads(path.read_text(encoding="utf-8"))
            cell_ids = [c["id"] for c in nb["cells"] if "id" in c]
            self.assertEqual(len(set(cell_ids)), len(cell_ids))
            self.assertIn('print("환경 변수를 불러왔습니다.")',
                          "".join("".join(c["source"]) for c in nb["cells"]))
            for cell in nb["cells"]:
                if cell["cell_type"] == "code":
                    ast.parse("".join(cell["source"]))
                    self.assertEqual(cell["outputs"], [])
                    self.assertIsNone(cell["execution_count"])

    def test_notebook_paths_resolve_from_root_shared_and_each_lab_folder(self):
        for part, path in NOTEBOOK_PATHS.items():
            source = self.source(part, f"lab{part:02d}-paths")
            for directory in (ROOT, ROOT / "workshop-support", ROOT / "labs", path.parent):
                with self.subTest(part=part, cwd=directory), \
                     patch("pathlib.Path.cwd", return_value=directory), \
                     patch.object(sys, "path", []):
                    context = {}
                    exec(source, context)
                    self.assertEqual(context["repository_root"], ROOT)
                    self.assertEqual(sys.path, [str(ROOT / "workshop-support")])
                    exec(source, context)
                    self.assertEqual(sys.path, [str(ROOT / "workshop-support")])
                    self.assertEqual(context["repository_root"] / "data", ROOT / "data")
                    import work_iq_auth
                    self.assertEqual(Path(work_iq_auth.__file__), ROOT / "workshop-support" / "work_iq_auth.py")

    def test_notebook_paths_reject_working_directory_outside_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            for part in NOTEBOOK_PATHS:
                with self.subTest(part=part), \
                     patch("pathlib.Path.cwd", return_value=Path(directory)), \
                     patch.object(sys, "path", []) as paths:
                    with self.assertRaisesRegex(FileNotFoundError, "저장소 안에서"):
                        exec(self.source(part, f"lab{part:02d}-paths"), {})
                    self.assertEqual(paths, [])

    def test_notebooks_load_environment_from_repository_root(self):
        environment = {
            "AZURE_SEARCH_SERVICE_ENDPOINT": "https://test.search.windows.net",
            "AZURE_OPENAI_ENDPOINT": "https://example.invalid",
            "AZURE_OPENAI_CHATGPT_DEPLOYMENT": "test-chat",
            "AZURE_OPENAI_CHATGPT_MODEL_NAME": "test-model",
            "AZURE_TENANT_ID": TENANT_ID,
            "WORK_IQ_TENANT_ID": TENANT_ID,
            "WORK_IQ_APPLICATION_ID": APP_ID,
            "WORK_IQ_CLIENT_ID": CLIENT_ID,
            "WORK_IQ_FEDERATED_CREDENTIAL_ID": CREDENTIAL_ID,
            "FABRIC_WORKSPACE_ID": TENANT_ID,
            "FABRIC_ONTOLOGY_ID": APP_ID,
            "WEB_IQ_KEY": "test",
        }
        for part, path in NOTEBOOK_PATHS.items():
            notebook = json.loads(path.read_text(encoding="utf-8"))
            source = next(
                "".join(cell["source"]) for cell in notebook["cells"]
                if cell["cell_type"] == "code" and "load_dotenv(" in "".join(cell["source"])
            )
            with self.subTest(part=part), \
                 patch.dict("os.environ", environment, clear=True), \
                 patch.dict("sys.modules", {"work_iq_auth": auth}), \
                 patch("dotenv.load_dotenv") as load, \
                 patch("azure.identity.DefaultAzureCredential"), \
                 patch("builtins.print"):
                exec(source, {"repository_root": ROOT})
                load.assert_called_once_with(ROOT / ".env", override=True)

    def test_part1_upload_uses_repository_data_without_network(self):
        notebook = json.loads(NOTEBOOK_PATHS[1].read_text(encoding="utf-8"))
        source = next(
            "".join(cell["source"]) for cell in notebook["cells"]
            if cell["cell_type"] == "code" and "data_dir =" in "".join(cell["source"])
        )
        client = Mock()
        client.send_request.return_value.status_code = 201
        client.send_request.return_value.json.return_value = {
            "fileId": "test-file", "fileName": "test.pdf", "fileSizeBytes": 1,
        }
        context = {"repository_root": ROOT, "index_client": client,
                   "FILE_KNOWLEDGE_SOURCE_NAME": "test-file-source", "json": json,
                   "AZURE_SEARCH_SERVICE_ENDPOINT": "https://example.search.windows.net",
                   "AZURE_SEARCH_API_VERSION": "2026-10-01"}
        with patch("builtins.print"):
            exec(source, context)
        self.assertEqual(
            context["files_to_upload"],
            [ROOT / "data" / "ai-search-data" / "filesource" / "MSFT_cloud_architecture_zava.pdf"],
        )
        client.send_request.assert_called_once()
        request = client.send_request.call_args.args[0]
        self.assertIn("api-version=2026-10-01", request.url)
        self.assertGreater(len(request.files["content"][1]), 0)
        self.assertEqual(json.loads(request.files["metadata"][1])["fileName"],
                         context["files_to_upload"][0].name)

    def test_part3_repair_uses_repository_root_from_lab_directory(self):
        with patch("subprocess.run") as run, patch("builtins.print"):
            exec(self.source(3, "939154c0"), {"repository_root": ROOT})
        run.assert_called_once_with(
            [sys.executable, ROOT / "infra" / "recreate-fabric-ontology.py", "--repair-existing"],
            cwd=ROOT, check=True, text=True,
        )

    def test_mail_send_failure_stops_before_success_message(self):
        for accepted in (0, 1):
            with self.subTest(accepted=accepted), \
                 patch("azure.identity.DeviceCodeCredential"), \
                 patch.dict("sys.modules", {"work_iq_auth": auth}), \
                 patch("requests.get") as get, patch("requests.post") as post, \
                 patch("builtins.print") as output:
                get.return_value.ok = True
                get.return_value.json.return_value = {"mail": "participant@example.invalid"}
                post.side_effect = [
                    *[Mock(status_code=202) for _ in range(accepted)],
                    Mock(status_code=403, text="Mail.Send consent required"),
                ]
                with self.assertRaisesRegex(RuntimeError, "데모 이메일 발송 실패"):
                    exec(self.source(4, "46755bcf"), {"AZURE_TENANT_ID": TENANT_ID})
                self.assertEqual(post.call_count, accepted + 1)
                self.assertNotIn("데모 이메일 발송 완료", str(output.call_args_list))

    def test_part4_setup_invokes_repository_script_from_repository_root(self):
        with patch("subprocess.run") as run, patch("builtins.print"):
            exec(self.source(4, "7f603ab1"), {"repository_root": ROOT})
        run.assert_called_once_with(
            [sys.executable, str(ROOT / "infra" / "configure-work-iq.py")],
            cwd=ROOT, capture_output=True, text=True,
        )
        run.return_value.check_returncode.assert_called_once_with()

    def test_latest_intent_shape(self):
        wire = KnowledgeBaseRetrievalRequest(
            intents=[KnowledgeRetrievalSemanticIntent(search="demo")],
        ).as_dict()
        self.assertEqual(wire["intents"], [{"search": "demo", "type": "semantic"}])


class AzureCLILoginTests(unittest.TestCase):
    def setUp(self):
        self.process = Mock()
        self.process.stdout = iter([
            "To sign in, use a web browser to open the page https://microsoft.com/devicelogin "
            "and enter the code ABC123 to authenticate.\n",
        ])
        self.process.wait.return_value = 0
        self.popen = patch.object(auth.subprocess, "Popen")
        self.launch = self.popen.start()
        self.launch.return_value.__enter__.return_value = self.process
        self.addCleanup(self.popen.stop)

    def test_streamed_device_prompt_and_subscription_selection(self):
        with patch.object(auth.shutil, "which", return_value="az"), \
             patch.object(auth.subprocess, "run", return_value=Mock(stdout="workshop\n")) as run, \
             patch("builtins.print") as output:
            auth.login_azure_cli(" subscription-id ")
        self.assertEqual(self.launch.call_args.args[0],
                         ["az", "login", "--use-device-code", "--output", "none"])
        self.assertEqual(self.launch.call_args.kwargs["env"]["AZURE_CORE_LOGIN_EXPERIENCE_V2"], "off")
        self.assertEqual(self.launch.call_args.kwargs["stdin"], auth.subprocess.DEVNULL)
        self.assertEqual(run.call_args_list[0].args[0],
                         ["az", "account", "set", "--subscription", "subscription-id"])
        self.assertIn("코드 ABC123", str(output.call_args_list))
        self.assertNotIn("To sign in", str(output.call_args_list))

    def test_default_subscription_is_not_changed(self):
        with patch.object(auth.shutil, "which", return_value="az"), \
             patch.object(auth.subprocess, "run", return_value=Mock(stdout="workshop\n")) as run, \
             patch("builtins.print"):
            auth.login_azure_cli()
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][1:3], ["account", "show"])

    def test_failed_login_stops_before_subscription_access(self):
        self.process.wait.return_value = 1
        with patch.object(auth.shutil, "which", return_value="az"), \
             patch.object(auth.subprocess, "run") as run, patch("builtins.print"):
            with self.assertRaisesRegex(RuntimeError, "로그인이 실패"):
                auth.login_azure_cli()
        run.assert_not_called()

    def test_missing_cli_has_korean_guidance(self):
        with patch.object(auth.shutil, "which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "Azure CLI가 없습니다"):
                auth.login_azure_cli()
        self.launch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
