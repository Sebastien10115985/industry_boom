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

### 云端持久化（可选）

Streamlit Cloud / ModelScope 实例重启会丢失运行时写入的文件。在应用的环境变量或
Streamlit Secrets 中配置以下变量，即可把数据回写到部署源仓库 `Sebastien10115985/industry_boom`：

| 变量 | 说明 |
| --- | --- |
| `PERSIST_GITHUB_TOKEN` | 必填，该仓库 contents 读写权限的 fine-grained PAT |
| `PERSIST_GITHUB_REPO` | 可选，默认 `Sebastien10115985/industry_boom` |
| `PERSIST_GITHUB_BRANCH` | 可选，默认 `master` |

启用后：日任务生成的 `catalog/sw_l3_constituents.csv` 与 `sw_constituents.py` 以纯文本回写；
网页新增的机器人 Webhook 配置用令牌派生的密钥加密后写入 `config/webhook_store.enc.json`，
公开仓库里只有密文。未配置时自动降级为运行实例本地文件。令牌属于密钥，不要写入源码或提交。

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
