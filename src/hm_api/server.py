"""FastAPI OpenAI-compatible proxy server for DevEco Code (multi-account)."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import AsyncGenerator
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles

from .accounts import AccountPicker, AccountStore
from .config import (
    DEFAULT_PORT,
    DEVECO_BASE_URL,
    REFRESH_CHECK_INTERVAL_SEC,
    REFRESH_LEAD_TIME_SEC,
    USER_AGENT,
)
from .login import (
    build_login_url,
    exchange_temp_token,
    is_logged_in,
    jwt_expiry,
    load_session,
    make_login_secret,
    refresh_account,
    save_account,
)
from .stats import extract_usage, get_stats_snapshot, record_chat_completion


TARGET_BASE = f"{DEVECO_BASE_URL}/sse/codeGenie/maas"
WEB_DIR = Path(__file__).resolve().parent / "web"


def _public_session(session: dict | None) -> dict | None:
    if not session:
        return None
    return {
        "user_id": session.get("user_id") or "",
        "user_name": session.get("user_name") or "",
        "account_count": session.get("account_count", 0),
    }


def _infer_public_port(request: Request) -> int:
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    if ":" in host:
        port_text = host.rsplit(":", 1)[-1]
        if port_text.isdigit():
            return int(port_text)
    if request.url.port:
        return request.url.port
    return DEFAULT_PORT


def _auth_result_page(title: str, message: str, ok: bool) -> HTMLResponse:
    accent = "#107c41" if ok else "#9f1d20"
    safe_title = escape(title)
    safe_message = escape(message)
    html = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="refresh" content="1.8; url=/">
  <title>{safe_title}</title>
  <style>
    body {{
      margin: 0;
      min-height: 100vh;
      display: grid;
      place-items: center;
      background: #f3f5f1;
      color: #171a1f;
      font-family: "Microsoft YaHei", "PingFang SC", sans-serif;
    }}
    main {{
      width: min(480px, calc(100vw - 40px));
      border: 1px solid #d7ddd4;
      background: #fff;
      padding: 32px;
      box-shadow: 0 24px 80px rgba(31, 42, 33, .12);
    }}
    .mark {{
      width: 44px;
      height: 6px;
      background: {accent};
      margin-bottom: 28px;
    }}
    h1 {{
      margin: 0 0 12px;
      font-size: 26px;
      line-height: 1.2;
    }}
    p {{
      margin: 0;
      color: #566057;
      line-height: 1.7;
    }}
    a {{
      color: {accent};
      font-weight: 700;
    }}
  </style>
</head>
<body>
  <main>
    <div class="mark"></div>
    <h1>{safe_title}</h1>
    <p>{safe_message} 即将返回控制台，也可以 <a href="/">立即返回</a>。</p>
  </main>
</body>
</html>"""
    return HTMLResponse(html)


def _extract_manual_auth_params(value: str) -> dict[str, str | None]:
    text = value.strip()
    if not text:
        return {"code": None, "tempToken": None, "siteId": None, "quit": None}

    parsed = urlparse(text)
    query = parsed.query
    raw_query = query or text.lstrip("?")
    params = parse_qs(raw_query)

    def _first(key: str) -> str | None:
        values = params.get(key)
        return values[0] if values else None

    known_keys = {"code", "tempToken", "siteId", "quit"}
    temp_token = _first("tempToken")
    if not temp_token and not known_keys.intersection(params):
        temp_token = text

    return {
        "code": _first("code"),
        "tempToken": temp_token,
        "siteId": _first("siteId"),
        "quit": _first("quit"),
    }


def _chat_model(body_json: dict) -> str:
    model = body_json.get("model")
    return model if isinstance(model, str) and model else "unknown"


def _duration_ms(start: float) -> int:
    return int((time.perf_counter() - start) * 1000)


