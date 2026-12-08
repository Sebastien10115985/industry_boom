# 详细设计文档

本文档面向开发和维护者，包括架构、模块、数据存储、接口与流程说明。产品使用方式见 [README.md](../README.md)，牛熊评分的完整算法规格见 [A股牛熊状态评分算法.md](A股牛熊状态评分算法.md)。

## 1. 设计目标与边界

- 以本地文件为唯一持久化层，不依赖数据库服务；所有结果可离线回放。
- 以申万三级行业为横截面排名单元，严格按公告日构建点时快照，避免前视偏差。
- 所有采集与更新入口都可从页面或命令行触发，单个数据源失败不阻断其它数据源。
- 消息催化除了价量与技术面提示，可以手动输入关键词，来检索相关新闻或政策事件。
- 所有输出均为研究筛选结果，不构成收益预测或投资建议。

## 2. 总体架构

```mermaid
flowchart TD
    A["公开数据源<br/>巨潮 / 统计局 / 海关 / 中金所 / akshare / 东方财富"] --> B["采集与刷新层<br/>*_provider.py / liquidity_sources.py / bull_bear/data_loader.py / catalyst.py"]
    B --> C["本地缓存层<br/>catalog/ + data/*.csv + data/*.json"]
    C --> D["计算与评分层<br/>ranking.py / prosperity.py / liquidity.py / bull_bear/ / catalyst.py"]
    D --> E["应用层<br/>app.py Streamlit 页面"]
    D --> F["调度层<br/>daily_refresh.py"]
    E --> G["导出层<br/>wechat_export.py"]
    F --> C
    G --> H["data/export/wechat/gzhYYYYMMDD/<br/>Markdown + PNG + 自包含 HTML"]
```

系统没有自建 HTTP 服务，只有两类入口：Streamlit Web UI（`app.py`）和命令行工具（`cli.py`、`online_cli.py`、`daily_refresh.py` 等）。外部网站仅作为数据提供方，程序以客户端方式低频访问。

## 3. 模块划分

| 层次 | 模块 / 文件 | 职责 |
|---|---|---|
| 应用入口 | `app.py` | Streamlit 主界面，包含风险预警、观察库、行业景气度、行业详情、海关数据、流动性分析、消息催化、数据质量、公告证据、算法说明等页签；管理员侧栏提供公众号导出。 |
| 启动器 | `launcher.py` | Windows EXE 启动本地 Streamlit（默认 8501）并打开浏览器。 |
| 命令行 | `cli.py` | 静态文件的季度排名，`--input/--as-of/--report-period/--output`。 |
| 命令行 | `online_cli.py` | 在线命令：`catalog-wind`、`catalog-freeze`、`update`、`rank`、`prosperity`、`constituents`、`industry sync/rank/list`、`financing sync`。 |
| 命令行 | `user_commands.py` | 解析侧栏中文命令，如「更新知名公司」「更新行业景气度」。 |
| 调度 | `daily_refresh.py` | 收盘后按缓存日期逐源核对并增量刷新，结果写入 `data/daily_refresh_status.json`。 |
| 行业基础 | `public_industry_taxonomy.py`、`industry_match.py`、`industry_catalog.py`、`sw_constituents.py` | 内置申万行业目录、名称模糊匹配、行业模型固化、成分公司快照读取。 |
| 财报管线 | `industry_pipeline.py`、`disclosure_pipeline.py`、`cninfo_provider.py`、`financial_extract.py` | 巨潮公告检索、PDF 下载与财务抽取、全市场公告同步、市值与融资分红补齐、行业内排名。 |
| 行业评分 | `ranking.py`、`data_io.py` | 横截面百分位评分、模型权重、输入规范化与去重。 |
| 景气 | `nbs_provider.py`、`prosperity.py`、`prosperity_mapping.py` | 统计局月度数据抓取、景气打分、统计行业到申万三级行业映射。 |
| 海关 | `customs_provider.py` | 海关总署英文站月度公报抓取、`customs_monthly.csv` 维护与中文站 HTML 回填。 |
| 流动性 | `liquidity_sources.py`、`liquidity.py` | 七类流动性指标抓取/缓存、同向化、滚动 Z-score、加权合成。 |
| 牛熊 | `bull_bear/` | `data_loader.py` 拉取与缓存、`factors.py` 因子、`scoring.py` 综合、`calibration.py` 阈值校准、`report.py` 输出。 |
| 牛熊适配 | `regime_provider.py` | 缓存恢复、`bundled_data/regime/` 回退、重算失败回退。 |
| 期货 IF | `cffex_provider.py` | 中金所 IF 主力连续日线下载与缓存。 |
| 消息催化 | `catalyst.py` | 期货/股票日线、分位评分、状态判定、价量提示、关键词与财经快讯获取。 |
| 行情补充 | `market_cap_provider.py`、`financing_dividend_provider.py` | 个股市值、历史融资与累计分红缓存。 |
| 投票与评论 | `macro_risk.py` | 管理员/会话维度的评论存储、宏观状态手工登记。 |
| 导出 | `wechat_export.py`、`admin_auth.py` | Markdown、PNG、自包含 HTML 生成；管理员密钥校验。 |
| 工具脚本 | `tools/*.py` | 行业分类刷新、成分固化/合并、海关回填、阈值重校准、EXE 构建。 |

