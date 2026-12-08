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

"""A股牛熊状态评分算法（五宽基指数、三因子、分位标准化、广度调节）。"""

from .config import DEFAULT_CONFIG_PATH, RegimeConfig, load_config, ruler_bands
from .data_loader import IndexDataError, PriceBundle, load_prices
from .factors import compute_factors
from .scoring import (
    compute_composite,
    compute_group_scores,
    compute_index_scores,
    state_of,
)
from .calibration import calibrate_series, suggest_thresholds
from .report import build_report

__all__ = [
    "DEFAULT_CONFIG_PATH",
    "RegimeConfig",
    "load_config",
    "ruler_bands",
    "IndexDataError",
    "PriceBundle",
    "load_prices",
    "compute_factors",
    "compute_index_scores",
    "compute_group_scores",
    "compute_composite",
    "state_of",
    "calibrate_series",
    "suggest_thresholds",
    "build_report",
]
