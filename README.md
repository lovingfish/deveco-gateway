<div align="center">

# `hm-api` ⚡

**OpenAI-compatible API gateway with multi-account rotation**

[![Python](https://img.shields.io/badge/Python-3.12%2B-blue?logo=python)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi)](https://fastapi.tiangolo.com/)
[![uv](https://img.shields.io/badge/uv-powered-8A2BE2?logo=astral)](https://docs.astral.sh/uv/)
[![License](https://img.shields.io/badge/License-AGPL--3.0%20%2B%20Non--Commercial-red)](LICENSE)

<p align="center">
  <strong>Round-robin account pool · automatic 429 cooldown · web panel · streaming</strong>
</p>

</div>

---

> ⚠️ **Disclaimer**
>
> This project is provided "AS IS" for **learning, research, and technical
> exchange only**. It is not an official client of any third-party service and
> is not affiliated with, sponsored by, or endorsed by any company.
>
> - Use of this project may violate the **Terms of Service** of upstream
>   services. All consequences (including but not limited to account suspension,
>   service termination, or legal liability) are borne solely by the user.
> - This project comes with **no warranty**, express or implied. No guarantee
>   is made regarding availability, accuracy, or stability, and the author is
>   not liable for any direct or indirect damages arising from its use.
> - Upstream models are served by their providers in quantized form; quality,
>   speed, and quotas are determined by the provider and not guaranteed here.
> - **Commercial use is strictly prohibited**, including selling, reselling, or
>   embedding into commercial products or paid services.
> - Use only where you hold proper authorization and in compliance with local
>   laws. If you represent a service provider and believe this project
>   infringes your rights, open an issue for removal.
>
> Proceeding implies you have read and accepted all of the above.

---

## ✨ Features

- **Multi-account rotation** — round-robin scheduling with automatic cooldown
  on rate-limit (429), spreading load across accounts
- **OpenAI-compatible** — `/v1/models` and `/v1/chat/completions`, streaming SSE
  and non-streaming
- **Web panel** — authorize, add/remove/toggle accounts, and inspect per-account
  usage from the browser
- **Encrypted credentials** — access / refresh / jwt are AES-GCM encrypted on
  disk under `./cred`
- **Deployment-friendly** — Docker, docker-compose, cloud callback bridge
- **Usage stats** — requests / tokens / success rate, daily trends, per-model
  breakdown, recent calls tagged with the source account
- **Async** — FastAPI + `httpx` + `uvloop`

---

## 🚀 Quick Start

```bash
# 1. clone
git clone https://github.com/lovingfish/deveco-gateway.git
cd deveco-gateway

# 2. install dependencies (requires uv)
uv sync

# 3. start the API and web panel
uv run hm-api serve --host 0.0.0.0 --port 8000 --key your-secret-key

# 4. open the web panel and authorize
#    http://localhost:8000  →  set an alias  →  authorize
```

After the first login the account enters the **account pool**. Click
`authorize` again with another account to add it; requests are then forwarded
**round-robin** across all active accounts.

> For headless / remote environments use `hm-api login --no-browser`, or the
> `bridge` command to forward a local callback to the cloud (see below).

---

## 🔁 How the account pool works

| Mechanism | Behavior |
|-----------|----------|
| **Round-robin** | Each request picks the next active account by cursor, balancing evenly |
| **429 cooldown** | On upstream 429 the account cools down 60s; subsequent requests skip it and retry the next |
| **401 refresh** | On upstream 401 it tries to refresh; on failure the account is disabled and another is tried |
| **Stream-safe** | Streaming requests rotate only at the header stage; once bytes are sent, no rotation |
| **Per-account stats** | Each account tracks its own request / token counters in the panel |

> Token auto-refresh depends on upstream refresh behavior, which is **not
> officially documented**. If unsupported, an expired account is marked
> `disabled` and the panel prompts to re-login; other accounts are unaffected.

---

## 📖 Commands

<div align="center">

| Command | Description |
|---------|-------------|
| `hm-api login [--alias NAME] [--proxy PROXY] [--no-browser]` | Authorize and **append** to the pool (dedup by user_id) |
| `hm-api serve [--host HOST] [--port PORT] [--proxy PROXY] [--key KEY]` | Start the API server and web panel |
| `hm-api bridge --target URL [--port PORT]` | Forward a local OAuth callback to a cloud deployment |
| `hm-api status` | Show account pool status (total / active / cooling / disabled) |

</div>

`serve` also reads `HM_HOST` / `HM_PORT` / `HM_PROXY` / `HM_API_KEY`.

---

## 🤖 Available models

Determined by the upstream service; call `/v1/models` for the live list.
Typical entries:

| Model ID (request) | Upstream identifier | Notes |
|--------------------|---------------------|-------|
| `GLM-5.1` | `GLM5_1_W4A8-1.0.0` | Quantized W4A8 variant (not full precision) |
| `Qwen3_VL_235B_A22B_Instruct` | — | Multimodal MoE, 235B total / 22B active |

> The actual model id may change over time — trust `/v1/models`. The response
> `model` field reflects the upstream precision identifier.

---

## 🔌 Usage Example

```bash
# list available models
curl http://localhost:8000/v1/models \
  -H "Authorization: Bearer your-secret-key"

# chat completion (non-streaming)
curl http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer your-secret-key" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "GLM-5.1",
    "messages": [{"role": "user", "content": "Hello!"}]
  }'

# streaming
curl -N http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer your-secret-key" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "GLM-5.1",
    "stream": true,
    "messages": [{"role": "user", "content": "count to 5"}]
  }'

# inspect the account pool and per-account usage
curl http://localhost:8000/api/accounts
```

---

## 🛡️ Credentials

Account credentials (access / refresh / jwt) and usage stats are stored locally
under `./cred`; sensitive fields are AES-GCM encrypted.

<div align="center">

⚠️ **Never commit the `cred/` directory.** It is already in `.gitignore`.

</div>

---

## 🐳 Docker

```bash
# docker compose
HM_API_KEY=your-secret-key docker compose up --build

# or build and run directly
docker build -t hm-api .
docker run --rm -p 8000:8000 -v hm-api-cred:/app/cred \
  -e HM_API_KEY=your-secret-key hm-api
```

Open `http://localhost:8000` and click `authorize`. The OAuth callback uses the
browser-visible port; if you map a different host port (e.g. `8080:8000`), log
in via `http://localhost:8080`.

---

## ☁️ Cloud deployment

Deploy with the Dockerfile, expose port `8000`, and set:

```env
HM_API_KEY=your-secret-key
HM_PROXY=
```

Mount a persistent volume at `/app/cred` to keep encrypted credentials across
restarts. For cloud login, run a local callback bridge before clicking
`authorize` on the cloud panel:

```bash
uv run hm-api bridge --target https://your-app.example.com --port 8000
```

The upstream provider redirects OAuth callbacks to `localhost`; the bridge
captures that local callback and forwards it to your cloud service. If the
failed callback URL contains a temp token, you can also paste it into the
`callback URL / tempToken` field and click `import`.

---

## 📜 License

<div align="center">

Licensed under **AGPL-3.0 with an additional Non-Commercial clause**.

[![License: AGPL v3](https://img.shields.io/badge/License-AGPL%20v3-blue.svg)](https://www.gnu.org/licenses/agpl-3.0)

</div>

Use, modification, and distribution are permitted **for non-commercial purposes
only**. Commercial use — including selling, offering paid services, or embedding
into commercial products — is **strictly prohibited**. See [LICENSE](LICENSE).

---

## 🙏 Acknowledgements

This project stands on the shoulders of earlier work:

- **[CuzTeam/hm-rev](https://github.com/CuzTeam/hm-rev)** — the original
  OpenAI-compatible CLI this derives from
- **[0401lucky/hm-rev](https://github.com/0401lucky/hm-rev)** — the web panel,
  Docker setup, and usage stats this repo is directly built upon; the
  multi-account pool is layered on top of it

Both upstreams are AGPL-3.0 + Non-Commercial; this repo inherits the same
license.

---

<div align="center">

For learning only · Use at your own risk · Non-commercial

</div>
