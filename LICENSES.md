# Third-party licenses

Dialocal's own code is MIT ([LICENSE](LICENSE)). The pieces below are not.

Versions for the Python packages were read from each service's `uv.lock` and from the installed package metadata: RagFerret on 2026-12-10, voice-service on 2026-12-16. Model licenses are the ones published with those models. Re-check both when you upgrade. Model weights are downloaded at runtime into gitignored directories (`models/`, and `models/` in the RagFerret checkout) and are not part of this tree.

## Copyleft boundary

| Component | License | Where it runs |
|---|---|---|
| Asterisk (Ubuntu 24.04 `asterisk` / `asterisk-modules`) | GPL-2.0 | Its own container. Dialocal's Python does not link it. AudioSocket is a socket between the containers. |
| phonemizer 3.6.0 | GPL-3.0-or-later | Inside the voice-service process (pulled in by kokoro-onnx) |
| espeak-ng, via espeakng-loader 0.2.4 | GPL-3.0-or-later for the bundled library | Inside the voice-service process. The loader's own metadata declares no license; it ships `libespeak-ng` and espeak-ng data, and espeak-ng is GPL-3.0-or-later |
| soxr 1.2.0 (python-soxr, bundles libsoxr) | LGPL-2.1-or-later | Inside the voice-service process (sample-rate conversion) |

Distributing the voice-service image, or any build that includes those libraries, carries the GPL-3.0-or-later and LGPL-2.1-or-later terms for those components. Asterisk's GPL-2.0 terms apply to the Asterisk container.

RagFerret's runtime has no GPL or LGPL. Its only non-permissive licenses are MPL-2.0 (`certifi`, `tqdm`), which is file-level copyleft. The package tables are in `../ragferret/LICENSES.md`.

## Models

None of these weights are committed.

| Component | License | Source | Used for |
|---|---|---|---|
| Qwen3-4B | Apache-2.0 | Default download is `unsloth/Qwen3-4B-GGUF`, file `Qwen3-4B-Q4_K_M.gguf` | The phone model's answers, served by llama.cpp |
| Whisper `small` | MIT | faster-whisper / Systran conversion of OpenAI Whisper | Speech to text |
| Silero VAD (`silero_vad_v6.onnx`) | MIT | Bundled by faster-whisper; upstream [snakers4/silero-vad](https://github.com/snakers4/silero-vad) | End-of-speech detection |
| Kokoro-82M | Apache-2.0 | [kokoro-onnx model-files-v1.0](https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/) (`kokoro-v1.0.int8.onnx`, `voices-v1.0.bin`) | Text to speech |
| BGE-M3 | MIT | [BAAI/bge-m3](https://huggingface.co/BAAI/bge-m3) and the ONNX export [Xenova/bge-m3](https://huggingface.co/Xenova/bge-m3) | RagFerret embeddings |
| bge-reranker-base | MIT | Default [Xenova/bge-reranker-base](https://huggingface.co/Xenova/bge-reranker-base); upstream BAAI. Optional `onnx-community/bge-reranker-v2-m3-ONNX` is the same family | Optional RagFerret rerank. Off unless configured |

If you redistribute a model file, keep the notice from that model's card.

## Container images

| Image | License | Notes |
|---|---|---|
| `ubuntu:24.04` plus the Asterisk packages | GPL-2.0 for Asterisk; Ubuntu packages under their own licenses | `asterisk/Dockerfile`. Separate container |
| `python:3.12-slim` | PSF-2.0 for Python; Debian packages under their own licenses | Base of the voice-service and RagFerret images |
| `ghcr.io/astral-sh/uv` | MIT OR Apache-2.0 | Build stage only |
| `ghcr.io/ggml-org/llama.cpp:server-cuda` | MIT for llama.cpp | The CUDA runtime in that image is under NVIDIA's license |
| `pgvector/pgvector:pg17` | PostgreSQL License | Database. Internal network only |

## voice-service Python packages

Direct dependencies, from `voice-service/uv.lock`:

| Package | Version | License | Used for |
|---|---|---|---|
| fastapi | 0.165.2 | MIT | Health HTTP API |
| uvicorn | 0.56.0 | BSD-3-Clause | ASGI server |
| pydantic-settings | 2.16.4 | MIT | Configuration |
| faster-whisper | 1.2.1 | MIT | Speech to text |
| numpy | 2.5.5 | BSD-3-Clause, plus bundled 0BSD, MIT, Zlib, and CC0-1.0 | Audio arrays |
| soxr | 1.2.0 | LGPL-2.1-or-later | Resampling to 8 kHz |
| onnxruntime | 1.32.0 | MIT | Kokoro inference |
| httpx | 0.29.0 | BSD-3-Clause | LLM and RagFerret clients |
| kokoro-onnx | 0.6.1 | MIT | Kokoro runtime. Its `LICENSE` is Copyright (c) 2025 github.com/thewh1teagle |

Transitive dependencies installed on Linux. `colorama` is a Windows-only extra and is not installed here. `httpx2-jsfetch` is emscripten-only.

| Package | Version | License |
|---|---|---|
| annotated-doc | 0.0.7 | MIT |
| annotated-types | 0.8.0 | MIT |
| anyio | 4.16.0 | MIT |
| attrs | 26.1.0 | MIT |
| av | 19.0.2 | BSD-3-Clause |
| certifi | 2026.11.20 | MPL-2.0 |
| click | 8.5.1 | BSD-3-Clause |
| cloudpickle | 3.1.3 | BSD-3-Clause |
| ctranslate2 | 4.9.2 | MIT |
| dlinfo | 2.0.0 | MIT |
| espeakng-loader | 0.2.4 | No license declared in metadata; bundled espeak-ng is GPL-3.0-or-later |
| filelock | 4.3.3 | MIT |
| flatbuffers | 25.12.19 | Apache-2.0 |
| fsspec | 2026.9.0 | BSD-3-Clause |
| h11 | 0.16.0 | MIT |
| hf-xet | 1.8.0 | Apache-2.0 |
| httpcore | 1.0.9 | BSD-3-Clause |
| httpcore2 | 2.18.1 | BSD-3-Clause |
| httpx2 | 2.18.1 | BSD-3-Clause |
| huggingface_hub | 2.6.0 | Apache-2.0 |
| idna | 3.21 | BSD-3-Clause |
| joblib | 1.6.0 | BSD-3-Clause |
| opentelemetry-api | 1.46.1 | Apache-2.0 |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause |
| phonemizer | 3.6.0 | GPL-3.0-or-later |
| protobuf | 7.36.2 | BSD-3-Clause |
| pydantic | 2.14.4 | MIT |
| pydantic_core | 2.50.5 | MIT |
| python-dotenv | 1.2.4 | BSD-3-Clause |
| PyYAML | 6.0.4 | MIT |
| starlette | 1.10.0 | BSD-3-Clause |
| tokenizers | 0.23.3 | Apache-2.0 |
| tqdm | 4.70.1 | MPL-2.0 AND MIT |
| truststore | 0.10.5 | MIT |
| typing_extensions | 4.16.0 | PSF-2.0 |
| typing-inspection | 0.4.5 | MIT |

Development only (not in the runtime image): pytest 9.2.0 (MIT), pluggy 1.7.0 (MIT), iniconfig 2.3.1 (MIT), Pygments 2.21.0 (BSD-2-Clause).

## RagFerret Python packages

The direct and transitive lists, with versions, are in the sibling project at `../ragferret/LICENSES.md`. They are a separate lockfile. fastapi, hf-xet, protobuf, and filelock are not the same versions as in voice-service, so the two tables stay separate.
