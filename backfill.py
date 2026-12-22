"""一次性回補過去因為排程中斷而缺掉的交易日選股結果。

只能補「全市場收盤行情 / 融資餘額 / 三大法人買賣超」這三項官方有提供
「指定日期」查詢參數的資料（見 data_sources.get_all_daily_price_for_date /
get_margin_balance_for_date，以及本來就有日期參數的 get_institutional_net），
重建當天 stage1（籌碼面粗篩）+ stage2（技術面複核）的選股結果；跟
screener.py 的唯一差異是個股歷史日線改用「只取到目標日期為止」的資料算
技術指標，避免不小心用到目標日期之後才發生的「未來資料」（look-ahead
bias）。

集保戶股權分散表官方只提供「最新一週」快照、沒有歷史查詢參數（見
shareholding_store.py 開頭說明），沒辦法回補，所以回補的這幾天
retail_holders_pct / big_holder_shares_pct 以及依賴這兩欄的 Smart Money
因子（big_holder_accumulation / retail_exit）一律留空（None，不是 0）—— 這是
官方資料本身的限制，不是這支程式沒做，也符合「缺資料不當成確認沒訊號」
的設計原則。

用法（務必由舊到新依序列出要補的日期，這樣 margin_history.csv 每一天的
快照才會符合「只用當天以前的資訊」，之後 Smart Money 算分時融資連續去化
天數等因子才不會不小心看到未來)：
    python backfill.py 20261214 20261215 20261216 20261217 20261218 20261221

注意：這支腳本只會重建 output/picks_YYYYMMDD.csv 和累積 data/margin_history.csv
/ data/smart_money_log.csv，不會重新產生、發布 dashboard.html（網站本來就只
顯示「最新一天」的結果，回補過去某一天不會、也不應該讓網站倒退顯示舊資料）。
"""
from __future__ import annotations

import sys
import time
from datetime import date, datetime
from pathlib import Path
from time import monotonic

import pandas as pd

import data_sources as ds
import institutional_store
import margin_store
import shareholding_store
import smart_money
import smart_money_log
from indicators import detect_neckline_breakout
from indicators import macd as macd_indicator
from indicators import moving_average, rsi
from screener import (
    CHIP_SHORTLIST_SIZE,
    CONSOLIDATION_WINDOW,
    MAX_CONSOLIDATION_RANGE_PCT,
    MIN_CLOSE_PRICE,
    MIN_VOLUME,
    OUTPUT_DIR,
    PICKS_COLUMNS,
    RSI_HIGH,
    RSI_LOW,
    STAGE2_COLUMNS,
    VOLUME_SURGE_RATIO,
)

HISTORY_FETCH_TIME_BUDGET_SECONDS = 900  # 15 分鐘，跟 screener.py 一致


def stage1_chip_filter_asof(trade_date: date) -> pd.DataFrame:
    print(f"[1/4] 抓取 {trade_date} 全市場收盤行情（歷史回補）...")
    price = ds.get_all_daily_price_for_date(trade_date)

    print(f"[1/4] 抓取 {trade_date} 三大法人買賣超...")
    chip = ds.get_institutional_net(trade_date)

    print(f"[1/4] 抓取 {trade_date} 融資融券餘額（歷史回補）...")
    margin = ds.get_margin_balance_for_date(trade_date)

    df = price.merge(chip[["code", "foreign_net", "trust_net", "dealer_net", "total_net"]], on="code")
    df = df.merge(margin, on="code", how="left")

    df = df[(df["close"] >= MIN_CLOSE_PRICE) & (df["volume"] >= MIN_VOLUME)]
    df = df[df["total_net"] > 0]
    df = df.sort_values("total_net", ascending=False).head(CHIP_SHORTLIST_SIZE)
    return df.reset_index(drop=True)


