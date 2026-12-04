"""Part 2의 Web IQ 검색 근거 비교. Auto 근거는 최종 KB 답변이 아닙니다.

공식 계약: https://learn.microsoft.com/en-us/web-iq/reference/web-search
https://learn.microsoft.com/en-us/web-iq/reference/auto
https://learn.microsoft.com/en-us/web-iq/guides/create-scopes
https://learn.microsoft.com/en-us/web-iq/concepts/content-formats
"""

import re
from time import perf_counter, sleep
from urllib.parse import urlsplit

import requests


WEB_URL = "https://api.microsoft.ai/v3/search/web"
AUTO_URL = "https://api.microsoft.ai/v3/auto"


class WebIQError(RuntimeError):
    """검색 실패 또는 검증할 수 없는 근거를 나타냅니다."""


def _url(value: str):
    if not isinstance(value, str) or re.search(r"[\s\\]", value):
        raise WebIQError("출처 URL 형식이 올바르지 않습니다.")
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or ":" in parsed.netloc
            or re.search(r"%(?:25|2e|2f|5c)", parsed.path, re.I)
            or any(part in (".", "..") for part in parsed.path.split("/"))
        ):
            raise ValueError
    except ValueError:
        raise WebIQError("출처 URL 형식이 올바르지 않습니다.") from None
    return parsed


def _selector(value: str) -> tuple[str, str, str]:
    if (
        not isinstance(value, str) or not value or len(value) > 2048
        or any(char in value for char in "*?#")
    ):
        raise ValueError("승인 사이트에는 도메인, 경로 또는 정확한 HTTPS URL을 지정하세요.")
    exact = value.startswith("https://")
    try:
        parsed = _url(value if exact else f"https://{value}")
    except WebIQError:
        raise ValueError("승인 사이트 선택자 형식이 올바르지 않습니다.") from None
    if not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label)
               for label in parsed.hostname.split(".")):
        raise ValueError("승인 사이트 호스트를 확인하세요.")
    return ("exact" if exact else "path" if parsed.path.strip("/") else "domain",
            parsed.hostname, parsed.path or "/")


def _allowed(url: str, selectors: list[tuple[str, str, str]]) -> bool:
    parsed = _url(url)
    for kind, host, path in selectors:
        if kind == "domain":
            if parsed.hostname == host or parsed.hostname.endswith(f".{host}"):
                return True
        elif parsed.hostname == host:
            if kind == "exact":
                if parsed.scheme == "https" and (parsed.path or "/") == path:
                    if not parsed.query and not parsed.fragment:
                        return True
            elif parsed.path == path.rstrip("/") or parsed.path.startswith(path.rstrip("/") + "/"):
                return True
    return False


def _http_diagnostics(response: requests.Response | None, key: str, query: str) -> str:
    if response is None:
        return "Web IQ HTTP 오류"
    message = f"Web IQ HTTP {response.status_code}"
    try:
        body = response.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    retry_pattern = (
        r"(?:[0-9]{1,9}s?|[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"
        r"|[A-Za-z]{3}, [0-9]{2} [A-Za-z]{3} [0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2} GMT)"
    )
    fields = [
        ("errorCode", body.get("errorCode"), r"[A-Za-z][A-Za-z0-9]{0,79}"),
        ("traceId", body.get("traceId"), r"[A-Za-z0-9_.:-]{1,128}"),
        ("requestId", body.get("requestId"), r"[A-Za-z0-9_.:-]{1,128}"),
        ("retryAfter", body.get("retryAfter"), retry_pattern),
        ("Retry-After", response.headers.get("Retry-After"), retry_pattern),
    ]
    for name, value, pattern in fields:
        if (
            isinstance(value, str) and re.fullmatch(pattern, value)
            and key not in value and query not in value
        ):
            message += f" {name}={value}"
    return message


def _retry_delay(response: requests.Response | None) -> float | None:
    if response is None or response.status_code not in (429, 500):
        return None
    try:
        body = response.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    if response.status_code == 500 and body.get("errorCode") != "ScopeFailedToApply":
        return None
    delay = response.headers.get("Retry-After")
    if delay is None:
        delay = body.get("retryAfter")
        if isinstance(delay, str) and re.fullmatch(r"[0-9]{1,9}s?", delay):
            delay = int(delay.removesuffix("s"))
    elif isinstance(delay, str) and re.fullmatch(r"[0-9]{1,9}", delay):
        delay = int(delay)
    if type(delay) in (int, float) and 0 < delay <= 60:
        return float(delay)
    return None


