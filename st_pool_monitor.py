import csv
import datetime
import os
import re
import time
import requests

# 北京时间 (UTC+8)
TZ_CN = datetime.timezone(datetime.timedelta(hours=8))
NOW = datetime.datetime.now(TZ_CN)
TODAY_STR = NOW.strftime("%Y-%m-%d")

# 公告回看天数（默认 3 天，兼顾跨周末；想只看当天可改为 1）
ANNOUNCEMENT_LOOKBACK_DAYS = 3
# 风险排雷公告回看天数（过去 30 天内若有立案调查/终止上市风险提示，直接筛除）
RISK_LOOKBACK_DAYS = 30
# 最低安全股价阈值（低于 1.5 元接近 1 元面值退市红线，直接筛除）
MIN_SAFE_PRICE = 1.5

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
}

# ==============================================================================
# 1. 信号规则与“人话翻译”配置
# ==============================================================================

# 利好/关注类公告关键词
POSITIVE_RULES = [
    {
        "name": "获批摘帽",
        "pattern": r"撤销.*风险警示(?!.*不予)",
        "exclude": r"申请|不予|拟|问询|延期",
        "verdict": "🟡 利好兑现（防高开低走）",
        "meaning": "交易所已批准摘帽，好票常一字板买不进，能买进的反而要防获利盘砸盘。",
        "score": 25,
    },
    {
        "name": "申请摘帽",
        "pattern": r"申请撤销.*(?:ST|风险警示)",
        "exclude": r"不予|延期",
        "verdict": "🟢 可以适当关注",
        "meaning": "公司认为已达标并正式向交易所提交摘帽申请，通常是资金博弈的活跃期。",
        "score": 30,
    },
    {
        "name": "重整计划执行完毕",
        "pattern": r"重整计划执行完毕|重整计划已执行完毕",
        "exclude": r"未|延期|风险",
        "verdict": "🟢 可以适当关注",
        "meaning": "债务危机和历史包袱基本出清，新资方入场，公司迎来基本面重生。",
        "score": 28,
    },
    {
        "name": "资金占用已清偿",
        "pattern": r"资金占用.*(?:清偿|归还|解决|整改完毕)|(?:清偿|归还|解决).*资金占用",
        "exclude": r"未|未能|新增|风险提示",
        "verdict": "🟢 可以适当关注",
        "meaning": "大股东掏空公司的钱还上了，触发 ST 的核心违规障碍已消除。",
        "score": 25,
    },
    {
        "name": "业绩扭亏",
        "pattern": r"扭亏|扭亏为盈",
        "exclude": r"未能|风险",
        "verdict": "🟢 可以适当关注",
        "meaning": "公司从亏钱变成赚钱，是财务类 *ST 解除退市警报的最核心前提。",
        "score": 22,
    },
    {
        "name": "业绩预告",
        "pattern": r"业绩预告|业绩快报",
        "exclude": r"预亏|首亏|续亏|下修",
        "verdict": "🟡 需核对盈亏细节",
        "meaning": "公司提前剧透年度成绩单，需确认是否盈利且营收达标（主板3亿/双创1亿）。",
        "score": 10,
    },
]

# 高危排雷类公告关键词（命中即判定“风险过大”，直接筛除不碰）
DANGER_RULES = [
    {
        "name": "涉嫌违法被立案",
        "pattern": r"立案告知书|立案调查",
        "reason": "🔴 风险极大：被证监会立案调查，随时可能面临财务造假处罚或强制退市，坚决不碰。",
    },
    {
        "name": "终止上市/退市警报",
        "pattern": r"终止上市|可能被终止上市|退市风险提示|面值退市|股票停牌暨退市",
        "reason": "🔴 风险极大：已触发或逼近强制退市红线，存在血本无归风险，坚决不碰。",
    },
    {
        "name": "摘帽被拒",
        "pattern": r"不予撤销.*风险警示",
        "reason": "🔴 风险变大：交易所驳回摘帽申请，短期极易连续跌停，坚决不碰。",
    },
    {
        "name": "破产清算",
        "pattern": r"宣告破产|破产清算",
        "reason": "🔴 风险极大：进入破产清算程序（非重整），股票面临归零风险，坚决不碰。",
    },
    {
        "name": "业绩预亏/续亏",
        "pattern": r"业绩预告.*(?:预亏|续亏|亏损)|预计.*亏损",
        "reason": "🔴 风险变大：业绩继续亏损，摘帽无望且退市风险上升，直接筛除。",
    },
]


