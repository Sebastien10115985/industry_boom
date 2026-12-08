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

"""市场牛熊状态：后台算法入口。

按 doc/A股牛熊状态评分算法.md 计算五个宽基指数的分值并合成综合分。
页面只读取结果，不再提供人工设置入口。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pandas as pd

from bull_bear import (
    DEFAULT_CONFIG_PATH,
    compute_composite,
    compute_factors,
    compute_group_scores,
    compute_index_scores,
    load_config,
    load_prices,
)
from bull_bear.config import PROJECT_DIR
from bull_bear.report import LATEST_COLUMNS, build_report
from macro_risk import load_regime, save_regime

DEFAULT_REGIME = -80.0
# 随代码分发的只读缓存副本：部署环境 data/ 被清空时用它恢复，避免首次启动联网失败
BUNDLED_DIR = Path(__file__).resolve().parent / "bundled_data" / "regime"


def _persist(value: float) -> None:
    """把自动计算结果写回全局缓存，供其他页面与会话读取。"""
    try:
        if abs(value - load_regime()) >= 0.5:
            save_regime(value, is_admin=True)
    except Exception:
        # 缓存写失败不影响本次计算结果展示
        pass


def _restore_cache_from_bundled(config: Any) -> None:
    """部署环境 data/regime 为空时，从随代码分发的副本恢复缓存（尽力而为）。"""
    # 测试用的临时路径不参与恢复，避免污染测试预期
    if PROJECT_DIR not in config.cache_dir.parents:
        return
    try:
        config.cache_dir.mkdir(parents=True, exist_ok=True)
        for source in BUNDLED_DIR.glob("*.csv"):
            if len(source.stem) != 6 or not source.stem.isdigit():
                continue
            target = config.cache_dir / source.name
            if not target.exists():
                shutil.copy2(source, target)
        for name, attribute in (
            ("bull_bear_latest.json", "latest_path"),
            ("bull_bear_history.csv", "history_path"),
        ):
            source = BUNDLED_DIR / name
            target = getattr(config, attribute)
            if source.exists() and not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
    except Exception:
        pass


def _read_report_from(latest_path: Path, history_path: Path) -> dict[str, Any] | None:
    try:
        latest = json.loads(Path(latest_path).read_text(encoding="utf-8"))
        history = pd.read_csv(history_path, dtype={"date": str}, encoding="utf-8-sig")
        history["date"] = pd.to_datetime(history["date"], errors="coerce")
        history = history.dropna(subset=["date"])
        if "score" not in history.columns and "S" in history.columns:
            history = history.rename(columns={"S": "score"})
        if history.empty or not {"date", "score", "state"}.issubset(history.columns):
            return None
        index_columns = [column for column in history.columns if str(column).startswith("S_")]
        index_history = (
            history[["date", *index_columns]].copy()
            if index_columns
            else pd.DataFrame(columns=["date"])
        )
        return {
            "latest": latest,
            "table": pd.DataFrame(latest.get("indices", []), columns=LATEST_COLUMNS),
            "composite": history[["date", "score", "state"]].copy(),
            "index_history": index_history,
            "cached": True,
        }
    except Exception:
        return None


def load_cached_report(config_path: str | Path = DEFAULT_CONFIG_PATH) -> dict[str, Any] | None:
    """从磁盘读取已算好的牛熊估算结果，页面打开时不做任何计算。"""
    config = load_config(config_path)
    _restore_cache_from_bundled(config)
    report = _read_report_from(config.latest_path, config.history_path)
    if report is not None:
        return report
    return _read_report_from(
        BUNDLED_DIR / "bull_bear_latest.json",
        BUNDLED_DIR / "bull_bear_history.csv",
    )


def compute_full_report(
    force_refresh: bool = False,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> dict[str, Any]:
    """拉取/读取指数数据，完整计算并返回结果表、历史序列与校准摘要。"""
    config = load_config(config_path)
    _restore_cache_from_bundled(config)
    bundle = load_prices(config, force_refresh=force_refresh)
    factors = compute_factors(bundle, config)
    scores = compute_index_scores(factors, config)
    groups = compute_group_scores(scores, config)
    composite = compute_composite(scores, factors, groups, config)
    report = build_report(bundle, factors, scores, groups, composite, config)
    _persist(float(report["latest"]["score"]))
    return report


def compute_or_cached_report(
    force_refresh: bool = False,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> dict[str, Any]:
    """计算牛熊估算；若行情不可用则回退到上次缓存结果，并在提示中说明。"""
    try:
        return compute_full_report(force_refresh=force_refresh, config_path=config_path)
    except Exception as exc:
        cached = load_cached_report(config_path)
        if cached is None:
            raise
        reason = f"行情更新失败，改用已缓存的上次估算结果：{exc}"
        cached["fallback_reason"] = reason
        latest = cached.get("latest")
        if isinstance(latest, dict):
            notes = latest.setdefault("warnings", [])
            if reason not in notes:
                notes.insert(0, reason)
        return cached


def compute_regime(force_refresh: bool = False) -> float:
    """返回当前全市场综合分（-100 ~ 100）。"""
    return float(compute_full_report(force_refresh=force_refresh)["latest"]["score"])
