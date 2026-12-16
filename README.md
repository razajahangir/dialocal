# Dialocal

Dialocal is an on-prem English phone assistant. It answers one call at a time on a single machine, in Docker Compose, with no external AI APIs. Call audio is not stored.

![Demo: a call to extension 600](docs/demo.gif)

That picture is a placeholder. A short recording of a call to extension 600 goes in `docs/demo.gif`.

## Architecture

```
Softphone ──SIP/RTP (G.711)──► Asterisk ──AudioSocket (8 kHz slin, 20 ms frames)──► voice-service
                                                                                         │
   Silero VAD → Faster-Whisper small (CPU) → knowledge-base search (RagFerret)           │
   → Qwen3 4B Q4 on llama.cpp (GPU, streamed) → sentence splitter → Kokoro TTS (CPU)     │
   → 8 kHz frames back to the caller ◄───────────────────────────────────────────────────┘
```

| Service | What it does | Network |
|---|---|---|
| `asterisk` | SIP PBX. Extension **600** is the assistant; **601** is Asterisk's own echo, for checking SIP/RTP alone | host: UDP 5060, UDP 10000–10099 |
| `voice-service` | Python asyncio: AudioSocket server + `GET /health` | 127.0.0.1:9092, 127.0.0.1:8080; `rag-api` (internal) to reach `rag-service` |
| `llm` | llama.cpp server, all layers on the GPU | internal `llm-net` only, no ports, no internet |
| `rag-service` | RagFerret: upload documents, hybrid search (BGE-M3 + pgvector + full text). Searched once per caller turn | 127.0.0.1:8090; `rag-net`, `rag-api` (internal) |
| `rag-db` | PostgreSQL 17 + pgvector for RagFerret | internal `rag-net` only, no ports, no internet |

## Benchmark

Measured with Qwen3-4B Q4 at temperature 0 and reranker setup C, on a GTX 1650 with 4 GB:

- **71%** of 77 golden questions (55 correct). The sets and the comparison are in [eval/benchmarks/qwen3-4b-q4-rerank-setups.md](eval/benchmarks/qwen3-4b-q4-rerank-setups.md).
- About **4 seconds** from the end of the caller's sentence to the first spoken word.

## Limitations

- One call at a time. A further caller hears that all lines are busy, then the call hangs up.
- SIP is cleartext on the LAN, and SRTP is off.
- English only.
- The knowledge base is trusted. Text uploaded to it is context the assistant can say back.

## Running it

```bash
cp .env.example .env        # set HOST_LAN_IP (hostname -I)
./scripts/setup-env.sh      # fills empty SIP_PASSWORD, RAG_API_KEY and RAG_DB_PASSWORD
docker compose --profile setup run --rm llm-download   # once: the LLM model (~2.5 GB; needs ~3.1 of the GPU's 4 GB free)
docker compose up -d --build
curl -s localhost:8080/health
docker compose logs -f voice-service
```

The first start also downloads Whisper (~465 MB) and Kokoro into the `models` volume. After that, everything loads from disk.

If the firewall is on, allow the softphone in from your LAN:

```bash
sudo ufw allow from 192.168.1.0/24 to any port 5060 proto udp
sudo ufw allow from 192.168.1.0/24 to any port 10000:10099 proto udp
```

**Softphone (Zoiper / Linphone):** server `HOST_LAN_IP`, port 5060 over **UDP**, user `1001`, password `SIP_PASSWORD`, codecs PCMU/PCMA. Turn STUN, ICE and SRTP off. Dial **600**. Asterisk listens for SIP only on `HOST_LAN_IP`, and accepts registrations from `SIP_ALLOW_CIDR` (empty means the /24 of that address, so a Zoiper on the same LAN still registers).

### Knowledge base (RAG)

