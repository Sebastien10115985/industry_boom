# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 孔维刚(Kong Weigang, Sebastien)
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
# 软件名称：行业景气度、出口商品和货币流动性分析系统V1.0

"""管理员登录：密钥验证。

密钥来源：环境变量 INDUSTRY_BOOM_ADMIN_KEY 优先，其次 data/admin_secret.txt；
文件缺失时自动生成随机密钥写入（请勿提交到版本库）。
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path

SECRET_FILE = Path(__file__).resolve().parent / "data" / "admin_secret.txt"
ENV_KEY = "INDUSTRY_BOOM_ADMIN_KEY"


def load_admin_secret() -> str:
    """返回管理员密钥；环境变量优先，其次密钥文件（缺失时自动生成）。"""
    env_secret = os.environ.get(ENV_KEY, "").strip()
    if env_secret:
        return env_secret
    try:
        existing = SECRET_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        existing = ""
    if existing:
        return existing
    secret = secrets.token_hex(6)
    SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
    SECRET_FILE.write_text(secret + "\n", encoding="utf-8")
    return secret


def verify_admin_key(key: str) -> bool:
    """常数时间比较密钥，防止计时攻击。"""
    return secrets.compare_digest(str(key).strip(), load_admin_secret())
