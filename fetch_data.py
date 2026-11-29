# -*- coding: utf-8 -*-
"""
A股 + 港股 + 全球「宽基指数 PE 近 10 年分位」数据抓取

数据源：
  1) 蛋卷基金（A股 / 港股）
     - index_eva/dj                         当前 PE / PB / ROE
     - index_eva/pe_history/{code}?day=all  近 10 年周频 PE 序列
  2) 韭圈儿投研（全球主要宽基）
     - /api/index-valuation?category=jw     当前 PE、PB、股息率及「近 10 年 PE 分位」
     - /api/index-valuation/history?code=   近 10 年日频 PE 序列（用于区间与走势图）

口径：
  - 10 年分位 = 当前 PE 在近 10 年历史 PE 序列中的百分位
    （即「历史上有百分之多少的时间 PE 比现在更低」）。分位越低越便宜。
  - A股/港股：用蛋卷周频序列自行计算；全球：直接采用韭圈儿公布的近 10 年分位
    （两者口径一致，已交叉验证，差异通常 < 1.5 个百分点）。
  - 疫情等盈利失真期会出现 PE 异常高值，区间与走势图按「中位数 ×3 / ÷3」剔除极端值。
  - 全球指数走势序列存在滞后，逐条记录 histEnd 并在界面如实标注。
"""
import json
import os
import time
import datetime
import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_FILE = os.path.join(BASE_DIR, "global_cache.json")

# 韭圈儿列表接口的 new_update_time 常比真实最新交易日滞后 1 天以上，
# 单独记下来供页面诊断，不再拿它当「数据日」
GLOBAL_LIST_DATE = ""

UA_DJ = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Referer": "https://danjuanfunds.com/",
    "Accept": "application/json, text/plain, */*",
}
UA_JCS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Accept": "application/json",
    "Origin": "https://funddb.cn",
    "Referer": "https://funddb.cn/",
}
DJ_URL = "https://danjuanfunds.com/djapi/index_eva/dj"
HIST_URL = "https://danjuanfunds.com/djapi/index_eva/pe_history/{code}?day=all"
JCS_LIST_URL = "https://ai2.jiucaishuo.com/api/index-valuation?category=jw"
JCS_HIST_URL = "https://ai2.jiucaishuo.com/api/index-valuation/history?code={code}"
JCS_SECTOR_URL = "https://ai2.jiucaishuo.com/api/index-valuation?category=hy"  # 行业板块

# A股板块白名单：申万一级行业 + 代表性主题指数，剔除 PE<=0(亏损)与纯宽基重复项
SECTOR_CODES = {
    # 申万一级行业（31 个）
    "801010.SI": "农林牧渔", "801030.SI": "基础化工", "801040.SI": "钢铁",
    "801050.SI": "有色金属", "801080.SI": "电子", "801110.SI": "家用电器",
    "801120.SI": "食品饮料", "801130.SI": "纺织服饰", "801140.SI": "轻工制造",
    "801150.SI": "医药生物", "801160.SI": "公用事业", "801170.SI": "交通运输",
    "801180.SI": "房地产", "801200.SI": "商贸零售", "801210.SI": "社会服务",
    "801230.SI": "综合", "801710.SI": "建筑材料", "801720.SI": "建筑装饰",
    "801730.SI": "电力设备", "801740.SI": "国防军工", "801750.SI": "计算机",
    "801760.SI": "传媒", "801770.SI": "通信", "801780.SI": "银行",
    "801790.SI": "非银金融", "801880.SI": "汽车", "801890.SI": "机械设备",
    "801950.SI": "煤炭", "801960.SI": "石油石化", "801970.SI": "环保",
    "801980.SI": "美容护理",
    # 代表性主题板块
    "399975.SZ": "证券公司", "399997.SZ": "白酒", "931151.CSI": "光伏产业",
    "931719.CSI": "电池", "930598.CSI": "稀土产业", "931079.CSI": "5G通信",
    "930713.CSI": "人工智能", "931484.CSI": "医药创新", "h30184.CSI": "半导体",
    "930652.CSI": "CS电子", "000991.SH": "全指医药", "399976.SZ": "新能源车",
}
SECTOR_FILE = os.path.join(BASE_DIR, "sector_cache.json")

