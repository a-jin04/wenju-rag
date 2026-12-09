"""Public KH_RERANKINGS registration example (no secrets).

Add this block to a flowsettings.py copy after the existing KH_RERANKINGS list.
The app data copy also needs a matching `reranking` table row named "dashscope".
"""
import os

KH_RERANKINGS["dashscope"] = {
    "spec": {
        "__type__": "dashscope_rerank.DashScopeReranking",
        "endpoint_url": os.environ.get(
            "RAG_RERANK_URL",
            "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank",
        ),
        "model_name": "qwen3-rerank",
    },
    "default": False,
}
