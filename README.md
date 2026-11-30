# ST 摘帽潜力股票池 & 自动排雷监控 (st_stock v2)

每天北京时间 **09:00** 和 **20:00** 自动扫描全市场 ST/*ST 股票，完成以下动作：
1. **自动排雷（筛除不能碰的高危股）**：剔除股价低于 1.5 元（逼近 1 元面值退市）、净资产为负（资不抵债）、近 30 天发过立案调查 / 终止上市 / 破产清算 / 摘帽被拒 / 业绩预亏公告的股票。
2. **建立可关注 ST 股票池**：筛选出“三季报净利润>0、扣非净利润>0、净资产>0”的财务稳健股，以及近期触发“申请摘帽、扭亏、业绩预告、重整计划执行完毕、资金占用清偿”公告的标的。
3. **自动生成人话版表格**：
   - 在 GitHub 仓库根目录自动更新 `st_pool_report.md`（打开仓库即可直接看完整表格）和 `st_pool.csv`（可下载用 Excel 打开）。
   - 同时通过 **PushPlus / Server酱** 推送精选 HTML 表格到微信。

## 使用方法（直接覆盖上传到 `st_stock` 仓库）
1. 解压压缩包，将所有文件上传覆盖到你的 `st_stock` 仓库根目录（含 `.github/workflows/monitor.yml`、`st_pool_monitor.py`、`requirements.txt`、`README.md`）。
2. 确保仓库 **Settings -> Secrets and variables -> Actions** 中已经配置了 `PUSHPLUS_TOKEN`（沿用你之前的配置即可，无需重配）。
3. 进入仓库 **Actions** -> **ST股票池与摘帽风险监控** -> 点击 **Run workflow** 手动测试。约 1 分钟后：
   - 微信会收到手机版表格推送；
   - 刷新 GitHub 仓库首页，会自动多出 `st_pool_report.md` 和 `st_pool.csv` 两个最新报表文件。
