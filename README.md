# Dank's Chatbot

A self-hosted AI chat interface powered by [NVIDIA NIM](https://build.nvidia.com/), [Ollama](https://ollama.com/), and [Cloudflare AI](https://developers.cloudflare.com/workers-ai/) (or any OpenAI-compatible API). Built with FastAPI, SQLite, and vanilla JavaScript.

---

## Demo

<p align="center">
  <img src=".demo/Demo.gif" alt="Demo">
</p>

---

## Features

- **Multi-provider** — switch between NVIDIA NIM, Ollama, and Cloudflare AI (or any OpenAI-compatible endpoint) via a pill toggle
- **Context-aware history** — older conversation turns are summarized while recent turns are retained, keeping long chats within the selected model's input budget
- **Duo Mode** — chat with two models simultaneously side-by-side to compare responses; supports independent scrolling and synchronized retries
- **Dynamic Personas** — switch between custom persona profiles (e.g., sarcastic, therapist, drunk) on the fly, seamlessly injected into the system prompt.
- **Streaming responses** with real-time token rendering and a **stop button** to cancel generation at any time
- **Persistent chat history** — all conversations stored in a local SQLite database
- **Token-limit thinking summaries** — when thinking is cut off by the model's output limit, its progress is summarized separately from the conversation
- **Starred / recent chats** in a collapsible sidebar; auto-titles chats from the first message
- **Chat Search & Management** — search through all past conversations, bulk select, bulk star/unstar, and bulk delete chats via a dedicated modal
- **Markdown + math** — rendered via marked.js, highlight.js, and KaTeX (LaTeX math blocks)
- **Edit & retry** — inline-edit any user message; retry the last assistant response
- **Copy & download** — copy button on messages and code blocks; download button on code blocks
- **Image attachments** — attach images or paste copied pictures and screenshots directly into the input; passed as base64 to vision-capable models
- **Document attachments** — attach PDF, DOCX, PPTX, XLSX, or plain text files (25 MB maximum; up to 143,000 extracted characters); original text remains in chat storage, is chunked for retrieval, and relevant excerpts are added to prompts within the context budget
- **Web search** — globe toggle enables a hosted Exa → Tavily → Firecrawl search-and-extraction cascade with a 15-second deadline; results are reranked through local ONNX embeddings (`fastembed`), and search can auto-trigger from intent phrases
- **Dark / light theme** toggle, persisted in `localStorage`
- **Settings modal** — configure API key, base URL, generation temperature, and UI behaviors (like auto-scrolling); key verification built in
- **Voice input** — microphone button for hands-free message dictation via the Web Speech API
- **Config-driven architecture** — add/remove models, background tasks (titles, query rewrites, embeddings), and API config entirely in `config.yaml`, no code changes needed
- **Model warmup** — keeps the selected model warm to avoid cold-start delays
- **Optimized pipeline** — reuses HTTP/2 connection pools and caches prompts/personas for minimal Time-To-First-Token latency
- **Auto-opens** the most recently updated chat on page load

---

## Project Structure

```
Dank's Chatbot/
├── app/
│   ├── main.py          # FastAPI app entry point, router registration
│   ├── config.py        # config.yaml loading, environment overrides, personas
│   ├── database.py      # SQLite initialization, migrations, and helpers
│   ├── llm.py           # LLM client/stream wrapper and message construction
│   ├── context.py       # History summaries, document indexing/retrieval, and prompt budgets
│   ├── schemas.py       # Pydantic request/response models
│   ├── routers/
│   │   ├── chats.py     # Chat CRUD (create, list, get, update, delete)
│   │   ├── messages.py  # SSE streaming, regeneration, and title generation
│   │   ├── files.py     # Document text extraction endpoint
│   │   └── settings.py  # Models, settings, warmup, and key verification
│   └── search/
│       ├── pipeline.py        # Search orchestration and context assembly
│       ├── engines.py         # Exa, Tavily, and Firecrawl integrations
│       ├── fetcher.py         # Content validation, truncation, and URL filtering
│       ├── llm_processing.py  # Query rewriting and semantic reranking
│       ├── embedder.py        # Local fastembed/ONNX embeddings
│       ├── domain_trust.py    # URL/content quality and trust scoring
│       ├── cache.py           # In-memory search caching
│       └── README.md          # Detailed search-pipeline documentation
├── config.yaml          # Model lists, API configuration, and defaults
├── .system_prompt       # Optional system-prompt override (plain text)
├── personas/            # Text files defining dynamic personas
├── requirements.txt
├── icon/                # Provider icons served at /icon/*
├── chatbot.db           # Local SQLite chat database (created at runtime)
└── static/
    ├── index.html
    ├── css/              # Stylesheets
    │   ├── base.css      # CSS variables and resets
    │   ├── layout.css    # Sidebar, main area, topbar layout
    │   ├── input.css     # Input bar, attachments, send button
    │   ├── messages.css  # Message bubbles, code blocks, streaming cursor
    │   ├── components.css # Buttons, pill toggles, generic UI elements
    │   ├── settings.css  # Settings modal, sliders, debug panels
    │   └── modals.css    # Model picker, chat search, confirm dialogs
    └── js/               # ES modules
        ├── app.js        # Entry point — imports and global window bindings
        ├── state.js      # Shared state, DOM refs, utility helpers
        ├── api.js        # Fetch wrapper
        ├── chat.js       # Chat management, sidebar, sendMessage
        ├── search.js     # Chat search modal and bulk chat management
        ├── messages.js   # Message rendering, edit/retry, truncation notices
        ├── stream.js     # SSE stream parsing and token rendering
        ├── events.js     # All DOM event listeners
        ├── files.js      # File attachment handling and doc viewer
        ├── models.js     # Model picker dropdown + provider badges
        ├── markdown.js   # Marked + highlight.js + KaTeX rendering
        ├── settings.js   # Settings modal
        ├── speech.js     # Voice input via Web Speech API
        ├── theme.js      # Dark/light theme toggle
        ├── icons.js      # Shared inline SVG icons
        └── preload.js    # Startup resource preloading
```

---

## Setup

**1. Create and activate a virtual environment**

```bash
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate
```

**2. Install dependencies**

```bash
pip install -r requirements.txt
```

**3. Configure your API key**

Create a `.env` file in the project root:

```
NVIDIA_API_KEY=nvapi-YOUR_KEY_HERE
OLLAMA_API_KEY=your-ollama-key        # optional, for Ollama provider
CLOUDFLARE_API_KEY=your-cf-key        # optional, for Cloudflare provider
CLOUDFLARE_ACCOUNT_ID=your-account-id # required for Cloudflare
EXA_API_KEY=your-exa-key              # primary web-search provider
TAVILY_API_KEY=your-tavily-key        # secondary web-search provider
FIRECRAWL_API_KEY=your-firecrawl-key  # final search/extraction fallback
```

Model-provider credentials can also be set later through the Settings modal. Search-provider keys are read from `.env`; restart the server after editing them.

For local Ollama without authentication, just set the base URL to `http://localhost:11434` in Settings — no key needed.

**4. (Optional) Set a system prompt or customize personas**

Create a `.system_prompt` file in the project root and write your prompt as plain text. If the file exists it overrides the `system_prompt` field in `config.yaml`. You can also add `.txt` files to the `personas/` directory to create new dynamic personas available in the UI.

**5. Run the server**

```bash
uvicorn app.main:app --reload
```

Open [http://localhost:8000](http://localhost:8000) in your browser.

---

## Configuration

**`.env`** — secrets, gitignored:

```
NVIDIA_API_KEY=nvapi-...
OLLAMA_API_KEY=...          # optional
CLOUDFLARE_API_KEY=...      # optional
CLOUDFLARE_ACCOUNT_ID=...   # required for Cloudflare
USER_EMAIL=...              # Google account email used by MCP tools
EXA_API_KEY=...             # primary search + content
TAVILY_API_KEY=...          # secondary search + raw content
FIRECRAWL_API_KEY=...       # final fallback and page repair
```

Environment variables `NVIDIA_BASE_URL`, `OLLAMA_BASE_URL` / `OLLAMA_HOST`, `CLOUDFLARE_BASE_URL`, and `CLOUDFLARE_ACCOUNT_ID` can also override settings.

**`.system_prompt`** — plain text system prompt (optional). Overrides `system_prompt` in `config.yaml` when present. Edit any time — picked up within 5 seconds, no restart needed.

**`config.yaml`** — everything else:

```yaml
api_nim:
  base_url: https://integrate.api.nvidia.com/v1
  key: ""                     # overridden by NVIDIA_API_KEY env var

api_ollama:
  base_url: http://localhost:11434/v1
  key: ""                     # overridden by OLLAMA_API_KEY env var

api_cloudflare:
  base_url: https://api.cloudflare.com/client/v4/accounts/.../ai/v1
  key: ""                     # overridden by CLOUDFLARE_API_KEY env var
  account_id: ""              # overridden by CLOUDFLARE_ACCOUNT_ID env var

defaults:
  max_tokens: 15000           # hard cap on output tokens
  max_search_urls: 5          # URLs fetched per web search
  temperature: 0.5            # 0 = deterministic, 1 = creative
  system_prompt: ""           # fallback if .system_prompt file absent

# ... default models, title models, thinking_summary_model, compact_model fallback, and embed_model_fastembed definitions

models_nim:
  - id: meta/llama-3.3-70b-instruct
    name: "Llama 3.3 70B"
    icon: "meta-color.png"      # filename inside icon/
    description: "One-sentence description shown in the model picker."
    stats: {consistency: 8, accuracy: 8, latency: 6, mastery: 8}

# ... and similar blocks for models_ollama and models_cloudflare
```

To add a model: drop its icon PNG into `icon/` and add an entry to `models_nim`, `models_ollama`, or `models_cloudflare`. Config is cached and auto-reloads when the file changes (stat check every 5 seconds).

---

## Model Stats (CALM)

Each model entry carries a `stats` block that drives the stat bars shown in the model picker. All stats are scored **1–10** — higher is always better. Stat bars render in declaration order: **C**onsistency → **A**ccuracy → **L**atency → **M**astery.

| Stat | Description |
|------|-------------|
| **C**onsistency | Stability of output quality across repeated and varied prompts. A high score means the model holds its formatting, follows instructions faithfully, stays on task without drifting, and degrades gracefully on edge cases instead of producing erratic or malformed responses. Models that hallucinate less and maintain coherence across long conversations score higher. |
| **A**ccuracy | Likelihood of producing factually correct, contextually appropriate, and instruction-faithful answers **without web search**. Reflects how well the model avoids hallucinations, stays on topic, and interprets nuanced prompts correctly. Choose a high-accuracy model when correctness matters more than speed. |
| **L**atency | How quickly the model answers. Combines time-to-first-token and tokens-per-second with serving responsiveness. A model that is usually fast but occasionally stalls scores lower than one that is steadily quick. Flash and smaller models lead here; bigger models trade latency for depth. |
| **M**astery | Overall knowledge and capability, with the depth of pre-trained world knowledge plus specialized skills like coding, math, structured extraction, and multimodal understanding. Vision-capable models score higher than text-only equivalents; a model that sees, reads, and reasons across modalities earns a higher ceiling than one confined to text alone. |

---

## Duo Mode (Split-Screen)

Duo Mode allows you to chat with **two different models simultaneously**, placing their responses side-by-side in a split-screen layout. This is incredibly useful for comparing model outputs, verifying facts, or seeing how different reasoning engines tackle complex logic.

- **Concurrent Streaming**: When you send a prompt, the frontend fires off both requests over HTTP/2 concurrently. The FastAPI backend processes them entirely in parallel, meaning generation speed is **not limited or throttled** by using two models at once (unless you are running two local Ollama models on a single GPU without parallelization configured).
- **Independent Scrolling**: Each model's response (including its `<think>` process) is contained in its own independently scrollable wrapper. One model generating a massive wall of text will not stretch or break the layout of the other.
- **Synchronized Retries**: If you stop a generation midway or if both finish, a central **"Retry Both"** button appears between the columns to instantly wipe and regenerate both responses. Alternatively, you can click the individual retry icon on a specific model to isolate the regeneration to just that side.
- **Persistent State**: Duo mode rows, chosen models, and applied personas are saved directly into the chat history. When you reopen a past chat, the split-screen layout, independent models, and settings are fully restored.

---

## Web Search

Click the globe icon (🌐) in the input toolbar to toggle web search for the current chat. The toggle state is saved per chat. For detailed technical breakdown, see [`app/search/README.md`](app/search/README.md).

Web search also **auto-triggers** when the message contains high-confidence search-intent patterns — phrases like "latest news on", "what's happening with", "update on", "what happened to", "who won", "current score", etc. This can be enabled in settings.

When triggered, the backend:
1. **Rewrites** the user message into a standalone search query. Uses a regex fast-path for obvious intents (media, documentation, dictionary, opinion) to skip the LLM overhead. For complex queries, uses a fast LLM (races Ollama and NIM via `config.yaml`) to resolve pronouns and determine intent.
2. **Routes** documentation, dictionary, wiki, and general intents into a provider-ready query.
3. **Queries providers sequentially**: Exa first, Tavily only when Exa is inadequate, then Firecrawl Search only when neither earlier provider returns any candidates.
4. **Repairs incomplete pages** through Firecrawl Scrape, limited to URLs already returned by the selected provider and only while time remains.
5. **Reranks** up to five results using local ONNX embeddings via `fastembed`, with a keyword/trust heuristic fallback.
6. **Injects** the best available context and citation instructions into the conversation before calling the model.

The complete retrieval operation has a shared 15-second deadline. It preserves usable partial content instead of waiting indefinitely for a slow fallback. A five-minute TTL cache and in-flight request coalescing avoid duplicate provider calls.

---

## API Reference

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/models?provider=nim` | List available models and default for a provider |
| `GET` | `/api/settings?provider=nim` | Get current API config and temperature |
| `PATCH` | `/api/settings` | Update API key, base URL, or temperature |
| `POST` | `/api/verify-key` | Test an API key + base URL combination |
| `POST` | `/api/warmup` | Background-warm a serverless model (throttled) |
| `GET` | `/api/boot-id` | Unique server boot ID (detects restarts) |
| `POST` | `/api/extract-text` | Extract plain text from an uploaded file (PDF, DOCX, PPTX, XLSX, TXT) |
| `GET` | `/api/chats` | List all chats (starred first, then by recency) |
| `POST` | `/api/chats` | Create a new chat |
| `GET` | `/api/chats/{id}` | Get chat with full message history |
| `PATCH` | `/api/chats/{id}` | Update title, model, or starred status |
| `DELETE` | `/api/chats/{id}` | Delete a chat and all of its messages |
| `POST` | `/api/chats/{id}/messages` | Send a user message and stream the response (SSE) |
| `POST` | `/api/chats/{id}/messages/assistant` | Save a partial assistant message (used by stop) |
| `DELETE` | `/api/chats/{id}/messages/from/{msg_id}` | Delete a message and all subsequent ones |
| `POST` | `/api/chats/{id}/regenerate` | Re-stream a response without adding a new user message |

### SSE Event Types (`/messages`, `/regenerate`)

```
data: {"type": "meta",         "user_msg_id": "..."}                   # assigned ID for the user message
data: {"type": "searching",    "query": "..."}                         # web search in progress
data: {"type": "search_debug", "got_context": true,
                               "site": "fandom.com",
                               "original_query": "...",
                               "rewritten_query": "...",
                               "query": "...",
                               "fallback": false,
                               "sources": [...]}                       # search diagnostics
data: {"type": "delta",        "content": "..."}                       # streaming token chunk
data: {"type": "title",        "title": "..."}                         # auto-generated chat title
data: {"type": "done",         "asst_msg_id": "...",
                               "finish_reason": "stop"}                # stream finished
data: {"type": "error",        "message": "..."}                       # error during generation
```

---

## Tech Stack

| Layer | Technology |
|-------|-----------|
| Backend | Python 3.11+, FastAPI, Uvicorn |
| AI API | NVIDIA NIM + Ollama + Cloudflare AI (OpenAI-compatible) via `openai` SDK |
| Database | SQLite (via `sqlite3` stdlib, WAL mode) |
| Web Search | Exa + Tavily + Firecrawl APIs + ONNX embeddings (reranking) |
| Document parsing | pypdf, python-docx, python-pptx, openpyxl |
| Frontend | Vanilla JS (ES modules), CSS custom properties |
| Markdown / Math | marked.js + highlight.js + KaTeX (CDN) |

---

## Using a Different Provider

Any OpenAI-compatible endpoint works. Update the relevant section in `config.yaml`:

```yaml
api_nim:
  base_url: https://api.openai.com/v1    # or any compatible endpoint

api_ollama:
  base_url: http://localhost:11434/v1     # local Ollama instance
```

API keys are best set via `.env` (`NVIDIA_API_KEY`, `OLLAMA_API_KEY`, `CLOUDFLARE_API_KEY`) or the Settings modal. Then update `models_nim` / `models_ollama` / `models_cloudflare` to match the provider's model IDs.
