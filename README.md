<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/dialocal-logo-dark.png">
    <img alt="Dialocal. Your phone line, answered by AI that never leaves your server." src="docs/dialocal-logo-light.png" width="720">
  </picture>
</p>

<p align="center">
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-f97316"></a>
  <a href="voice-service/pyproject.toml"><img alt="Python 3.12" src="https://img.shields.io/badge/python-3.12-3776AB"></a>
  <a href="https://github.com/razajahangir/dialocal/actions/workflows/test.yml"><img alt="Test status" src="https://img.shields.io/github/actions/workflow/status/razajahangir/dialocal/test.yml?branch=main&label=tests"></a>
  <a href="https://github.com/razajahangir/ragferret"><img alt="Knowledge base: RagFerret" src="https://img.shields.io/badge/knowledge%20base-RagFerret-111111"></a>
</p>

Dialocal answers a phone extension on your own machine. English only. One call at a time by default (`MAX_CONCURRENT_CALLS` in `.env` raises it). Docker Compose. No external AI API, and call audio is not saved.

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/razajahangir/dialocal/main/install.sh | bash
```

Needs Docker (Compose v2), git, python3, curl, and an NVIDIA GPU with the Container Toolkit. The script clones into `~/dialocal`, picks an LLM for your GPU, opens SIP/RTP firewall rules when it can, builds local images, downloads models once, starts the stack, and runs a health check. Re-runs keep existing `.env` secrets and model volumes.

Already cloned? `./install.sh` · later: `./install.sh --doctor` · swap model: `./install.sh --reconfigure` · site hosting: [docs/WEB_INSTALL.md](docs/WEB_INSTALL.md).

Dial **600** from a softphone on the same LAN (UDP). Extension **601** is Asterisk echo. Zoiper/Linphone: server `HOST_LAN_IP`, port 5060, user `1001`, password `SIP_PASSWORD` in `.env`. Codecs PCMU or PCMA. STUN, ICE, and SRTP off.

The first start also downloads Whisper and Kokoro. After that, they load from disk.

## What a call does

<p align="center">
  <img alt="Dialocal architecture. Listen: the caller dials 600, Asterisk takes the call, Silero VAD detects speech, Whisper turns it into text. Answer: RagFerret searches your documents, Qwen3 4B on llama.cpp writes the reply, Kokoro speaks it, and the caller hears it." src="docs/dialocal-architecture.svg" width="900">
</p>

```
Softphone  --SIP-->  Asterisk  --AudioSocket-->  voice-service
                                                    |
                    listen  ->  transcribe  ->  search your docs  ->  answer  ->  speak
```

| Piece | Job |
|---|---|
| Asterisk | SIP on your LAN address. **600** is the assistant. **601** is echo. |
| voice-service | One call pipeline: VAD, Whisper, search, the model, Kokoro. Health check on 127.0.0.1:8080. |
| llama.cpp | Qwen3 4B, on the GPU. Not published to the network. |
| [RagFerret](https://github.com/razajahangir/ragferret) | Finds passages in your documents. Compose service name stays `rag-service`. |
| Postgres | Stores those documents. Not published to the network. |

On a GTX 1650 (4 GB), Qwen3-4B Q4 at temperature 0 got **71%** of 77 golden questions right (55 of 77, asked as text, reranker setup C). See the [full results](https://github.com/razajahangir/dialocal/blob/1b5081d/eval/benchmarks/qwen3-4b-q4-rerank-setups.md). In 77 test calls, the first spoken word came [about 4.6 seconds after the caller stopped](https://github.com/razajahangir/dialocal/blob/1b5081d/eval/benchmarks/qwen3-4b-q4-text-vs-call.md) (median). To test your own setup, use [llm-evals](https://github.com/razajahangir/llm-evals), a general test kit.

## Limits

- One call at a time by default. A second caller hears that all lines are busy, then the call hangs up. To allow more, raise `MAX_CONCURRENT_CALLS` in `.env`.
- With more than one call, replies may wait for each other. Speech to text and text to speech each handle one job at a time, and so does the model by default. `LLM_PARALLEL` adds model slots, but they share `LLM_CTX_SIZE`.
- SIP is cleartext on the LAN. SRTP is off.
- English only.
- The knowledge base is trusted. The assistant can say back what you upload.

## Knowledge base

Dialocal pulls [RagFerret](https://github.com/razajahangir/ragferret) as `RAG_IMAGE` (default `ghcr.io/razajahangir/ragferret:1`). Upload **your** documents; nothing is preloaded.

```bash
# After install (rag-service healthy), create a collection matching RAG_COLLECTION in .env (default: docs):
curl -s -XPOST 127.0.0.1:8090/collections \
  -H "Authorization: Bearer $RAG_API_KEY" -H 'content-type: application/json' \
  -d '{"name": "docs", "fts_language": "english"}'
