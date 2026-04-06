# APPROACH.md

## Overview

The baseline app sends the full extracted text of a single PDF in every prompt. For a 60-page lease that is ~90,000 tokens — already pushing context limits, and completely unworkable once you add a title register, a Deed of Variation, and an environmental report. More critically, its "citations" are a regex that counts how many times the model wrote the word "clause". A lawyer can't verify an answer against that.

Both problems have the same fix: index documents at upload time so that query time is a retrieval problem, not a summarisation-of-everything problem.

## Architecture

**Upload:** PyMuPDF already segments text by page with `--- Page N ---` markers. After saving the `Document` row, a new `embed_document()` service function splits each page into ~400-token windows (splitting on `\n\n` paragraph breaks, with overlap to avoid cutting mid-clause), embeds each window using `sentence-transformers` (`BAAI/bge-small-en-v1.5`, 384 dimensions), and bulk-inserts `Chunk` rows with `(document_id, page_num, chunk_index, text, embedding vector(384))`. The model runs locally inside the backend container — no external embedding API or extra credentials required.

**Query:** `retrieve_chunks()` embeds the user message with the same `SentenceTransformer` instance (model is loaded once at startup and reused) and runs a single SQL query against pgvector — `ORDER BY embedding <-> $query_vec LIMIT 15` joined to `documents` filtered by `conversation_id`. This naturally searches across all documents in the conversation. The top 15 chunks are passed to Claude as a labelled context block: `[deed-of-variation.pdf, p.3]\n{chunk text}`. Prompt size is fixed at ~6,000 tokens regardless of whether the conversation has 3 documents or 30.

**Citations:** After streaming completes, a second synchronous call extracts `{chunk_id, quote}` pairs as structured JSON. Each `chunk_id` is validated against the `chunks` table — any ID that doesn't resolve is dropped before the citation reaches the frontend.

## Retrieval & Grounding

pgvector was chosen over a dedicated vector store (Pinecone, Weaviate) because the document data is already in PostgreSQL, the conversation-scoped filter (`WHERE d.conversation_id = $1`) is a natural SQL join, and ivfflat indexing is sufficient for the corpus size here (tens of thousands of chunks per deployment, not billions). Adding a second stateful service for this scale would be premature.

The retrieval crosses document boundaries by design. A question like "what was the rent on 15/08/2016?" needs chunks from the Deed of Variation (which amended the rent) alongside chunks from the original lease (which set the baseline). Scoping retrieval to a single document — as the old `get_document_for_conversation()` call did — silently fails this class of question.

## Citation Reliability

This is the part I was most careful about. The original `count_sources_cited()` regex is not a citation system — it tells you the model mentioned the word "section", not that the section exists or that the answer actually came from it. For legal work, a citation that can't be verified is worse than no citation, because it creates false confidence.

The two-phase approach — stream the answer, then extract citations in a separate structured call — is deliberately conservative. Asking Claude to emit JSON citations inline with a streamed prose answer degrades format compliance significantly; the model drifts from the schema mid-stream. The second call costs an extra ~300ms but means citations are guaranteed to be chunk IDs that resolve to real rows with real page numbers. The resolved `{filename, page_num}` is stored denormalised on the `Message.citations` column so that re-embedding documents later (with a better model) doesn't break historical citation display.

## Tradeoffs

Page-level chunking is the right default for navigation — "Lease.pdf p.4" is something a lawyer can immediately find — but it's imprecise for long dense pages. A 40-line rent review clause that spans two pages will be split across two chunks, and the boundary chunk may score poorly in retrieval even when relevant. The fix is clause-boundary detection using heading patterns (`^\s*\d+\.\d+`, `^Schedule \d+`), but that requires document-type heuristics I didn't have time to tune against real-world variance.

The ivfflat index requires a minimum row count before it outperforms a sequential scan (`lists` should be `sqrt(row_count)`). For a freshly seeded database with one document, exact search would be faster. At this scale the difference is under 5ms either way, so I left the index in place for when the corpus grows.

## What I Would Do Next

**Clause-boundary chunking.** Replace the paragraph-split fallback with a regex pass that detects clause headings before splitting. This would fix the boundary-chunk retrieval problem and make citations more precise (clause 4.3 rather than page 12).

**Cross-encoder reranking.** Retrieve top-30 by embedding similarity, then rerank with a cross-encoder before passing the final 15 to Claude. Embedding similarity finds topically related chunks; reranking finds the chunks that actually answer the specific question. The gap matters for legal queries with precise temporal or conditional qualifiers ("as at the break date").

**OCR for scanned documents.** Several documents in `/real-docs` are scanned images with no text layer. PyMuPDF can render each page to a PNG (`page.get_pixmap()`); those images are passed to `claude-sonnet-4-6` with a prompt to extract the text verbatim. The extracted text feeds into the same chunking pipeline as native PDFs — no separate OCR service required. Site plans and title plan images would need a different prompt (describe the boundary, identify coloured zones) and region-level rather than page-level citations.

**Structured report generation.** The retrieval pipeline is the hard part; a Report on Title is a fixed schema of ~15 sections (ownership, tenure, incumbrances, etc.). Each section can be answered by running retrieval for its standard set of questions in parallel, then assembling the results into a structured draft. This is the highest-value workflow improvement for the actual user.
