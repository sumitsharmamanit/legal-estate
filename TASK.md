# TASK.md — Orbital AI Engineering Task

## Current Limitations

- **One PDF per conversation** — `upload_document()` in `services/document.py:29` raises `ValueError` if a doc already exists; router maps this to 409
- **Full document text in every prompt** — `messages.py:110-111` loads `document.extracted_text` and passes the entire string to `chat_with_document()`; breaks at scale
- **No vector storage** — `db/models.py` has no `Chunk` model; no embeddings stored anywhere
- **Citations are hallucinated** — `llm.py:87-98` regex-counts clause references in the response string; no actual source linking

---

## Target Architecture

```
Upload:  PDF → page chunks → embed each chunk → INSERT INTO chunks (doc_id, page, text, embedding)
Query:   embed(user_msg) → SELECT chunks ORDER BY embedding <-> query LIMIT 15
         → build prompt with labelled excerpts → Claude returns {answer, citations:[{chunk_id, quote}]}
         → store chunk_ids on Message → API returns citations → frontend links to page
```

---

## Implementation Plan

### Step 1 — Enable pgvector and add `chunks` table

**Migration** `alembic/versions/002_add_chunks.py`:
- `CREATE EXTENSION IF NOT EXISTS vector`
- `CREATE TABLE chunks (id TEXT PK, document_id TEXT FK→documents.id CASCADE, page_num INT, chunk_index INT, text TEXT, embedding vector(384))`
- Create index: `CREATE INDEX ON chunks USING ivfflat (embedding vector_cosine_ops)`

**`db/models.py`** — add `Chunk` ORM model with `Vector(384)` column (via `pgvector.sqlalchemy`); add `chunks` relationship on `Document`

**Test:** `alembic upgrade head` runs without error; `\d chunks` in `just db-shell` shows the vector column

---

### Step 2 — Remove the one-document-per-conversation constraint

**`services/document.py`:**
- Delete lines 29-31 (the `get_document_for_conversation` guard and `ValueError` raise)
- Rename `get_document_for_conversation` → `get_documents_for_conversation`; change return type to `list[Document]`; update `select()` to return all rows (drop `scalar_one_or_none`)

**`web/routers/documents.py`:**
- Remove the 409 branch in `upload_document_endpoint` (lines 65-66)

**`web/routers/messages.py`:**
- Line 110: replace `get_document_for_conversation` call + `document.extracted_text` with call to the renamed `get_documents_for_conversation`; update import

**Test:** `POST /api/conversations/{id}/documents` twice with different PDFs returns 201 both times; both rows appear in `SELECT * FROM documents`

---

### Step 3 — Chunk and embed on upload

**`services/document.py`** — after `session.commit()` on the new `Document`, call a new function `embed_document(session, document)`:

```python
async def embed_document(session: AsyncSession, document: Document) -> None:
    # Split document.extracted_text by "--- Page N ---" markers already produced by PyMuPDF loop
    # For each page: further split into ~400-token windows (split on "\n\n", accumulate until limit)
    # Embed via sentence-transformers: SentenceTransformer("BAAI/bge-small-en-v1.5").encode(texts)
    # bge-small-en-v1.5 outputs 384-dimensional vectors — no external API key required
    # Bulk INSERT Chunk rows with page_num, chunk_index, text, embedding
```

No new API key needed — model runs inside the backend container. Install: `just add-dep sentence-transformers`.

Note: `BAAI/bge-small-en-v1.5` (384 dim) outperforms `all-MiniLM-L6-v2` on retrieval benchmarks at comparable size. Model is downloaded once on first use and cached in the container. Adds ~500MB via PyTorch to the image.

**Test:** after uploading a 5-page PDF, `SELECT count(*) FROM chunks WHERE document_id = '...'` returns > 0; `SELECT page_num FROM chunks ... ORDER BY chunk_index` shows correct page numbers

---

### Step 4 — Replace full-text prompt with retrieval

**`services/llm.py`** — add:

```python
async def retrieve_chunks(
    session: AsyncSession, conversation_id: str, query: str, k: int = 15
) -> list[Chunk]:
    query_embedding = embed_text(query)  # SentenceTransformer.encode(), same model as upload
    # Raw SQL via session.execute():
    # SELECT c.* FROM chunks c
    # JOIN documents d ON c.document_id = d.id
    # WHERE d.conversation_id = :conversation_id
    # ORDER BY c.embedding <-> :query_vec
    # LIMIT :k
    ...
```

**Rewrite `chat_with_document()` signature:**

```python
async def chat_with_document(
    user_message: str,
    retrieved_chunks: list[Chunk],      # replaces document_text: str | None
    conversation_history: list[dict],
) -> AsyncIterator[str]:
```

Build context block from chunks: `"[{doc.filename}, p.{chunk.page_num}]\n{chunk.text}"` joined with `\n\n---\n\n`. Update system prompt to instruct citation by chunk label.

**`web/routers/messages.py`** — in `send_message`:
- Replace lines 110-111 with `chunks = await retrieve_chunks(session, conversation_id, body.content)`
- Pass `retrieved_chunks=chunks` to `chat_with_document`

**Test:** ask "what is the rent?" against a lease PDF; confirm the streamed response only references content from the retrieved pages, not from pages outside the top-K

---

### Step 5 — Structured citation output

**`services/llm.py`** — change `chat_with_document` to use a two-phase approach:
1. Stream the answer text as before (keep SSE working)
2. After streaming, call `agent.run()` with the same context + completed answer to extract citations as structured output via a Pydantic result type:

```python
class Citation(BaseModel):
    chunk_id: str
    quote: str      # verbatim short excerpt from the chunk

class CitationResult(BaseModel):
    citations: list[Citation]
```

Return `citations` alongside the streamed text via the final `message` SSE event.

**`db/models.py`** — add `citations: Mapped[str | None]` JSON column on `Message` (store as `json.dumps(list[{chunk_id, quote, doc_filename, page_num}])`)

**`web/routers/messages.py`** — in `event_stream()`:
- After streaming completes, resolve each `citation.chunk_id` → `Chunk` row → `{filename, page_num}` 
- Store enriched citations JSON on `assistant_message.citations`
- Include `citations` array in the `message` SSE event payload

**`MessageOut` schema** — add `citations: list[CitationOut] | None` field

**Test:** `GET /api/conversations/{id}/messages` for a conversation with an answer; each assistant message with a citation has `citations[].page_num` populated and `citations[].chunk_id` resolves to a real row in `chunks`

---

### Step 6 — Frontend: render citations as page-linked badges

**`frontend/src/components/MessageBubble.tsx`** — map `message.citations` array; render each as a `<Badge>` showing `"{filename} p.{page_num}"`; on click call a new `onCitationClick(page_num)` prop

**`frontend/src/App.tsx`** — pass `onCitationClick` down through `ChatWindow` → `MessageBubble`; handler calls `setDocumentPage(page_num)` (new state lifted to `App`)

**`frontend/src/components/DocumentViewer.tsx`** — accept `targetPage: number` prop; call pdfjs `pdfViewerRef.scrollPageIntoView({ pageNumber })` when prop changes

**Test:** click a citation badge → PDF viewer scrolls to the correct page; badge shows the right filename when multiple docs are in the conversation
