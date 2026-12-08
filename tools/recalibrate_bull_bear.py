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

"""按 config/bull_bear.json 的 target_shares 重算并写回阈值。

修改三态目标占比后运行：
    python tools/recalibrate_bull_bear.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bull_bear import (  # noqa: E402
    compute_composite,
    compute_factors,
    compute_group_scores,
    compute_index_scores,
    load_config,
    load_prices,
)
from bull_bear.calibration import suggest_thresholds  # noqa: E402


def main() -> None:
    config = load_config()
    bundle = load_prices(config)
    factors = compute_factors(bundle, config)
    scores = compute_index_scores(factors, config)
    groups = compute_group_scores(scores, config)
    composite = compute_composite(scores, factors, groups, config)

    suggestions = suggest_thresholds(scores, composite, config)
    config.thresholds.update(suggestions)
    config.save()

    print("目标三态占比：", config.target_shares)
    for key, value in suggestions.items():
        print(f"{key}: bear={value['bear']:.0f}, bull={value['bull']:.0f}")
    print("已写回配置：config/bull_bear.json")


if __name__ == "__main__":
    main()
