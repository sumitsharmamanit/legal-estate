# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**Orbital** is a Document Q&A tool for commercial real estate lawyers. Users upload PDF legal documents (leases, title reports, environmental assessments) and ask AI-powered questions, receiving streamed answers with source citations.

- **Backend:** Python 3.12, FastAPI, SQLAlchemy (async), PydanticAI, Alembic
- **Frontend:** React 18, TypeScript, Vite, Tailwind CSS, shadcn/Radix UI
- **Database:** PostgreSQL 16 (asyncpg)
- **LLM:** Anthropic Claude via PydanticAI (`claude-haiku-4-5-20251001`)
- **Dev environment:** Docker Compose + `just` command runner

## Commands

All commands use `just` (install via `cargo install just` or system package manager):

```bash
just setup              # First-time setup: copy .env, build Docker images
just dev                # Start full stack (PostgreSQL + backend + frontend)
just stop               # Stop all services
just reset              # Stop and wipe database volume

just check              # Run all linters and type checks
just fmt                # Format all code
just check-backend      # ruff lint + pyright (strict)
just check-frontend     # biome check + tsc
just fmt-backend        # ruff format + autofix
just fmt-frontend       # biome format

just db-init            # Run Alembic migrations
just db-migrate "msg"   # Create new migration
just db-upgrade         # Apply pending migrations
just db-shell           # Open psql shell

just shell-backend      # Exec into backend container
just add-dep package    # Install Python dependency via uv
just add-dep-frontend package  # Install npm dependency
```

**Running tests:**
```bash
# From inside the backend container or with Python env active:
pytest backend/tests/
```

## Architecture

### Data Model

Three entities with cascade deletes:
- **Conversation** — top-level session; auto-titled from first user message; sorted by `updated_at`
- **Document** — one PDF per conversation max; stores extracted text with page markers
- **Message** — chat turns (user/assistant), includes citation count

### Backend (`backend/src/takehome/`)

- **`web/app.py`** — FastAPI entry point; runs Alembic migrations on startup via lifespan hook; CORS enabled for all origins
- **`web/routers/`** — Three routers: `conversations`, `messages`, `documents`
- **`services/llm.py`** — PydanticAI agent wrapping Claude; `chat_with_document()` streams SSE chunks; `generate_title()` and `count_sources_cited()` are async helpers
- **`services/document.py`** — PDF upload validation (25MB max, PDF-only), PyMuPDF text extraction with page markers
- **`services/conversation.py`** — CRUD with eager-loaded documents via `selectinload()`
- **`db/models.py`** — SQLAlchemy ORM models; `db/session.py` — async engine factory
- **`config.py`** — reads `ANTHROPIC_API_KEY` from env; hardcoded DB URL and upload dir

### Frontend (`frontend/src/`)

- **`App.tsx`** — Three-pane layout (sidebar + chat + document viewer); coordinates state across hooks
- **`hooks/use-messages.ts`** — Core SSE streaming logic: parses `text/event-stream` line-by-line, accumulates chunks, handles `content`/`message`/`done` events
- **`hooks/use-conversations.ts`** — Conversation list state, create/select/delete
- **`hooks/use-document.ts`** — Upload and fetch document for active conversation
- **`lib/api.ts`** — Centralized fetch wrapper; base URL `/api` proxied to `http://backend:8000` by Vite
- **`components/`** — `ChatSidebar`, `ChatWindow`, `ChatInput`, `DocumentViewer` (react-pdf/pdfjs), `MessageBubble`

### Key Patterns

- **SSE streaming:** `POST /api/conversations/{id}/messages` streams chunks; frontend hook reconstructs response in real-time before receiving the final `message` event
- **One document per conversation:** Enforced at API level with 409 Conflict
- **Citation counting:** Regex heuristic in `llm.py` counts references to sections/clauses/pages/paragraphs in assistant responses
- **Auto-title:** First user message triggers `generate_title()` call to Claude; result patched back to conversation
- **Hot reload:** Docker volumes mount local `src/` into containers; both FastAPI (`--reload`) and Vite watch for file changes

### Infrastructure

- **`docker-compose.yml`** — Three services: `db` (PostgreSQL), `backend` (FastAPI on :8000), `frontend` (Vite on :5173)
- **`.env`** — Requires `ANTHROPIC_API_KEY`; copy from `.env.example`
- **`alembic/`** — Database migrations; single initial schema in `versions/001_initial_schema.py`
- **`pyproject.toml`** — Python deps (uv/hatchling), ruff config (rules: E,W,F,I,B,C4,UP; line-length 100), pyright strict mode
