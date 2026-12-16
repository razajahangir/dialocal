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

Dialocal answers a phone extension on your own machine. English only. One call at a time. Docker Compose. No external AI API, and call audio is not saved.

Dial **600** from a softphone on the same LAN. Extension **601** is Asterisk's echo, for checking the phone itself.

## Start

```bash
cp .env.example .env          # set HOST_LAN_IP (hostname -I)
./scripts/setup-env.sh        # fills an empty SIP password, RAG key, and database password
docker compose --profile setup run --rm llm-download
docker compose up -d --build
curl -s localhost:8080/health
```

The first start also downloads Whisper and Kokoro. After that, they load from disk.

**Phone:** Zoiper or Linphone, UDP, server `HOST_LAN_IP`, port 5060, user `1001`, password from `SIP_PASSWORD`. Codecs PCMU or PCMA. Turn STUN, ICE, and SRTP off.

If the firewall is on:

```bash
sudo ufw allow from 192.168.1.0/24 to any port 5060 proto udp
sudo ufw allow from 192.168.1.0/24 to any port 10000:10099 proto udp
```

## What a call does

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

On a GTX 1650 (4 GB), temperature 0: **71%** of 77 golden questions, and about **4 seconds** to the first spoken word. Details are in [eval/benchmarks/qwen3-4b-q4-rerank-setups.md](eval/benchmarks/qwen3-4b-q4-rerank-setups.md).

## Limits

- A second caller hears that all lines are busy, then the call hangs up.
- SIP is cleartext on the LAN. SRTP is off.
- English only.
- The knowledge base is trusted. The assistant can say back what you upload.

## Knowledge base

Dialocal pulls [RagFerret](https://github.com/razajahangir/ragferret) as `RAG_IMAGE` (default `ghcr.io/razajahangir/ragferret:1`).

```bash
docker compose --profile setup run --rm rag-prefetch   # once: embedding model and reranker
docker compose up -d rag-db rag-service
curl -s 127.0.0.1:8090/health/ready
```

Sample clinic documents and the load commands are in [knowledge-base/](knowledge-base/README.md). Set `RAG_URL=` (empty) to answer with no documents.

To build the sibling checkout instead of pulling:

```bash
docker compose -f docker-compose.yml -f docker-compose.build.yml build rag-service
docker compose up -d rag-service
```

To upgrade, change the `RAG_IMAGE` tag, then:

```bash
docker compose pull rag-service
docker compose up -d rag-service
```

Re-run the golden sets at temperature 0 afterward. Setup C is `RAG_RERANKER=local`, `RAG_RERANK_MIN_SCORE=0.1`, and `RAG_RERANK_MIN_KEEP=2`. The published score is 55/77.

```bash
docker compose run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v ./eval:/srv/eval voice-tests \
    python eval/run_golden.py eval/golden/v1/golden_questions.csv eval/results/v1-check
docker compose run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v ./eval:/srv/eval voice-tests \
    python eval/run_golden.py eval/golden/v2/golden_questions_v2.csv eval/results/v2-check
python3 eval/score_runs.py score eval/results/v1-answer-grades.csv v1=v1-check
python3 eval/score_runs.py score eval/results/v2-answer-grades.csv v2=v2-check
```

New answer wordings have to be graded into the CSV files before `score` accepts them. `eval/score_runs.py todo` lists those.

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

The square icon is [docs/dialocal-icon.png](docs/dialocal-icon.png). The wordmark for light and dark pages is [docs/dialocal-logo-light.png](docs/dialocal-logo-light.png) and [docs/dialocal-logo-dark.png](docs/dialocal-logo-dark.png).