def _usage_from_sse_line(line: str) -> dict[str, int] | None:
    stripped = line.strip()
    if not stripped.startswith("data:"):
        return None
    data = stripped[5:].strip()
    if not data or data == "[DONE]":
        return None
    try:
        payload = json.loads(data)
    except json.JSONDecodeError:
        return None
    usage = extract_usage(payload)
    return usage if usage["total_tokens"] > 0 else None


async def _try_refresh(store: AccountStore, account) -> bool:
    """尝试用 refresh 续期;成功则更新池中凭据并返回 True。"""
    result = await refresh_account(account)
    if result.success:
        await store.update_tokens(
            account.id, access=result.access, refresh=result.refresh, jwt=result.jwt
        )
        return True
    return False


async def _periodic_refresh(store: AccountStore) -> None:
    """周期检查账号 jwt 过期,提前刷新。refresh 失败仅记日志,不禁用账号。

    若 DevEco refresh 端点实测不支持,此循环只会反复打印失败日志,不影响转发
    (转发用 access token,过期 401 时再即时尝试刷新,失败才 disabled)。
    """
    while True:
        await asyncio.sleep(REFRESH_CHECK_INTERVAL_SEC)
        try:
            accounts = await store.list_accounts()
            now = datetime.now(timezone.utc)
            for account in accounts:
                if account.status == "disabled":
                    continue
                exp = jwt_expiry(account.jwt)
                if exp is None:
                    continue
                if (exp - now).total_seconds() > REFRESH_LEAD_TIME_SEC:
                    continue
                result = await refresh_account(account)
                if result.success:
                    await store.update_tokens(
                        account.id,
                        access=result.access,
                        refresh=result.refresh,
                        jwt=result.jwt,
                    )
                else:
                    print(
                        f"[hm-api refresh] {account.alias or account.user_id}: {result.error}"
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[hm-api refresh] loop error: {exc}")


def build_app(api_key: str | None = None, proxy: str | None = None) -> FastAPI:
    store = AccountStore()
    picker = AccountPicker(store)

    mounts: dict[str, httpx.AsyncHTTPTransport] | None = None
    if proxy:
        transport = httpx.AsyncHTTPTransport(proxy=proxy)
        mounts = {"http://": transport, "https://": transport}

    client = httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT, "Accept-Language": "zh-CN"},
        timeout=httpx.Timeout(600.0),
        follow_redirects=True,
        mounts=mounts,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        refresh_task = asyncio.create_task(_periodic_refresh(store))
        try:
            yield
        finally:
            refresh_task.cancel()
            try:
                await refresh_task
            except asyncio.CancelledError:
                pass

    app = FastAPI(title="hm-api", version="0.1.0", lifespan=lifespan)

    auth_state: dict[str, object] = {
        "secret": None,
        "proxy": proxy,
        "created_at": 0.0,
        "alias": "",
    }

    @app.middleware("http")
    async def auth_middleware(request: Request, call_next):
        if api_key is None or not request.url.path.startswith("/v1/"):
            return await call_next(request)
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer ") or auth[7:] != api_key:
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        return await call_next(request)

    app.mount("/assets", StaticFiles(directory=WEB_DIR), name="assets")

    @app.get("/", response_model=None, include_in_schema=False)
    async def dashboard() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html")

    @app.get("/api/status", response_model=None)
    async def auth_status() -> JSONResponse:
        session = await load_session()
        return JSONResponse(
            {
                "logged_in": is_logged_in(),
                "user": _public_session(session),
                "api_key_enabled": api_key is not None,
                "accounts": await store.summary(),
            }
        )

    @app.get("/api/stats", response_model=None)
    async def stats_snapshot() -> JSONResponse:
        return JSONResponse(get_stats_snapshot())

    @app.get("/api/accounts", response_model=None)
    async def list_accounts() -> JSONResponse:
        accounts = await store.public_list()
        return JSONResponse({"accounts": accounts, "last_picked_id": picker.last_picked_id})

    @app.delete("/api/accounts/{account_id}", response_model=None)
    async def delete_account(account_id: str) -> JSONResponse:
        ok = await store.remove(account_id)
        if not ok:
            return JSONResponse({"error": "账号不存在"}, status_code=404)
        return JSONResponse({"success": True})

    @app.patch("/api/accounts/{account_id}", response_model=None)
    async def patch_account(account_id: str, request: Request) -> JSONResponse:
        body: dict = {}
        try:
            body = await request.json()
        except Exception:
            body = {}
        alias = body.get("alias") if isinstance(body, dict) else None
        enabled = body.get("enabled") if isinstance(body, dict) else None
        if isinstance(alias, str):
            await store.rename(account_id, alias)
        if isinstance(enabled, bool):
            await store.set_enabled(account_id, enabled)
        return JSONResponse({"success": True})

    @app.post("/api/auth/start", response_model=None)
    async def start_auth(request: Request) -> JSONResponse:
        body: dict = {}
        try:
            body = await request.json()
        except Exception:
            body = {}

        override_proxy = body.get("proxy") if isinstance(body, dict) else None
        alias = body.get("alias") if isinstance(body, dict) else None
        if not isinstance(override_proxy, str):
            override_proxy = None
        if not isinstance(alias, str):
            alias = ""
        callback_port = _infer_public_port(request)
        secret = make_login_secret()
        auth_state.update(
            {
                "secret": secret,
                "proxy": override_proxy or proxy,
                "created_at": time.time(),
                "alias": alias.strip(),
            }
        )
        return JSONResponse(
            {
                "login_url": build_login_url(callback_port, secret),
                "callback_port": callback_port,
                "expires_in": 600,
            }
        )

    @app.post("/api/auth/import", response_model=None)
    async def import_auth(request: Request) -> JSONResponse:
        body: dict = {}
        try:
            body = await request.json()
        except Exception:
            body = {}

        raw_value = body.get("callback") if isinstance(body, dict) else None
        if not isinstance(raw_value, str) or not raw_value.strip():
            return JSONResponse({"error": "请粘贴回调 URL 或 tempToken"}, status_code=400)

        override_proxy = body.get("proxy") if isinstance(body, dict) else None
        alias = body.get("alias") if isinstance(body, dict) else None
        if not isinstance(override_proxy, str):
            override_proxy = None
        if not isinstance(alias, str) or not alias.strip():
            state_alias = auth_state.get("alias")
            alias = state_alias if isinstance(state_alias, str) else ""
        else:
            alias = alias.strip()

        params = _extract_manual_auth_params(raw_value)
        code = params["code"]
        temp_token = params["tempToken"]
        site_id = params["siteId"]
        quit_value = params["quit"]
        expected_code = auth_state.get("secret")
        created_at = auth_state.get("created_at")

        if quit_value in ("true", "access_denied"):
            return JSONResponse({"error": "当前账号没有完成授权"}, status_code=400)
        if not temp_token:
            return JSONResponse({"error": "未找到 tempToken"}, status_code=400)
        if site_id and site_id != "1":
            return JSONResponse({"error": "当前仅支持中国站账号"}, status_code=400)
        if (
            code
            and isinstance(expected_code, str)
            and expected_code
            and isinstance(created_at, (int, float))
            and time.time() - created_at <= 600
            and code != expected_code
        ):
            return JSONResponse({"error": "回调校验未通过"}, status_code=400)

        try:
            state_proxy = override_proxy or auth_state.get("proxy")
            proxy_value = (
                state_proxy if isinstance(state_proxy, str) and state_proxy else None
            )
            user_info = await exchange_temp_token(temp_token, proxy=proxy_value)
            account, created = await save_account(user_info, alias=alias or None)
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        auth_state["secret"] = None
        auth_state["alias"] = ""
        return JSONResponse(
            {
                "success": True,
                "created": created,
                "user": {"user_id": user_info.user_id, "user_name": user_info.user_name},
                "account": {"id": account.id, "alias": account.alias},
            }
        )

    @app.api_route("/callback", methods=["GET", "POST"], response_model=None)
    async def auth_callback(request: Request) -> HTMLResponse:
        params = dict(request.query_params)
        if request.method == "POST":
            body = await request.body()
            for key, values in parse_qs(body.decode("utf-8", errors="replace")).items():
                if values:
                    params[key] = values[0]

        code = params.get("code")
        temp_token = params.get("tempToken")
        site_id = params.get("siteId")
        quit_value = params.get("quit")
        expected_code = auth_state.get("secret")
        created_at = auth_state.get("created_at")
        state_alias = auth_state.get("alias")
        alias = state_alias if isinstance(state_alias, str) else None

        if not isinstance(expected_code, str) or not expected_code:
            return _auth_result_page(
                "授权未开始", "请先在 hm-api 控制台中点击授权登录", ok=False
            )
        if not isinstance(created_at, (int, float)) or time.time() - created_at > 600:
            auth_state["secret"] = None
            return _auth_result_page("授权已过期", "请回到控制台重新发起授权", ok=False)
        if not code or code != expected_code:
            return _auth_result_page("授权失败", "回调校验未通过", ok=False)
        if quit_value in ("true", "access_denied"):
            auth_state["secret"] = None
            return _auth_result_page("授权已取消", "当前账号没有完成授权", ok=False)
        if not temp_token or not site_id:
            auth_state["secret"] = None
            return _auth_result_page("授权失败", "回调缺少必要参数", ok=False)
        if site_id != "1":
            auth_state["secret"] = None
            return _auth_result_page("暂不支持该区域", "当前仅支持中国站账号", ok=False)

        try:
            state_proxy = auth_state.get("proxy")
            proxy_value = (
                state_proxy if isinstance(state_proxy, str) and state_proxy else None
            )
            user_info = await exchange_temp_token(temp_token, proxy=proxy_value)
            await save_account(user_info, alias=alias)
        except Exception as exc:
            auth_state["secret"] = None
            auth_state["alias"] = ""
            return _auth_result_page("授权失败", str(exc), ok=False)

        auth_state["secret"] = None
        auth_state["alias"] = ""
        return _auth_result_page("授权成功", "hm-api 已完成 DevEco 登录", ok=True)

    @app.get("/v1/models", response_model=None)
    async def list_models() -> JSONResponse:
        account = await picker.pick()
        if account is None:
            raise HTTPException(status_code=401, detail="Not logged in")
        resp = await client.get(
            f"{DEVECO_BASE_URL}/codeGenie/modelConfig?localVersion=0&pluginVersion=CLI.0.1.0",
            headers={
                "Authorization": f"Bearer {account.access}",
                "Content-Type": "application/json",
            },
        )
        if resp.status_code != 200:
            raise HTTPException(status_code=resp.status_code, detail=resp.text)
        data = resp.json()
        models: list[dict] = []
        for group in data.get("body", {}).get("inner_models", []):
            for cfg in group.get("model_configs", []):
                model_id = cfg.get("model_id")
                if model_id:
                    models.append(
                        {"id": model_id, "object": "model", "owned_by": "deveco"}
                    )
        return JSONResponse({"object": "list", "data": models})

    @app.post("/v1/chat/completions", response_model=None)
    async def chat_completions(request: Request) -> StreamingResponse | JSONResponse:
        started_at = time.perf_counter()
        body_bytes = await request.body()
        if not body_bytes:
            body_bytes = b"{}"
        try:
            body_json = json.loads(body_bytes)
        except json.JSONDecodeError:
            record_chat_completion(
                model="unknown",
                account_id=None,
                stream=False,
                status_code=400,
                duration_ms=_duration_ms(started_at),
                error="Invalid JSON body",
            )
            raise HTTPException(status_code=400, detail="Invalid JSON body")

        model = _chat_model(body_json)
        stream = bool(body_json.get("stream"))
        target_path = "v2/chat/completions" if stream else "v2/no-stream/chat/completions"
        url = f"{TARGET_BASE}/{target_path}"

        session_id = request.headers.get("x-deveco-session") or request.headers.get(
            "x-session-affinity"
        )

        passthrough_headers: dict[str, str] = {}
        for key, value in request.headers.items():
            if key.lower() in {
                "host",
                "authorization",
                "content-length",
                "content-type",
                "connection",
                "accept-encoding",
            }:
                continue
            passthrough_headers[key] = value

        last_error = "no account available"
        attempts = 0
        while attempts < picker.max_retry:
            attempts += 1
            account = await picker.pick()
            if account is None:
                break

            chat_id = uuid.uuid4().hex.replace("-", "")
            upstream_headers = {
                "Authorization": f"Bearer {account.access}",
                "Content-Type": "application/json",
                "lang": "en",
                "Chat-Id": chat_id,
            }
            if session_id:
                upstream_headers["Session-Id"] = session_id
            upstream_headers.update(passthrough_headers)

            if stream:
                req = client.build_request(
                    "POST", url, headers=upstream_headers, content=body_bytes
                )
                upstream_resp = await client.send(req, stream=True)

                if upstream_resp.status_code == 429:
                    await upstream_resp.aclose()
                    await store.mark_429(account.id)
                    await store.record_usage(account.id, success=False, total_tokens=0)
                    record_chat_completion(
                        model=model,
                        account_id=account.id,
                        stream=True,
                        status_code=429,
                        duration_ms=_duration_ms(started_at),
                        error="429 rate limited",
                    )
                    last_error = "429"
                    continue
                if upstream_resp.status_code == 401:
                    await upstream_resp.aclose()
                    if await _try_refresh(store, account):
                        continue
                    await store.record_usage(account.id, success=False, total_tokens=0)
                    await store.mark_disabled(account.id)
                    last_error = "401"
                    continue

                # DevEco token 失效常返回 HTTP 200 + JSON errorCode(如 4016),
                # 既不是标准 401 也不是 SSE。本该吐流式却给了 JSON,解析后按失效/错误换号。
                if upstream_resp.status_code == 200 and "application/json" in upstream_resp.headers.get("content-type", ""):
                    raw_err_body = await upstream_resp.aread()
                    await upstream_resp.aclose()
                    try:
                        err_payload = json.loads(raw_err_body)
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        err_payload = None
                    if isinstance(err_payload, dict) and err_payload.get("errorCode") in (4016, "4016"):
                        if await _try_refresh(store, account):
                            continue
                        await store.record_usage(account.id, success=False, total_tokens=0)
                        await store.mark_disabled(account.id)
                        last_error = "token invalid (errorCode 4016)"
                        continue
                    await store.record_usage(account.id, success=False, total_tokens=0)
                    record_chat_completion(
                        model=model, account_id=account.id, stream=True,
                        status_code=200, duration_ms=_duration_ms(started_at),
                        error=(str(err_payload)[:200] if err_payload else "non-SSE JSON response"),
                    )
                    last_error = "non-SSE JSON response"
                    continue

                # 非 429/401(通常 200)→ 进入流式。此后中途失败不再换号。
                acct_id = account.id
                resp_ref = upstream_resp

                async def streamer() -> AsyncGenerator[bytes, None]:
                    usage: dict[str, int] | None = None
                    line_buffer = ""
                    recorded = False
                    try:
                        if resp_ref.status_code != 200:
                            text = await resp_ref.aread()
                            error_text = (
                                text.decode("utf-8", errors="replace") or "Upstream error"
                            )
                            await store.record_usage(acct_id, success=False, total_tokens=0)
                            record_chat_completion(
                                model=model,
                                account_id=acct_id,
                                stream=True,
                                status_code=resp_ref.status_code,
                                duration_ms=_duration_ms(started_at),
                                error=error_text,
                            )
                            recorded = True
                            yield json.dumps({"error": error_text}).encode()
                            return
                        async for chunk in resp_ref.aiter_bytes():
                            line_buffer += chunk.decode("utf-8", errors="ignore")
                            while "\n" in line_buffer:
                                line, line_buffer = line_buffer.split("\n", 1)
                                parsed = _usage_from_sse_line(line)
                                if parsed:
                                    usage = parsed
                            yield chunk
                        usage_tokens = usage["total_tokens"] if usage else 0
                        await store.record_usage(
                            acct_id, success=True, total_tokens=usage_tokens
                        )
                        record_chat_completion(
                            model=model,
                            account_id=acct_id,
                            stream=True,
                            status_code=200,
                            duration_ms=_duration_ms(started_at),
                            usage=usage,
                        )
                        recorded = True
                    finally:
                        await resp_ref.aclose()
                        if not recorded:
                            await store.record_usage(acct_id, success=False, total_tokens=0)
                            record_chat_completion(
                                model=model,
                                account_id=acct_id,
                                stream=True,
                                status_code=499,
                                duration_ms=_duration_ms(started_at),
                                usage=usage,
                                error="Stream closed before completion",
                            )

                return StreamingResponse(
                    streamer(),
                    status_code=200,
                    media_type="text/event-stream",
                    headers={"Cache-Control": "no-cache"},
                )

            # 非流式
            upstream_resp = await client.post(
                url, headers=upstream_headers, content=body_bytes
            )

            if upstream_resp.status_code == 429:
                await store.mark_429(account.id)
                await store.record_usage(account.id, success=False, total_tokens=0)
                record_chat_completion(
                    model=model,
                    account_id=account.id,
                    stream=False,
                    status_code=429,
                    duration_ms=_duration_ms(started_at),
                    error="429 rate limited",
                )
                last_error = "429"
                continue
            if upstream_resp.status_code == 401:
                if await _try_refresh(store, account):
                    continue
                await store.record_usage(account.id, success=False, total_tokens=0)
                await store.mark_disabled(account.id)
                last_error = "401"
                continue

            content_type = upstream_resp.headers.get("content-type", "")
            response_payload = (
                upstream_resp.json()
                if content_type.startswith("application/json")
                else None
            )
            # DevEco token 失效:HTTP 200 + body errorCode 4016(非标准 401),触发刷新/换号
            if isinstance(response_payload, dict) and response_payload.get("errorCode") in (4016, "4016"):
                if await _try_refresh(store, account):
                    continue
                await store.record_usage(account.id, success=False, total_tokens=0)
                await store.mark_disabled(account.id)
                last_error = "token invalid (errorCode 4016)"
                continue

            success = upstream_resp.status_code < 400
            usage = extract_usage(response_payload)
            await store.record_usage(
                account.id, success=success, total_tokens=usage["total_tokens"]
            )
            record_chat_completion(
                model=model,
                account_id=account.id,
                stream=False,
                status_code=upstream_resp.status_code,
                duration_ms=_duration_ms(started_at),
                usage=usage,
                error=None if success else (upstream_resp.text or "Upstream error"),
            )
            if success:
                content = response_payload if response_payload is not None else {"data": upstream_resp.text}
                return JSONResponse(content=content, status_code=upstream_resp.status_code)
            return JSONResponse(
                content={"error": upstream_resp.text or "Upstream error"},
                status_code=upstream_resp.status_code,
            )

        record_chat_completion(
            model=model,
            account_id=None,
            stream=stream,
            status_code=503,
            duration_ms=_duration_ms(started_at),
            error=f"all accounts exhausted: {last_error}",
        )
        raise HTTPException(
            status_code=503, detail=f"所有账号不可用或尝试均失败: {last_error}"
        )

    return app


def run_server(host: str, port: int, api_key: str | None, proxy: str | None) -> None:
    import uvicorn

    app = build_app(api_key=api_key, proxy=proxy)
    uvicorn.run(app, host=host, port=port)
