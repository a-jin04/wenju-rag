"""Minimal DashScope qwen3-rerank adapter.

This is a sanitized, version-managed copy of the R004/R005 runtime adapter.
It preserves the original Document objects (and chunk IDs), writes
metadata["reranking_score"], and returns documents in descending rerank order.
No API key or machine-specific path is stored here; provide DASHSCOPE_API_KEY.
"""
from __future__ import annotations

import os
from typing import Optional

import httpx

from kotaemon.base import Document, Param
from kotaemon.rerankings.base import BaseReranking

DEFAULT_ENDPOINT = (
    "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
)


class DashScopeReranking(BaseReranking):
    endpoint_url: str = Param(
        os.environ.get("RAG_RERANK_URL", DEFAULT_ENDPOINT),
        help="DashScope text-rerank HTTP endpoint",
        required=True,
    )
    model_name: str = Param("qwen3-rerank", help="Rerank model name", required=True)
    api_key: Optional[str] = Param(
        None,
        help="DashScope API key; read from DASHSCOPE_API_KEY if omitted",
        required=False,
    )

    def __repr__(self) -> str:
        return (
            "DashScopeReranking("
            f"endpoint_url={self.endpoint_url!r}, model_name={self.model_name!r}, api_key=<redacted>)"
        )

    def run(self, documents: list[Document], query: str) -> list[Document]:
        if not documents:
            return []
        if isinstance(documents[0], str):
            documents = self.prepare_input(documents)
        texts = [getattr(d, "content", None) or d.text for d in documents]
        response = httpx.post(
            self.endpoint_url,
            headers={
                "Authorization": f"Bearer {self.api_key or os.environ.get('DASHSCOPE_API_KEY', '')}",
                "Content-Type": "application/json",
            },
            json={
                "model": self.model_name,
                "input": {"query": query, "documents": texts},
                "parameters": {"top_n": len(texts), "return_documents": False},
            },
            timeout=60,
        )
        response.raise_for_status()
        results = response.json().get("output", {}).get("results", [])
        ordered = []
        for item in results:
            idx = int(item["index"])
            if 0 <= idx < len(documents):
                doc = documents[idx]
                doc.metadata["reranking_score"] = float(item["relevance_score"])
                ordered.append(doc)
        ordered.sort(
            key=lambda d: d.metadata.get("reranking_score", float("-inf")),
            reverse=True,
        )
        return ordered