def _request(key: str, query: str, endpoint: str, payload: dict) -> tuple[dict, float]:
    if not isinstance(key, str) or not key.strip() or re.search(r"\s", key):
        raise ValueError("Web IQ API 키를 확인하세요.")
    if not isinstance(query, str) or not query.strip() or len(query) > 1000:
        raise ValueError("검색어는 1~1000자의 문자열이어야 합니다.")
    for field in ("language", "region"):
        if not isinstance(payload[field], str) or not re.fullmatch(r"[A-Za-z]{2}", payload[field]):
            raise ValueError("language와 region에는 두 자리 코드를 지정하세요.")
    started = perf_counter()
    for attempt in range(3):
        try:
            response = requests.post(
                endpoint, headers={"x-apikey": key, "content-type": "application/json"},
                json={"query": query, **payload}, timeout=90, allow_redirects=False,
            )
            response.raise_for_status()
            break
        except requests.HTTPError as error:
            delay = _retry_delay(error.response) if attempt < 2 else None
            if delay is not None:
                print(
                    f"Web IQ 일시적 오류. 서버 안내에 따라 {delay:g}초 후 "
                    f"동일 요청을 재시도합니다 ({attempt + 2}/3).", flush=True,
                )
                sleep(delay)
                continue
            message = _http_diagnostics(error.response, key, query)
            raise WebIQError(message) from requests.HTTPError(message)
        except requests.RequestException as error:
            message = "Web IQ 요청이 실패했습니다. 인증, 권한 또는 네트워크를 확인하세요."
            raise WebIQError(message) from type(error)(message)
    elapsed = perf_counter() - started
    if response.status_code != 200:
        raise WebIQError("Web IQ가 예상하지 않은 HTTP 상태를 반환했습니다.")
    try:
        data = response.json()
    except ValueError:
        raise WebIQError("Web IQ 응답이 JSON 형식이 아닙니다.") from None
    if not isinstance(data, dict) or data.get("error") or data.get("errors"):
        raise WebIQError("Web IQ가 검색 오류 또는 알 수 없는 응답을 반환했습니다.")
    return data, elapsed