curl -s -XPOST 127.0.0.1:8090/collections/docs/documents \
  -H "Authorization: Bearer $RAG_API_KEY" \
  -F files=@your-policy.md -F files=@your-faq.md
```

Set `RAG_URL=` (empty) to answer with no documents.

To build the sibling RagFerret checkout instead of pulling:

```bash
docker compose -f docker-compose.yml -f docker-compose.build.yml build rag-service
docker compose up -d rag-service
```

To upgrade, change the `RAG_IMAGE` tag, then:

```bash
docker compose pull rag-service
docker compose up -d rag-service
```

## System prompt

The assistant's instructions are in `voice-service/prompts/system_prompt.txt`. To use your own:

```bash
cp voice-service/prompts/system_prompt.txt voice-service/prompts/my_prompt.local.txt   # git ignores *.local.txt
# edit it, then set LLM_SYSTEM_PROMPT_FILE=my_prompt.local.txt in .env
docker compose up -d voice-service
```

After later edits to the file, run `docker compose restart voice-service`. Keep the parts about short spoken replies, the reference information and `[interrupted by the caller]`; the call pipeline relies on them. A longer prompt uses up more of `LLM_CTX_SIZE`.

## How a turn works

Speech starts after 250 ms above the VAD threshold and ends after 400 ms of silence. A short follow-up, four words or fewer, is searched together with the previous caller turn ("and on Sundays?").

The top 3 passages go into that turn's user message only. If search is down or slower than 0.8 s, the turn is answered without them.

The reply is spoken sentence by sentence while the model is still writing. History stays in memory for the call, up to 8 exchanges.

If the caller talks for 250 ms during playback, the assistant stops in the same audio frame. Coughs are ignored. The first 300 ms of playback ignores the VAD, so line echo does not cut the reply off.

| File | Role |
|---|---|
| `audiosocket.py` | AudioSocket frame format |
| `session.py` | One task per call: turns, replies, barge-in, playback |
| `vad.py` | Silero VAD and the turn detector |
| `stt.py` | Whisper, English only |
| `rag.py` | RagFerret `/search`. It never raises. |
| `llm.py` | Streaming llama.cpp client |
| `sentences.py` | Splits the stream into sentences |
| `tts.py` | Kokoro, then 8 kHz frames |
| `config.py` | Settings from `.env` |

## Logs

Each turn is one line per stage, prefixed with the call id, so `grep "7631725f t1"` shows that turn:

```
[7631725f t1] stt      1602 ms | whisper=1144ms audio=1920ms lang=en detected=off text="…"
[7631725f t1] rag        37 ms | hits=3 mode=hybrid server[embed=20 vector_search=5 keyword_search=11 …]
[7631725f t1] reply    3220 ms | lang=en finish=stop text="…"
[7631725f t1] latency  3831 ms | first audio 3831 ms after caller stopped
[7631725f t1] totals   6993 ms | llm=1394ms tokens=21 prompt_cached=0
```

`latency` is the wait until the first word. The parts add up to that total. Transcript text is logged only when `LOG_TRANSCRIPTS=true`. The default is false, and then only the length is logged. DTMF digits are never logged.

```bash
docker compose logs -f voice-service | grep -E "\] (stt|rag|reply|latency|totals)"
```

If `barge-in` lines appear when nobody spoke, try a headset first, then one of `BARGE_IN_GRACE_MS=600`, `BARGE_IN_MIN_SPEECH_MS=400`, `VAD_THRESHOLD=0.65`, or `BARGE_IN_ENABLED=false`. Apply each with `docker compose up -d voice-service`.

## Tests

```bash
cd voice-service && uv run pytest -q
docker compose --profile test run --rm voice-tests
```

The English clips in `voice-service/tests/fixtures/` are synthetic.

## When something is quiet

- **The phone will not register.** Check the IP, UDP, and the firewall. Then `docker compose logs asterisk`.
- **601 works and 600 is silent.** The voice service is the place to look. Find `call start` and `call end` in its logs.
- **601 is silent too.** RTP or the firewall (UDP 10000–10099), or the phone is using STUN or another codec.
- `docker compose exec asterisk asterisk -rx "pjsip show contacts"` shows whether the phone is registered.

## Privacy

Caller and TTS audio stay in memory for the turn. History is dropped when the call ends. Asterisk call-detail files are off. Model telemetry is off. The `models` volume is the only thing kept on disk.

## License

MIT. See [LICENSE](LICENSE). Other code, models, and the Asterisk container are listed in [LICENSES.md](LICENSES.md). How to run it, and how to report a vulnerability, is in [SECURITY.md](SECURITY.md).

Built by [Raza Jahangir](https://razajahangir.dev/). Read the [project write-up](https://razajahangir.dev/work/dialocal/).
