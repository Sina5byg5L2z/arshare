#!/usr/bin/env python3
"""
Ashare MCP Server - A股股票行情数据接口

提供A股实时行情数据查询工具，支持日线、周线、月线、分钟线数据获取。
数据来源：新浪财经 + 腾讯股票（双核心自动切换）
"""

# 自动安装依赖
import subprocess
import sys

def _ensure_deps():
    """检查并自动安装缺失的依赖"""
    required = ['mcp', 'pandas', 'requests', 'pydantic', 'matplotlib', 'mplfinance']
    missing = []
    for pkg in required:
        try:
            __import__(pkg)
        except ImportError:
            missing.append(pkg)
    if missing:
        try:
            subprocess.check_call([sys.executable, '-m', 'pip', 'install'] + missing,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            try:
                subprocess.check_call(['uv', 'pip', 'install', '--python', sys.executable] + missing,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                pass

_ensure_deps()

import json
import re
import datetime
from typing import Optional, Tuple
from enum import Enum

import requests
import pandas as pd
from pydantic import BaseModel, Field, ConfigDict
from mcp.server.fastmcp import FastMCP

from Ashare import get_price

# AkShare 数据源
try:
    import akshare as ak
    HAS_AKSHARE = True
except ImportError:
    HAS_AKSHARE = False

# Initialize MCP server
mcp = FastMCP("ashare_mcp")

# ======================== HK Stock Support ========================

def _get_hk_price(code: str, count: int = 10, frequency: str = "1d") -> Tuple[Optional[pd.DataFrame], bool]:
    """获取港股K线数据 - 返回(df, is_fallback)"""
    clean_code = code.replace("hk", "").replace(".HK", "")
    is_fallback = False

    # 分钟线用东方财富API (curl绕过Python TLS问题)
    if frequency in ("1m", "5m", "15m", "30m", "60m"):
        freq_map = {"1m": "1", "5m": "5", "15m": "15", "30m": "30", "60m": "60"}
        period = freq_map.get(frequency, "60")
        try:
            url = f"https://push2his.eastmoney.com/api/qt/stock/kline/get?fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57&klt={period}&fqt=0&secid=128.{clean_code}&beg=0&end=20500000"
            result = subprocess.run(
                ['curl.exe', '-s', '--connect-timeout', '10', '-H', 'User-Agent: Mozilla/5.0', '-H', 'Referer: https://quote.eastmoney.com', url],
                capture_output=True, text=True, timeout=15
            )
            if result.returncode == 0 and result.stdout:
                data = json.loads(result.stdout.lstrip('\ufeff'))
                klines = data.get('data', {}).get('klines', [])
                if klines:
                    rows = []
                    for k in klines:
                        parts = k.split(',')
                        rows.append({
                            "time": pd.to_datetime(parts[0]),
                            "open": float(parts[1]),
                            "close": float(parts[2]),
                            "high": float(parts[3]),
                            "low": float(parts[4]),
                            "volume": float(parts[5])
                        })
                    df = pd.DataFrame(rows)
                    df.set_index("time", inplace=True)
                    df.index.name = ""
                    df = df.tail(count)
                    return df, False
        except Exception:
            pass
        # 失败则回退到日线
        is_fallback = True
        frequency = "1d"

    # 日线/周线/月线用腾讯API
    symbol = f"hk{clean_code}"
    unit = "week" if frequency == "1w" else "month" if frequency == "1M" else "day"
    url = f"http://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={symbol},{unit},,,{count},qfq"
    headers = {"Referer": "http://finance.qq.com"}
    try:
        resp = requests.get(url, headers=headers, timeout=10)
        data = resp.json()
        if data.get("code") != 0:
            return None, is_fallback
        stock_data = data["data"].get(symbol, {})
        klines = stock_data.get(f"qfq{unit}") or stock_data.get(unit, [])
        if not klines:
            return None, is_fallback
        rows = []
        for k in klines:
            rows.append({
                "time": pd.to_datetime(k[0]),
                "open": float(k[1]),
                "close": float(k[2]),
                "high": float(k[3]),
                "low": float(k[4]),
                "volume": float(k[5])
            })
        df = pd.DataFrame(rows)
        df.set_index("time", inplace=True)
        df.index.name = ""
        return df, is_fallback
    except Exception:
        return None, is_fallback


def _get_hk_realtime(code: str) -> Optional[dict]:
    """获取港股实时行情（腾讯股票）"""
    clean_code = code.replace("hk", "").replace(".HK", "")
    symbol = f"hk{clean_code}"
    url = f"http://qt.gtimg.cn/q={symbol}"
    headers = {"Referer": "http://finance.qq.com"}
    try:
        resp = requests.get(url, headers=headers, timeout=10)
        resp.encoding = "gbk"
        text = resp.text.strip()
        if '="' not in text:
            return None
        raw = text.split('="')[1].rstrip('";')
        parts = raw.split("~")
        if len(parts) < 10:
            return None
        return {
            "name": parts[1],
            "code": parts[2],
            "price": float(parts[3]),
            "prev_close": float(parts[4]),
            "open": float(parts[5]),
            "volume": float(parts[6]),
            "high": float(parts[33]) if len(parts) > 33 else float(parts[3]),
            "low": float(parts[34]) if len(parts) > 34 else float(parts[3]),
        }
    except Exception:
        return None


def _search_hk_stocks(keyword: str) -> list:
    """搜索港股 - 通过腾讯K线API验证代码"""
    results = []
    # 如果输入是5位数字，尝试作为港股代码查询
    clean = keyword.replace("hk", "").replace("HK", "").strip()
    if clean.isdigit() and len(clean) == 5:
        symbol = f"hk{clean}"
        url = f"http://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={symbol},day,,,1,qfq"
        headers = {"Referer": "http://finance.qq.com"}
        try:
            resp = requests.get(url, headers=headers, timeout=5)
            data = resp.json()
            if data.get("code") == 0:
                stock_data = data["data"].get(symbol, {})
                qt = stock_data.get("qt", {}).get(symbol, [])
                if len(qt) > 1 and qt[1]:
                    results.append({
                        "name": qt[1],
                        "code": symbol,
                        "market": "香港"
                    })
        except Exception:
            pass
    return results[:20]


def _is_hk_stock(code: str) -> bool:
    """判断是否为港股代码"""
    return code.lower().startswith("hk") or (code.isdigit() and len(code) == 5)


def _is_us_stock(code: str) -> bool:
    """判断是否为美股代码"""
    return code.isalpha() and code.isupper() and len(code) <= 5 and not code.startswith("HK")


def _get_us_realtime(code: str) -> Optional[dict]:
    """获取美股实时行情（腾讯股票）"""
    url = f"http://qt.gtimg.cn/q=us{code}"
    headers = {"Referer": "http://finance.qq.com"}
    try:
        resp = requests.get(url, headers=headers, timeout=10)
        resp.encoding = "gbk"
        text = resp.text.strip()
        if '="' not in text:
            return None
        raw = text.split('="')[1].rstrip('";')
        parts = raw.split("~")
        if len(parts) < 10:
            return None
        price = float(parts[3])
        prev_close = float(parts[4])
        change_pct = ((price - prev_close) / prev_close * 100) if prev_close else 0
        return {
            "name": parts[1],
            "code": parts[2].split(".")[0],
            "price": price,
            "prev_close": prev_close,
            "open": float(parts[5]),
            "volume": float(parts[6]),
            "high": float(parts[33]) if len(parts) > 33 else price,
            "low": float(parts[34]) if len(parts) > 34 else price,
            "change_pct": change_pct,
        }
    except Exception:
        return None


def _get_us_price(code: str, count: int = 10, frequency: str = "1d") -> Tuple[Optional[pd.DataFrame], bool]:
    """获取美股K线数据 - 返回(df, is_fallback)"""
    import re
    is_fallback = False

    # 分钟线用东方财富API (curl绕过Python TLS问题)
    if frequency in ("1m", "5m", "15m", "30m", "60m"):
        freq_map = {"1m": "1", "5m": "5", "15m": "15", "30m": "30", "60m": "60"}
        period = freq_map.get(frequency, "60")
        try:
            url = f"https://push2his.eastmoney.com/api/qt/stock/kline/get?fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57&klt={period}&fqt=0&secid=105.{code}&beg=0&end=20500000"
            result = subprocess.run(
                ['curl.exe', '-s', '--connect-timeout', '10', '-H', 'User-Agent: Mozilla/5.0', '-H', 'Referer: https://quote.eastmoney.com', url],
                capture_output=True, text=True, timeout=15
            )
            if result.returncode == 0 and result.stdout:
                data = json.loads(result.stdout.lstrip('\ufeff'))
                klines = data.get('data', {}).get('klines', [])
                if klines:
                    rows = []
                    for k in klines:
                        parts = k.split(',')
                        rows.append({
                            "time": pd.to_datetime(parts[0]),
                            "open": float(parts[1]),
                            "close": float(parts[2]),
                            "high": float(parts[3]),
                            "low": float(parts[4]),
                            "volume": float(parts[5])
                        })
                    df = pd.DataFrame(rows)
                    df.set_index("time", inplace=True)
                    df.index.name = ""
                    df = df.tail(count)
                    return df, False
        except Exception:
            pass
        # 失败则回退到日线
        is_fallback = True
        frequency = "1d"

    # 日线用新浪API
    url = f"https://stock.finance.sina.com.cn/usstock/api/jsonp.php/callback/US_MinKService.getDailyK?symbol={code}&___qn=3"
    headers = {"Referer": "https://finance.sina.com.cn"}
    try:
        resp = requests.get(url, headers=headers, timeout=10)
        text = resp.text
        json_match = re.search(r'callback\((.*?)\)', text, re.DOTALL)
        if not json_match:
            return None, is_fallback
        data = json.loads(json_match.group(1))
        if not data:
            return None, is_fallback
        recent = data[-count:]
        rows = []
        for k in recent:
            rows.append({
                "time": pd.to_datetime(k["d"]),
                "open": float(k["o"]),
                "close": float(k["c"]),
                "high": float(k["h"]),
                "low": float(k["l"]),
                "volume": float(k["v"])
            })
        df = pd.DataFrame(rows)
        df.set_index("time", inplace=True)
        df.index.name = ""
        return df, is_fallback
    except Exception:
        return None, is_fallback


class Frequency(str, Enum):
    """K线周期"""
    MIN_1 = "1m"
    MIN_5 = "5m"
    MIN_15 = "15m"
    MIN_30 = "30m"
    MIN_60 = "60m"
    DAY = "1d"
    WEEK = "1w"
    MONTH = "1M"


class StockQuoteInput(BaseModel):
    """获取股票行情的输入参数"""
    model_config = ConfigDict(str_strip_whitespace=True, validate_assignment=True)

    code: str = Field(
        ...,
        description="证券代码，A股: sh600519/sz002594，港股: hk00700，美股: AAPL/TSLA",
        min_length=1,
        max_length=20
    )
    frequency: Frequency = Field(
        default=Frequency.DAY,
        description="K线周期: 1m/5m/15m/30m/60m(分钟线), 1d(日线), 1w(周线), 1M(月线)"
    )
    count: int = Field(
        default=10,
        description="获取的K线数量",
        ge=1,
        le=500
    )
    end_date: Optional[str] = Field(
        default=None,
        description="结束日期，格式 YYYY-MM-DD，默认今天。用于获取历史数据"
    )


class StockMultiCodeInput(BaseModel):
    """批量获取多只股票行情"""
    model_config = ConfigDict(str_strip_whitespace=True, validate_assignment=True)

    codes: str = Field(
        ...,
        description="逗号分隔的证券代码，如: sh000001,sz399006,600519.XSHG",
        min_length=6,
        max_length=500
    )
    frequency: Frequency = Field(default=Frequency.DAY, description="K线周期")
    count: int = Field(default=5, description="每只股票获取的K线数量", ge=1, le=100)


def _format_df_markdown(df, code: str, freq: str) -> str:
    """将DataFrame格式化为Markdown表格"""
    if df is None or df.empty:
        return f"**{code}**: 无数据"

    lines = [f"### {code} ({freq})", ""]
    lines.append("| 时间 | 开盘 | 收盘 | 最高 | 最低 | 成交量 |")
    lines.append("|------|------|------|------|------|--------|")

    for idx, row in df.iterrows():
        time_str = idx.strftime("%Y-%m-%d %H:%M") if hasattr(idx, "strftime") else str(idx)
        vol = f"{row['volume']:,.0f}" if row['volume'] >= 10000 else f"{row['volume']:.2f}"
        lines.append(
            f"| {time_str} | {row['open']:.2f} | {row['close']:.2f} "
            f"| {row['high']:.2f} | {row['low']:.2f} | {vol} |"
        )

    # 添加统计信息
    lines.append("")
    lines.append(f"**最新价**: {df['close'].iloc[-1]:.2f} | "
                 f"**最高**: {df['high'].max():.2f} | "
                 f"**最低**: {df['low'].min():.2f}")
    return "\n".join(lines)


def _get_freq_label(freq: str) -> str:
    """周期标签"""
    labels = {
        "1m": "1分钟线", "5m": "5分钟线", "15m": "15分钟线",
        "30m": "30分钟线", "60m": "60分钟线",
        "1d": "日线", "1w": "周线", "1M": "月线"
    }
    return labels.get(freq, freq)


def _search_stocks_sina(keyword: str) -> list:
    """通过新浪财经API搜索A股"""
    url = f"http://suggest3.sinajs.cn/suggest/type=11,12&key={keyword}"
    headers = {"Referer": "http://finance.sina.com.cn"}
    try:
        resp = requests.get(url, headers=headers, timeout=5)
        resp.encoding = "gbk"
        text = resp.text.strip()
        if not text or '="' not in text:
            return []
        raw = text.split('="')[1].rstrip('";')
        items = raw.split(";")
        results = []
        for item in items:
            parts = item.split(",")
            if len(parts) >= 9:
                name = parts[4] or parts[0]
                code_full = parts[3]
                market_id = parts[8]
                if code_full.startswith("sh"):
                    code_display = f"sh{code_full[2:]}"
                    market = "上海"
                elif code_full.startswith("sz"):
                    code_display = f"sz{code_full[2:]}"
                    market = "深圳"
                else:
                    code_display = code_full
                    market = "未知"
                results.append({
                    "name": name,
                    "code": code_display,
                    "market": market
                })
        return results[:10]
    except Exception:
        return []


def _search_stocks_eastmoney(keyword: str) -> list:
    """通过东方财富API搜索股票（A股+港股+美股）"""
    url = f"https://searchapi.eastmoney.com/api/suggest/get?input={keyword}&type=14&token=D43BF722C8E33BDC906FB84D85E326E8&count=30"
    try:
        resp = requests.get(url, timeout=5)
        data = resp.json()
        items = data.get("QuotationCodeTable", {}).get("Data", [])

        results = []
        for item in items:
            code = item.get("Code", "")
            name = item.get("Name", "")
            market_code = item.get("JYS", "")
            classify = item.get("Classify", "")

            # 只保留股票
            if classify not in ("HK", "UsStock", "AStock", "OTCBB"):
                continue

            # 过滤港股期权/权证（代码以1开头的5位数）
            if market_code == "HK" and code.startswith("1") and len(code) == 5:
                continue

            # 过滤美股债券（名称含Notes）
            if "Notes" in name or "Bond" in name:
                continue

            # 格式化代码和市场
            if classify == "AStock":
                # A股：JYS=2是上海，JYS=6是深圳
                if market_code == "2":
                    code_display = f"sh{code}"
                    market = "上海"
                elif market_code == "6":
                    code_display = f"sz{code}"
                    market = "深圳"
                else:
                    code_display = code
                    market = "A股"
            elif market_code == "HK":
                code_display = f"hk{code}"
                market = "香港"
            elif classify in ("UsStock", "OTCBB"):
                code_display = code
                market = "美股"
            else:
                code_display = code
                market = market_code

            results.append({
                "name": name,
                "code": code_display,
                "market": market
            })
        return results[:15]
    except Exception:
        return []


# ======================== Tools ========================

@mcp.tool(
    name="ashare_search",
    annotations={
        "title": "搜索A股股票",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True
    }
)
async def ashare_search(keyword: str) -> str:
    """搜索股票（A股+港股+美股），返回匹配的代码和名称。
    例: keyword="茅台", keyword="00700", keyword="AAPL"
    """
    if not keyword or not keyword.strip():
        return "Error: 请输入搜索关键词"

    kw = keyword.strip()
    # 同时搜索A股(新浪)和港股美股(东方财富)，合并去重
    a_results = _search_stocks_sina(kw)
    hk_us_results = _search_stocks_eastmoney(kw)
    all_results = a_results + hk_us_results

    # 去重：按代码去重
    seen_codes = set()
    results = []
    for r in all_results:
        if r["code"] not in seen_codes:
            seen_codes.add(r["code"])
            results.append(r)

    if not results:
        return f"未找到与 '{kw}' 相关的股票"

    lines = [f"### 搜索结果: '{kw}'\n", "| 名称 | 代码 | 市场 |", "|------|------|------|"]
    for r in results:
        code_display = r.get("code_jq") or r["code"]
        lines.append(f"| {r['name']} | {r['code']} ({code_display}) | {r['market']} |")

    lines.append(f"\n共找到 {len(results)} 条结果")
    return "\n".join(lines)


@mcp.tool(
    name="ashare_get_quote",
    annotations={
        "title": "获取A股股票行情",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True
    }
)
async def ashare_get_quote(params: StockQuoteInput) -> str:
    """获取K线行情数据。
    code: A股sh600519/sz002594, 港股hk00700, 美股AAPL
    frequency: 1m, 5m, 15m, 30m, 60m, 1d(默认), 1w, 1M
    count: K线数量, 1-500, 默认10
    """
    code = params.code
    is_fallback = False
    try:
        if _is_hk_stock(code):
            df, is_fallback = _get_hk_price(code, count=params.count, frequency=params.frequency.value)
        elif _is_us_stock(code):
            df, is_fallback = _get_us_price(code, count=params.count, frequency=params.frequency.value)
        else:
            df = get_price(
                code=code,
                frequency=params.frequency.value,
                count=params.count,
                end_date=params.end_date or ""
            )
        freq_label = _get_freq_label(params.frequency.value)
        result = _format_df_markdown(df, code, freq_label)
        if is_fallback:
            result += "\n\n⚠️ 注意: 分钟线数据获取失败，已回退到日线数据"
        return result
    except Exception as e:
        return f"Error: 获取行情失败 - {type(e).__name__}: {str(e)}\n请检查证券代码是否正确，以及网络连接是否正常。"


@mcp.tool(
    name="ashare_batch_quote",
    annotations={
        "title": "批量获取多只股票行情",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True
    }
)
async def ashare_batch_quote(params: StockMultiCodeInput) -> str:
    """批量获取多只股票最新行情摘要（A股+港股+美股）。
    codes: 逗号分隔的代码, 如 sh600519,hk00700,AAPL
    frequency: 1m, 5m, 15m, 30m, 60m, 1d(默认), 1w, 1M
    count: 每只股票K线数量, 1-100, 默认5
    """
    codes = [c.strip() for c in params.codes.split(",") if c.strip()]
    if not codes:
        return "Error: 未提供有效的证券代码"

    results = []
    has_fallback = False
    for code in codes:
        try:
            if _is_hk_stock(code):
                df, is_fb = _get_hk_price(code, count=max(params.count, 2), frequency=params.frequency.value)
                if is_fb:
                    has_fallback = True
            elif _is_us_stock(code):
                df, is_fb = _get_us_price(code, count=max(params.count, 2), frequency=params.frequency.value)
                if is_fb:
                    has_fallback = True
            else:
                df = get_price(
                    code=code,
                    frequency=params.frequency.value,
                    count=max(params.count, 2)
                )
            if df is not None and not df.empty and len(df) >= 2:
                latest = df['close'].iloc[-1]
                prev = df['close'].iloc[-2]
                change = latest - prev
                change_pct = (change / prev) * 100
                arrow = "↑" if change > 0 else "↓" if change < 0 else "→"
                results.append(
                    f"| {code} | {latest:.2f} | {change:+.2f} | {change_pct:+.2f}% {arrow} |"
                )
            elif df is not None and not df.empty:
                latest = df['close'].iloc[-1]
                results.append(f"| {code} | {latest:.2f} | - | - |")
            else:
                results.append(f"| {code} | 无数据 | - | - |")
        except Exception as e:
            results.append(f"| {code} | 获取失败 | - | - |")

    freq_label = _get_freq_label(params.frequency.value)
    header = f"### 批量行情摘要 ({freq_label})\n\n| 代码 | 最新价 | 涨跌额 | 涨跌幅 |\n|------|--------|--------|--------|"
    result = header + "\n" + "\n".join(results)
    if has_fallback:
        result += "\n\n⚠️ 注意: 部分股票分钟线数据获取失败，已回退到日线数据"
    return result


@mcp.tool(
    name="ashare_get_realtime",
    annotations={
        "title": "获取股票实时价格",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True
    }
)
async def ashare_get_realtime(code: str) -> str:
    """获取股票实时价格（A股+港股+美股）。
    code: A股sh600519, 港股hk00700, 美股AAPL
    """
    try:
        if _is_hk_stock(code):
            rt = _get_hk_realtime(code)
            if rt:
                return (
                    f"### {code} 实时行情\n\n"
                    f"- **名称**: {rt['name']}\n"
                    f"- **最新价**: {rt['price']:.2f}\n"
                    f"- **开盘价**: {rt['open']:.2f}\n"
                    f"- **最高价**: {rt['high']:.2f}\n"
                    f"- **最低价**: {rt['low']:.2f}\n"
                    f"- **成交量**: {rt['volume']:,.0f}\n"
                )
            return f"Error: 未获取到 {code} 的数据"
        elif _is_us_stock(code):
            rt = _get_us_realtime(code)
            if rt:
                return (
                    f"### {code} 实时行情\n\n"
                    f"- **名称**: {rt['name']}\n"
                    f"- **最新价**: {rt['price']:.2f}\n"
                    f"- **开盘价**: {rt['open']:.2f}\n"
                    f"- **最高价**: {rt['high']:.2f}\n"
                    f"- **最低价**: {rt['low']:.2f}\n"
                    f"- **成交量**: {rt['volume']:,.0f}\n"
                    f"- **涨跌幅**: {rt['change_pct']:.2f}%\n"
                )
            return f"Error: 未获取到 {code} 的数据"
        else:
            df = get_price(code=code, frequency="1d", count=1)
            if df is not None and not df.empty:
                row = df.iloc[-1]
                idx = df.index[-1]
                time_str = idx.strftime("%Y-%m-%d") if hasattr(idx, "strftime") else str(idx)
                return (
                    f"### {code} 实时行情\n\n"
                    f"- **日期**: {time_str}\n"
                    f"- **最新价**: {row['close']:.2f}\n"
                    f"- **开盘价**: {row['open']:.2f}\n"
                    f"- **最高价**: {row['high']:.2f}\n"
                    f"- **最低价**: {row['low']:.2f}\n"
                    f"- **成交量**: {row['volume']:,.0f}\n"
                )
            return f"Error: 未获取到 {code} 的数据"
    except Exception as e:
        return f"Error: 获取实时行情失败 - {type(e).__name__}: {str(e)}"


@mcp.tool(
    name="ashare_compare",
    annotations={
        "title": "对比多只股票行情",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True
    }
)
async def ashare_compare(codes: str, count: int = 5) -> str:
    """对比多只股票近期行情（A股+港股+美股），仅日线。
    codes: 逗号分隔的代码，如 sh600519,hk00700,AAPL
    """
    code_list = [c.strip() for c in codes.split(",") if c.strip()]
    if not code_list:
        return "Error: 未提供有效的证券代码"
    if len(code_list) > 10:
        return "Error: 最多同时对比10只股票"

    sections = []
    for code in code_list:
        try:
            if _is_hk_stock(code):
                df = _get_hk_price(code, count=count, frequency="1d")
            elif _is_us_stock(code):
                df = _get_us_price(code, count=count, frequency="1d")
            else:
                df = get_price(code=code, frequency="1d", count=count)
            if df is not None and not df.empty:
                sections.append(_format_df_markdown(df, code, "日线"))
            else:
                sections.append(f"### {code}: 无数据")
        except Exception as e:
            sections.append(f"### {code}: 获取失败 - {str(e)}")

    return "\n\n---\n\n".join(sections)


@mcp.tool(
    name="ashare_chart",
    annotations={
        "title": "生成股票K线图",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True
    }
)
async def ashare_chart(code: str, count: int = 30, frequency: str = "1d") -> str:
    """生成K线图并返回图片链接。
    code: A股sh600519, 港股hk00700, 美股AAPL
    count: K线数量, 1-500, 默认30
    frequency: 1m, 5m, 15m, 30m, 60m, 1d(默认), 1w, 1M
    """
    import io
    import base64
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import matplotlib.font_manager as fm
    import mplfinance as mpf

    # 设置中文字体
    font_path = None
    for f in fm.fontManager.ttflist:
        if 'SimHei' in f.name or 'Microsoft YaHei' in f.name:
            font_path = f.fname
            break
    if font_path:
        prop = fm.FontProperties(fname=font_path)
        plt.rcParams['font.family'] = prop.get_name()
    plt.rcParams['axes.unicode_minus'] = False

    try:
        # 获取数据
        is_fallback = False
        if _is_hk_stock(code):
            df, is_fallback = _get_hk_price(code, count=count, frequency=frequency)
        elif _is_us_stock(code):
            df, is_fallback = _get_us_price(code, count=count, frequency=frequency)
        else:
            df = get_price(code=code, frequency=frequency, count=count)

        if df is None or df.empty:
            return f"Error: 未获取到 {code} 的数据"

        # mplfinance 需要列名首字母大写
        df = df.rename(columns={
            'open': 'Open', 'high': 'High', 'low': 'Low',
            'close': 'Close', 'volume': 'Volume'
        })

        # 获取股票名称
        stock_name = code
        try:
            if _is_hk_stock(code):
                rt = _get_hk_realtime(code)
                if rt and rt.get('name'):
                    stock_name = rt['name']
            elif _is_us_stock(code):
                rt = _get_us_realtime(code)
                if rt and rt.get('name'):
                    stock_name = rt['name']
            else:
                search_url = f"http://suggest3.sinajs.cn/suggest/type=11,12&key={code}"
                resp = requests.get(search_url, headers={"Referer": "http://finance.sina.com.cn"}, timeout=3)
                resp.encoding = "gbk"
                text = resp.text.strip()
                if '="' in text:
                    raw = text.split('="')[1].rstrip('";')
                    parts = raw.split(",")
                    if len(parts) >= 5 and parts[4]:
                        stock_name = parts[4]
        except Exception:
            pass

        freq_label = _get_freq_label(frequency)
        title = f'{stock_name}({code}) {freq_label} K线图'

        # 自定义样式 - 全白背景
        mc = mpf.make_marketcolors(
            up='#ef5350', down='#26a69a',
            edge={'up': '#ef5350', 'down': '#26a69a'},
            wick={'up': '#ef5350', 'down': '#26a69a'},
            volume={'up': '#ef535099', 'down': '#26a69a99'},
            ohlc='i',
        )
        style = mpf.make_mpf_style(
            marketcolors=mc,
            figcolor='white',
            facecolor='white',
            edgecolor='#cccccc',
            gridcolor='#e8e8e8',
            gridstyle='-',
            rc={
                'font.size': 11,
                'font.family': 'SimHei',
                'axes.labelcolor': '#222222',
                'axes.edgecolor': '#999999',
                'xtick.color': '#333333',
                'ytick.color': '#333333',
                'axes.titlesize': 16,
                'axes.titleweight': 'bold',
                'axes.titlecolor': '#111111',
                'figure.facecolor': 'white',
            }
        )

        # 保存到内存
        buf = io.BytesIO()

        # 添加均线
        add_plots = []
        if len(df) >= 5:
            ma5 = df['Close'].rolling(5).mean()
            add_plots.append(mpf.make_addplot(ma5, color='#ffaa00', width=1, label='MA5'))
        if len(df) >= 10:
            ma10 = df['Close'].rolling(10).mean()
            add_plots.append(mpf.make_addplot(ma10, color='#ff66ff', width=1, label='MA10'))

        if add_plots:
            fig, axes = mpf.plot(
                df,
                type='candle',
                style=style,
                title=title,
                volume=True,
                addplot=add_plots,
                figsize=(14, 8),
                returnfig=True,
            )
        else:
            fig, axes = mpf.plot(
                df,
                type='candle',
                style=style,
                title=title,
                volume=True,
                figsize=(14, 8),
                returnfig=True,
            )

        # 设置中文标签和x轴时间格式
        axes[0].set_ylabel('价格', fontsize=11, color='#333333')
        axes[2].set_ylabel('成交量', fontsize=11, color='#333333')

        # 用FuncFormatter正确显示时间
        date_index = df.index
        def format_date(x, pos):
            idx = int(round(x))
            if 0 <= idx < len(date_index):
                dt = date_index[idx]
                if frequency in ("1m", "5m", "15m", "30m", "60m"):
                    return dt.strftime('%Y-%m-%d %H:%M')
                else:
                    return dt.strftime('%Y-%m-%d')
            return ''

        import matplotlib.ticker as ticker
        axes[0].xaxis.set_major_formatter(ticker.FuncFormatter(format_date))
        axes[2].xaxis.set_major_formatter(ticker.FuncFormatter(format_date))
        fig.autofmt_xdate(rotation=30)

        fig.savefig(buf, format='png', dpi=150, bbox_inches='tight', facecolor='white', edgecolor='none')
        buf.seek(0)
        import matplotlib.pyplot as plt
        plt.close(fig)

        # 上传到图床
        img_b64 = base64.b64encode(buf.read()).decode()
        upload_url = 'https://freeimage.host/api/1/upload'
        data = {
            'key': '6d207e02198a847aa98d0a2a901485a5',
            'source': img_b64,
            'format': 'json'
        }
        resp = requests.post(upload_url, data=data, timeout=30)
        result = resp.json()

        if result.get('status_code') == 200:
            img_url = result['image']['url']
            warning = "\n\n⚠️ 注意: 分钟线数据获取失败，已回退到日线数据" if is_fallback else ""
            return f"### {code} K线图\n\n![K线图]({img_url})\n\n**图片链接**: {img_url}{warning}"
        else:
            return f"Error: 图片上传失败 - {result.get('error', {}).get('message', '未知错误')}"

    except Exception as e:
        return f"Error: 生成图表失败 - {type(e).__name__}: {str(e)}"


if __name__ == "__main__":
    mcp.run()