## 4. 数据存储设计

项目不使用关系型数据库。所有持久化为本地 CSV / JSON / XLSX，文件被 `.gitignore` 分级管理：目录结构、行业快照和必要回退数据入库；运行缓存不入库。

| 路径 | 格式 | 写入方 | 读取方 | 说明 |
|---|---|---|---|---|
| `catalog/sw_l3_taxonomy.csv` | CSV | `public_industry_taxonomy.py` | 页面、命令行 | 内置申万 2021 三级行业目录。 |
| `catalog/sw_l3_constituents.csv` | CSV | `tools/freeze_sw_constituents.py` | `sw_constituents.py` | 公开来源固化的三级行业成分快照。 |
| `catalog/catalog_metadata.json` | JSON | `online_cli.py catalog-freeze/catalog-wind` | 目录模块 | 记录来源、日期与 SHA-256 校验。 |
| `data/industries/<行业ID>.csv` | CSV | `industry_pipeline.py` | 观察库、行业详情、排名 | 每个三级一份财报点与排名缓存。 |
| `data/industries/_search_log.csv` | CSV | `industry_pipeline.py` | 增量同步 | 公告检索台账，7 天冷却期避免重复查询。 |
| `data/prosperity/nbs_monthly.csv` | CSV | `nbs_provider.py` | `prosperity.py` | 统计局分行业月度工业增加值与利润。 |
| `data/prosperity/customs_monthly.csv` | CSV | `customs_provider.py` | 海关页 | 重点出口商品当月金额、累计金额与同比。 |
| `data/prosperity/cffex_if_daily.csv` | CSV | `cffex_provider.py` | 风险预警页 | IF 主力连续日线。 |
| `data/liquidity/*.csv` | CSV | `liquidity_sources.py` | `liquidity.py` | DR007、国债、两融、M1/M2、社融等原始值。 |
| `data/regime/<代码>.csv` | CSV | `bull_bear/data_loader.py` | 牛熊计算 | 五个宽基指数日线。 |
| `data/regime/bull_bear_history.csv` | CSV | `bull_bear/report.py` | 风险预警页、导出 | 综合分历史序列。 |
| `data/regime/bull_bear_latest.json` | JSON | `bull_bear/report.py` | 风险预警页、导出 | 最新五指数、分组、广度与状态。 |
| `bundled_data/regime/` | CSV/JSON | 随仓库分发 | `regime_provider.py` | 部署环境无 `data/` 时的只读回退。 |
| `data/catalyst/<代码>_daily.csv` | CSV | `catalyst.py` | 消息催化、底部放量 | 期货/股票日线。 |
| `data/catalyst/score_<代码>.csv` | CSV | `catalyst.py` | 消息催化页 | 分值曲线缓存。 |
| `data/catalyst/meta_<代码>.json` | JSON | `catalyst.py` | 消息催化页 | 日线指纹与参数签名，用于增量重建。 |
| `data/catalyst/alerts.json` | JSON | `catalyst.py` | 消息催化页 | 价量提示台账。 |
| `data/catalyst/keywords/<代码>.json` | JSON | 随仓库分发 | 消息催化页 | 各板块财经快讯本地筛选词。 |
| `data/market_cap.csv` | CSV | `market_cap_provider.py` | 财报管线 | 个股市值快照，最大陈旧度 1 天。 |
| `data/financing_dividend.csv` | CSV | `financing_dividend_provider.py` | 财报管线 | 融资与分红累计值。 |
| `data/model_weights.json` | JSON | 页面 | 行业详情 | 各 tab 自定义评分权重，按 tab 隔离。 |
| `data/liquidity/custom_weights.json` | JSON | 页面 | 流动性页 | 自定义指标权重。 |
| `data/display_mode.json` | JSON | 页面 | 全站 | 演示模式开关，用于录屏脱敏。 |
| `data/daily_refresh_status.json` | JSON | `daily_refresh.py` | 页面 | 刷新运行台账。 |
| `data/export/wechat/gzhYYYYMMDD/` | MD/PNG/HTML | `wechat_export.py` | 用户 | 公众号导出产物。 |

