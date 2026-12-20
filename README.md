# Lisenare API

**Lisenare (Listen and Repeat)** is a backend service for an English learning app focused on speaking fluency through short, practical sentences called *bricks*.

## Concept

Users learn English by listening and repeating small real-world sentences they actually want to use in daily life.

Instead of fixed lessons, learners:
- Add sentences they personally want to speak
- Retrieval them through an automated repetition scheduler
- Keep track of their learning progress

The system automatically determines when each sentence should be reviewed to help long-term retention.

## Core Idea

> Learn English by repeatedly practicing the exact sentences you need in real life.

---

## System Architecture

Lisenare is engineered as a decoupled, multi-container microservices system separating **API orchestration & data persistence (`apigw`)** from **GPU/CPU-intensive ML inference (`inference`)**.

```mermaid
flowchart LR
    Client["Web / Mobile Client"] -->|HTTPS| CF["Cloudflare Edge (TLS / Routing / Insights)"]
    CF --> APIGW["API Gateway (FastAPI - apigw)"]

    subgraph Data & Cache Layer
        PG[("PostgreSQL + pgvector")]
        Redis[("Redis (Sessions & Media Cache)")]
        S3[("S3-Compatible Storage (Audio & Images)")]
    end

    subgraph ML Inference Layer
        INF["Inference Service (FastAPI - inference)"]
        Ollama["Ollama (gemma3:270m-it-qat)"]
    end

    APIGW --> PG
    APIGW --> Redis
    APIGW --> S3
    APIGW -->|HTTP / httpx| INF
    APIGW --> Ollama
```

### Design Trade-offs
- **Decoupled Gateway vs. Inference**: Isolating PyTorch, `torchaudio`, `transformers`, and `sentence-transformers` inside `inference` keeps `apigw` lightweight, fast to deploy, and independently scalable across CPU and CUDA (`--extra cpu` / `--extra cu128`) environments.
- **Content-Addressed Embedding Deduplication**: Embeddings are stored in a dedicated `text_embedding` table keyed by `(target_lang, model_version, SHA-256 content_hash)` so identical sentences shared across learners reuse a single vector without redundant model inference.
- **Two-Tier Media Caching**: Audio clips and compressed WebP images live in S3-compatible object storage (`boto3`) and are lazily cached on local disk with Redis TTL tracking and `APScheduler` background eviction.

---

## AI & Machine Learning Capabilities

### 1. Personalized Spaced Repetition (FSRS)
- Implements the **Free Spaced Repetition Scheduler (`fsrs`)** in `apigw/services/spaced_repetition_service.py`, loading per-learner `fsrs_weights` and `target_retention` from `LearnerSetting`.
- **Background Parameter Optimization**: Once a learner accumulates sufficient review logs (`>= 100` logs; retention optimization at `>= 512`), `apigw` dispatches review histories to `POST /fsrs/optimize` on `inference` (`inference/services/fsrs_service.py`), fitting personalized FSRS weights without blocking user requests.

### 2. Speech, Audio & LoRA Fine-Tuned Forced Alignment
- **Multi-Language Speech-to-Text (STT)**:
  - Audio uploads are normalized via `ffmpeg` to 16 kHz mono PCM `float32`.
  - **English**: `distil-whisper-small.en` via Hugging Face `transformers` ASR pipeline.
  - **Japanese**: `ReazonSpeech` (`reazonspeech-k2-asr`) acoustic model.
- **LoRA Fine-Tuned Forced Alignment & Phoneme Recognition**:
  - Built on `torchaudio.pipelines.WAV2VEC2_ASR_BASE_960H` with custom **LoRA adapters** (`inference/cv_finetune/loaders.py`, `LoRALinear` with rank `r=8`, `alpha=16`) injected into the Query and Value projections across all 12 self-attention layers.
  - Supports runtime adapter toggling via a `lora_mode(enabled)` context manager and loads fine-tuned checkpoints (`lora_adapter_*.pt`).
  - Performs CTC trellis construction and backtracking (`_get_trellis`, `_backtrack`, `_merge_repeats`, `_merge_words`) to return word-level timestamps (`start_sec`, `end_sec`) and alignment confidence scores (`POST /audio/align`).
- **Neural Text-to-Speech (TTS)**:
  - Uses **Kokoro-82M** (`KModel` / `KPipeline`) for on-demand English and Japanese WAV synthesis (`POST /text/to-speech`).
- **Pronunciation & Linguistic Analysis**:
  - Grapheme-to-phoneme conversion via `phonemizer` (`espeak-ng`), sequence alignment via `fastdtw`, Japanese phonetic/romaji normalization via `pykakasi`, and lexical normalization/spell-fixing via `spacy` (`en_core_web_sm`), `nltk` (`LancasterStemmer`), `pyenchant`, and `wordfreq`.

