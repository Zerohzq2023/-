#!/usr/bin/env python3
"""
A股高ROE公司筛选脚本
筛选条件：近5年（年报）平均ROE > 15%
数据来源：Tushare Pro API（需要大会员权限）
"""

import time
import datetime
import os
import sys
import pandas as pd
import tushare as ts

# ── 配置区 ────────────────────────────────────────────────────────────────────
TOKEN = os.environ.get("TUSHARE_TOKEN", "")          # 优先从环境变量读取
OUTPUT_FILE = "high_roe_companies.csv"               # 输出文件
ROE_THRESHOLD = 15.0                                 # ROE 阈值（%）
YEARS_LOOKBACK = 5                                   # 回看年数
SLEEP_BETWEEN_CALLS = 0.4                            # 每次 API 调用后的等待（秒）
# ─────────────────────────────────────────────────────────────────────────────


def get_token() -> str:
    """从环境变量或命令行参数获取 Token。"""
    if TOKEN:
        return TOKEN
    if len(sys.argv) >= 2:
        return sys.argv[1]
    print("请通过环境变量 TUSHARE_TOKEN 或命令行第一个参数传入 Tushare Token。")
    print("示例：")
    print("  export TUSHARE_TOKEN=your_token && python fetch_high_roe_companies.py")
    print("  python fetch_high_roe_companies.py your_token")
    sys.exit(1)


def get_report_periods(years: int) -> list[str]:
    """
    生成最近 years 个已结束财年的年报期，格式 YYYYMMDD（每年 1231）。
    以上一自然年为最新年报（保守，确保数据已披露）。
    """
    current_year = datetime.date.today().year
    # 上一年为最新完整财年
    latest_year = current_year - 1
    return [f"{y}1231" for y in range(latest_year - years + 1, latest_year + 1)]


def fetch_all_stocks(pro) -> pd.DataFrame:
    """获取所有 A 股上市公司列表（主板/中小板/创业板/科创板/北交所）。"""
    print("正在获取 A 股上市公司列表...")
    dfs = []
    for market in ["主板", "创业板", "科创板", "北交所"]:
        try:
            df = pro.stock_basic(
                exchange="",
                list_status="L",
                fields="ts_code,symbol,name,industry,market,list_date",
            )
            if df is not None and not df.empty:
                dfs.append(df)
                break          # stock_basic 一次返回全部，无需按 market 循环
        except Exception as e:
            print(f"  警告：获取股票列表失败 - {e}")
            time.sleep(2)

    if not dfs:
        # 兜底：不带参数直接拉全量
        df = pro.stock_basic(list_status="L",
                             fields="ts_code,symbol,name,industry,market,list_date")
        return df.drop_duplicates("ts_code").reset_index(drop=True)

    result = pd.concat(dfs).drop_duplicates("ts_code").reset_index(drop=True)
    print(f"  共获取 {len(result)} 只股票。")
    return result


def fetch_roe_for_period(pro, period: str, retry: int = 3) -> pd.DataFrame:
    """
    拉取指定报告期（年报）的全市场 ROE 数据。
    字段：ts_code, roe（净资产收益率 %，加权）
    """
    for attempt in range(retry):
        try:
            df = pro.fina_indicator_vip(
                period=period,
                fields="ts_code,ann_date,end_date,roe",
            )
            if df is not None and not df.empty:
                return df
        except Exception as e:
            wait = 2 ** attempt
            print(f"  [{period}] 第 {attempt+1} 次请求失败：{e}，{wait}s 后重试...")
            time.sleep(wait)
    print(f"  [{period}] 所有重试均失败，跳过该期。")
    return pd.DataFrame(columns=["ts_code", "ann_date", "end_date", "roe"])


def main():
    token = get_token()
    ts.set_token(token)
    pro = ts.pro_api()

    # 1. 获取股票列表
    stocks_df = fetch_all_stocks(pro)
    all_codes = set(stocks_df["ts_code"].tolist())

    # 2. 确定近 5 个年报期
    periods = get_report_periods(YEARS_LOOKBACK)
    print(f"\n将拉取以下年报期的 ROE 数据：{periods}\n")

    # 3. 按年报期批量拉取，汇总成 {ts_code: [roe1, roe2, ...]}
    roe_records: dict[str, list[float]] = {}

    for period in periods:
        print(f"正在获取 {period[:4]} 年报 ROE...")
        df = fetch_roe_for_period(pro, period)
        time.sleep(SLEEP_BETWEEN_CALLS)

        if df.empty:
            continue

        # 只保留 A 股、且 roe 有效的行
        df = df[df["ts_code"].isin(all_codes)].copy()
        df["roe"] = pd.to_numeric(df["roe"], errors="coerce")
        df = df.dropna(subset=["roe"])

        # 同一公司同一期可能有多条（中报/年报混入），取 end_date == period 的
        # fina_indicator_vip 按 period 查询时通常只返回该期数据，但做个过滤保险
        if "end_date" in df.columns:
            df = df[df["end_date"] == period]

        # 若一家公司该年报期有多条记录，取最新披露的一条
        df = df.sort_values("ann_date", ascending=False)
        df = df.drop_duplicates("ts_code", keep="first")

        for _, row in df.iterrows():
            code = row["ts_code"]
            roe_records.setdefault(code, []).append(float(row["roe"]))

        print(f"  {period[:4]} 有效数据：{len(df)} 条。")

    # 4. 计算平均 ROE，筛选
    print(f"\n正在筛选近 {YEARS_LOOKBACK} 年平均 ROE > {ROE_THRESHOLD}% 的公司...")
    results = []
    for code, roe_list in roe_records.items():
        if len(roe_list) < YEARS_LOOKBACK:
            # 数据年份不足 5 年的公司跳过（可根据需要改为允许部分年份）
            continue
        avg_roe = sum(roe_list) / len(roe_list)
        if avg_roe >= ROE_THRESHOLD:
            results.append({"ts_code": code, "avg_roe": round(avg_roe, 2),
                            "years_data": len(roe_list),
                            "roe_per_year": ";".join(
                                f"{r:.2f}" for r in roe_list)})

    if not results:
        print("未找到符合条件的公司。")
        return

    result_df = pd.DataFrame(results).sort_values("avg_roe", ascending=False)

    # 5. 合并公司基本信息
    result_df = result_df.merge(
        stocks_df[["ts_code", "name", "industry", "market", "list_date"]],
        on="ts_code", how="left",
    )

    # 6. 整理列顺序
    cols = ["ts_code", "name", "industry", "market", "list_date",
            "avg_roe", "years_data", "roe_per_year"]
    result_df = result_df[[c for c in cols if c in result_df.columns]]

    # 7. 输出
    result_df.to_csv(OUTPUT_FILE, index=False, encoding="utf-8-sig")
    print(f"\n筛选完成！共 {len(result_df)} 家公司满足条件。")
    print(f"结果已保存至：{OUTPUT_FILE}")
    print("\n前 20 名：")
    print(result_df.head(20).to_string(index=False))


if __name__ == "__main__":
    main()
