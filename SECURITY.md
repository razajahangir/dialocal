# Security

Dialocal is a single-machine phone assistant. The defaults assume the host, the LAN, and the uploaded documents are trusted. They are not a substitute for putting the machine on a network you do not control.

## How it is meant to run

`./install.sh` (or `./scripts/setup-env.sh`) copies `.env.example` when `.env` is missing and fills an empty `SIP_PASSWORD`, `RAG_API_KEY`, and `RAG_DB_PASSWORD`. Existing non-empty values are never rotated on a re-run. If an old `dialocal_rag-db-data` volume exists while `RAG_DB_PASSWORD` is empty, `install.sh` asks whether to keep the data (ALTER password in-place) or drop that volume; `setup-env.sh` alone refuses to invent a mismatched password. `SIP_PASSWORD` has to be at least 12 characters. RagFerret exits on startup when `RAG_API_KEY` is empty, unless `RAG_ALLOW_NO_AUTH=true`. Leave that flag false.

voice-service (`8080`, `9092`) and the RagFerret container (Compose service `rag-service`, port `8090`) are published on `127.0.0.1` only. The LLM and Postgres stay on internal Docker networks and are not published. RagFerret checks the API key with a constant-time compare. `/health` stays open so a local probe can run without the key. Prefetch of the embedding model does not send the key.

SIP binds to `HOST_LAN_IP`, not `0.0.0.0`. The endpoint ACL `lan` permits `SIP_ALLOW_CIDR` and denies everything else. When `SIP_ALLOW_CIDR` is empty, the entrypoint uses the `/24` of `HOST_LAN_IP`. SIP is cleartext UDP, and SRTP is off. That is a known limit of this setup: keep the phone and the host on a LAN you trust, and leave STUN, ICE, and SRTP off on the softphone so media stays on that LAN.

`LOG_TRANSCRIPTS` defaults to false. Logs then keep UUIDs, timings, and counters. DTMF digits are not logged. Caller and TTS audio stay in memory for the turn and are not written to disk. Conversation history is dropped when the call ends.

`MAX_CONCURRENT_CALLS` defaults to 1. A call past that limit hears "All lines are busy." and is hung up. It never reaches the model.

Documents uploaded to RagFerret become context for the model. Upload only text you are willing to have spoken back on a call.

## Reporting a vulnerability

Tell the maintainer privately. Do not open a public issue that includes the details. This repository does not publish a security email. If it is hosted on GitHub, use a private security advisory.