### 3. Semantic Search, Vector Embeddings & Online Profiling
- **Bilingual 384-D Embeddings**: `all-MiniLM-L6-v2` (English) and `ruri-v3-70m` (Japanese) served via `SentenceTransformer` on `inference` (`POST /text/embeddings`) and indexed in PostgreSQL with `pgvector`.
- **Hybrid Retrieval & MMR Re-ranking**: `apigw/services/search_service.py` queries nearest neighbors using `pgvector` L2 distance (`<->`), deduplicates by `target_text`, and applies **Maximal Marginal Relevance (MMR)** to balance relevance and diversity, alongside PostgreSQL Full-Text Search (`FTS`).
- **Online Session Recommendation**: `apigw/services/session_profile_service.py` maintains an incremental Rocchio-style user interest vector updated in $O(1)$ on `ADD` and `LISTEN` interactions to surface relevant public bricks.

### 4. Local LLM Tutoring & Explanations
- **Streaming Chat Tutor**: `apigw/services/chat_service.py` streams responses from a local **Ollama** instance (`gemma3:270m-it-qat`) with conversation history persisted in Redis (`3600s` sliding TTL).
- **Structured Vocabulary Explanations**: `apigw/services/explanation_service.py` generates XML-constrained definitions and example sentences with iterative difficulty simplification tailored to the learner's vocabulary familiarity.

---

## End-to-End Data Engineering Pipeline

To bootstrap real-world listening and shadowing content, the system includes a custom curated dataset of **10,232 short audio sentences** (`apigw/bricks-metadata.csv`) built through a multi-stage data pipeline:
- **Automated Acquisition & Segmentation**: Web scraping and downloading of YouTube audio/subtitles, sliced into sentence-level `.wav` clips keyed by `<video_id>_sentence_<index>.wav`.
- **Multi-Stage Iterative Cleaning & Enrichment**: Deduplication, length/quality filtering, Vietnamese translation pairing, CEFR level classification (`A1`–`C2`), `word`/`sentence` categorization, and lesson/island clustering (`lesson_id`, `match_count`, `no_conflict_match_count`).
- **Production Seeding & Object Storage**: Seeded into PostgreSQL (`apigw/database/dbconfig.py`) with media assets served from S3-compatible object storage.

---

## Backend Architecture & MLOps

- **Authentication & Security**: JWT access tokens (`pyjwt`) with Argon2 password hashing (`pwdlib[argon2]`), OTP email verification (`fastapi-mail`), and strict HTTP security headers (`Strict-Transport-Security`, `X-Frame-Options`, `X-Content-Type-Options`, `Permissions-Policy` scoped to microphone access, and production `Content-Security-Policy`).
- **Cloudflare Integration**: Production traffic is routed through Cloudflare (edge TLS termination, DNS, and `static.cloudflareinsights.com` analytics permitted via CSP).
- **Containerized Deployment**: Orchestrated via `docker-compose.yml` across four services (`apigw`, `inference`, `database`, `catch_db` Redis) with `uv` lockfile-pinned builds (`uv sync --frozen --no-dev`), pre-baked ML weights/Ollama models in the inference image, and shared log volumes.

---

## Tech Stack

| Layer | Technologies |
| :--- | :--- |
| **API & Backend** | Python 3.12, FastAPI, SQLAlchemy 2.0, Pydantic v2, Alembic, APScheduler, `uv` |
| **ML & Speech** | PyTorch, TorchAudio (Wav2Vec2 + custom LoRA), Hugging Face Transformers (`distil-whisper-small.en`), ReazonSpeech (`k2-asr`), Kokoro-82M, SentenceTransformers (`all-MiniLM-L6-v2`, `ruri-v3-70m`), Ollama (`gemma3:270m-it-qat`), FSRS |
| **NLP & Audio** | `ffmpeg`, `phonemizer` (`espeak-ng`), `fastdtw`, `spacy`, `nltk`, `pykakasi`, `pyenchant`, `wordfreq` |
| **Data & Storage** | PostgreSQL + `pgvector`, Redis (`fakeredis` fallback), S3-compatible storage (`boto3`), Pandas, NumPy |
| **Infra & Edge** | Docker, Docker Compose, Cloudflare (TLS / Routing / Insights) |

---

## Repository Structure

```text
lisenare/
├── apigw/                  # API Gateway (auth, CRUD, FSRS scheduling, vector search, S3/Redis caching)
│   ├── database/           # SQLAlchemy 2.0 models, pgvector schema, DB seeding
│   ├── routers/            # FastAPI route handlers
│   ├── services/           # Business logic, search/MMR, FSRS, chat, media cache
│   ├── schemas/            # Pydantic v2 request/response schemas
│   ├── shared_schemas/     # Shared contracts synced with inference
│   ├── bricks-metadata.csv # Curated 10,232-sentence YouTube audio dataset
│   └── tests/              # Pytest test suite
├── inference/              # ML Inference Service (STT, TTS, Forced Alignment, Embeddings, FSRS Optimizer)
│   ├── cv_finetune/        # Custom LoRA linear layers & Wav2Vec2 adapter loader
│   ├── routers/            # /audio, /text, /fsrs endpoints
│   ├── services/           # Model inference pipelines
│   └── shared_schemas/     # Shared contracts synced with apigw
├── docker-compose.yml      # Production multi-container orchestration
└── docker-compose.dev.yml  # Local dev infrastructure (Postgres + Redis)
```