配置集中在 `config/bull_bear.json` 与 `config/catalyst.json`。管理员密钥优先取环境变量 `INDUSTRY_BOOM_ADMIN_KEY`，其次 `data/admin_secret.txt`。

## 5. 核心算法

### 5.1 通用行业评分

所有指标在同一三级行业内转换为 0—100 百分位分。

| 指标 | 权重 | 方向 |
|---|---:|---|
| 营收增长率 | 12.5% | 越高越好 |
| 利润增长率 | 12.5% | 越高越好 |
| 毛利率 | 25% | 越高越好 |
| 市值 | 10% | 越高越好 |
| 营收 | 20% | 越高越好 |
| 净利润 | 20% | 越高越好 |

利润上年同期为正时使用普通同比；不为正时使用对称增长率：

$$
g=\frac{2(P_t-P_{t-1})}{|P_t|+|P_{t-1}|}
$$

原始综合分为 `Σ(权重 × 百分位分)`，缺失指标按 50 分中性值处理，再施加完整度惩罚：

$$
S=S_{raw}\times(0.8+0.2C)
$$

其中 \(C\) 为已有数据对应的权重之和；默认 \(C<60\%\) 的公司不参与排名。

### 5.2 行业景气度

国家统计局口径，使用近 N 月分行业工业增加值与利润总额数据：

| 分项 | 权重 |
|---|---:|
| 近 N 月利润增长率均值 | 45% |
| 近 N 月工业增加值增长率均值 | 25% |
| 最新月利润增长率 | 15% |
| 利润增长动量（最新 − 均值） | 15% |

缺失分项按 50 分中性值计入并在 `data_note` 说明。统计行业到申万行业的映射在 `prosperity_mapping.py`，优先按申万二级行业映射并展开为全部三级行业。仅能从利润发布页取到数据的行业在页面以 `*` 标注。

### 5.3 流动性指数

七个指标先同向化（利率类乘 −1），再按各自频率做滚动 Z-score（周度 52 周、月度 36 个月），最后加权合成。月度数据按次月 10 日生效。

| 分组 | 指标 | 频率 | 总指数权重 | 子指数权重 |
|---|---|---|---:|---:|
| 短期资金价格与市场风偏 | DR007 | 周 | 15% | 40.5% |
| 短期资金价格与市场风偏 | 两融余额 | 周 | 11% | 29.7% |
| 短期资金价格与市场风偏 | 两融余额同比 | 周 | 11% | 29.8% |
| 信用货币长期利率与增速 | M1-M2 剪刀差 | 月 | 18% | 28.6% |
| 信用货币长期利率与增速 | M2 同比 | 月 | 12% | 19.0% |
| 信用货币长期利率与增速 | 社融存量同比 | 月 | 18% | 28.6% |
| 信用货币长期利率与增速 | 十年期国债收益率 | 周 | 15% | 23.8% |