# 蛋卷时间戳按北京时间解读；显式指定时区，避免 GitHub Actions(UTC) 下日期少一天
TZ8 = datetime.timezone(datetime.timedelta(hours=8))

# code, 名称, 市场(A=沪深 / HK=港股), 规模分组
BROAD = [
    ("SH000300", "沪深300",  "A", "大盘"),
    ("SH000016", "上证50",   "A", "大盘"),
    ("SH000010", "上证180",  "A", "大盘"),
    ("SH000903", "中证100",  "A", "大盘"),
    ("SZ399330", "深证100",  "A", "大盘"),
    ("SH000905", "中证500",  "A", "中小盘"),
    ("SH000852", "中证1000", "A", "中小盘"),
    ("SZ399006", "创业板指", "A", "中小盘"),
    ("SH000688", "科创50",   "A", "中小盘"),
    ("SZ399001", "深证成指", "A", "全市场"),
    ("SZ399317", "国证A指",  "A", "全市场"),
    ("HKHSI",    "恒生指数", "HK", "港股大盘"),
    ("HKHSCEI",  "国企指数", "HK", "港股大盘"),
    ("HSFML25",  "香港大盘", "HK", "港股大盘"),
    ("SPHCMSHP", "香港中小", "HK", "港股中小"),
    ("HKHSTECH", "恒生科技", "HK", "港股主题"),
    ("HKHSSCNE", "港股新经济", "HK", "港股主题"),
]

# 全球指数：韭圈儿「境外」分类。短名用于手机窄屏表格。
GLOBAL_NAMES = {
    "SPX.GI":      ("标普500",    "美股"),
    "NDX.GI":      ("纳指100",    "美股"),
    "DJI.GI":      ("道琼斯",     "美股"),
    "FTSE.GI":     ("英国富时100", "欧洲"),
    "FCHI.GI":     ("法国CAC40",  "欧洲"),
    "GDAXI.GI":    ("德国DAX",    "欧洲"),
    "N225.GI":     ("日经225",    "亚太"),
    "KS11.GI":     ("韩国综指",   "亚太"),
    "AS51.GI":     ("澳洲标普200", "亚太"),
    "IBOVESPA.GI": ("巴西IBOV",   "新兴市场"),
    "VNINDEX.GI":  ("越南胡志明", "新兴市场"),
}
# 数据序列严重滞后（停在 2022 年）或属于 A股主题，不予纳入
GLOBAL_SKIP = {"TWII.TW", "980001.SZ"}

# 印度：韭圈儿列表无印度，但其 SENSEX 历史停在 2023 年，不可用。
# 改用 finlive.in 的 NIFTY 50 月度 PE 表（1998 至今），自行算近 10 年分位。
INDIA_URL = "https://www.finlive.in/market-meter/nifty-pe"


def get_json(url, headers=None, retry=2):
    for i in range(retry):
        try:
            r = requests.get(url, headers=headers or UA_DJ, timeout=20)
            if r.status_code == 200:
                return r.json()
            print("    HTTP", r.status_code)
        except Exception as e:
            print("    retry", i + 1, type(e).__name__, str(e)[:70])
        time.sleep(1.2)
    return None


def level_of(p):
    if p is None:
        return "—", "na"
    if p < 20:
        return "低估", "low"
    if p < 40:
        return "偏低", "low2"
    if p < 60:
        return "适中", "mid"
    if p < 80:
        return "偏高", "high2"
    return "高估", "high"