def _text(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise WebIQError("검색 근거 또는 인용의 필수 문자열이 비어 있습니다.")
    return value


def _items(value: object) -> list:
    if not isinstance(value, list) or not value:
        raise WebIQError("검색 근거 또는 인용이 없습니다. 비교를 중단합니다.")
    if any(not isinstance(item, dict) or item.get("error") or item.get("errors") for item in value):
        raise WebIQError("검색 근거 또는 출처에 오류가 있습니다.")
    return value


def _result(
    key: str, query: str, route: str, mode: str | None, scope_name: str | None,
    data: dict, results: list[dict], elapsed: float,
) -> dict:
    signals = data.get("querySignals", {})
    if not isinstance(signals, dict) or (
        "freshness" in signals and type(signals["freshness"]) is not bool
    ):
        raise WebIQError("querySignals 응답 형식이 올바르지 않습니다.")
    citations = [citation for item in results for citation in item["citations"]]
    output = {
        "route": route, "query": query, "mode": mode, "scope_name": scope_name,
        "scope_applied": True if scope_name else None, "results": results,
        "query_signals": {k: v for k, v in signals.items() if k == "freshness"},
        "latency_seconds": elapsed, "evidence_count": len(results),
        "citation_count": len(citations),
        "source_urls": list(dict.fromkeys(c["url"] for c in citations)),
        "evidence_types": list(dict.fromkeys(item["evidence"]["type"] for item in results)),
    }
    def redact(value: object) -> object:
        if isinstance(value, str):
            return value.replace(key, "[REDACTED]")
        if isinstance(value, list):
            return [redact(item) for item in value]
        if isinstance(value, dict):
            return {name: redact(item) for name, item in value.items()}
        return value

    return {name: redact(value) for name, value in output.items()}


def web_search(
    key: str, query: str, *, scope_name: str | None = None,
    approved_sites: list[str] | None = None, language: str = "en", region: str = "US",
) -> dict:
    """동일한 passage 조건으로 검색하고 서버의 Scope 적용 및 모든 출처를 검증합니다."""
    payload = {
        "language": language, "region": region, "contentFormat": "passage",
        "maxLength": 3000, "maxResults": 5, "safeSearch": "strict",
    }
    selectors = []
    if scope_name is not None:
        if not isinstance(scope_name, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", scope_name):
            raise ValueError("scope_name 형식을 확인하세요.")
        if not isinstance(approved_sites, list) or not approved_sites:
            raise ValueError("Scope 검증에는 비어 있지 않은 approved_sites가 필요합니다.")
        selectors = [_selector(site) for site in approved_sites]
        payload.update(scopeName=scope_name, failOnMissingScope=True)
    elif approved_sites is not None:
        raise ValueError("approved_sites와 함께 scope_name을 지정하세요.")
    data, elapsed = _request(key, query, WEB_URL, payload)
    if scope_name is not None and data.get("scopeApplied") is not True:
        raise WebIQError("서버의 Scope 적용 증명이 없습니다. 비교를 중단합니다.")
    results = []
    for item in _items(data.get("webResults")):
        url = _text(item.get("url"))
        _url(url)
        if selectors and not _allowed(url, selectors):
            raise WebIQError("승인 사이트 밖의 출처가 반환되었습니다. 비교를 중단합니다.")
        citation = {"url": url, "contentSource": "web"}
        if "title" in item:
            if not isinstance(item["title"], str):
                raise WebIQError("출처 제목 형식이 올바르지 않습니다.")
            citation["title"] = item["title"]
        results.append({
            "evidence": {"type": "text", "content": _text(item.get("content"))},
            "citations": [citation],
        })
    return _result(key, query, "web", None, scope_name, data, results, elapsed)


def auto_search(
    key: str, query: str, *, mode: str = "lite", language: str = "en", region: str = "US",
) -> dict:
    """Scope 없이 Web/News의 결과별 텍스트 근거와 인용을 반환합니다."""
    if mode not in ("lite", "advanced"):
        raise ValueError("mode는 lite 또는 advanced여야 합니다.")
    data, elapsed = _request(key, query, AUTO_URL, {
        "language": language, "region": region, "mode": mode,
        "maxResponseLength": 15000, "maxCitations": 5, "responseFilter": ["web", "news"],
    })
    results = []
    for item in _items(data.get("results")):
        evidence = item.get("evidence")
        if (
            not isinstance(evidence, dict) or evidence.get("error") or evidence.get("errors")
            or evidence.get("type") not in ("text", "text/news")
        ):
            raise WebIQError("지원하지 않는 Auto 근거 형식입니다.")
        citations = []
        expected_source = "web" if evidence["type"] == "text" else "news"
        for citation in _items(item.get("citations")):
            url = _text(citation.get("url"))
            _url(url)
            if citation.get("contentSource", expected_source) != expected_source:
                raise WebIQError("Auto 근거 유형과 인용 출처가 일치하지 않습니다.")
            normalized = {"url": url, "contentSource": expected_source}
            if "title" in citation:
                if not isinstance(citation["title"], str):
                    raise WebIQError("출처 제목 형식이 올바르지 않습니다.")
                normalized["title"] = citation["title"]
            citations.append(normalized)
        results.append({
            "evidence": {"type": evidence["type"], "content": _text(evidence.get("content"))},
            "citations": citations,
        })
    return _result(key, query, "auto", mode, None, data, results, elapsed)


def compare_scopes(
    key: str, query: str, scope_name: str, approved_sites: list[str],
    *, language: str = "en", region: str = "US",
) -> dict:
    """공개 웹과 승인 사이트를 비교합니다. 두 요청은 Scope 설정만 다릅니다."""
    if not isinstance(scope_name, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", scope_name):
        raise ValueError("scope_name 형식을 확인하세요.")
    if not isinstance(approved_sites, list) or not approved_sites:
        raise ValueError("approved_sites를 지정하세요.")
    for site in approved_sites:
        _selector(site)
    return {
        "open": web_search(key, query, language=language, region=region),
        "scoped": web_search(key, query, scope_name=scope_name, approved_sites=approved_sites,
                             language=language, region=region),
    }


def compare_modes(
    key: str, query: str, *, include_advanced: bool = False,
    language: str = "en", region: str = "US",
) -> dict:
    """같은 검색어와 언어/지역으로 비교합니다. API별 길이 제한은 동등한 예산이 아닙니다."""
    results = {
        "web": web_search(key, query, language=language, region=region),
        "lite": auto_search(key, query, mode="lite", language=language, region=region),
    }
    if include_advanced:
        results["advanced"] = auto_search(key, query, mode="advanced", language=language, region=region)
    return results
