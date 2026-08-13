# -*- coding: utf-8 -*-
"""独立回测脚本：比例价差多空入场器对比（不依赖 GUI/采集端，仅复用其纯函数逻辑）。

对比四组方向入场器（fu / ag 主连，最近约 1 个月）：
  A: 5min  EMA21/55/144 绝对多头/空头排列（状态型）
  B: 15min LON 红绿柱转色（事件型，钱龙同源公式）
  C: 15min EMA21/55/144 绝对排列（对照：分离周期/指标两个变量）
  D: 15min LON 转色 + 5min EMA 排列同向确认（双确认）

交易模拟（合成比例价差，Black-76 理论重估）：
  方向偏多 → CALL 比例价差：买 1 档虚值 Call ×1 + 卖 3 档虚值 Call ×2
  方向偏空 → PUT  比例价差：买 1 档虚值 Put  ×1 + 卖 3 档虚值 Put  ×2
  离场：持满 5 个交易日 / 标的触及卖腿行权价 / 方向器反转，先到先出。

用法：盘后运行  python3 回测-多空入场对比.py
"""
import math
import datetime as dt

TQ_USER = "18365470981"
TQ_PASS = "Woaini1314@"

PRODUCTS = {
    # 主连代码, 合约乘数（行权价档间距按标的价动态取“整数好档”≈S×1.5%）
    "fu": ("KQ.m@SHFE.fu", 10),
    "ag": ("KQ.m@SHFE.ag", 15),
    "au": ("KQ.m@SHFE.au", 1000),
    "cu": ("KQ.m@SHFE.cu", 5),
    "rb": ("KQ.m@SHFE.rb", 10),
    "al": ("KQ.m@SHFE.al", 5),
    "zn": ("KQ.m@SHFE.zn", 5),
    "ru": ("KQ.m@SHFE.ru", 10),
}
BACKTEST_DAYS = 180         # 回测最近N个自然日（5min 单序列上限 8000 根≈110 天，实际取两者交集）
HOLD_TRADE_DAYS = 5         # 最长持有交易日
RATIO_N = 2                 # 1:2
BUY_OTM_STEPS = 1           # 买腿虚值档数
SELL_OTM_STEPS = 3          # 卖腿虚值档数
OPT_TTM_DAYS = 20.0         # 合成期权初始剩余自然日
RISK_FREE_RATE = 0.025
SESSION_MIN_PER_DAY = 345   # 上期所日盘+夜间近似分钟数（用于把K线数折算交易日）


# ---------- 复用 GUI 的纯函数逻辑 ----------
def _norm_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def black76(F, K, T, sigma, r=RISK_FREE_RATE, is_call=True):
    if F <= 0 or K <= 0:
        return None
    if T <= 0 or sigma <= 0:
        return max(F - K, 0.0) if is_call else max(K - F, 0.0)
    sq = sigma * math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * sigma * sigma * T) / sq
    d2 = d1 - sq
    df = math.exp(-r * T)
    if is_call:
        return df * (F * _norm_cdf(d1) - K * _norm_cdf(d2))
    return df * (K * _norm_cdf(-d2) - F * _norm_cdf(-d1))


def calc_lon(highs, lows, closes, volumes):
    """钱龙 LON 红绿柱（与 期权-gui.py `_calc_qianlong_lon` 同公式）。"""
    n = len(closes)
    if n == 0:
        return []

    def _f(x):
        try:
            v = float(x)
            return 0.0 if v != v else v
        except Exception:
            return 0.0

    rc = [0.0] * n
    for i in range(n):
        if i == 0:
            vol2 = _f(volumes[0]); hh = _f(highs[0]); ll = _f(lows[0])
        else:
            vol2 = _f(volumes[i]) + _f(volumes[i - 1])
            hh = max(_f(highs[i]), _f(highs[i - 1]))
            ll = min(_f(lows[i]), _f(lows[i - 1]))
        denom = (hh - ll) * 100.0
        vid = (vol2 / denom) if denom > 0 else 0.0
        rc[i] = 0.0 if i == 0 else (_f(closes[i]) - _f(closes[i - 1])) * vid

    long_line = [0.0] * n
    acc = 0.0
    for i in range(n):
        acc += rc[i]
        long_line[i] = acc

    def _sma(vals, p, w):
        out = [0.0] * len(vals)
        prev = vals[0]
        for i, v in enumerate(vals):
            prev = (v * w + prev * (p - w)) / p if i else v
            out[i] = prev
        return out

    diff = _sma(long_line, 10, 1)
    dea = _sma(long_line, 20, 1)
    return [diff[i] - dea[i] for i in range(n)]


def ema(vals, period):
    out = [0.0] * len(vals)
    k = 2.0 / (period + 1.0)
    prev = vals[0]
    for i, v in enumerate(vals):
        prev = v if i == 0 else v * k + prev * (1 - k)
        out[i] = prev
    return out