流动性总指数 = `0.37 × 短期子指数 + 0.63 × 长期子指数`。组内缺失时按现有指标归一化补位。指数图叠加滚动均线和 80% 波动区间（10%~90% 分位带）。

### 5.4 A股牛熊综合分

1. 单指数三因子：`f1=(C−MA60)/MA60`（50%）、`f2=MA60/MA60_{t−20}−1`（30%）、`f3=MA120/MA120_{t−60}−1`（20%）。
2. 每个因子取过去 1250 个交易日百分位 `p`，映射 `z=2p−1`，窗口仅含当日及之前数据。
3. 单指数分 `S_i = clip(100×(0.5z1 + 0.3z2 + 0.2z3), −100, 100)`。
4. 分组：大盘价值 = (上证50 + 沪深300)/2；中证500 单列；成长 = (创业板指 + 科创50)/2。三组按 40%/20%/40% 合成 `S_base`。
5. 广度 `breadth` = 收盘价站上 MA60 的指数占比，`z_b = 2×breadth − 1`，最终 `S = clip(S_base×(1 + 0.3×z_b), −100, 100)`。
6. 状态按历史三态占比校准，当前综合分阈值 `< −21` 熊市、`> 47` 牛市，中间震荡市。参数集中在 `config/bull_bear.json`，完整规格见 [A股牛熊状态评分算法.md](A股牛熊状态评分算法.md)。

### 5.5 商品分值

大宗商品价格，按当日收盘价在滚动窗口内的百分位 `p` 映射为 `score = 200p − 100`，取值 −100~100。状态分为深牛、牛、震荡、熊、深熊五档，背景带按五档着色，阈值线为深灰虚线。

### 5.6 底部放量观察

底部放量只分析**观察库中的股票**，不扫描全市场，也不使用消息催化的期货标的池。筛选对象先在观察库中取综合得分严格大于 60 的股票，再按以下口径筛选投机观察标的池：

1. 近 250 个交易日价格分位 ≤ 15%。
2. 近 40 个交易日（约两个月）未创 250 日新低。
3. 近 5 个交易日内，成交额代理（收盘价 × 成交量）至少连续 3 日递增。

结果以 Markdown 表格进入公众号导出；无命中写「暂无底部起量标的可观察。」。

### 5.7 景气详情：股票观察库

景气详情的股票观察库需要展示融资分红信息。巨潮的定期报告公告不含公司历史融资与分红汇总，因此该部分数据取自东方财富：

- F10「融资分红」页（`BonusFinancing/PageAjax`）：历年分红合计、增发/配股明细；
- 数据中心「IPO 申购」表（`RPTA_APP_IPOAPPLY`）：首发募集资金总额。

对外展示三项核心口径：

- 历史融资总额 = IPO 募资 + 增发净募资 + 配股募资（元）；
- 历史分红总额 = 历年实施分红合计（元）；
- 分红融资比 = 分红总额 / 融资总额（越小说明从市场拿得多、回报得少，`<1` 表示拿的比还的多）；
- 上市日期：用于「上市超 20 年且分红融资比 < 0.6」的灰化提示。

缓存文件为 `data/financing_dividend.csv`。此类数据变化极低频（分红按年实施），缓存默认 90 天有效；页面展示只读缓存，联网拉取走命令行或财报同步流程。

### 5.8 子行业模型

| 模型 | 营收 | 净利润 | 营收增长 | 利润增长 | 毛利率 | 适用 |
|---|---:|---:|---:|---:|---:|---|
| `growth` | 10% | 15% | 20% | 30% | 25% | 软件、半导体、电子设备 |
| `innovative_drug` | 10% | 15% | 20% | 30%（对称） | 25% | 化学制剂、生物制品、CXO |
| `quality` | 10% | 25% | 10% | 15% | 40% | 食品饮料、品牌消费 |
| `cyclical` | 20% | 30% | 10% | 25% | 15% | 金属、矿业、化工、能源 |
| `scale` | 30% | 30% | 10% | 15% | 15% | 公用事业、运输、建筑工程 |