# ==============================================================================
# 2. 数据抓取模块
# ==============================================================================

def fetch_st_stocks_eastmoney() -> list[dict]:
    """从东方财富获取全市场 ST/*ST 股票列表、当天股价、涨跌幅与所属板块"""
    url = "https://push2.eastmoney.com/api/qt/clist/get"
    stocks = []
    page = 1
    page_size = 100

    while True:
        params = {
            "pn": page,
            "pz": page_size,
            "po": 1,
            "np": 1,
            "ut": "bd1d9ddb04089700cf9c27f6f7426281",
            "fltt": 2,
            "invt": 2,
            "fid": "f3",
            "fs": "b:BK0511",  # 东方财富 ST 概念板块
            "fields": "f2,f3,f12,f14,f20,f23,f100",
        }
        try:
            resp = requests.get(url, params=params, headers=HEADERS, timeout=15)
            resp.raise_for_status()
            data = resp.json().get("data") or {}
            diff = data.get("diff") or []
            if not diff:
                break

            for item in diff:
                code = str(item.get("f12", "")).strip()
                name = str(item.get("f14", "")).strip()
                # 只保留明确带 ST 的股票，排除退市整理期
                if "ST" not in name.upper() or "退" in name:
                    continue
                price = item.get("f2")
                pct = item.get("f3")
                pb = item.get("f23")
                sector = item.get("f100") or "未知板块"

                try:
                    price_val = float(price)
                except (TypeError, ValueError):
                    price_val = None

                try:
                    pct_val = float(pct)
                except (TypeError, ValueError):
                    pct_val = 0.0

                try:
                    pb_val = float(pb)
                except (TypeError, ValueError):
                    pb_val = None

                stocks.append({
                    "code": code,
                    "name": name,
                    "price": price_val,
                    "pct": pct_val,
                    "pb": pb_val,
                    "sector": sector,
                })

            if len(diff) < page_size:
                break
            page += 1
        except Exception as e:
            print(f"[东方财富] 获取ST列表第 {page} 页失败: {e}")
            break

    print(f"[东方财富] 共获取 ST 股票 {len(stocks)} 只")
    return stocks


def get_latest_q3_report_date() -> str:
    """动态确定最近一期三季报日期（11月及以后用当年09-30，否则用上年09-30）"""
    year = NOW.year if NOW.month >= 11 else NOW.year - 1
    return f"{year}-09-30"


def fetch_q3_financials(codes: list[str]) -> tuple[dict, str]:
    """
    从东方财富数据中心批量获取三季报财务数据：
    - PARENTNETPROFIT: 归母净利润
    - KCFJCXSYJLR: 扣非净利润
    - BPS: 每股净资产（>0 即代表净资产为正）
    - TOTALOPERATEREVE: 营业总收入
    """
    report_date = get_latest_q3_report_date()
    fin_map = {}
    url = "https://datacenter-web.eastmoney.com/api/data/v1/get"

    # 分批查询，每批 40 只股票
    batch_size = 40
    for i in range(0, len(codes), batch_size):
        batch = codes[i : i + batch_size]
        in_clause = ",".join(f'"{c}"' for c in batch)
        params = {
            "reportName": "RPT_F10_FINANCE_MAINFINADATA",
            "columns": (
                "SECURITY_CODE,REPORT_DATE,PARENTNETPROFIT,"
                "KCFJCXSYJLR,BPS,TOTALOPERATEREVE"
            ),
            "filter": f'(SECURITY_CODE in ({in_clause}))(REPORT_DATE=\'{report_date}\')',
            "pageNumber": 1,
            "pageSize": 100,
            "source": "HSF10",
            "client": "PC",
        }
        try:
            resp = requests.get(url, params=params, headers=HEADERS, timeout=15)
            resp.raise_for_status()
            result = resp.json().get("result") or {}
            rows = result.get("data") or []
            for row in rows:
                code = str(row.get("SECURITY_CODE", "")).strip()
                fin_map[code] = {
                    "net_profit": row.get("PARENTNETPROFIT"),
                    "deduct_profit": row.get("KCFJCXSYJLR"),
                    "bps": row.get("BPS"),
                    "revenue": row.get("TOTALOPERATEREVE"),
                }
        except Exception as e:
            print(f"[财务数据] 批次 {i // batch_size + 1} 获取失败: {e}")
        time.sleep(0.2)

    print(f"[财务数据] 成功匹配 {report_date} 三季报财务数据 {len(fin_map)} 只")
    return fin_map, report_date