def stage2_technical_filter_asof(candidates: pd.DataFrame, trade_date: date) -> pd.DataFrame:
    """跟 screener.stage2_technical_filter 邏輯完全相同，唯一差異：算技術指標
    前先把個股歷史日線截到 trade_date 為止，避免用到目標日期之後的未來資料。
    """
    rows = []
    total = len(candidates)
    start = monotonic()
    budget_exceeded_announced = False
    for i, row in candidates.iterrows():
        code, name = row["code"], row["name"]
        print(f"[2/4] ({i + 1}/{total}) 抓取 {code} {name} 歷史日線並計算技術指標...")

        over_budget = (monotonic() - start) > HISTORY_FETCH_TIME_BUDGET_SECONDS
        if over_budget and not budget_exceeded_announced:
            print(f"  時間預算（{HISTORY_FETCH_TIME_BUDGET_SECONDS}秒）已用完，"
                  f"剩下的股票改用快速模式（不做缺月份重試），避免大範圍限流時拖太久")
            budget_exceeded_announced = True
        hist_full = ds.get_stock_history(code, months=4, coverage_passes=1 if over_budget else 2)
        time.sleep(0.5)  # 換下一檔股票前稍微停頓，避免被官方主機限流
        hist = hist_full[hist_full["date"] <= trade_date].reset_index(drop=True)
        if len(hist) < 60:
            continue  # 資料不足以算 MA60，跳過

        close = hist["close"]
        ma5 = moving_average(close, 5).iloc[-1]
        ma20 = moving_average(close, 20).iloc[-1]
        ma60 = moving_average(close, 60).iloc[-1]
        rsi14 = rsi(close, 14).iloc[-1]
        _, _, hist_macd = macd_indicator(close)
        macd_hist = hist_macd.iloc[-1]
        last_close = close.iloc[-1]

        bullish_alignment = last_close > ma5 > ma20 > ma60
        rsi_ok = RSI_LOW <= rsi14 <= RSI_HIGH
        macd_ok = macd_hist > 0
        signal_trend = bullish_alignment and rsi_ok and macd_ok

        breakout = detect_neckline_breakout(
            hist, CONSOLIDATION_WINDOW, MAX_CONSOLIDATION_RANGE_PCT, VOLUME_SURGE_RATIO,
        )
        signal_breakout = breakout.get("is_breakout", False)

        if not (signal_trend or signal_breakout):
            continue

        signal_labels = []
        if signal_trend:
            signal_labels.append("均線多頭")
        if signal_breakout:
            signal_labels.append("頸線突破")

        rows.append({
            "code": code, "name": name, "close": last_close,
            "ma5": round(ma5, 2), "ma20": round(ma20, 2), "ma60": round(ma60, 2),
            "rsi14": round(rsi14, 1), "macd_hist": round(macd_hist, 2),
            "signal": "+".join(signal_labels),
            "neckline": breakout.get("neckline"),
            "breakout_vol_ratio": breakout.get("vol_ratio"),
            "foreign_net": row["foreign_net"], "trust_net": row["trust_net"],
            "dealer_net": row["dealer_net"], "total_net": row["total_net"],
            "volume": row["volume"], "change": row.get("change"),
            "margin_balance": row.get("margin_balance"), "margin_balance_prev": row.get("margin_balance_prev"),
            "smart_money_f1": smart_money.score_institutional_intensity(row["total_net"], row["volume"]),
            "smart_money_f8": smart_money.score_volume_pullback_pattern(hist),
        })
    return pd.DataFrame(rows, columns=STAGE2_COLUMNS)


def _margin_trend_asof(code: str, trade_date: date, max_days: int = 10) -> list[dict]:
    """跟 margin_store.load_trend() 一樣，但只看 trade_date（含）以前的紀錄，
    避免回補那天的 Smart Money 分數不小心用到「未來」才記錄的資料。
    """
    full = margin_store.load_trend(code, max_days=10_000)
    cutoff = trade_date.strftime("%Y%m%d")
    full = [t for t in full if t["date"] <= cutoff]
    return full[-max_days:]


def _shareholding_trend_asof(code: str, trade_date: date) -> list[dict]:
    full = shareholding_store.load_trend(code)
    cutoff = trade_date.isoformat()
    return [t for t in full if t["date"] <= cutoff]