金融行业单独使用 `bank`、`securities`、`insurance` 模型；若 PDF 未提取到足够监管指标，则整体切换到 `financial_report` 后备模型（营收 20%、净利润 30%、营收增长 20%、利润增长 30%），并在 `model_fallback_reason` 记录原因。

## 6. 接口说明

### 6.1 页面入口

- Streamlit：`streamlit run app.py`，默认端口 8501。
- 管理员：会话内登录后可刷新数据并导出公众号内容。
- 侧栏中文命令：`更新知名公司`、`更新全部公司`、`更新公司 600000.SH`、`更新行业景气度`，可追加 `截止 YYYY-MM-DD`。

### 6.2 命令行入口

```powershell
# 静态季度排名
python cli.py --input wind_data.xlsx --as-of 2026-10-31 --report-period 2026-09-30 --output output/2026Q3.xlsx

# 公告同步与排名
python online_cli.py update --scope seed --as-of 2026-10-31
python online_cli.py rank --as-of 2026-10-31 --output output/latest.xlsx

# 三级行业财报管线
python online_cli.py industry sync --industry 数字芯片设计 --as-of 2026-11-02
python online_cli.py industry rank --industry 数字芯片设计 --as-of 2026-11-02 --output output/数字芯片设计.xlsx

# 景气、成分、海关、流动性、牛熊
python online_cli.py prosperity --months 6 --window 6 --top-n 5 --output output/prosperity.xlsx
python online_cli.py constituents --industry 半导体设备
python -c "from customs_provider import update_customs; print(update_customs(months=13).shape)"
python -c "from liquidity_sources import update_liquidity_cache; print(update_liquidity_cache())"
python -c "from regime_provider import compute_or_cached_report; print(compute_or_cached_report(force_refresh=True)['latest'])"

# 统一刷新
python daily_refresh.py --force
```

### 6.3 出站数据源与更新周期

| 数据源 | 官方更新周期 | 项目更新入口 |
|---|---|---|
| 巨潮资讯正式定期报告 | 每年 4 期，4/8/10 月底为高峰 | `industry_pipeline.sync_industry_reports()`、`disclosure_pipeline.sync_official_reports()` |
| 申万三级行业成分 | 静态快照，官方约半年调整 | `tools/freeze_sw_constituents.py` |
| 国家统计局工业增加值、利润 | 月度，次月中旬/下旬 | `nbs_provider.update_history()` |
| 海关重点出口商品量值 | 月度公报，次月 18 日前后 | `customs_provider.update_customs()` |
| 中金所 IF 主力连续日线 | 交易日每日 | `cffex_provider.update_if_daily()` |
| DR007 / 两融余额 / 十年期国债 | 交易日每日 | `liquidity_sources.update_liquidity_cache()` |
| M1/M2、社融存量与同比 | 月度，次月 10 日前后 | `liquidity_sources.update_liquidity_cache()` |
| 五个宽基指数日线 | 交易日每日 | `regime_provider.compute_or_cached_report(force_refresh=True)` |
| 消息催化期货/股票日线 | 交易日每日 | `catalyst.build_symbol_report()`、`load_or_fetch_daily()` |
| 个股市值行情 | 快照，最大陈旧度 1 天 | `market_cap_provider.sync_market_caps()` |
| 财经快讯 | 7×24 滚动，手动获取 | `catalyst.fetch_finance_news()` |

采集失败时保留现有缓存并在页面提示，不覆盖已有数据。

## 7. 关键流程

### 7.1 财报与行业排名

```mermaid
flowchart TD
    A["申万行业目录 / 成分快照"] --> B["巨潮全文检索<br/>机构ID + 定期报告类别"]
    B --> C["PDF 下载与财报抽取<br/>financial_extract.py"]
    C --> D["市值 / 融资分红补齐"]
    D --> E["写入 data/industries/&lt;ID&gt;.csv"]
    E --> F["确定共同报告期"]
    F --> G["ranking.py 行业内百分位排名"]
    G --> H["观察库 / 行业详情 / Excel"]
```

