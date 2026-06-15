"""Multi-account pool with round-robin scheduling and 429 cooldown.

存储于 ``cred/auth.json``(version 2 结构)。敏感字段(access/refresh/jwt)
经 ``crypto.encrypt_record`` 加密落盘。全新部署空池启动,无需迁移。
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .config import (
    ACCOUNT_COOLDOWN_SEC,
    AUTH_FILE,
    CRED_DIR,
    MAX_RETRY_PER_REQUEST,
)
from .crypto import decrypt_record, encrypt_record


# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------


def _empty_stats() -> dict[str, int]:
    return {"requests": 0, "success": 0, "error": 0, "total_tokens": 0}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


@dataclass
class Account:
    """单个 DevEco 账号。含明文凭据,仅在服务端内部流转。"""

    id: str
    user_id: str
    user_name: str
    access: str
    refresh: str
    jwt: str
    alias: str = ""
    added_at: str = ""
    last_used_at: str | None = None
    status: str = "active"  # active | cooling | disabled
    cooldown_until: str | None = None
    stats: dict[str, int] = field(default_factory=_empty_stats)

    def available_at(self, now: datetime) -> bool:
        if self.status == "disabled":
            return False
        if self.status == "cooling":
            until = _parse_iso(self.cooldown_until)
            if until is not None and until > now:
                return False
        return True

    def cooldown_remaining(self, now: datetime) -> int:
        if self.status != "cooling":
            return 0
        until = _parse_iso(self.cooldown_until)
        if until is None:
            return 0
        return max(0, int((until - now).total_seconds()))

    def public_view(self) -> dict[str, Any]:
        """脱敏视图:供 Web/API 返回,不含 access/refresh/jwt。"""
        now = datetime.now(timezone.utc)
        remaining = self.cooldown_remaining(now)
        effective = "active" if (self.status == "cooling" and remaining == 0) else self.status
        return {
            "id": self.id,
            "alias": self.alias,
            "user_id": self.user_id,
            "user_name": self.user_name,
            "status": effective,
            "cooldown_remaining": remaining,
            "added_at": self.added_at,
            "last_used_at": self.last_used_at,
            "stats": dict(self.stats),
        }


def _account_from_raw(raw: dict[str, Any]) -> Account:
    return Account(
        id=str(raw.get("id", "")),
        user_id=str(raw.get("user_id", "")),
        user_name=str(raw.get("user_name", "")),
        access=str(raw.get("access", "")),
        refresh=str(raw.get("refresh", "")),
        jwt=str(raw.get("jwt", "")),
        alias=str(raw.get("alias", "")),
        added_at=str(raw.get("added_at", "")),
        last_used_at=raw.get("last_used_at"),
        status=str(raw.get("status", "active")),
        cooldown_until=raw.get("cooldown_until"),
        stats={**_empty_stats(), **(raw.get("stats") or {})},
    )


# ---------------------------------------------------------------------------
# 持久化账号池
# ---------------------------------------------------------------------------


class AccountStore:
    """账号池的持久化与并发安全访问。

    所有公开方法都是协程,内部用 ``asyncio.Lock`` 串行化读写,避免并发
    请求下的状态竞态。``_load_raw``/``_save_raw`` 是同步底层(在锁内调用)。
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()

    def _load_raw(self) -> list[dict[str, Any]]:
        if not AUTH_FILE.exists():
            return []
        try:
            with open(AUTH_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(raw, dict):
            return []
        accounts = raw.get("accounts")
        if not isinstance(accounts, list):
            return []
        return [decrypt_record(a) for a in accounts if isinstance(a, dict)]

    def _save_raw(self, accounts: list[dict[str, Any]]) -> None:
        CRED_DIR.mkdir(parents=True, exist_ok=True)
        payload = {"version": 2, "accounts": [encrypt_record(a) for a in accounts]}
        tmp = AUTH_FILE.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, AUTH_FILE)

    async def _mutate(self, fn: Callable[[list[dict[str, Any]]], None]) -> None:
        async with self._lock:
            accounts = self._load_raw()
            fn(accounts)
            self._save_raw(accounts)

    # -- 查询 --

    async def list_accounts(self) -> list[Account]:
        async with self._lock:
            raw = self._load_raw()
        return [_account_from_raw(a) for a in raw]

    async def public_list(self) -> list[dict[str, Any]]:
        return [a.public_view() for a in await self.list_accounts()]

    async def summary(self) -> dict[str, int]:
        now = datetime.now(timezone.utc)
        accounts = await self.list_accounts()
        active = sum(1 for a in accounts if a.available_at(now))
        cooling = sum(1 for a in accounts if a.status == "cooling" and not a.available_at(now))
        disabled = sum(1 for a in accounts if a.status == "disabled")
        return {
            "total": len(accounts),
            "active": active,
            "cooling": cooling,
            "disabled": disabled,
        }

    async def get_raw(self, account_id: str) -> Account | None:
        for a in await self.list_accounts():
            if a.id == account_id:
                return a
        return None

    # -- 增删改 --

    async def add(self, user_info: Any, alias: str | None = None) -> tuple[Account, bool]:
        """按 user_id 去重追加。返回 (account, created)。已存在则更新凭据并复活。"""

        def op(accounts: list[dict[str, Any]]) -> tuple[dict[str, Any], bool]:
            for a in accounts:
                if a.get("user_id") == user_info.user_id:
                    a["access"] = user_info.access_token
                    a["refresh"] = user_info.refresh_token
                    a["jwt"] = user_info.jwt_token
                    if user_info.user_name:
                        a["user_name"] = user_info.user_name
                    if alias:
                        a["alias"] = alias
                    a["status"] = "active"
                    a["cooldown_until"] = None
                    return a, False
            record = {
                "id": "acc_" + secrets.token_hex(4),
                "alias": alias or "",
                "user_id": user_info.user_id,
                "user_name": user_info.user_name,
                "access": user_info.access_token,
                "refresh": user_info.refresh_token,
                "jwt": user_info.jwt_token,
                "added_at": _now_iso(),
                "last_used_at": None,
                "status": "active",
                "cooldown_until": None,
                "stats": _empty_stats(),
            }
            accounts.append(record)
            return record, True

        async with self._lock:
            raw = self._load_raw()
            record, created = op(raw)
            self._save_raw(raw)
        return _account_from_raw(record), created

    async def remove(self, account_id: str) -> bool:
        removed = False

        def op(accounts: list[dict[str, Any]]) -> None:
            nonlocal removed
            before = len(accounts)
            accounts[:] = [a for a in accounts if a.get("id") != account_id]
            removed = len(accounts) != before

        await self._mutate(op)
        return removed

    async def rename(self, account_id: str, alias: str) -> bool:
        return await self._patch(account_id, lambda a: a.update(alias=alias))

    async def set_enabled(self, account_id: str, enabled: bool) -> bool:
        return await self._patch(
            account_id,
            lambda a: a.update(status="active" if enabled else "disabled", cooldown_until=None),
        )

    async def _patch(self, account_id: str, apply: Callable[[dict[str, Any]], None]) -> bool:
        found = False

        def op(accounts: list[dict[str, Any]]) -> None:
            nonlocal found
            for a in accounts:
                if a.get("id") == account_id:
                    apply(a)
                    found = True
                    return

        await self._mutate(op)
        return found

    # -- 运行期状态更新 --

    async def record_usage(
        self, account_id: str, *, success: bool, total_tokens: int
    ) -> None:
        def bump(a: dict[str, Any]) -> None:
            stats = a.setdefault("stats", _empty_stats())
            stats["requests"] = int(stats.get("requests", 0)) + 1
            if success:
                stats["success"] = int(stats.get("success", 0)) + 1
            else:
                stats["error"] = int(stats.get("error", 0)) + 1
            stats["total_tokens"] = int(stats.get("total_tokens", 0)) + max(0, total_tokens)
            a["last_used_at"] = _now_iso()

        await self._patch(account_id, bump)

    async def mark_429(
        self, account_id: str, cooldown_sec: int = ACCOUNT_COOLDOWN_SEC
    ) -> None:
        until = (datetime.now(timezone.utc) + timedelta(seconds=cooldown_sec)).isoformat()
        await self._patch(account_id, lambda a: a.update(status="cooling", cooldown_until=until))

    async def mark_disabled(self, account_id: str) -> None:
        await self._patch(account_id, lambda a: a.update(status="disabled", cooldown_until=None))

    async def update_tokens(
        self, account_id: str, *, access: str, refresh: str, jwt: str
    ) -> None:
        await self._patch(
            account_id, lambda a: a.update(access=access, refresh=refresh, jwt=jwt)
        )