# ---------- 方向器 ----------
def dir_ema_align(closes):
    """EMA21/55/144 绝对排列 → +1 偏多 / -1 偏空 / 0 纠缠（逐根）。"""
    e21, e55, e144 = ema(closes, 21), ema(closes, 55), ema(closes, 144)
    out = []
    for i in range(len(closes)):
        if i < 144:
            out.append(0)
        elif e21[i] > e55[i] > e144[i]:
            out.append(1)
        elif e21[i] < e55[i] < e144[i]:
            out.append(-1)
        else:
            out.append(0)
    return out


def dir_lon(highs, lows, closes, volumes):
    """LON 红绿柱 → +1 红(偏多) / -1 绿(偏空)（逐根）。"""
    lon = calc_lon(highs, lows, closes, volumes)
    return [1 if v >= 0 else -1 for v in lon]


# ---------- 交易模拟 ----------
def simulate(kl, entries, mult, bars_per_day, label, daily_vol_pct):
    """entries: [(bar_idx, +1/-1)]。返回统计 dict。
    kl: dict(datetime, open, high, low, close) 列表（回测期内 K 线，含 close 序列）。"""
    closes = [b["close"] for b in kl]
    highs = [b["high"] for b in kl]
    lows = [b["low"] for b in kl]
    n = len(kl)
    hold_bars = int(HOLD_TRADE_DAYS * bars_per_day)
    # 合成 IV：用回测期 15min 收益率折算的年化波动 ×1.1（期权 IV 通常高于已实现波动）
    sigma = daily_vol_pct / 100.0 * math.sqrt(252.0) * 1.1

    trades = []
    for idx, side in entries:
        if idx + 1 >= n:
            continue
        S0 = closes[idx]
        is_call = side > 0
        sgn = 1.0 if is_call else -1.0
        step = nice_step(S0)
        k_buy = (round(S0 / step) + int(sgn * BUY_OTM_STEPS)) * step
        k_sell = (round(S0 / step) + int(sgn * SELL_OTM_STEPS)) * step
        T0 = OPT_TTM_DAYS / 365.0
        p_buy0 = black76(S0, k_buy, T0, sigma, is_call=is_call)
        p_sell0 = black76(S0, k_sell, T0, sigma, is_call=is_call)
        if not p_buy0 or not p_sell0:
            continue
        exit_i, exit_reason = None, "hold5d"
        end_i = min(idx + hold_bars, n - 1)
        for j in range(idx + 1, end_i + 1):
            touched = (highs[j] >= k_sell) if is_call else (lows[j] <= k_sell)
            if touched:
                exit_i, exit_reason = j, "breach"
                break
        if exit_i is None:
            exit_i = end_i
        S1 = closes[exit_i]
        held_days = (exit_i - idx) / bars_per_day
        T1 = max(OPT_TTM_DAYS - held_days * 365.0 / 252.0, 0.0) / 365.0
        p_buy1 = black76(S1, k_buy, T1, sigma, is_call=is_call)
        p_sell1 = black76(S1, k_sell, T1, sigma, is_call=is_call)
        pnl = ((p_buy1 - p_buy0) * 1 - (p_sell1 - p_sell0) * RATIO_N) * mult
        fav_move = sgn * (S1 - S0) / S0 * 100.0
        trades.append({
            "pnl": pnl, "breach": exit_reason == "breach",
            "dir_hit": fav_move >= 0.5 * daily_vol_pct,
        })

    if not trades:
        return {"label": label, "n": 0}
    pnls = sorted(t["pnl"] for t in trades)
    n_t = len(trades)
    return {
        "label": label,
        "n": n_t,
        "win": sum(1 for t in trades if t["pnl"] > 0) / n_t * 100,
        "avg": sum(pnls) / n_t,
        "p5": pnls[max(0, int(n_t * 0.05) - 1)] if n_t >= 2 else pnls[0],
        "worst": pnls[0],
        "hit": sum(1 for t in trades if t["dir_hit"]) / n_t * 100,
        "breach": sum(1 for t in trades if t["breach"]) / n_t * 100,
    }


def nice_step(S):
    """动态行权价档间距：≈S×1.5% 向 1/2/2.5/5×10^k 取整。"""
    raw = S * 0.015
    k = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * k:
            return m * k
    return 10 * k


def state_to_entries(states):
    """状态序列 → 入场事件（状态从非X变为X的那根，用下一根开仓则由 simulate 内部 idx+1 处理）。"""
    ev = []
    for i in range(1, len(states)):
        if states[i] != 0 and states[i] != states[i - 1]:
            ev.append((i, states[i]))
    return ev


