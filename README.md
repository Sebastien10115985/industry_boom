---
domain:
tags:
- dashboard
datasets:
  evaluation:
  test:
  train:
models:
# deployspec:
#   entry_file: app.py
license: Apache License 2.0
---

# 行业景气 | 出口商品 | 流动性观察看板

> 在线访问（ModelScope）：https://sebastienkwg-industryboom-and-liquidityanalysis-of.ms.show
>
> 在线访问（Streamlit Cloud）：https://industryboom-and-liquidityanalysis-of-china.streamlit.app/

本地运行的 Streamlit 观察看板。内置申万三级行业目录（无需万得授权），从公开数据源整理财报、行业景气、重点出口商品、流动性、A股牛熊状态和消息催化信号；管理员可一键生成公众号文章素材。研究筛选用途，不构成投资建议。

## 功能概述

- **观察库 / 行业详情**：按三级行业检索正式定期报告，构建点时快照，行业内百分位排名，并展示历史财务趋势。
- **行业景气度**：国家统计局口径的月度景气打分，映射到申万三级行业并列出排名靠前公司。
- **海关数据**：跟踪重点出口商品的当月金额、累计金额与累计同比。
- **流动性分析**：七个指标同向化、滚动 Z-score 后合成短期/长期指数与总指数。
- **风险预警**：五个宽基指数计算牛熊综合分与状态，含历史曲线与 IF 主力合约图。
- **消息催化**：油、铜、锂、金银的纯技术面分值曲线与价量提示，支持本地关键词筛选财经快讯。
- **公众号导出**：管理员导出 Markdown、PNG 和自包含 HTML，浏览器打开后可整页复制到公众号后台。

## 技术栈

- Python 3.11、Streamlit
- pandas、Altair、`vl-convert-python`
- akshare 及公开网页/API 采集，公告 PDF 文本抽取
- 本地 CSV / JSON / XLSX 文件缓存，无数据库服务
- Windows 可通过 `launcher.py` 打包启动

## 快速安装 / 启动

在 PowerShell 中进入项目根目录（含 `app.py` 的目录）：

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
streamlit run app.py
```

若激活虚拟环境时提示禁止运行脚本，先执行：

```powershell
Set-ExecutionPolicy RemoteSigned -Scope CurrentUser
```

首次启动时本地可能没有财报缓存。可在「行业详情」页选定三级行业后点「拉取近一年财报」，或用下方命令拉取。

## 简单示例

同步并排名某个三级行业：

```powershell
python online_cli.py industry sync --industry 数字芯片设计 --as-of 2026-11-02
python online_cli.py industry rank --industry 数字芯片设计 --as-of 2026-11-02 --output output/数字芯片设计.xlsx
```

收盘后统一刷新各数据源：

```powershell
python daily_refresh.py --force
```

海关中文月报可用附件 URL 自动下载并导入，`--url` 支持海关 `attachDir` 的 XLS/XLSX 直链，也支持 Office viewer 链接中的 `src` 参数；重复传入可批量处理。先 dry-run，确认后再写库：

```powershell
python tools/import_customs_html_dir.py --url "海关附件直链或Office viewer链接"
python tools/import_customs_html_dir.py --url "海关附件直链或Office viewer链接" --apply
```

下载文件归档到 `data/customs_html_backfill/`，写库前自动备份 CSV。完整月报覆盖同月全部旧记录；8 号左右只有部分商品的快报须显式加 `--allow-partial --apply`，后续完整月报会补齐并替换它。月份只从工作表标题识别，不按随机附件 ID 猜测。提供 URL 后无需人工下载；从文章页自动发现附件仍可能受网站 Cookie/瑞数限制。

页面操作：管理员登录后，侧栏点击「输出公众号内容」，按当天日期生成 Markdown、PNG 与自包含 HTML。

## 云端定时刷新

常驻部署实例（如 ModelScope）上，应用启动时会起一个内嵌后台线程，按北京时间在交易与盘后时段（默认每小时第 17 分）自动执行 `daily_refresh.main()`，逐源校验并只刷新过期数据，周末自动跳过。不再依赖 GitHub Actions 定时门铃（高频 cron 会被平台限流丢弃）。Streamlit Cloud 无人访问会休眠，休眠时定时线程暂停，因此定时刷新以常驻部署为主。只刷新容器内缓存，不回写 git；容器重置后以部署仓库为准。

可用环境变量调整：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `ENABLE_INTERNAL_SCHEDULER` | `1` | 设为 `0` 关闭内嵌定时（本地/测试建议关闭） |
| `REFRESH_SCHEDULE_HOURS` | `9-17` | 触发小时窗口，支持 `9-17` 区间或 `9,10,16` 列表；全天用 `0-23` |
| `REFRESH_SCHEDULE_MINUTE` | `17` | 每小时第几分钟触发（错峰，避开整点高负载） |
| `SCHEDULER_RUN_ON_START` | `0` | 设为 `1` 时启动后立即先补一轮（云端冷启动建议开启，本地/测试勿开） |

GitHub 的 `daily-refresh` 工作流已停用 schedule，仅保留 `workflow_dispatch` 作为手动触发备用。

## 链接入口

- 在线看板（ModelScope）：https://sebastienkwg-industryboom-and-liquidityanalysis-of.ms.show
- 在线看板（Streamlit Cloud）：https://industryboom-and-liquidityanalysis-of-china.streamlit.app/
- 详细设计：[doc/design.md](doc/design.md)
- A股牛熊算法规格：[doc/A股牛熊状态评分算法.md](doc/A股牛熊状态评分算法.md)
- 仓库克隆（GitHub → Gitee → ModelScope）：

```bash
git clone https://github.com/Sebastien10115985/industry_boom
git clone https://gitee.com/SebastienKwg/industry-boom
git clone https://www.modelscope.cn/studios/SebastienKwg/industryboom-and-liquidityanalysis-of-china.git
```
