"""Compare request-time reasoning without changing the stored knowledge base."""

from copy import deepcopy
from time import perf_counter
from typing import Any

from azure.search.documents.knowledgebases import KnowledgeBaseRetrievalClient
from azure.search.documents.knowledgebases.models import (
    KnowledgeBaseRetrievalRequest,
    KnowledgeRetrievalLowReasoningEffort,
    KnowledgeRetrievalMediumReasoningEffort,
)


def summarize_retrieval(payload: dict[str, Any], elapsed_ms: float) -> dict[str, Any]:
    activities = payload.get("activity") or []
    if not activities:
        raise RuntimeError("활동 로그가 없어 추론·검색 사용량을 비교할 수 없습니다.")
    if any(activity.get("error") for activity in activities):
        raise RuntimeError("지식 소스 또는 모델 오류가 있습니다. 활동 로그를 확인하세요.")
    references = payload.get("references") or []
    answer = "\n\n".join(
        content.get("text", "")
        for message in payload.get("response") or []
        for content in message.get("content") or []
        if content.get("type") == "text"
    )
    if not answer.strip() or not references:
        raise RuntimeError("비어 있지 않은 답변과 인용이 모두 필요합니다.")
    activity_sources = {activity["id"]: activity.get("knowledgeSourceName") for activity in activities}
    queries = [
        {"source": activity.get("knowledgeSourceName"),
         "query": activity.get("searchIndexArguments", {}).get("search")}
        for activity in activities if activity.get("type") == "searchIndex"
    ]
    if not queries:
        raise RuntimeError("색인 검색 활동이 없어 검색 횟수를 비교할 수 없습니다.")
    for query in queries:
        if not query["source"] or not query["query"]:
            raise RuntimeError("검색 활동의 소스 또는 검색어가 누락됐습니다.")
    usage = [
        {"activity_type": activity["type"], "input_tokens": activity.get("inputTokens"),
         "output_tokens": activity.get("outputTokens")}
        for activity in activities
        if activity.get("type") in ("modelQueryPlanning", "modelAnswerSynthesis")
    ]
    return {
        "answer": answer,
        "elapsed_ms": round(elapsed_ms, 1),
        "search_activity_count": len(queries),
        "queries": queries,
        "reference_count": len(references),
        "referenced_sources": sorted({
            activity_sources.get(reference.get("activitySource"))
            for reference in references
            if activity_sources.get(reference.get("activitySource"))
        }),
        "model_usage": usage,
        "agentic_reasoning_tokens": [
            activity.get("reasoningTokens") for activity in activities
            if activity.get("type") == "agenticReasoning"
        ],
        "warnings": [activity["warning"] for activity in activities if activity.get("warning")],
    }


def compare_reasoning(
    client: KnowledgeBaseRetrievalClient,
    request: KnowledgeBaseRetrievalRequest,
) -> list[dict[str, Any]]:
    if not request.messages:
        raise ValueError("동일한 질문을 비교할 messages가 필요합니다.")
    rows = []
    for label, effort in (
        ("low", KnowledgeRetrievalLowReasoningEffort()),
        ("medium", KnowledgeRetrievalMediumReasoningEffort()),
    ):
        comparison_request = deepcopy(request)
        comparison_request.retrieval_reasoning_effort = effort
        comparison_request.include_activity = True
        started = perf_counter()
        response = client.retrieve(retrieval_request=comparison_request)
        row = summarize_retrieval(response.as_dict(), (perf_counter() - started) * 1000)
        rows.append({"effort": label, **row})
    return rows
