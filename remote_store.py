# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
"""把云端运行实例产生的文件回写到 GitHub 部署源仓库，实现跨重启持久化。

Streamlit Cloud / ModelScope 的实例重启或重新部署后，运行时写入的本地文件会丢失。
本模块通过 GitHub Contents API 把两类数据写回部署源仓库（README 中的主仓库）：

- 申万成份快照（``catalog/sw_l3_constituents.csv``、``sw_constituents.py``）：纯文本，
  下次部署随仓库一起分发；
- 用户配置的机器人 Webhook（含推送密钥）：用令牌派生的密钥加密后写入
  ``config/webhook_store.enc.json``，公开仓库里只会看到密文。

仅在部署环境配置 ``PERSIST_GITHUB_TOKEN`` 时启用；未配置、网络失败或接口异常时
全部函数安全降级，调用方继续沿用本地文件。令牌需为该仓库 contents 读写权限的
fine-grained PAT，可同时配置 ``PERSIST_GITHUB_REPO``（默认
``Sebastien10115985/industry_boom``）与 ``PERSIST_GITHUB_BRANCH``（默认 ``master``）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from typing import Any
from urllib.parse import quote

import requests

API_BASE = "https://api.github.com"
DEFAULT_REPO = "Sebastien10115985/industry_boom"
DEFAULT_BRANCH = "master"
REQUEST_TIMEOUT = 20
WEBHOOK_STORE_PATH = "config/webhook_store.enc.json"
WEBHOOK_CACHE_TTL_SECONDS = 60
_KEY_PREFIX = b"IndustryBoom/webhooks/v1|"

_WEBHOOK_CACHE: tuple[float, dict[str, Any] | None] | None = None


def _config(name: str, default: str = "") -> str:
    """读取配置：环境变量优先，其次 Streamlit Secrets。"""
    raw = os.getenv(name)
    if raw is not None and raw.strip():
        return raw.strip()
    try:
        from streamlit import secrets
    except Exception:
        return default
    try:
        value = secrets.get(name, default)
    except Exception:
        return default
    return str(value).strip() if value is not None else default


def configured() -> bool:
    """是否配置了可回写仓库的令牌。"""
    return bool(_config("PERSIST_GITHUB_TOKEN"))


def _branch() -> str:
    return _config("PERSIST_GITHUB_BRANCH", DEFAULT_BRANCH)


def _request(method: str, path: str, **kwargs: Any) -> requests.Response | None:
    token = _config("PERSIST_GITHUB_TOKEN")
    if not token:
        return None
    repo = _config("PERSIST_GITHUB_REPO", DEFAULT_REPO)
    url = f"{API_BASE}/repos/{repo}/contents/{quote(path, safe='/')}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        return requests.request(
            method, url, headers=headers, timeout=REQUEST_TIMEOUT, **kwargs
        )
    except Exception:
        return None


def read_text(path: str) -> str | None:
    """读取仓库中的文本文件；不存在或接口不可用时返回 None。"""
    response = _request("GET", path, params={"ref": _branch()})
    if response is None or response.status_code != 200:
        return None
    try:
        return base64.b64decode(response.json()["content"]).decode("utf-8")
    except Exception:
        return None


def write_text(path: str, content: str, message: str) -> bool:
    """创建或更新仓库中的文本文件；内容未变化时跳过提交。"""
    response = _request("GET", path, params={"ref": _branch()})
    sha = ""
    if response is not None and response.status_code == 200:
        try:
            payload = response.json()
            sha = str(payload.get("sha") or "")
            if base64.b64decode(payload["content"]).decode("utf-8") == content:
                return True
        except Exception:
            return False
    body: dict[str, str] = {
        "message": message,
        "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
        "branch": _branch(),
    }
    if sha:
        body["sha"] = sha
    result = _request("PUT", path, json=body)
    return result is not None and result.status_code in (200, 201)


def _key(token: str) -> bytes:
    return hashlib.sha256(_KEY_PREFIX + token.encode("utf-8")).digest()


def _xor_stream(data: bytes, key: bytes, nonce: bytes) -> bytes:
    """HMAC-SHA256 计数器模式密钥流，避免为加密单独引入第三方依赖。"""
    blocks = (len(data) + 31) // 32
    stream = b"".join(
        hmac.new(key, nonce + index.to_bytes(4, "big"), hashlib.sha256).digest()
        for index in range(blocks)
    )
    return bytes(left ^ right for left, right in zip(data, stream))


def encrypt_json(payload: dict[str, Any], token: str | None = None) -> str:
    """加密 JSON（encrypt-then-MAC），返回可安全入库的 base64 文本。"""
    key = _key(token or _config("PERSIST_GITHUB_TOKEN"))
    nonce = os.urandom(16)
    plain = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    cipher = _xor_stream(plain, key, nonce)
    tag = hmac.new(key, nonce + cipher, hashlib.sha256).digest()[:16]
    return base64.urlsafe_b64encode(nonce + tag + cipher).decode("ascii")


def decrypt_json(text: str, token: str | None = None) -> dict[str, Any] | None:
    """校验并解密 JSON；令牌错误、密文被篡改或格式异常时返回 None。"""
    secret = token or _config("PERSIST_GITHUB_TOKEN")
    if not secret or not text:
        return None
    try:
        blob = base64.urlsafe_b64decode(text.encode("ascii"))
        if len(blob) < 32:
            return None
        nonce, tag, cipher = blob[:16], blob[16:32], blob[32:]
        key = _key(secret)
        expected = hmac.new(key, nonce + cipher, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(tag, expected):
            return None
        value = json.loads(_xor_stream(cipher, key, nonce).decode("utf-8"))
    except Exception:
        return None
    return value if isinstance(value, dict) else None


def read_webhook_store() -> dict[str, Any] | None:
    """读取远端加密的 Webhook 配置，60 秒缓存避免页面每次渲染都打接口。"""
    global _WEBHOOK_CACHE
    now = time.monotonic()
    if _WEBHOOK_CACHE and now - _WEBHOOK_CACHE[0] < WEBHOOK_CACHE_TTL_SECONDS:
        return _WEBHOOK_CACHE[1]
    text = read_text(WEBHOOK_STORE_PATH)
    value = decrypt_json(text) if text else None
    _WEBHOOK_CACHE = (now, value)
    return value


def write_webhook_store(store: dict[str, Any]) -> bool:
    """把 Webhook 配置加密回写仓库，并刷新本地缓存。"""
    global _WEBHOOK_CACHE
    if not configured():
        return False
    ok = write_text(
        WEBHOOK_STORE_PATH,
        encrypt_json(store),
        "chore: 更新机器人推送配置（加密）",
    )
    if ok:
        _WEBHOOK_CACHE = (time.monotonic(), store)
    return ok