The knowledge base is [RagFerret](https://github.com/razajahangir/ragferret), the image named by `RAG_IMAGE` (default `ghcr.io/razajahangir/ragferret:1`). Dialocal talks to it over HTTP. The Compose service stays `rag-service` (`RAG_URL=http://rag-service:8080`). A checkout for local builds lives at `../ragferret`; its API is `docs/api.md` in that checkout.

```bash
docker compose --profile setup run --rm rag-prefetch   # once: BGE-M3 ONNX model (~590 MB) + reranker (~280 MB)
docker compose up -d rag-db rag-service
curl -s 127.0.0.1:8090/health/ready                     # API docs: http://127.0.0.1:8090/docs
docker compose --profile test run --rm rag-tests        # tests (own "rag_test" database, no internet)
```

`RAG_DB_PASSWORD` must be set in `.env`. The other `RAG_*` settings are in `.env.example`.

To build the sibling checkout and tag it as `RAG_IMAGE` instead of pulling:

```bash
docker compose -f docker-compose.yml -f docker-compose.build.yml build rag-service
docker compose up -d rag-service
```

### Upgrading RagFerret

1. Change the tag on `RAG_IMAGE` in `.env`, for example `ghcr.io/razajahangir/ragferret:1.1.0`.
2. Pull that image and restart the service:

```bash
docker compose pull rag-service
docker compose up -d rag-service
```

3. Run both golden sets at temperature 0. Setup C is `RAG_RERANKER=local`, `RAG_RERANK_MIN_SCORE=0.1`, and `RAG_RERANK_MIN_KEEP=2`. The published score is 55/77.

```bash
docker compose run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v ./eval:/srv/eval voice-tests \
    python eval/run_golden.py eval/golden/v1/golden_questions.csv eval/results/v1-check
docker compose run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v ./eval:/srv/eval voice-tests \
    python eval/run_golden.py eval/golden/v2/golden_questions_v2.csv eval/results/v2-check
python3 eval/score_runs.py score eval/results/v1-answer-grades.csv v1=v1-check
python3 eval/score_runs.py score eval/results/v2-answer-grades.csv v2=v2-check
```

New answer wordings have to be graded into the CSV files before `score` will accept them. `eval/score_runs.py todo` lists those.

Calls search the `RAG_COLLECTION` collection (default `clinic`). Sample documents and the commands to load them are in [knowledge-base/](knowledge-base/README.md). Set `RAG_URL=` (empty) to turn the knowledge base off.

## How a call works (`voice-service/app/`)

| File | Role |
|---|---|
| `audiosocket.py` | AudioSocket frame format |
| `session.py` | `CallManager` (one task per call) and `CallPipeline` (turns, replies, barge-in, paced playback) |
| `vad.py` | Silero VAD stream and the turn detector |
| `stt.py` | Whisper, English only (language detection is off) |
| `rag.py` | RagFerret `/search` client: passages for the turn's prompt, never raises |
| `llm.py` | Streaming llama.cpp client, `<think>` filter, per-call history |
| `sentences.py` | Splits streamed text into sentences (EN/ES rules) and strips markdown/emoji |
| `tts.py` | Kokoro synthesis and conversion to 8 kHz 20 ms frames |
| `config.py` | All settings (environment variables, see `.env.example`) |

- **Turns:** speech starts after 250 ms above the VAD threshold, and the turn ends after 400 ms of silence. 300 ms of pre-roll is kept so the first syllable isn't lost.
- **Language:** English only. Every turn is transcribed as English and the assistant replies in English.
- **Knowledge base:** after each transcribed turn, RagFerret `/search` runs on the caller's words (a turn of 4 words or fewer also includes the previous caller turn, so "and on Sundays?" still finds the opening hours). The top 3 passages go into that turn's user message only, never the system prompt or history. The system prompt tells the LLM to answer company questions only from them. If RagFerret is down or slower than 0.8 s, the turn is answered without it.
- **Replies:** the reply is split into sentences as it streams, so the first sentence is synthesised and playing while the LLM is still writing. TTS works at most 3 s ahead of playback.
- **History:** kept per call, in memory, up to 8 exchanges. Past that, the oldest half is dropped in one go, so llama.cpp can keep reusing its prompt cache.
- **Barge-in:** 250 ms of caller speech while the assistant is talking stops playback in the same 20 ms frame and cancels the LLM stream. Only the sentences actually heard go into the history, marked `[interrupted by the caller]`. If the caller keeps talking before hearing anything, both parts are answered as one turn. Shorter sounds (coughs, "mm") are ignored. For 300 ms after playback starts, the VAD is ignored so line echo can't interrupt.
- **Failures:** if the LLM is down, the caller hears a short spoken apology instead of silence.

### Logs

Every turn logs one line per stage, prefixed `[<call id> t<turn>]`, so `grep "7631725f t1"` shows one turn:

```
[7631725f t1] stt      1602 ms | whisper=1144ms audio=1920ms lang=en detected=off text="…"
[7631725f t1] rag        37 ms | hits=3 mode=hybrid server[embed=20 vector_search=5 keyword_search=11 …] | hours.md > Opening hours (0.033) ; …
[7631725f t1] reply    3220 ms | lang=en finish=stop text="…"
[7631725f t1] latency  3831 ms | first audio 3831 ms after caller stopped = stt 1602 + rag 37 + llm_first_token 1145 + llm_first_sentence 249 + tts_first_sentence 798 + playback_start 1
[7631725f t1] totals   6993 ms | llm=1394ms tokens=21 prompt_new=354 prompt_cached=0 prefill=1135ms gen=254ms | tts=798ms sentences=1 | playback=3162ms
barge-in   uuid=… turn=3 phase=playing speech_to_stop_ms=262 frames_flushed=122
call end   uuid=… reason=asterisk_closed duration=48.2s turns=4 replies=3 barge_ins=1 turns_ignored=0
```

- The number after the stage name is ms after the caller stopped speaking (for `stt`: including the wait for the end-of-turn silence; `rag`: the search's own time).
- `latency` is what the caller waits for the first word, split stage by stage; the parts add up to the total.
- `totals`: `prompt_new` / `prompt_cached` / `prefill` come from llama.cpp and show what the knowledge-base passages cost.
- `rag … FAILED` means that turn was answered without the knowledge base; `rag - off` means `RAG_URL` is empty.
- Text appears only while `LOG_TRANSCRIPTS=true` (the default is false); otherwise only its length is logged.

Follow the stages live: `docker compose logs -f voice-service | grep -E "\] (stt|rag|reply|latency|totals)"`

### If echo causes false interruptions

The symptom is `barge-in` lines when nobody spoke. Try these one at a time, then run `docker compose up -d voice-service`:

1. Use a headset, or turn on echo cancellation in the softphone.
2. `BARGE_IN_GRACE_MS=600`
3. `BARGE_IN_MIN_SPEECH_MS=400`
4. `VAD_THRESHOLD=0.65` (this also affects turn detection)
5. `BARGE_IN_ENABLED=false`

## Tests

```bash
cd voice-service && uv run pytest -q                  # everything that needs no model files
docker compose --profile test run --rm voice-tests    # also real Whisper, llama.cpp and Kokoro, with no internet access
```

The English clips in `voice-service/tests/fixtures/` are synthetic (espeak-ng, `make_fixtures.sh`).

## Troubleshooting

- **Registration fails:** check the IP, UDP transport and firewall, then `docker compose logs asterisk`.
- **601 works but 600 is silent:** the problem is in the voice service. Look for `call start` / `call end` in its logs.
- **601 is silent or one-way too:** the problem is RTP or the firewall (UDP 10000–10099), or the phone is using STUN or another codec.
- `docker compose exec asterisk asterisk -rx "pjsip show contacts"` shows whether the phone is registered.

## Privacy

- Caller and TTS audio exist only in memory while a turn is processed. Conversation history is dropped when the call ends.
- Logs hold UUIDs, timings and counters, plus text only while `LOG_TRANSCRIPTS=true` (local testing). DTMF digits are never logged.
- Asterisk CDR/CEL file logging is disabled, and onnxruntime and Hugging Face telemetry are off.
- Only model files are stored (the `models` volume).

## License and security

Dialocal is MIT ([LICENSE](LICENSE)). Third-party code, models, and the Asterisk container are listed in [LICENSES.md](LICENSES.md). How the defaults are meant to be run, and how to report a vulnerability, is in [SECURITY.md](SECURITY.md).