def query_cninfo_by_keyword(keyword: str, lookback_days: int) -> list[dict]:
    """从巨潮资讯网按关键词搜索最近 N 天的公告"""
    start_date = (NOW - datetime.timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    end_date = NOW.strftime("%Y-%m-%d")
    url = "http://www.cninfo.com.cn/new/hisAnnouncement/query"
    headers = {
        **HEADERS,
        "Referer": "http://www.cninfo.com.cn/new/commonUrl/pageOfSearch?url=disclosure/list/search",
        "X-Requested-With": "XMLHttpRequest",
    }
    payload = {
        "pageNum": 1,
        "pageSize": 50,
        "column": "szse",
        "tabName": "fulltext",
        "plate": "",
        "stock": "",
        "searchkey": keyword,
        "secid": "",
        "category": "",
        "trade": "",
        "seDate": f"{start_date}~{end_date}",
        "sortName": "",
        "sortType": "",
        "isHLtitle": "false",
    }
    try:
        resp = requests.post(url, data=payload, headers=headers, timeout=15)
        resp.raise_for_status()
        return resp.json().get("announcements") or []
    except Exception as e:
        print(f"[巨潮资讯] 搜索 '{keyword}' 异常: {e}")
        return []


def fetch_announcements_map(st_codes: set[str]) -> tuple[dict, dict]:
    """
    抓取两类公告并按股票代码归类：
    1. positive_map: 近期利好/关注类公告
    2. danger_map: 近 30 天高危排雷公告
    """
    positive_map = {}
    danger_map = {}

    pos_keywords = [
        "撤销风险警示",
        "撤销退市风险警示",
        "撤销其他风险警示",
        "扭亏",
        "业绩预告",
        "重整计划执行完毕",
        "资金占用",
    ]
    seen_pos = set()

    for kw in pos_keywords:
        items = query_cninfo_by_keyword(kw, ANNOUNCEMENT_LOOKBACK_DAYS)
        for item in items:
            code = str(item.get("secCode", "")).strip()
            if code not in st_codes:
                continue
            ann_id = item.get("announcementId", "")
            if ann_id in seen_pos:
                continue
            seen_pos.add(ann_id)

            title = re.sub(r"<[^>]+>", "", item.get("announcementTitle", "")).strip()
            ts_ms = item.get("announcementTime", 0)
            pub_date = (
                datetime.datetime.fromtimestamp(ts_ms / 1000, tz=TZ_CN).strftime("%m-%d %H:%M")
                if ts_ms
                else ""
            )
            adjunct = item.get("adjunctUrl", "")
            link = f"http://static.cninfo.com.cn/{adjunct}" if adjunct else "http://www.cninfo.com.cn"

            # 先检查是否属于高危公告
            for rule in DANGER_RULES:
                if re.search(rule["pattern"], title):
                    danger_map.setdefault(code, []).append({
                        "rule_name": rule["name"],
                        "reason": rule["reason"],
                        "title": title,
                        "time": pub_date,
                        "url": link,
                    })

            # 再检查是否命中利好/关注规则
            for rule in POSITIVE_RULES:
                if re.search(rule["pattern"], title):
                    if rule.get("exclude") and re.search(rule["exclude"], title):
                        continue
                    positive_map.setdefault(code, []).append({
                        "rule_name": rule["name"],
                        "verdict": rule["verdict"],
                        "meaning": rule["meaning"],
                        "score": rule["score"],
                        "title": title,
                        "time": pub_date,
                        "url": link,
                    })
                    break
        time.sleep(0.2)

    # 专门做一次 30 天内的排雷扫描，确保高危股被彻底筛除
    danger_keywords = ["立案调查", "立案告知书", "终止上市", "不予撤销", "破产清算"]
    seen_danger = set()
    for kw in danger_keywords:
        items = query_cninfo_by_keyword(kw, RISK_LOOKBACK_DAYS)
        for item in items:
            code = str(item.get("secCode", "")).strip()
            if code not in st_codes:
                continue
            ann_id = item.get("announcementId", "")
            if ann_id in seen_danger:
                continue
            seen_danger.add(ann_id)

            title = re.sub(r"<[^>]+>", "", item.get("announcementTitle", "")).strip()
            ts_ms = item.get("announcementTime", 0)
            pub_date = (
                datetime.datetime.fromtimestamp(ts_ms / 1000, tz=TZ_CN).strftime("%m-%d")
                if ts_ms
                else ""
            )
            for rule in DANGER_RULES:
                if re.search(rule["pattern"], title):
                    danger_map.setdefault(code, []).append({
                        "rule_name": rule["name"],
                        "reason": rule["reason"],
                        "title": title,
                        "time": pub_date,
                    })
                    break
        time.sleep(0.2)

    print(f"[巨潮资讯] 命中利好/关注公告股票 {len(positive_map)} 只，命中高危排雷股票 {len(danger_map)} 只")
    return positive_map, danger_map


# ==============================================================================
# 3. 综合评估、风险筛除与“人话翻译”
# ==============================================================================

def fmt_wan(val) -> str:
    """将金额（元）格式化为亿元或万元"""
    if val is None:
        return "暂无"
    try:
        v = float(val)
    except (TypeError, ValueError):
        return "暂无"
    if abs(v) >= 1e8:
        return f"{v / 1e8:.2f}亿"
    return f"{v / 1e4:.0f}万"


def evaluate_stocks(stocks: list[dict], fin_map: dict, pos_map: dict, danger_map: dict):
    """
    核心筛选逻辑：
    - 筛除高风险股票（面值退市风险、资不抵债、立案调查/退市警告/不予撤销等）
    - 保留“三季报财务健康（净利润>0、扣非>0、净资产>0）”或“近期触发重要摘帽/扭亏/重整/清偿公告”的股票
    - 输出通俗易懂的“人话翻译”与风险判断
    """
    watch_pool = []
    excluded_list = []

    for st in stocks:
        code = st["code"]
        name = st["name"]
        price = st["price"]
        pct = st["pct"]
        sector = st["sector"]
        fin = fin_map.get(code, {})
        pos_anns = pos_map.get(code, [])
        danger_anns = danger_map.get(code, [])

        # --- 一、硬性高危筛除（不能碰） ---
        exclude_reasons = []

        if price is None:
            exclude_reasons.append("停牌/无最新成交价")
        elif price < MIN_SAFE_PRICE:
            exclude_reasons.append(f"股价仅 {price:.2f} 元，逼近 1 元面值退市红线（风险极大）")

        bps = fin.get("bps")
        if bps is not None and bps <= 0:
            exclude_reasons.append(f"三季报每股净资产为负（{bps:.2f}元），资不抵债易触发退市")
        elif bps is None and st.get("pb") is not None and st["pb"] < 0:
            exclude_reasons.append("市净率为负（净资产为负），存在退市风险")

        if danger_anns:
            top_danger = danger_anns[0]
            exclude_reasons.append(f"近30天发过高危公告【{top_danger['rule_name']}】")

        if exclude_reasons:
            excluded_list.append({
                "code": code,
                "name": name,
                "price": f"{price:.2f}" if price is not None else "停牌",
                "reason": "；".join(exclude_reasons),
            })
            continue

        # --- 二、三季报财务“三正”体检 ---
        np_val = fin.get("net_profit")
        deduct_val = fin.get("deduct_profit")
        rev_val = fin.get("revenue")

        is_np_pos = np_val is not None and np_val > 0
        is_deduct_pos = deduct_val is not None and deduct_val > 0
        is_bps_pos = bps is not None and bps > 0
        is_three_pos = is_np_pos and is_deduct_pos and is_bps_pos

        fin_score = 0
        if is_three_pos:
            fin_tag = "✅ 三季报三项全正"
            fin_explain = (
                f"三季报净利 {fmt_wan(np_val)}、扣非 {fmt_wan(deduct_val)}、"
                f"每股净资产 {bps:.2f}元。人话：主业真赚钱且家底厚，具备摘帽财务底子。"
            )
            fin_score = 35
        elif is_np_pos and is_bps_pos and not is_deduct_pos:
            fin_tag = "⚠️ 净利正但扣非负"
            fin_explain = (
                f"净利 {fmt_wan(np_val)}，但扣非 {fmt_wan(deduct_val)}。"
                f"人话：表面赚钱实际主业还在亏，可能是靠卖资产/补贴凑利润（防假扭亏）。"
            )
            fin_score = 10
        else:
            fin_tag = "⬜ 财务尚未完全转正"
            fin_explain = (
                f"净利 {fmt_wan(np_val)} / 扣非 {fmt_wan(deduct_val)} / 营收 {fmt_wan(rev_val)}。"
            )

        # --- 三、是否纳入关注池 ---
        # 只保留：1) 三季报三项全正；或 2) 近期有利好/摘帽/扭亏/重整/清偿公告
        if not is_three_pos and not pos_anns:
            continue

        # 汇总公告与评分
        ann_score = sum(a["score"] for a in pos_anns)
        total_score = fin_score + ann_score
        # 股价在 3~15 元之间相对安全、资金更偏好，小幅加分
        if price is not None and price >= 3.0:
            total_score += 5

        if pos_anns:
            ann_tags = " / ".join(dict.fromkeys(a["rule_name"] for a in pos_anns))
            latest_ann = pos_anns[0]
            ann_summary = f"[{latest_ann['time']}] [{latest_ann['title']}]({latest_ann['url']})"
            ann_verdict = latest_ann["verdict"]
            ann_meaning = latest_ann["meaning"]
        else:
            ann_tags = "无新摘帽公告"
            ann_summary = "近期无特殊公告（财务潜伏池）"
            ann_verdict = "🟢 可以适当关注（提前潜伏）"
            ann_meaning = "财务已满足摘帽基础条件，可放入自选跟踪年报与业绩预告。"

        # 最终综合建议（人话版）
        if is_three_pos and pos_anns:
            overall_verdict = f"🌟 重点关注 | {ann_verdict}"
            plain_tip = f"{ann_meaning} 同时{fin_explain}"
        elif pos_anns:
            if not is_np_pos:
                overall_verdict = "🟡 谨慎关注（公告利好但财务弱）"
            else:
                overall_verdict = ann_verdict
            plain_tip = f"{ann_meaning}（财务现状：{fin_tag}）"
        else:
            overall_verdict = "🟢 可以适当关注（财务稳健潜伏）"
            plain_tip = fin_explain

        watch_pool.append({
            "code": code,
            "name": name,
            "price": price,
            "pct": pct,
            "sector": sector,
            "fin_tag": fin_tag,
            "ann_tags": ann_tags,
            "ann_summary": ann_summary,
            "overall_verdict": overall_verdict,
            "plain_tip": plain_tip,
            "score": total_score,
            "net_profit": fmt_wan(np_val),
            "deduct_profit": fmt_wan(deduct_val),
            "bps": f"{bps:.2f}" if bps is not None else "暂无",
        })

    # 按综合评分降序排列，最值得关注的排最前面
    watch_pool.sort(key=lambda x: (x["score"], x["pct"]), reverse=True)
    return watch_pool, excluded_list


# ==============================================================================
# 4. 报表导出（Markdown + CSV）与微信推送（PushPlus / Server酱）
# ==============================================================================

def save_markdown_report(watch_pool: list[dict], excluded_list: list[dict], report_date: str):
    now_str = NOW.strftime("%Y-%m-%d %H:%M")
    lines = [
        f"# ST 摘帽潜力股票池 & 风险排雷日报",
        f"",
        f"> 更新时间：`{now_str}`（北京时间） | 财务基准：`{report_date}` 三季报 | 公告回看：近 `{ANNOUNCEMENT_LOOKBACK_DAYS}` 天",
        f"> 本期入选可关注股票池：**{len(watch_pool)} 只** | 已自动筛除高风险股票：**{len(excluded_list)} 只**",
        f"",
        f"## 一、可关注 ST 股票池（已按关注优先级排序）",
        f"",
        f"| 股票名称(代码) | 当天股价(涨跌) | 所属板块 | 三季报财务体检 | 近期触发信号 | 当日/近期公告 | 风险与操作建议（人话版） |",
        f"| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]

    if not watch_pool:
        lines.append("| 暂无符合条件标的 | - | - | - | - | - | 市场暂无同时满足安全边际的标的 |")
    else:
        for row in watch_pool:
            pct_str = f"{row['pct']:+.2f}%"
            lines.append(
                f"| **{row['name']}** (`{row['code']}`) "
                f"| {row['price']:.2f} ({pct_str}) "
                f"| {row['sector']} "
                f"| {row['fin_tag']}<br>净利:{row['net_profit']} / 扣非:{row['deduct_profit']} / 净资产:{row['bps']} "
                f"| {row['ann_tags']} "
                f"| {row['ann_summary']} "
                f"| **{row['overall_verdict']}**<br>{row['plain_tip']} |"
            )

    lines.extend([
        "",
        "## 二、名词“人话翻译”速查（看懂风险与机会）",
        "",
        "| 术语/信号 | 真实含义（人话翻译） | 结论 |",
        "| :--- | :--- | :--- |",
        "| **三季报三项全正**（净利/扣非/净资产均>0） | 主营业务真在赚钱、不是靠卖资产凑数，且公司没资不抵债。 | 🟢 **可以适当关注**（摘帽底子最稳） |",
        "| **净利正但扣非负** | 账面赚钱，但主业还在亏，靠政府补贴或卖资产撑利润，容易被交易所问询卡住。 | 🟡 **谨慎观察**（防假扭亏） |",
        "| **扭亏 / 业绩预告预盈** | 公司从亏钱变成赚钱，财务类 *ST 解除退市警报的最核心信号。 | 🟢 **可以适当关注**（黄金埋伏点） |",
        "| **重整计划执行完毕** | 债务重组走完，旧债清掉、新资方进场，公司甩掉历史包袱重生。 | 🟢 **可以适当关注**（困境反转） |",
        "| **资金占用已清偿** | 大股东违规挪用的钱已经还清，戴帽的违规原因消除，具备摘帽条件。 | 🟢 **可以适当关注**（利空出尽） |",
        "| **获批摘帽（正式公告）** | 交易所已批准摘帽，好票常一字板买不进，能买进的容易高开低走被砸盘。 | 🟡 **防追高接盘**（重在提前潜伏） |",
        "| **股价<1.5元 / 净资产负 / 立案 / 退市提示** | 逼近 1 元面值退市、资不抵债或涉嫌造假立案，随时可能退市归零。 | 🔴 **风险极大（已自动筛除，不能碰）** |",
        "",
        f"## 三、已自动筛除的高风险 ST 股票（共 {len(excluded_list)} 只，展示前 20 只）",
        "",
        "| 股票名称(代码) | 最新价 | 筛除原因（为什么不能碰） |",
        "| :--- | :--- | :--- |",
    ])

    for ex in excluded_list[:20]:
        lines.append(f"| {ex['name']} (`{ex['code']}`) | {ex['price']} | {ex['reason']} |")

    with open("st_pool_report.md", "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print("[导出] 已生成 st_pool_report.md")


def save_csv_report(watch_pool: list[dict]):
    fieldnames = [
        "code", "name", "price", "pct", "sector", "fin_tag",
        "net_profit", "deduct_profit", "bps", "ann_tags",
        "overall_verdict", "plain_tip", "score",
    ]
    with open("st_pool.csv", "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in watch_pool:
            writer.writerow({k: row.get(k, "") for k in fieldnames})
    print("[导出] 已生成 st_pool.csv")


def build_wechat_html(watch_pool: list[dict], excluded_count: int, report_date: str) -> str:
    """生成适合手机微信阅读的 HTML 表格（PushPlus 支持 HTML 模板）"""
    now_str = NOW.strftime("%Y-%m-%d %H:%M")
    top_items = watch_pool[:20]  # 微信推送精选前 20 只，完整清单在 GitHub 仓库查看

    rows_html = ""
    for r in top_items:
        color = "#d93025" if r["pct"] > 0 else ("#188038" if r["pct"] < 0 else "#333")
        rows_html += f"""
        <tr>
          <td style="padding:6px;border:1px solid #ddd;"><b>{r['name']}</b><br><span style="color:#666;font-size:12px;">{r['code']} | {r['sector']}</span></td>
          <td style="padding:6px;border:1px solid #ddd;color:{color};font-weight:bold;">{r['price']:.2f}<br><span style="font-size:12px;">{r['pct']:+.2f}%</span></td>
          <td style="padding:6px;border:1px solid #ddd;font-size:12px;"><b>{r['overall_verdict']}</b><br>{r['fin_tag']}<br>信号：{r['ann_tags']}<br><span style="color:#555;">{r['plain_tip']}</span></td>
        </tr>
        """

    if not rows_html:
        rows_html = '<tr><td colspan="3" style="padding:10px;text-align:center;">今日暂无符合安全条件的 ST 标的</td></tr>'

    return f"""
    <div style="font-family:sans-serif;line-height:1.5;">
      <h3 style="margin:0 0 8px 0;">📊 ST 摘帽潜力池日报（{now_str}）</h3>
      <p style="font-size:13px;color:#555;margin:0 0 10px 0;">
        财务基准：{report_date} 三季报 ｜ 入选可关注：<b>{len(watch_pool)}</b> 只 ｜ 已筛除高风险：<b>{excluded_count}</b> 只（完整表格请查看 GitHub 仓库 <code>st_pool_report.md</code>）
      </p>
      <table style="width:100%;border-collapse:collapse;font-size:13px;">
        <thead>
          <tr style="background:#f4f6f8;">
            <th style="padding:6px;border:1px solid #ddd;text-align:left;width:28%;">股票/板块</th>
            <th style="padding:6px;border:1px solid #ddd;text-align:left;width:18%;">股价</th>
            <th style="padding:6px;border:1px solid #ddd;text-align:left;width:54%;">信号与通俗解读</th>
          </tr>
        </thead>
        <tbody>
          {rows_html}
        </tbody>
      </table>
    </div>
    """


def send_pushplus(token: str, title: str, html_content: str):
    url = "http://www.pushplus.plus/send"
    payload = {
        "token": token,
        "title": title,
        "content": html_content,
        "template": "html",
    }
    resp = requests.post(url, json=payload, timeout=15)
    print(f"[PushPlus] 推送结果: {resp.text}")


def send_serverchan(key: str, title: str, watch_pool: list[dict], excluded_count: int):
    lines = [
        f"### ST 摘帽潜力池日报（{NOW.strftime('%Y-%m-%d %H:%M')}）",
        f"入选可关注：**{len(watch_pool)}** 只 | 已筛除高风险：**{excluded_count}** 只\n",
    ]
    for r in watch_pool[:15]:
        lines.append(
            f"- **{r['name']} ({r['code']})** | {r['price']:.2f} ({r['pct']:+.2f}%) | {r['sector']}\n"
            f"  - 结论：{r['overall_verdict']}（{r['fin_tag']} / {r['ann_tags']}）\n"
            f"  - 解读：{r['plain_tip']}\n"
        )
    url = f"https://sctapi.ftqq.com/{key}.send"
    resp = requests.post(url, data={"title": title, "desp": "\n".join(lines)}, timeout=15)
    print(f"[Server酱] 推送结果: {resp.text}")


def main():
    stocks = fetch_st_stocks_eastmoney()
    if not stocks:
        print("未能获取到 ST 股票列表，程序退出。")
        return

    codes = [s["code"] for s in stocks]
    fin_map, report_date = fetch_q3_financials(codes)
    pos_map, danger_map = fetch_announcements_map(set(codes))

    watch_pool, excluded_list = evaluate_stocks(stocks, fin_map, pos_map, danger_map)
    print(f"[筛选完成] 可关注股票池 {len(watch_pool)} 只，已筛除高风险 {len(excluded_list)} 只。")

    save_markdown_report(watch_pool, excluded_list, report_date)
    save_csv_report(watch_pool)

    title = f"ST股票池日报：可关注{len(watch_pool)}只（已排雷{len(excluded_list)}只）"
    pushplus_token = os.getenv("PUSHPLUS_TOKEN", "").strip()
    serverchan_key = os.getenv("SERVERCHAN_KEY", "").strip()

    if pushplus_token:
        html_content = build_wechat_html(watch_pool, len(excluded_list), report_date)
        send_pushplus(pushplus_token, title, html_content)
    if serverchan_key:
        send_serverchan(serverchan_key, title, watch_pool, len(excluded_list))
    if not pushplus_token and not serverchan_key:
        print("未配置微信推送 Token，报表已保存至 st_pool_report.md 和 st_pool.csv。")


if __name__ == "__main__":
    main()