# ---------------------------------------------------------------------------
# 选号器:round-robin + 冷却跳过
# ---------------------------------------------------------------------------


class AccountPicker:
    """round-robin 游标推进,自动跳过 cooling/disabled 账号。

    pick() 在自身锁内完成"读快照 → 选号 → 推进游标",保证并发请求依次选到
    不同账号。全部不可用时返回 None,由上层返回 503。
    """

    def __init__(
        self,
        store: AccountStore,
        cooldown_sec: int = ACCOUNT_COOLDOWN_SEC,
        max_retry: int = MAX_RETRY_PER_REQUEST,
    ) -> None:
        self.store = store
        self.cooldown_sec = cooldown_sec
        self.max_retry = max_retry
        self._index = 0
        self._pick_lock = asyncio.Lock()
        self._last_picked_id: str | None = None

    async def pick(self) -> Account | None:
        async with self._pick_lock:
            accounts = await self.store.list_accounts()
            if not accounts:
                return None
            now = datetime.now(timezone.utc)
            n = len(accounts)
            for offset in range(n):
                idx = (self._index + offset) % n
                candidate = accounts[idx]
                if candidate.available_at(now):
                    self._index = (idx + 1) % n
                    self._last_picked_id = candidate.id
                    return candidate
            return None

    @property
    def last_picked_id(self) -> str | None:
        return self._last_picked_id
