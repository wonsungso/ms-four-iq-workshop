import copy
import importlib.util
from pathlib import Path
import traceback
import unittest
from unittest.mock import Mock, patch

import requests


ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "web_iq_comparison", ROOT / "workshop-support" / "web_iq_comparison.py",
)
comparison = importlib.util.module_from_spec(spec)
spec.loader.exec_module(comparison)
KEY = "unit-test-credential"
QUERY = "Zava product setup"
URL = "https://docs.example.com/products/setup"


def web_response():
    return {
        "webResults": [{"url": URL, "content": "설치 근거", "title": "설치"}],
        "querySignals": {"freshness": False},
    }


def auto_response():
    return {
        "results": [
            {"evidence": {"type": "text", "content": "웹 근거"},
             "citations": [{"url": URL, "contentSource": "web"}]},
            {"evidence": {"type": "text/news", "content": "뉴스 근거"},
             "citations": [{"url": "https://news.example.org/latest", "contentSource": "news"}]},
        ],
        "querySignals": {"freshness": True},
    }


class WebIQComparisonTests(unittest.TestCase):
    def setUp(self):
        self.post_patch = patch.object(comparison.requests, "post")
        self.post = self.post_patch.start()
        self.addCleanup(self.post_patch.stop)
        self.reply(web_response())

    def reply(self, body):
        self.post.return_value = Mock(status_code=200)
        self.post.return_value.json.return_value = body
        return body

    def failed_response(self, status, code, headers=None, retry_after=None):
        response = Mock(status_code=status, headers=headers or {})
        response.json.return_value = {"errorCode": code, "retryAfter": retry_after}
        response.raise_for_status.side_effect = requests.HTTPError(KEY, response=response)
        return response

    def scoped(self, sites=None):
        return comparison.web_search(
            KEY, QUERY, scope_name="ProductDocs",
            approved_sites=sites or ["docs.example.com/products"],
        )

    def test_web_payload_and_elapsed_are_explicit(self):
        with patch.object(comparison, "perf_counter", side_effect=[10.0, 10.25]):
            result = comparison.web_search(KEY, QUERY, language="ko", region="KR")
        self.post.assert_called_once_with(
            comparison.WEB_URL,
            headers={"x-apikey": KEY, "content-type": "application/json"},
            json={"query": QUERY, "language": "ko", "region": "KR",
                  "contentFormat": "passage", "maxLength": 3000, "maxResults": 5,
                  "safeSearch": "strict"},
            timeout=90, allow_redirects=False,
        )
        self.assertEqual(result["latency_seconds"], 0.25)
        self.assertEqual(result["source_urls"], [URL])
        self.assertEqual(result["query_signals"], {"freshness": False})
        self.assertEqual(result["evidence_count"], 1)
        self.assertEqual(result["citation_count"], 1)
        self.assertIsNone(result["scope_applied"])

    def test_scope_comparison_changes_only_scope_fields(self):
        self.reply(dict(web_response(), scopeApplied=True))
        result = comparison.compare_scopes(KEY, QUERY, "ProductDocs", ["docs.example.com/products"])
        baseline, scoped = [call.kwargs["json"].copy() for call in self.post.call_args_list]
        self.assertEqual(scoped.pop("scopeName"), "ProductDocs")
        self.assertIs(scoped.pop("failOnMissingScope"), True)
        self.assertEqual(baseline, scoped)
        self.assertIsNone(result["open"]["scope_applied"])
        self.assertIs(result["scoped"]["scope_applied"], True)

    def test_scope_requires_exact_boolean_proof_not_approved_links(self):
        for proof in (None, False, 1, "true"):
            with self.subTest(proof=proof):
                self.reply(dict(web_response(), scopeApplied=proof))
                with self.assertRaisesRegex(comparison.WebIQError, "증명"):
                    self.scoped()
        self.reply(web_response())
        with self.assertRaises(comparison.WebIQError):
            self.scoped()

    def test_domain_path_and_exact_selectors(self):
        cases = [
            ("example.com", URL, True),
            ("example.com", "https://example.com/", True),
            ("example.com", "https://evil-example.com/", False),
            ("example.com", "https://example.com.evil.org/products", False),
            ("docs.example.com/products", URL, True),
            ("docs.example.com/products/", "https://docs.example.com/products", True),
            ("docs.example.com/products", "https://docs.example.com/products-old", False),
            ("docs.example.com/products", "https://other.docs.example.com/products", False),
            (URL, URL, True),
            (URL, URL + "/child", False),
            (URL, URL + "?other=1", False),
            (URL, URL.replace("https:", "http:"), False),
        ]
        for selector, url, allowed in cases:
            with self.subTest(selector=selector, url=url):
                body = dict(web_response(), scopeApplied=True)
                body["webResults"][0]["url"] = url
                self.reply(body)
                if allowed:
                    self.assertTrue(self.scoped([selector])["scope_applied"])
                else:
                    with self.assertRaises(comparison.WebIQError):
                        self.scoped([selector])

    def test_all_scope_sources_are_checked(self):
        body = dict(web_response(), scopeApplied=True)
        body["webResults"].append({"url": "https://evil.example.org/", "content": "외부 근거"})
        self.reply(body)
        with self.assertRaisesRegex(comparison.WebIQError, "승인"):
            self.scoped()

    def test_ambiguous_source_urls_are_rejected(self):
        for url in (
            "https://docs.example.com@evil.org/products",
            "https://docs.example.com:443/products",
            "https://docs.example.com/products/../private",
            "https://docs.example.com/products/%2e%2e/private",
            "https://docs.example.com/products/%252e%252e/private",
            "https://docs.example.com/products%2fprivate",
            "https://docs.example.com\\@evil.org/products",
            "https://docs.example.com/\nproducts",
            "javascript:alert(1)",
        ):
            with self.subTest(url=url):
                body = dict(web_response(), scopeApplied=True)
                body["webResults"][0]["url"] = url
                self.reply(body)
                with self.assertRaises(comparison.WebIQError):
                    self.scoped()

    def test_invalid_selectors_stop_before_request(self):
        for selector in (
            "*.example.com", "example.com:443", "example.com?q=x", "example.com#fragment",
            "http://example.com", "https://user@example.com", "", " example.com",
            "example..com", "-example.com",
        ):
            with self.subTest(selector=selector):
                with self.assertRaises(ValueError):
                    self.scoped([selector])
        self.post.assert_not_called()

    def test_missing_scope_inputs_are_not_silently_unscoped(self):
        for kwargs in (
            {"scope_name": "ProductDocs"},
            {"scope_name": "", "approved_sites": ["example.com"]},
            {"scope_name": "not valid", "approved_sites": ["example.com"]},
            {"approved_sites": ["example.com"]},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                comparison.web_search(KEY, QUERY, **kwargs)
        self.post.assert_not_called()

    def test_401_and_network_errors_never_echo_credentials(self):
        self.post.return_value.status_code = 401
        self.post.return_value.raise_for_status.side_effect = requests.HTTPError(
            f"401 x-apikey={KEY}", response=self.post.return_value,
        )
        with self.assertRaises(comparison.WebIQError) as caught:
            comparison.web_search(KEY, QUERY)
        rendered = "".join(traceback.format_exception(caught.exception))
        self.assertNotIn(KEY, rendered)
        self.assertIsInstance(caught.exception.__cause__, requests.HTTPError)
        self.post.side_effect = requests.ConnectionError(f"request headers {KEY}")
        with self.assertRaises(comparison.WebIQError) as caught:
            comparison.auto_search(KEY, QUERY)
        self.assertNotIn(KEY, "".join(traceback.format_exception(caught.exception)))
        self.assertIsInstance(caught.exception.__cause__, requests.ConnectionError)
        self.assertIsNone(caught.exception.__cause__.request)
        self.assertIsNone(caught.exception.__cause__.response)

    def test_scoped_http_failure_retains_only_safe_service_diagnostics(self):
        body = {
            "errorCode": "ScopeFailedToApply", "traceId": "trace_xyz789",
            "requestId": "req_abc123", "retryAfter": "60s",
            "userMessage": f"{KEY} {QUERY}", "technicalDetails": "private-response-body",
        }
        self.reply(body)
        response = self.post.return_value
        response.status_code = 500
        response.headers = {"Retry-After": "60"}
        response.raise_for_status.side_effect = requests.HTTPError(KEY, response=response)
        with patch.object(comparison, "sleep") as wait, patch("builtins.print") as notice:
            with self.assertRaises(comparison.WebIQError) as caught:
                self.scoped()
        self.assertEqual(wait.call_count, 2)
        self.assertTrue(all(call.args == (60,) for call in wait.call_args_list))
        rendered = "".join(traceback.format_exception(caught.exception))
        for expected in (
            "HTTP 500", "errorCode=ScopeFailedToApply", "traceId=trace_xyz789",
            "requestId=req_abc123", "retryAfter=60s", "Retry-After=60",
        ):
            self.assertIn(expected, rendered)
        for forbidden in (KEY, QUERY, "private-response-body", "userMessage", "technicalDetails"):
            self.assertNotIn(forbidden, rendered)
            self.assertNotIn(forbidden, str(notice.call_args_list))
        self.assertIsInstance(caught.exception.__cause__, requests.HTTPError)
        self.assertIsNone(caught.exception.__cause__.response)
        self.assertEqual(self.post.call_count, 3)
        self.assertTrue(all(
            call.kwargs["json"]["failOnMissingScope"] is True for call in self.post.call_args_list
        ))

    def test_retry_uses_server_delay_and_identical_scoped_request_then_succeeds(self):
        for body_delay in (3, "3s"):
            self.post.reset_mock()
            self.post.side_effect = [
                self.failed_response(429, "AuthUserThrottled", {"Retry-After": "2"}, "50s"),
                self.failed_response(500, "ScopeFailedToApply", retry_after=body_delay),
                Mock(status_code=200, json=Mock(return_value=dict(web_response(), scopeApplied=True))),
            ]
            with self.subTest(body_delay=body_delay):
                with patch.object(comparison, "sleep") as wait, patch("builtins.print") as notice:
                    with patch.object(comparison, "perf_counter", side_effect=[10.0, 15.0]):
                        result = self.scoped()
                self.assertEqual([call.args for call in wait.call_args_list], [(2,), (3,)])
                self.assertEqual(notice.call_count, 2)
                self.assertIn("재시도", str(notice.call_args_list))
                self.assertNotIn(KEY, str(notice.call_args_list))
                self.assertIs(result["scope_applied"], True)
                self.assertEqual(result["latency_seconds"], 5)
                self.assertEqual(self.post.call_count, 3)
                self.assertTrue(all(
                    call == self.post.call_args_list[0] for call in self.post.call_args_list
                ))
                self.assertIs(self.post.call_args.kwargs["json"]["failOnMissingScope"], True)
                self.assertEqual(self.post.call_args.args, (comparison.WEB_URL,))

    def test_no_retry_for_auth_unknown_errors_or_missing_invalid_excessive_delay(self):
        cases = [
            (status, "ScopeFailedToApply", {"Retry-After": "1"}, None)
            for status in (400, 401, 403)
        ] + [
            (500, code, {"Retry-After": "1"}, None)
            for code in ("InternalServerError", "scopefailedtoapply", None)
        ] + [
            (status, "ScopeFailedToApply", headers, body_delay)
            for status in (429, 500)
            for headers, body_delay in (
                ({}, None), ({}, True), ({}, 0), ({}, 61), ({}, "-1s"),
                ({}, "invalid"), ({"Retry-After": "0"}, "1s"),
                ({"Retry-After": "-1"}, "1s"), ({"Retry-After": "61"}, "1s"),
                ({"Retry-After": "invalid"}, "1s"), ({"Retry-After": "1s"}, "1s"),
                ({"Retry-After": KEY}, "1s"),
            )
        ]
        for status, code, headers, body_delay in cases:
            with self.subTest(status=status, code=code, headers=headers, body_delay=body_delay):
                self.post.reset_mock()
                self.post.return_value = self.failed_response(status, code, headers, body_delay)
                with patch.object(comparison, "sleep") as wait, patch("builtins.print") as notice:
                    with self.assertRaises(comparison.WebIQError):
                        self.scoped()
                self.post.assert_called_once()
                wait.assert_not_called()
                notice.assert_not_called()

    def test_http_diagnostics_reject_echoed_secrets_and_non_json_bodies(self):
        response = self.post.return_value
        response.status_code = 500
        response.headers = {"Retry-After": KEY}
        response.raise_for_status.side_effect = requests.HTTPError(KEY, response=response)
        response.json.return_value = {
            "errorCode": "ScopeFailedToApply", "traceId": KEY, "requestId": QUERY,
            "retryAfter": KEY, "userMessage": "private-response-body",
        }
        for malformed_json in (False, True):
            if malformed_json:
                response.json.side_effect = ValueError(f"{KEY} private-response-body")
            with self.subTest(malformed_json=malformed_json):
                with self.assertRaises(comparison.WebIQError) as caught:
                    self.scoped()
                rendered = "".join(traceback.format_exception(caught.exception))
                self.assertIn("HTTP 500", rendered)
                for forbidden in (KEY, QUERY, "private-response-body"):
                    self.assertNotIn(forbidden, rendered)

    def test_service_echoed_key_is_removed_from_selected_output(self):
        for key in (KEY, 'key"\\value'):
            body = web_response()
            body["webResults"][0]["content"] = f"근거 {key}"
            self.reply(body)
            result = comparison.web_search(key, QUERY)
            self.assertEqual(result["results"][0]["evidence"]["content"], "근거 [REDACTED]")

    def test_redirect_is_not_success_and_json_failure_is_sanitized(self):
        self.post.return_value.status_code = 302
        with self.assertRaises(comparison.WebIQError):
            comparison.web_search(KEY, QUERY)
        self.reply(web_response())
        self.post.return_value.json.side_effect = ValueError(KEY)
        with self.assertRaises(comparison.WebIQError) as caught:
            comparison.web_search(KEY, QUERY)
        self.assertNotIn(KEY, "".join(traceback.format_exception(caught.exception)))

    def test_empty_unknown_and_error_web_responses_are_rejected(self):
        cases = [
            {}, [], {"webResults": []}, {"webResults": [{}]},
            {"webResults": [{"url": URL, "snippet": "구형 스키마"}]},
            {"groundingData": [{"url": URL, "content": "다른 스키마"}]},
            dict(web_response(), error={"message": KEY}),
            dict(web_response(), querySignals={"freshness": "true"}),
        ]
        for body in cases:
            with self.subTest(body=body):
                self.reply(body)
                with self.assertRaises(comparison.WebIQError):
                    comparison.web_search(KEY, QUERY)
        for field in ("url", "content"):
            for value in ("", " ", None, {}):
                body = web_response()
                body["webResults"][0][field] = value
                self.reply(body)
                with self.subTest(field=field, value=value), self.assertRaises(comparison.WebIQError):
                    comparison.web_search(KEY, QUERY)

    def test_auto_payload_typed_evidence_and_result_scoped_citations(self):
        self.reply(auto_response())
        result = comparison.auto_search(KEY, QUERY, mode="advanced")
        self.post.assert_called_once_with(
            comparison.AUTO_URL,
            headers={"x-apikey": KEY, "content-type": "application/json"},
            json={"query": QUERY, "language": "en", "region": "US", "mode": "advanced",
                  "maxResponseLength": 15000, "maxCitations": 5, "responseFilter": ["web", "news"]},
            timeout=90, allow_redirects=False,
        )
        self.assertEqual(result["evidence_types"], ["text", "text/news"])
        self.assertEqual(result["results"][0]["citations"][0]["url"], URL)
        self.assertEqual(result["results"][1]["citations"][0]["url"], "https://news.example.org/latest")
        self.assertEqual(result["citation_count"], 2)
        self.assertNotIn("answer", result)

    def test_absent_optional_auto_metadata_is_tolerated(self):
        body = auto_response()
        del body["querySignals"]
        for item in body["results"]:
            del item["citations"][0]["contentSource"]
        self.reply(body)
        result = comparison.auto_search(KEY, QUERY)
        self.assertEqual(result["query_signals"], {})
        self.assertEqual(result["results"][1]["citations"][0]["contentSource"], "news")

    def test_auto_empty_malformed_unsupported_and_mismatched_results_fail(self):
        cases = [{}, {"results": []}, {"results": [{}]}]
        for field, value in (
            ("evidence", {"type": "structured/weather", "content": {"location": "Seoul"}}),
            ("evidence", {"type": "text", "content": ""}),
            ("evidence", {"type": "Text", "content": "근거"}),
            ("citations", []),
            ("citations", [{"url": URL, "contentSource": "news"}]),
            ("citations", [{"title": "URL 없음"}]),
            ("error", {"message": "검색 실패"}),
        ):
            body = copy.deepcopy(auto_response())
            body["results"][0][field] = value
            cases.append(body)
        for body in cases:
            with self.subTest(body=body):
                self.reply(body)
                with self.assertRaises(comparison.WebIQError):
                    comparison.auto_search(KEY, QUERY)

    def test_mode_comparison_keeps_query_and_modes_separate(self):
        self.post.side_effect = [
            Mock(status_code=200, json=Mock(return_value=body))
            for body in (web_response(), auto_response(), auto_response())
        ]
        result = comparison.compare_modes(KEY, QUERY, include_advanced=True, language="ko", region="KR")
        self.assertEqual(list(result), ["web", "lite", "advanced"])
        bodies = [call.kwargs["json"] for call in self.post.call_args_list]
        self.assertEqual([body["query"] for body in bodies], [QUERY] * 3)
        self.assertEqual([body.get("mode") for body in bodies], [None, "lite", "advanced"])
        self.assertTrue(all(body["language"] == "ko" and body["region"] == "KR" for body in bodies))
        self.assertTrue(all("scopeName" not in body for body in bodies))
        lite, advanced = bodies[1].copy(), bodies[2].copy()
        lite.pop("mode")
        advanced.pop("mode")
        self.assertEqual(lite, advanced)

    def test_advanced_is_opt_in_and_query_is_not_cached(self):
        self.post.side_effect = [
            Mock(status_code=200, json=Mock(return_value=body))
            for body in (web_response(), auto_response(), auto_response())
        ]
        self.assertNotIn("advanced", comparison.compare_modes(KEY, QUERY))
        comparison.auto_search(KEY, "별도의 검색어")
        self.assertEqual(self.post.call_args.kwargs["json"]["query"], "별도의 검색어")
        self.assertEqual(self.post.call_count, 3)

    def test_invalid_inputs_never_call_service(self):
        for query in ("", " ", "x" * 1001, None):
            with self.subTest(query=query), self.assertRaises(ValueError):
                comparison.web_search(KEY, query)
        with self.assertRaises(ValueError):
            comparison.auto_search(KEY, QUERY, mode="unknown")
        with self.assertRaises(ValueError):
            comparison.web_search("", QUERY)
        with self.assertRaises(ValueError):
            comparison.web_search(KEY, QUERY, language="english")
        with self.assertRaises(ValueError):
            comparison.compare_scopes(KEY, QUERY, "", ["example.com"])
        self.post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
