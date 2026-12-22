# SPDX-License-Identifier: Apache-2.0
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0
"""部署源仓库持久化模块的单元测试。"""

from __future__ import annotations

import base64
import unittest
from unittest.mock import Mock, patch

import remote_store


TOKEN = "test-token-with-contents-access"


def response(status: int, content: str | None = None, sha: str = "sha-1") -> Mock:
    result = Mock()
    result.status_code = status
    payload = {"sha": sha}
    if content is not None:
        payload["content"] = base64.b64encode(content.encode("utf-8")).decode("ascii")
    result.json.return_value = payload
    return result


class EncryptionTests(unittest.TestCase):
    def test_roundtrip_and_no_plaintext_leak(self):
        store = {"version": 1, "configs": [{"webhook": "https://sctapi.ftqq.com/SECRET.send"}]}
        text = remote_store.encrypt_json(store, TOKEN)
        self.assertNotIn("SECRET", text)
        self.assertEqual(remote_store.decrypt_json(text, TOKEN), store)

    def test_wrong_token_or_tampering_returns_none(self):
        text = remote_store.encrypt_json({"configs": []}, TOKEN)
        self.assertIsNone(remote_store.decrypt_json(text, "another-token"))
        blob = bytearray(base64.urlsafe_b64decode(text))
        blob[-1] ^= 1
        self.assertIsNone(
            remote_store.decrypt_json(base64.urlsafe_b64encode(bytes(blob)).decode(), TOKEN)
        )
        self.assertIsNone(remote_store.decrypt_json("not-base64", TOKEN))
        self.assertIsNone(remote_store.decrypt_json("", TOKEN))


class ContentsApiTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(remote_store, "_config", side_effect=lambda name, default="": TOKEN if name == "PERSIST_GITHUB_TOKEN" else default)
        self.addCleanup(patcher.stop)
        patcher.start()

    def test_read_text_decodes_base64(self):
        with patch.object(remote_store, "_request", return_value=response(200, "中文内容")):
            self.assertEqual(remote_store.read_text("config/a.json"), "中文内容")
        with patch.object(remote_store, "_request", return_value=response(404)):
            self.assertIsNone(remote_store.read_text("config/a.json"))
        with patch.object(remote_store, "_request", return_value=None):
            self.assertIsNone(remote_store.read_text("config/a.json"))

    def test_write_text_skips_unchanged_content(self):
        with patch.object(
            remote_store, "_request", return_value=response(200, "same")
        ) as request:
            self.assertTrue(remote_store.write_text("config/a.json", "same", "msg"))
        self.assertEqual(request.call_count, 1)
        self.assertEqual(request.call_args.args[0], "GET")

    def test_write_text_updates_with_sha(self):
        with patch.object(
            remote_store,
            "_request",
            side_effect=[response(200, "old", sha="sha-9"), response(201)],
        ) as request:
            self.assertTrue(remote_store.write_text("config/a.json", "new", "msg"))
        put = request.call_args_list[1]
        self.assertEqual(put.args[0], "PUT")
        body = put.kwargs["json"]
        self.assertEqual(body["sha"], "sha-9")
        self.assertEqual(body["branch"], "master")
        self.assertEqual(base64.b64decode(body["content"]).decode("utf-8"), "new")

    def test_write_text_creates_without_sha(self):
        with patch.object(
            remote_store, "_request", side_effect=[response(404), response(201)]
        ) as request:
            self.assertTrue(remote_store.write_text("config/a.json", "new", "msg"))
        self.assertNotIn("sha", request.call_args_list[1].kwargs["json"])

    def test_write_text_reports_api_failure(self):
        with patch.object(
            remote_store, "_request", side_effect=[None, response(403)]
        ):
            self.assertFalse(remote_store.write_text("config/a.json", "new", "msg"))


class WebhookStoreTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, remote_store, "_WEBHOOK_CACHE", None)
        remote_store._WEBHOOK_CACHE = None

    def test_read_uses_cache_and_decrypts(self):
        store = {"version": 1, "configs": [{"webhook": "https://example.com/key"}]}
        with patch.object(remote_store, "_config", return_value=TOKEN), patch.object(
            remote_store, "read_text", return_value=remote_store.encrypt_json(store, TOKEN)
        ) as read:
            self.assertEqual(remote_store.read_webhook_store(), store)
            self.assertEqual(remote_store.read_webhook_store(), store)
        self.assertEqual(read.call_count, 1)

    def test_write_disabled_without_token(self):
        with patch.object(remote_store, "_config", return_value=""):
            self.assertFalse(remote_store.configured())
            self.assertFalse(remote_store.write_webhook_store({"configs": []}))

    def test_write_encrypts_and_refreshes_cache(self):
        store = {"version": 1, "configs": []}
        with patch.object(remote_store, "_config", return_value=TOKEN), patch.object(
            remote_store, "write_text", return_value=True
        ) as write:
            self.assertTrue(remote_store.write_webhook_store(store))
        path, text, message = write.call_args.args
        self.assertEqual(path, remote_store.WEBHOOK_STORE_PATH)
        self.assertEqual(remote_store.decrypt_json(text, TOKEN), store)
        self.assertIn("加密", message)
        self.assertEqual(remote_store.read_webhook_store(), store)


if __name__ == "__main__":
    unittest.main()
