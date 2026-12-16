"""Service settings, read from environment variables (see .env.example)."""

from functools import lru_cache

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    # ---------- Servers ----------
    audiosocket_bind_host: str = "0.0.0.0"
    audiosocket_bind_port: int = 9092
    http_bind_host: str = "0.0.0.0"
    http_bind_port: int = 8080

    handshake_timeout_s: float = Field(default=5.0, gt=0)  # wait this long for Asterisk's UUID frame
    idle_timeout_s: float = Field(default=10.0, gt=0)  # hang up if Asterisk sends nothing for this long
    max_call_duration_s: float = Field(default=900.0, gt=0)
    max_concurrent_calls: int = Field(default=1, ge=1)  # further calls hear a busy line and hang up

    # ---------- VAD (Silero, 16 kHz) ----------
    vad_threshold: float = Field(default=0.5, gt=0, lt=1)  # speech starts at this probability, continues above it - 0.15
    vad_min_speech_ms: int = Field(default=250, ge=32)  # shorter sounds (clicks, coughs) are not a turn
    vad_end_silence_ms: int = Field(default=400, ge=96)  # silence that ends the caller's turn
    vad_preroll_ms: int = Field(default=300, ge=0)  # audio kept from before speech start (first syllable)
    vad_end_pad_ms: int = Field(default=150, ge=0)  # audio kept after the last speech
    vad_max_turn_s: float = Field(default=30.0, gt=1, le=30)  # forced turn end; <= one Whisper window

    # ---------- Barge-in (caller interrupts the assistant) ----------
    barge_in_enabled: bool = True
    barge_in_min_speech_ms: int = Field(default=250, ge=32)  # speech needed to interrupt
    barge_in_grace_ms: int = Field(default=300, ge=0)  # VAD ignored after playback starts (echo of our own voice)

    # ---------- STT (Faster-Whisper) ----------
    stt_model: str = "small"
    stt_device: str = "cpu"
    stt_compute_type: str = "int8"
    stt_cpu_threads: int = Field(default=4, ge=1)
    stt_beam_size: int = Field(default=1, ge=1)
    stt_model_dir: str = "/models/whisper"
    stt_allow_download: bool = True  # download once if missing; afterwards always loaded from disk
    # English only: detection is off, so every turn is transcribed as English. The detection code is
    # kept for a future second language (set STT_DETECT_LANGUAGE=true and STT_ALLOWED_LANGUAGES).
    stt_language: str = "en"
    stt_detect_language: bool = False
    stt_allowed_languages: str = "en"
    stt_language_min_prob: float = Field(default=0.7, ge=0, le=1)
    stt_no_speech_threshold: float = Field(default=0.6, ge=0, le=1)

    @property
    def stt_allowed_language_set(self) -> set[str]:
        return {x.strip() for x in self.stt_allowed_languages.split(",") if x.strip()} | {self.stt_language}

    # ---------- LLM (llama.cpp server, OpenAI-compatible API) ----------
    llm_base_url: str = "http://llm:8080/v1"
    llm_model_name: str = "qwen3-4b"
    llm_max_tokens: int = Field(default=150, ge=16)
    llm_temperature: float = 0.7  # Qwen3 non-thinking recommendations: 0.7 / 0.8 / 20
    llm_top_p: float = 0.8
    llm_top_k: int = 20
    llm_timeout_s: float = 30.0
    llm_max_history_turns: int = Field(default=8, ge=0)  # caller+assistant pairs kept per call
    llm_system_prompt: str = (
        "You are a friendly, helpful voice assistant talking with a caller on a live phone call; "
        "everything you write is spoken aloud. Help the caller with whatever they ask, and if a "
        "question is unclear, ask a short question back. Reply in one or two short spoken sentences, "
        "in English. Never use lists, markdown, emojis or symbols; say numbers, times and prices the "
        "way a person would say them. Pay attention to what the caller has told you earlier in this "
        "call, such as their name, and use it when they ask. If an earlier reply of yours ends with "
        "[interrupted by the caller], the caller only heard the words before that mark; never write "
        "that mark yourself. A caller message may start with a block of reference information, each "
        "passage headed by its source in brackets; the caller cannot see it. Answer the caller's "
        "questions only from that information, using only the parts that answer the question. The "
        "reference information is not about you: you do not belong to any company or person it "
        "describes, so never present yourself as working for one. For greetings, small talk or "
        "questions about who you are, ignore the reference information and answer briefly as a "
        "helpful voice assistant. If the "
        "answer is not there, or there is no block, say you don't have that information and ask if "
        "there is anything else you can help with. Never invent facts, and never mention the block, "
        "sources, documents or files."
    )

    # ---------- RAG (knowledge base: rag-service /search, once per caller turn) ----------
    rag_url: str = ""  # e.g. http://rag-service:8080; empty = knowledge base off
    rag_collection: str = "clinic"
    rag_api_key: SecretStr | None = None  # only if rag-service has RAG_API_KEY set
    rag_top_k: int = Field(default=3, ge=1, le=10)  # passages put into the prompt
    rag_timeout_s: float = Field(default=1.5, gt=0)  # slower than this: answer without the knowledge base (reranker ~0.4 s)
    rag_followup_words: int = Field(default=4, ge=0)  # shorter turns search with the previous caller turn too

    @field_validator("rag_api_key", mode="before")
    @classmethod
    def _empty_is_none(cls, v):
        """Docker Compose passes unset variables as "" (RAG_API_KEY: ${RAG_API_KEY:-})."""
        return v or None

    # ---------- TTS (Kokoro, CPU) ----------
    tts_voice_en: str = "af_heart"
    tts_speed: float = Field(default=1.0, gt=0.5, lt=2.0)
    tts_cpu_threads: int = Field(default=4, ge=1)
    tts_model_dir: str = "/models/tts"
    tts_kokoro_model_file: str = "kokoro-v1.0.int8.onnx"  # or kokoro-v1.0.onnx (fp32)
    tts_allow_download: bool = True
    tts_gain: float = Field(default=1.0, gt=0, le=4)
    tts_soft_split_chars: int = Field(default=100, ge=20)  # split long sentences at , ; : so speech starts sooner

    # ---------- Logging ----------
    log_transcripts: bool = False  # set LOG_TRANSCRIPTS=true to log caller/assistant text; else only lengths
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
