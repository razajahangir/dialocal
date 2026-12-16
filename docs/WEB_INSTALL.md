# Hosting the one-line installer

Works immediately from GitHub:

```bash
curl -fsSL https://raw.githubusercontent.com/razajahangir/dialocal/main/install.sh | bash
```

That script (this repo’s `install.sh`) clones `https://github.com/razajahangir/dialocal` into `~/dialocal` (or `$DIALOCAL_DIR`), then builds and starts the stack.

Optional brand URL (same pattern as [In-house AI](https://inhouse-ai.razajahangir.dev/install.sh)):

```bash
curl -fsSL https://dialocal.razajahangir.dev/install.sh | bash
```

## Publish the brand URL

1. Serve **this repo’s** `install.sh` at `https://dialocal.razajahangir.dev/install.sh`.
2. Response must be `text/plain` (or any non-HTML body). No login wall.
3. Prefer proxying raw GitHub so the site always tracks `main`:

   ```text
   https://raw.githubusercontent.com/razajahangir/dialocal/main/install.sh
   ```

## Site copy

On the Dialocal page, show either the raw GitHub one-liner or the brand URL once DNS/hosting is live.
Needs: Docker + Compose v2, git, python3, curl, NVIDIA GPU + Container Toolkit. Softphone on the same LAN.

## Overrides

| Env / flag | Meaning |
|---|---|
| `DIALOCAL_DIR=~/my-dialocal` | Clone path (default `~/dialocal`) |
| `DIALOCAL_BRANCH=main` | Git branch |
| `DIALOCAL_PULL=0` | Don’t `git pull` an existing clone |
| `-y` / `DIALOCAL_YES=1` | Non-interactive defaults |

```bash
curl -fsSL https://raw.githubusercontent.com/razajahangir/dialocal/main/install.sh | bash -s -- -y
curl -fsSL https://raw.githubusercontent.com/razajahangir/dialocal/main/install.sh | bash -s -- --doctor
```

## Local checkout

Unchanged:

```bash
git clone https://github.com/razajahangir/dialocal.git
cd dialocal
./install.sh
```
