# Installer lessons (from manual fresh-install test run)

These pain points are wired into `./install.sh` (also the file you host for `curl | bash` — see [WEB_INSTALL.md](WEB_INSTALL.md)). Keep this note as the rationale.

| # | Problem | Installer behavior |
|---|---|---|
| 1 | New `RAG_DB_PASSWORD` vs surviving `rag-db-data` volume → auth failed | Before generating a password, detect `dialocal_rag-db-data`. Ask keep (ALTER USER) or reset (drop that volume only). `setup-env.sh` refuses blind generation when the volume exists. |
| 2 | Blank `HOST_LAN_IP` | Auto-detect first `192.168.*` / `10.*` from `hostname -I`; prompt if several. |
| 3 | `voice-service` / `asterisk` not published | `docker compose build voice-service asterisk` before first `up`. |
| 4 | Hidden `--profile setup` downloads | Runs `llm-download` then `rag-prefetch` automatically. |
| 5 | Jargon (`build` vs `pull`, `--profile`, `--rm`) | Plain-English line before each step. |
| 6 | UFW blocking RTP → silent audio | Opens SIP + RTP UDP for the LAN `/24` when UFW is active; warns if sudo fails. |
| 7 | No “is it working?” step | Ends with `scripts/doctor.sh` + Zoiper dial prompt. |
| 8 | Re-run must not reset Zoiper / re-download | Never overwrites non-empty `.env` values; model volumes skip if files exist. |
| Bonus | Swap LLM without full reinstall | `./install.sh --reconfigure` |
| 9 | Which model / will it fit the GPU? | Detects VRAM via `nvidia-smi`, recommends 4B (≥~3.5 GB) or 1.7B (tighter), asks before download. |
| 10 | Firewall surprise after long setup | Preflight UFW check before builds; offers to open SIP/RTP; warns if blocked. |
| 11 | “It’s up but calls don’t work” | End report lists blockers (GPU toolkit, llm health, rag_ok, UFW, empty KB) with fix commands. |