要点：

- 按公告日构建点时快照，同一公司同一报告期保留截止日前最后一次修订。
- 共同报告期默认取最新；若披露公司不足行业半数或不足 5 家，回退到覆盖率足够的报告期。
- 检索台账 `data/industries/_search_log.csv` 对同一公司同一截止日设置 7 天冷却期。
- PDF 提取保留 `source_url`、`extraction_confidence`、`needs_review`，低置信度需人工复核。
- 三季报标题写作「三季度报告」、大型公司按日期倒序翻页漏掉定期报告的问题已通过精确查询修复。

### 7.2 景气、海关与流动性

```mermaid
flowchart LR
    A["统计局月度附件"] --> B["nbs_provider.py"] --> C["prosperity.py 打分"] --> D["prosperity_mapping.py 映射申万三级"]
    E["海关总署英文站公报"] --> F["customs_provider.py"] --> G["customs_monthly.csv"] --> H["海关页曲线"]
    I["DR007 / 国债 / 两融 / M1M2 / 社融"] --> J["liquidity_sources.py"] --> K["liquidity.py 同向化+Z-score"] --> L["流动性三指数"]
```

### 7.3 牛熊、消息催化与刷新

```mermaid
flowchart TD
    A["akshare 五指数日线"] --> B["bull_bear/data_loader.py"] --> C["factors / scoring / calibration"] --> D["bull_bear_latest.json + history.csv"]
    E["akshare 商品与股票日线"] --> F["catalyst.py 分位评分"] --> G["score/meta/alerts 缓存"] --> H["消息催化页 + 底部放量观察"]
    D --> I["风险预警页"]
    I --> J["daily_refresh.py 逐源核对"]
    H --> J
    J --> K["data/daily_refresh_status.json"]
```

### 7.4 公众号导出

```mermaid
flowchart TD
    A["管理员点击输出公众号内容"] --> B["导出前逐源校验并补更"]
    B --> C["组装 blocks<br/>heading/text/table/image"]
    C --> D["Altair 图表内联数据并固定宽度"]
    D --> E["保存 PNG"]
    E --> F["生成 Markdown 占位图"]
    E --> G["Base64 内嵌进自包含 HTML"]
    F & G --> H["data/export/wechat/gzhYYYYMMDD/"]
```

导出章节顺序：风险预警 → 流动性分析 → 行业景气与详情 → 底部放量观察 → 海关数据 → 大宗商品价格 → 公网地址 → 免责声明。表格最多保留 60 行，底部放量标的池按全量输出。

## 8. 输入数据约定

静态导入必需字段：

- `company_id`：证券代码
- `report_period`：报告期
- `announcement_date`：公告日期
- `industry_l3_id` 或 `industry_l3_name`：三级行业 ID 或名称（仅给名称时自动模糊匹配）

建议同时提供 `company_name`、`industry_l3_name`、`model_type` 及模型所需指标。金额单位可自定，但同一期必须一致；比率统一使用小数或百分数均可，因为横截面百分位排名不受统一倍数影响。修订公告保留为独立记录，程序按截止日选取最后一次公告。

## 9. 边界与注意事项

- 这是研究筛选模型，不是收益预测模型；正式使用前应做历史点时回测，纳入退市公司并计入交易成本。
- 低置信度 PDF 抽取结果需要打开原公告复核；有万得结构化财务数据权限时，生产环境应优先使用结构化字段。
- 演示模式会隐藏证券代码并将公司名替换为「示例企业N」，用于录屏合规，设置保存在 `data/display_mode.json`。
- 导出目录、运行缓存与刷新台账均为运行产物，历史日期目录保留便于归档。

## 10. 相关文档

- [README.md](../README.md)：安装、启动与快速示例
- [A股牛熊状态评分算法.md](A股牛熊状态评分算法.md)：牛熊评分完整规格