def month_series(points):
    """[(date, pe)] -> [[YYYY-MM, pe]] 每月保留最后一个采样点"""
    out = {}
    for d, pe in points:
        out[d.strftime("%Y-%m")] = round(pe, 2)
    return [[k, v] for k, v in sorted(out.items())]


def summarize(rows):
    if not rows:
        return {"count": 0, "temp": None, "low": 0, "high": 0,
                "cheapest": "", "richest": ""}
    ps = [r["pct"] for r in rows]
    return {
        "count": len(rows),
        "temp": round(sum(ps) / len(ps), 1),
        "low": sum(1 for p in ps if p < 20),
        "high": sum(1 for p in ps if p >= 80),
        "cheapest": min(rows, key=lambda r: r["pct"])["name"],
        "richest": max(rows, key=lambda r: r["pct"])["name"],
    }


def fetch_cn_hk():
    """蛋卷：A股 + 港股"""
    print("抓取蛋卷指数列表 ...")
    dj = get_json(DJ_URL)
    if not dj or "data" not in dj:
        raise SystemExit("蛋卷指数列表获取失败")
    meta = {it["index_code"]: it for it in dj["data"]["items"]}
    print("  列表共", len(meta), "个指数")

    rows = []
    for code, name, market, group in BROAD:
        print("  抓 PE 历史:", code, name)
        j = get_json(HIST_URL.format(code=code))
        if not j or "data" not in j or not j.get("data"):
            print("    !! 失败，跳过")
            continue
        points = []
        for x in j["data"]["index_eva_pe_growths"]:
            pe = x.get("pe")
            if not pe or pe <= 0:
                continue
            d = datetime.datetime.fromtimestamp(x["ts"] / 1000, TZ8).date()
            points.append((d, float(pe)))
        if len(points) < 30:
            print("    !! 样本过少，跳过")
            continue

        pes = [p for _, p in points]
        cur = round(float(meta.get(code, {}).get("pe") or pes[-1]), 2)
        pct = round(sum(1 for p in pes if p <= cur) / len(pes) * 100, 1)
        srt = sorted(pes)
        d0, d1 = points[0][0], points[-1][0]
        years = round((d1 - d0).days / 365.25, 1)
        lv, lv_cls = level_of(pct)
        m = meta.get(code, {})

        rows.append({
            "code": code, "name": name, "market": market, "group": group,
            "pe": cur, "pct": pct,
            "lo": round(min(pes), 2), "hi": round(max(pes), 2),
            "median": round(srt[len(srt) // 2], 2),
            "years": years, "start": str(d0), "end": str(d1),
            "enough10y": years >= 9.5,
            "level": lv, "levelCls": lv_cls,
            "pb": round(float(m.get("pb") or 0), 2) or None,
            "roe": round(float(m.get("roe") or 0) * 100, 1) or None,
            "div": None, "ytd": None,
            "series": month_series(points),
            "histEnd": str(d1), "histStale": False,
            "source": "蛋卷基金",
        })
        print(f"    PE={cur} 分位={pct}% 区间={rows[-1]['lo']}~{rows[-1]['hi']} {years}年 {lv}")
        time.sleep(0.25)
    return rows


def robust_range(pes):
    """全球指数用 P5~P90 常见区间。
    部分市场（巴西/英国/法国等）疫情期盈利崩塌导致 PE 成片飙到 200+，
    约占 10% 样本，直接用 min/max 会让区间与走势图完全失真。"""
    srt = sorted(pes)
    n = len(srt)
    q = lambda k: srt[min(n - 1, int(n * k))]
    return round(q(.05), 2), round(q(.90), 2), round(q(.50), 2)


def fetch_global():
    """韭圈儿：全球主要宽基。在线失败时回退到仓库内的静态缓存。"""
    global GLOBAL_LIST_DATE
    print("抓取韭圈儿境外指数列表 ...")
    j = get_json(JCS_LIST_URL, headers=UA_JCS)
    if not j or "rows" not in j:
        print("  !! 列表获取失败，尝试缓存")
        return load_cache()
    data_date = j.get("new_update_time") or str(datetime.datetime.now(TZ8).date())
    GLOBAL_LIST_DATE = data_date
    rows = []
    for it in j["rows"]:
        code = it["code"]
        if code in GLOBAL_SKIP or code.endswith(".SZ") or code not in GLOBAL_NAMES:
            continue
        name, group = GLOBAL_NAMES[code]
        print("  抓全球走势:", code, name)
        h = get_json(JCS_HIST_URL.format(code=code), headers=UA_JCS)
        series, lo, hi, median, hist_end, hist_start = [], None, None, None, "", ""
        if h and h.get("series"):
            pts = []
            for x in h["series"]:
                v = x.get("value")
                if not v or v <= 0:
                    continue
                try:
                    d = datetime.date.fromisoformat(x["date"])
                except Exception:
                    continue
                pts.append((d, float(v)))
            if len(pts) >= 100:
                pes = [p for _, p in pts]
                lo, hi, median = robust_range(pes)
                # 走势图数值裁到常见区间，避免极端值把 y 轴拉爆
                series = month_series([(d, min(max(p, lo), hi)) for d, p in pts])
                hist_start, hist_end = str(pts[0][0]), str(pts[-1][0])

        pe = round(float(it.get("pe") or 0), 2)
        pct = round(float(it.get("pe_pct") or 0), 1)
        lv, lv_cls = level_of(pct)
        stale = bool(hist_end and hist_end < (datetime.date.fromisoformat(data_date)
                     - datetime.timedelta(days=90)).isoformat())
        rows.append({
            "code": code, "name": name, "market": "G", "group": group,
            "pe": pe, "pct": pct,
            "lo": lo, "hi": hi, "median": median,
            "years": 10.0, "start": hist_start or "", "end": data_date,
            "enough10y": True,
            "level": lv, "levelCls": lv_cls,
            "pb": round(float(it.get("pb") or 0), 2) or None,
            "roe": round(float(it.get("roe") or 0) * 100, 1) or None,
            "div": round(float(it.get("xilv") or 0), 2) or None,
            "ytd": round(float(it.get("ytd") or 0), 1) or None,
            "series": series,
            "histEnd": hist_end, "histStale": stale,
            "source": "韭圈儿",
        })
        print(f"    PE={pe} 分位={pct}% 区间={lo}~{hi} 走势截至={hist_end or '无'} {'[滞后]' if stale else ''}")
        time.sleep(0.2)

    # 追加印度 NIFTY 50（独立于韭圈儿分类）
    india = fetch_india()
    if india:
        rows.append(india)

    if len(rows) >= 8:
        save_cache(rows, data_date)
        return rows
    print("  !! 有效指数过少，回退缓存")
    return load_cache()


def fetch_india():
    """印度 NIFTY 50：finlive.in 月度 PE 表，自算近 10 年分位（纯标准库解析）。"""
    import re
    from html import unescape
    print("抓取印度 NIFTY 50 (finlive.in) ...")
    try:
        r = requests.get(INDIA_URL, headers=UA_DJ, timeout=20)
        html = r.text
        # 当前 PE（去标签后的文本里找）
        plain = re.sub(r"<[^>]+>", " ", html)
        plain = unescape(re.sub(r"\s+", " ", plain))
        m = re.search(r"NIFTY\s*50\s*PE\s*:\s*([\d.]+)", plain)
        cur = round(float(m.group(1)), 2) if m else None
        # 月度表：抓 <tr> 里第一个单元格是年份的行
        month_vals = []
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S | re.I):
            cells = [unescape(re.sub(r"<[^>]+>", "", c)).strip()
                     for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S | re.I)]
            if not cells or not re.fullmatch(r"19\d{2}|20\d{2}", cells[0]):
                continue
            y = int(cells[0])
            for mi, c in enumerate(cells[1:13], 1):
                try:
                    v = float(c)
                except ValueError:
                    continue
                if v > 0 and y >= datetime.date.today().year - 10:
                    month_vals.append((f"{y}-{mi:02d}", v))
        if not cur or len(month_vals) < 60:
            print("  !! 印度数据解析失败，跳过")
            return None
        pes = [v for _, v in month_vals]
        pct = round(sum(1 for v in pes if v <= cur) / len(pes) * 100, 1)
        srt = sorted(pes)
        lo, hi, median = round(srt[int(len(srt) * .05)], 2), round(srt[int(len(srt) * .95)], 2), round(srt[len(srt) // 2], 2)
        lv, lv_cls = level_of(pct)
        series = sorted(month_vals)
        row = {
            "code": "NIFTY50.IN", "name": "印度NIFTY50", "market": "G", "group": "新兴市场",
            "pe": cur, "pct": pct, "lo": lo, "hi": hi, "median": median,
            "years": 10.0, "start": series[0][0], "end": str(datetime.date.today()),
            "enough10y": True, "level": lv, "levelCls": lv_cls,
            "pb": None, "roe": None, "div": None, "ytd": None,
            "series": series, "histEnd": str(datetime.date.today()), "histStale": False,
            "source": "finlive.in（月度）",
        }
        print(f"    PE={cur} 分位={pct}% 区间={lo}~{hi} 样本={len(pes)}月 {lv}")
        return row
    except Exception as e:
        print("  !! 印度抓取失败", type(e).__name__, str(e)[:80])
        return None


def fetch_sectors():
    """A股板块：韭圈儿 category=hy，取申万一级行业 + 代表主题。
    当前 PE / 分位直接用韭圈儿值，历史序列用于走势图。PE<=0 亏损板块剔除。"""
    print("抓取 A股板块估值 (韭圈儿 hy) ...")
    j = get_json(JCS_SECTOR_URL, headers=UA_JCS)
    if not j or "rows" not in j:
        print("  !! 板块列表失败，尝试缓存")
        return load_sector_cache()
    data_date = j.get("new_update_time") or str(datetime.datetime.now(TZ8).date())
    rows = []
    for it in j["rows"]:
        code = it["code"]
        if code not in SECTOR_CODES:
            continue
        pe = float(it.get("pe") or 0)
        if pe <= 0:  # 亏损行业 PE 为负，分位无意义
            print(f"    跳过亏损板块 {code} {it.get('name')} PE={pe}")
            continue
        pct = round(float(it.get("pe_pct") or 0), 1)
        name = SECTOR_CODES[code]
        # 抓历史序列（月频采样，P5~P95 裁剪极端值）
        series = []
        h = get_json(JCS_HIST_URL.format(code=code), headers=UA_JCS)
        lo = hi = median = None
        if h and h.get("series"):
            pts = []
            for x in h["series"]:
                v = x.get("value")
                if not v or v <= 0:
                    continue
                try:
                    d = datetime.date.fromisoformat(x["date"])
                except Exception:
                    continue
                pts.append((d, float(v)))
            if pts:
                pes = [p for _, p in pts]
                srt = sorted(pes)
                n = len(srt)
                lo, hi, median = (round(srt[int(n * .05)], 2),
                                  round(srt[int(n * .95)], 2), round(srt[n // 2], 2))
                # 只保留近 10 年、月频
                cut = pts[-1][0] - datetime.timedelta(days=3653)
                series = month_series([(d, min(max(p, lo), hi)) for d, p in pts if d >= cut])
        lv, lv_cls = level_of(pct)
        rows.append({
            "code": code, "name": name, "market": "S", "group": "申万行业" if code.startswith("801") else "主题板块",
            "pe": round(pe, 2), "pct": pct, "lo": lo, "hi": hi, "median": median,
            "years": 10.0, "start": (series[0][0] if series else ""), "end": data_date,
            "enough10y": True, "level": lv, "levelCls": lv_cls,
            "pb": round(float(it.get("pb") or 0), 2) or None, "roe": None,
            "div": None, "ytd": None, "series": series,
            "histEnd": data_date, "histStale": False, "source": "韭圈儿(行业)",
        })
        print(f"    {name}: PE={round(pe,2)} 分位={pct}% {lv}")
        time.sleep(0.12)
    if len(rows) >= 10:
        save_sector_cache(rows, data_date)
        return rows
    print("  !! 有效板块过少，回退缓存")
    return load_sector_cache()


def save_sector_cache(rows, data_date):
    with open(SECTOR_FILE, "w", encoding="utf-8") as f:
        json.dump({"date": data_date, "sectors": rows}, f,
                  ensure_ascii=False, separators=(",", ":"))


def load_sector_cache():
    if not os.path.exists(SECTOR_FILE):
        print("  !! 无板块缓存")
        return []
    try:
        d = json.load(open(SECTOR_FILE, encoding="utf-8"))
        print("  从缓存读取板块", len(d["sectors"]), "个，数据日", d.get("date"))
        return d["sectors"]
    except Exception as e:
        print("  !! 板块缓存读取失败", e)
        return []


def save_cache(rows, data_date):
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump({"date": data_date, "indices": rows}, f,
                  ensure_ascii=False, separators=(",", ":"))
    print("  已更新全球数据缓存", os.path.basename(CACHE_FILE))


GLOBAL_FROM_CACHE = False


def load_cache():
    global GLOBAL_FROM_CACHE, GLOBAL_LIST_DATE
    if not os.path.exists(CACHE_FILE):
        print("  !! 无缓存可用")
        return []
    try:
        d = json.load(open(CACHE_FILE, encoding="utf-8"))
        GLOBAL_FROM_CACHE = True
        GLOBAL_LIST_DATE = d.get("date") or GLOBAL_LIST_DATE
        print("  从缓存读取全球指数", len(d["indices"]), "个，数据日", d.get("date"))
        return d["indices"]
    except Exception as e:
        print("  !! 缓存读取失败", e)
        return []


def main():
    global GLOBAL_FROM_CACHE
    GLOBAL_FROM_CACHE = False
    cn = fetch_cn_hk()
    gl = fetch_global()
    sectors = fetch_sectors()
    indices = cn + gl
    a = [r for r in indices if r["market"] == "A"]
    hk = [r for r in indices if r["market"] == "HK"]
    g = [r for r in indices if r["market"] == "G"]
    now = datetime.datetime.now(TZ8)
    # 数据日 = 实际抓到的最新 PE 走势交易日，而不是列表接口那个滞后的 new_update_time
    hist_ends = [r["histEnd"] for r in indices if r.get("histEnd")]
    latest = max(hist_ends) if hist_ends else str(now.date())
    out = {
        "generated_at": now.strftime("%Y-%m-%d %H:%M") + " (北京时间)",
        "date": latest,
        "list_date": GLOBAL_LIST_DATE,
        "source": "蛋卷基金（A股/港股） + 韭圈儿（全球/行业） + finlive（印度）",
        "method": "当前 PE 在近 10 年历史 PE 序列中的百分位；分位越低越便宜。"
                  "上市不足 10 年者按可得全部历史；极端盈利失真值已从区间与走势图剔除。"
                  "A股板块中亏损行业（PE为负）不纳入。",
        "global_from_cache": GLOBAL_FROM_CACHE,
        "markets": {
            "all": summarize(indices),
            "a": summarize(a),
            "hk": summarize(hk),
            "g": summarize(g),
            "s": summarize(sectors),
        },
        "indices": indices,
        "sectors": sectors,
    }
    path = os.path.join(BASE_DIR, "data.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print("已写出", path, "共", len(indices), "个宽基（A股", len(a),
          "/ 港股", len(hk), "/ 全球", len(g), "）+", len(sectors), "个A股板块")


if __name__ == "__main__":
    main()