def backfill_one_day(trade_date: date) -> None:
    print(f"\n===== 回補 {trade_date} =====\n")
    candidates = stage1_chip_filter_asof(trade_date)
    print(f"\n[1/4] 籌碼面初篩留下 {len(candidates)} 檔，進入技術面複核...\n")

    n_margin = margin_store.record_snapshot(candidates, trade_date)
    if n_margin:
        print(f"已將 {trade_date} 融資餘額快照存入 data/margin_history.csv（{n_margin} 檔證券）")

    picks = stage2_technical_filter_asof(candidates, trade_date)

    if not picks.empty:
        print("\n[Smart Money] 計算疑似建倉分數（僅用於排序，不影響上面的入選結果）...")
        print("（集保股權分散表官方沒有歷史查詢參數，這天沒辦法回補，"
              "big_holder_accumulation / retail_exit 這兩個因子這次留白）")
        raw_chip_hist = institutional_store.load_history(picks["code"].tolist(), calendar_days=90)
        cutoff_iso = trade_date.isoformat()
        chip_hist_map = {code: [r for r in rows if r["date"] <= cutoff_iso] for code, rows in raw_chip_hist.items()}
        trading_calendar = {
            datetime.strptime(d, "%Y-%m-%d").date()
            for d in institutional_store.get_all_dates()
            if datetime.strptime(d, "%Y-%m-%d").date() <= trade_date
        }
        score_rows = []
        for _, r in picks.iterrows():
            code = r["code"]
            chip_hist = chip_hist_map.get(code, [])
            margin_trend = _margin_trend_asof(code, trade_date)
            sh_trend = _shareholding_trend_asof(code, trade_date)

            price_change_pct = None
            change, close = r.get("change"), r.get("close")
            if change is not None and close not in (None, 0) and not pd.isna(change):
                prev_close = close - change
                if prev_close:
                    price_change_pct = change / prev_close

            margin_decline = smart_money.score_margin_decline_streak(margin_trend, trading_calendar)
            big_holder = smart_money.score_big_holder_accumulation(sh_trend)
            retail_exit = smart_money.score_retail_exit(sh_trend)
            concentration = smart_money.compute_concentration_confirmation(
                big_holder["delta_1w"], retail_exit["delta_1w"])

            components = {
                "institutional_intensity": r.get("smart_money_f1"),
                "institutional_streak": smart_money.score_institutional_streak(chip_hist),
                "trust_momentum": smart_money.score_trust_momentum(chip_hist),
                "margin_divergence": smart_money.score_margin_divergence(
                    r.get("margin_balance"), r.get("margin_balance_prev"), price_change_pct),
                "margin_decline_streak": margin_decline["score"],
                "big_holder_accumulation": big_holder["score"],
                "retail_exit": retail_exit["score"],
                "volume_pullback_pattern": r.get("smart_money_f8"),
            }
            confidences = {
                "margin_decline_streak": margin_decline["confidence"],
                "big_holder_accumulation": big_holder["confidence"],
                "retail_exit": retail_exit["confidence"],
            }
            result = smart_money.aggregate(components, confidences)
            score_rows.append({
                "code": code,
                "smart_money_score": result["score"],
                "smart_money_coverage_pct": result["coverage_pct"],
                **{f"sm_{k}": v for k, v in result["components"].items()},
                "sm_margin_decline_confidence": margin_decline["confidence"],
                "sm_margin_decline_observation_days": margin_decline["trading_day_span"],
                "sm_big_holder_confidence": big_holder["confidence"],
                "sm_big_holder_delta_1w": big_holder["delta_1w"],
                "sm_big_holder_delta_4w": big_holder["delta_4w"],
                "sm_big_holder_zscore": big_holder["zscore"],
                "sm_big_holder_history_weeks": big_holder["history_weeks"],
                "sm_retail_confidence": retail_exit["confidence"],
                "sm_retail_delta_1w": retail_exit["delta_1w"],
                "sm_retail_delta_4w": retail_exit["delta_4w"],
                "sm_retail_zscore": retail_exit["zscore"],
                "sm_retail_history_weeks": retail_exit["history_weeks"],
                "sm_concentration_confirmed": concentration["confirmed"],
                "sm_concentration_strength": concentration["strength"],
            })
        picks = picks.merge(pd.DataFrame(score_rows), on="code", how="left")

        # 集保資料沒辦法回補，股權分散相關欄位固定留空（而不是算成 0），
        # 避免「缺資料」被誤讀成「確認沒有訊號」（見 smart_money.py 開頭說明）。
        for col in ["retail_holders_pct", "retail_shares_pct", "big_holder_shares_pct"]:
            picks[col] = None
    else:
        picks = picks.reindex(columns=PICKS_COLUMNS)

    OUTPUT_DIR.mkdir(exist_ok=True)
    out_path = OUTPUT_DIR / f"picks_{trade_date.strftime('%Y%m%d')}.csv"

    if not picks.empty:
        picks = picks.sort_values(
            ["smart_money_score", "total_net"], ascending=[False, False], na_position="last")
        smart_money_log.record_daily(trade_date, picks)

    picks.to_csv(out_path, index=False, encoding="utf-8-sig")

    if not picks.empty:
        print(f"\n[4/4] 完成！共選出 {len(picks)} 檔，結果已存到 {out_path}\n")
        print(picks.to_string(index=False))
    else:
        print(f"\n[4/4] 完成，{trade_date} 沒有股票同時符合籌碼面條件、且觸發均線多頭或頸線突破訊號。"
              f"已寫入空白結果 {out_path}")


def main():
    if len(sys.argv) < 2:
        print("用法：python backfill.py YYYYMMDD [YYYYMMDD ...]（務必由舊到新依序列出）")
        sys.exit(1)

    dates = [datetime.strptime(s, "%Y%m%d").date() for s in sys.argv[1:]]
    if dates != sorted(dates):
        print("日期不是由舊到新排序，Smart Money 因子的歷史趨勢可能會不小心看到未來資料，"
              "請照時間先後重新排列後再跑。")
        sys.exit(1)

    for d in dates:
        backfill_one_day(d)


if __name__ == "__main__":
    main()