def main():
    from tqsdk import TqApi, TqAuth
    api = TqApi(auth=TqAuth(TQ_USER, TQ_PASS), disable_print=True)
    results = {}
    try:
        cutoff = (dt.datetime.now() - dt.timedelta(days=BACKTEST_DAYS)).timestamp() * 1e9
        for prod, (sym, mult) in PRODUCTS.items():
            k5 = api.get_kline_serial(sym, 300, 8000)
            k15 = api.get_kline_serial(sym, 900, 8000)

            def to_bars(df):
                bars = []
                for _, r in df.iterrows():
                    if r["datetime"] != r["datetime"] or r["close"] != r["close"]:
                        continue
                    if r["datetime"] < cutoff:
                        continue
                    bars.append({"datetime": r["datetime"], "open": r["open"],
                                 "high": r["high"], "low": r["low"],
                                 "close": r["close"], "volume": r["volume"]})
                return bars

            b5, b15 = to_bars(k5), to_bars(k15)
            # 排列/LON 需要暖机：多取 cutoff 之前的数据参与指标计算
            def to_bars_all(df):
                bars = []
                for _, r in df.iterrows():
                    if r["datetime"] != r["datetime"] or r["close"] != r["close"]:
                        continue
                    bars.append({"datetime": r["datetime"], "open": r["open"],
                                 "high": r["high"], "low": r["low"],
                                 "close": r["close"], "volume": r["volume"]})
                return bars
            a5, a15 = to_bars_all(k5), to_bars_all(k15)
            off5 = len(a5) - len(b5)
            off15 = len(a15) - len(b15)

            # 日均波幅（15min 收益率折算）与每日K线根数
            c15 = [b["close"] for b in b15]
            rets = [abs(c15[i] / c15[i - 1] - 1) for i in range(1, len(c15))]
            bars15_per_day = SESSION_MIN_PER_DAY / 15.0
            daily_vol_pct = (sum(r * r for r in rets) / max(len(rets), 1)) ** 0.5 \
                            * math.sqrt(bars15_per_day) * 100.0
            bars5_per_day = SESSION_MIN_PER_DAY / 5.0

            # 方向器（在全量序列上算，再裁剪到回测期）
            st_a = dir_ema_align([b["close"] for b in a5])[off5:]
            st_c = dir_ema_align([b["close"] for b in a15])[off15:]
            st_b = dir_lon([b["high"] for b in a15], [b["low"] for b in a15],
                           [b["close"] for b in a15], [b["volume"] for b in a15])[off15:]

            # D: LON 转色事件 + 之后 12 根 5min 内出现同向 EMA 排列才入场
            ev_b = state_to_entries(st_b)
            ev_d = []
            t15 = [b["datetime"] for b in b15]
            t5 = [b["datetime"] for b in b5]
            for i15, side in ev_b:
                t_ev = t15[i15]
                j0 = next((j for j, t in enumerate(t5) if t >= t_ev), None)
                if j0 is None:
                    continue
                for j in range(j0, min(j0 + 12, len(t5))):
                    if st_a[j] == side:
                        ev_d.append((j, side))
                        break

            rows = [
                simulate(b5, state_to_entries(st_a), mult, bars5_per_day,
                         "A 5min EMA排列", daily_vol_pct),
                simulate(b15, ev_b, mult, bars15_per_day,
                         "B 15min LON转色", daily_vol_pct),
                simulate(b15, state_to_entries(st_c), mult, bars15_per_day,
                         "C 15min EMA排列", daily_vol_pct),
                simulate(b5, ev_d, mult, bars5_per_day,
                         "D LON+5minEMA确认", daily_vol_pct),
            ]
            results[prod] = (rows, daily_vol_pct, len(b5), len(b15))
    finally:
        api.close()

    # 输出 markdown 对比表
    lines = [f"# 多空入场器回测对比（最近{BACKTEST_DAYS}天 · 合成1:{RATIO_N}比例价差 · Black-76重估）", ""]
    for prod, (rows, dv, n5, n15) in results.items():
        lines.append(f"## {prod.upper()}（日均波幅≈{dv:.2f}% · 5min×{n5}根≈{n5/69:.0f}交易日 / 15min×{n15}根≈{n15/23:.0f}交易日）")
        lines.append("")
        lines.append("| 方案 | 信号数 | 胜率% | 平均盈亏(元) | P5分位(元) | 最大亏损(元) | 方向命中率% | 踩雷率%(触卖腿价) |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for r in rows:
            if r["n"] == 0:
                lines.append(f"| {r['label']} | 0 | - | - | - | - | - | - |")
            else:
                lines.append(
                    f"| {r['label']} | {r['n']} | {r['win']:.0f} | {r['avg']:+.0f} "
                    f"| {r['p5']:+.0f} | {r['worst']:+.0f} | {r['hit']:.0f} | {r['breach']:.0f} |")
        lines.append("")
    out = "\n".join(lines)
    print(out)
    with open("回测结果-多空入场对比.md", "w", encoding="utf-8") as f:
        f.write(out)


if __name__ == "__main__":
    main()
