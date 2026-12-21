---
title: FTS5 BM25 vs Vector Search
tags: [search, sqlite, rag, architecture]
---

# FTS5 BM25 vs Vector Search

For small-to-medium developer knowledge bases (hundreds to tens of thousands of notes), SQLite FTS5 with BM25 ranking is often the highest-ROI starting point:

- **Zero infrastructure**: Ships inside Python's standard library (`sqlite3`).
- **Exact keyword precision**: Handles IDs, error codes, flags, and API names better than dense embeddings alone.
- **Explainable scoring**: Weighted fields (title > tags > body) and highlighted snippets are easy to debug and present to interviewers.
- **Porter stemming**: Matches inflected forms (`searching` <-> `search`, `agents` <-> `agent`).

## When to Add Hybrid Vector Search

Layer embeddings + Reciprocal Rank Fusion (RRF) on top when users ask conceptual paraphrases with little lexical overlap, or when the corpus scales across heterogeneous documents where semantic recall matters.
