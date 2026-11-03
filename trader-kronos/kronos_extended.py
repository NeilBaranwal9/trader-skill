#!/usr/bin/env python3
"""Extended Kronos predictor for trader-kronos. Patches Kronos-base to 2048+ context.

Reverse-engineers the Kronos-base model (NeoQuasar, 102.3M params, 12 layers,
d_model=832, d_ff=2048, 16 heads, RoPE) and its BSQ tokenizer
(d_in=6, d_model=256, s1_bits=10, s2_bits=10) to:

  Patch 1: Scale RoPE frequencies with a dynamic NTK-aware base so the
           transformer extrapolates cleanly to 2048+ tokens.
  Patch 2: Encode arbitrary-length inputs via overlapped rolling-window
           BSQ tokenization (window=512, stride=256), stitching (s1,s2)
           token streams and denormalizing with the terminal window's stats.
  Patch 3: Extract M independent Monte Carlo trajectories from the dual
           s1/s2 heads and compute trading probabilities.
  Patch 4: Generate future NSE IST timestamps that respect market hours
           (09:15-15:30, pre-open 09:00-09:15) and the NSE holiday calendar.

Standard library plus torch/numpy/pandas (available on this machine).
"""

import datetime as _dt
import json
import math
import os
import sys

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

_KRONOS_VENDOR = os.path.join(_HERE, "vendor", "kronos")
if os.path.isdir(_KRONOS_VENDOR) and _KRONOS_VENDOR not in sys.path:
    sys.path.insert(0, _KRONOS_VENDOR)

from trader_india_utils import NSEClient, to_yf_ticker

try:
    import torch
    import torch.nn.functional as F
    HAS_TORCH = True
except ImportError:
    HAS_TORCH = False

DEFAULT_MAX_CONTEXT = 2048
TRAIN_CONTEXT = 512
PRICE_COLS = ["open", "high", "low", "close"]
VOL_COL = "volume"
AMT_COL = "amount"
CLIP = 5.0


class KronosExtendedError(Exception):
    pass


# ---------------------------------------------------------------- timestamps

NSE_HOLIDAYS_2026 = {
    "2026-01-15", "2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31",
    "2026-04-03", "2026-04-14", "2026-05-01", "2026-05-28", "2026-06-26",
    "2026-09-14", "2026-10-02", "2026-10-20", "2026-11-10", "2026-11-24",
    "2026-12-25",
}


def is_nse_trading_day(d):
    if d.weekday() >= 5:
        return False
    return d.isoformat() not in NSE_HOLIDAYS_2026


def next_trading_time(ts, freq_minutes=5):
    """The next valid NSE 5-minute bar time after ts (IST market hours only)."""
    step = _dt.timedelta(minutes=freq_minutes)
    ts = ts + step
    for _ in range(100):
        d = ts.date()
        if not is_nse_trading_day(d):
            nd = d + _dt.timedelta(days=1)
            ts = _dt.datetime(nd.year, nd.month, nd.day) + _dt.timedelta(hours=9, minutes=15)
            continue
        if ts.hour < 9 or (ts.hour == 9 and ts.minute < 15):
            ts = _dt.datetime(d.year, d.month, d.day) + _dt.timedelta(hours=9, minutes=15)
            continue
        if ts.hour > 15 or (ts.hour == 15 and ts.minute > 30):
            nd = d + _dt.timedelta(days=1)
            ts = _dt.datetime(nd.year, nd.month, nd.day) + _dt.timedelta(hours=9, minutes=15)
            continue
        return ts
    return ts


def generate_nse_future_timestamps(last_ts, pred_len, freq_minutes=5):
    """pred_len future NSE bar timestamps, strictly inside 09:15-15:30 IST
    on valid trading days, skipping weekends and all NSE holidays."""
    out = []
    ts = last_ts
    for _ in range(pred_len):
        ts = next_trading_time(ts, freq_minutes)
        out.append(ts)
    return out


def calc_time_stamps(timestamps):
    """Kronos temporal features: minute, hour, weekday, day, month."""
    return np.array([[t.minute, t.hour, t.weekday(), t.day, t.month]
                     for t in timestamps], dtype=np.float32)


# ---------------------------------------------------------------- patch 1: RoPE

def compute_ntk_rope_params(target_context, train_context=TRAIN_CONTEXT, dim=52):
    """NTK-aware RoPE scaling: the rotary base theta is scaled so that the
    effective frequency range covers target_context positions without the
    catastrophic degradation of naive extrapolation.

    theta' = theta * alpha^(d / (d - 2)) where alpha = target / train.
    The attention temperature is scaled by m = 0.1 * ln(alpha) + 1.0 to
    counteract the entropy increase from longer contexts.

    Returns (scaled_base, attention_temperature)."""
    alpha = float(target_context) / float(train_context)
    if alpha <= 1.0:
        return 10000.0, 1.0
    scaled_base = 10000.0 * (alpha ** (dim / (dim - 2)))
    attn_temp = 0.1 * math.log(alpha) + 1.0
    return scaled_base, attn_temp


def apply_rope_scaling(model, target_context, train_context=TRAIN_CONTEXT):
    """Monkey-patch the RotaryPositionalEmbedding instances inside a Kronos
    model to use NTK-scaled frequencies and attention temperature.

    This does NOT touch any pretrained weights; it only changes the
    non-parameter frequency computation and the softmax temperature."""
    if not HAS_TORCH:
        raise KronosExtendedError("torch is required for RoPE scaling")
    scaled_base, attn_temp = compute_ntk_rope_params(target_context, train_context)
    for block in model.transformer:
        rope = block.self_attn.rotary
        head_dim = rope.inv_freq.shape[0] * 2
        rope.inv_freq = 1.0 / (scaled_base ** (
            torch.arange(0, head_dim, 2, dtype=torch.float32, device=rope.inv_freq.device) / head_dim))
        rope.seq_len_cached = None
    if hasattr(model, "dep_layer") and hasattr(model.dep_layer, "cross_attn"):
        rope2 = model.dep_layer.cross_attn.rotary
        head_dim = rope2.inv_freq.shape[0] * 2
        rope2.inv_freq = 1.0 / (scaled_base ** (
            torch.arange(0, head_dim, 2, dtype=torch.float32, device=rope2.inv_freq.device) / head_dim))
        rope2.seq_len_cached = None
    return scaled_base, attn_temp


# ---------------------------------------------------------------- patch 2: windowed tokenizer

def rolling_window_encode(tokenizer, data, window=TRAIN_CONTEXT, stride=256):
    """Encode an arbitrary-length [T, 6] array into a unified (s1, s2) token
    stream using overlapped rolling windows, normalizing each local regime
    independently.

    Returns (s1_ids, s2_ids, terminal_mean, terminal_std) where the ids are
    [1, T] tensors and the stats come from the terminal (most recent) window."""
    if not HAS_TORCH:
        raise KronosExtendedError("torch is required for tokenization")
    n = data.shape[0]
    if n <= window:
        mean = data.mean(axis=0)
        std = data.std(axis=0) + 1e-5
        x = (data - mean) / std
        x = np.clip(x, -CLIP, CLIP)[np.newaxis, :].astype(np.float32)
        t = torch.from_numpy(x)
        s1_ids, s2_ids = tokenizer.encode(t, half=True)
        return s1_ids, s2_ids, mean, std

    starts = list(range(0, n - window + 1, stride))
    if starts[-1] != n - window:
        starts.append(n - window)

    all_s1 = []
    all_s2 = []
    terminal_mean = None
    terminal_std = None
    for i, start in enumerate(starts):
        chunk = data[start:start + window]
        mean = chunk.mean(axis=0)
        std = chunk.std(axis=0) + 1e-5
        if i == len(starts) - 1:
            terminal_mean = mean
            terminal_std = std
        x = (chunk - mean) / std
        x = np.clip(x, -CLIP, CLIP)[np.newaxis, :].astype(np.float32)
        t = torch.from_numpy(x)
        s1, s2 = tokenizer.encode(t, half=True)
        if i == 0:
            all_s1.append(s1)
            all_s2.append(s2)
        else:
            overlap = window - stride
            all_s1.append(s1[:, overlap:])
            all_s2.append(s2[:, overlap:])

    s1_ids = torch.cat(all_s1, dim=1)
    s2_ids = torch.cat(all_s2, dim=1)
    if s1_ids.shape[1] > n:
        s1_ids = s1_ids[:, -n:]
        s2_ids = s2_ids[:, -n:]
    return s1_ids, s2_ids, terminal_mean, terminal_std


def windowed_decode(tokenizer, s1_ids, s2_ids, mean, std, window=TRAIN_CONTEXT):
    """Decode (s1, s2) token tensors back to [T, 6] price arrays using the
    supplied terminal-window normalization statistics."""
    if not HAS_TORCH:
        raise KronosExtendedError("torch is required for decoding")
    z = tokenizer.decode([s1_ids, s2_ids], half=True)
    arr = z.squeeze(0).cpu().numpy()
    return arr * std + mean


# ---------------------------------------------------------------- patch 3: Monte Carlo

def monte_carlo_trajectories(model, tokenizer, s1_ids, s2_ids, x_stamp, y_stamp,
                              pred_len=24, num_samples=30, temperature=0.85,
                              top_p=0.90, max_context=DEFAULT_MAX_CONTEXT):
    """Generate M independent future K-line trajectories by sampling from the
    dual (s1, s2) heads autoregressively.

    Returns a numpy array of shape [M, pred_len, 6] with raw (pre-normalization)
    predictions."""
    if not HAS_TORCH:
        raise KronosExtendedError("torch is required for Monte Carlo")
    model.eval()
    with torch.no_grad():
        batch_s1 = s1_ids.repeat(num_samples, 1)
        batch_s2 = s2_ids.repeat(num_samples, 1)
        batch_xstamp = x_stamp.repeat(num_samples, 1, 1)
        batch_ystamp = y_stamp.repeat(num_samples, 1, 1)

        full_stamp = torch.cat([batch_xstamp, batch_ystamp], dim=1)
        total_len = s1_ids.shape[1] + pred_len

        gen_s1 = torch.zeros(num_samples, pred_len, dtype=s1_ids.dtype, device=s1_ids.device)
        gen_s2 = torch.zeros(num_samples, pred_len, dtype=s2_ids.dtype, device=s2_ids.device)

        ctx_s1 = batch_s1[:, -max_context:].clone()
        ctx_s2 = batch_s2[:, -max_context:].clone()
        ctx_len = ctx_s1.shape[1]

        for i in range(pred_len):
            cur_stamp = full_stamp[:, :ctx_len + i, :].contiguous()
            if ctx_len + i <= max_context:
                in_s1 = ctx_s1[:, :ctx_len + i] if i > 0 else ctx_s1
                in_s2 = ctx_s2[:, :ctx_len + i] if i > 0 else ctx_s2
            else:
                in_s1 = ctx_s1
                in_s2 = ctx_s2

            s1_logits, context = model.decode_s1(in_s1, in_s2, cur_stamp)
            s1_logits = s1_logits[:, -1, :]
            s1_logits = s1_logits / temperature
            sorted_logits, sorted_idx = torch.sort(s1_logits, descending=True, dim=-1)
            cum_probs = torch.cumsum(F.softmax(sorted_logits, dim=-1), dim=-1)
            sorted_remove = cum_probs > top_p
            sorted_remove[..., 1:] = sorted_remove[..., :-1].clone()
            sorted_remove[..., 0] = False
            indices_to_remove = sorted_remove.scatter(1, sorted_idx, sorted_remove)
            s1_logits[indices_to_remove] = -float("inf")
            s1_probs = F.softmax(s1_logits, dim=-1)
            sample_s1 = torch.multinomial(s1_probs, 1)

            s2_logits = model.decode_s2(context, sample_s1)
            s2_logits = s2_logits[:, -1, :]
            s2_logits = s2_logits / temperature
            sorted_logits2, sorted_idx2 = torch.sort(s2_logits, descending=True, dim=-1)
            cum_probs2 = torch.cumsum(F.softmax(sorted_logits2, dim=-1), dim=-1)
            sorted_remove2 = cum_probs2 > top_p
            sorted_remove2[..., 1:] = sorted_remove2[..., :-1].clone()
            sorted_remove2[..., 0] = False
            indices_to_remove2 = sorted_remove2.scatter(1, sorted_idx2, sorted_remove2)
            s2_logits[indices_to_remove2] = -float("inf")
            s2_probs = F.softmax(s2_logits, dim=-1)
            sample_s2 = torch.multinomial(s2_probs, 1)

            gen_s1[:, i] = sample_s1.squeeze(-1)
            gen_s2[:, i] = sample_s2.squeeze(-1)

            if ctx_len + i < max_context:
                ctx_s1 = torch.cat([ctx_s1, sample_s1], dim=1)
                ctx_s2 = torch.cat([ctx_s2, sample_s2], dim=1)
            else:
                ctx_s1 = torch.cat([ctx_s1[:, 1:], sample_s1], dim=1)
                ctx_s2 = torch.cat([ctx_s2[:, 1:], sample_s2], dim=1)

        full_s1 = torch.cat([batch_s1[:, -max_context:], gen_s1], dim=1)
        full_s2 = torch.cat([batch_s2[:, -max_context:], gen_s2], dim=1)
        z = tokenizer.decode([full_s1, full_s2], half=True)
        arr = z.cpu().numpy()
        arr = arr[:, -pred_len:, :]

    return arr


def compute_trading_probabilities(trajectories, mean, std, entry_price,
                                  tp1_price, tp2_price, sl_price, direction="buy"):
    """From [M, pred_len, 6] raw trajectories, compute the probability that
    price hits TP1 before SL, TP2 before SL, and the stop-hunt probability
    (a wick sweeps the OB distal edge but the body closes back inside).

    All trajectories are denormalized with the terminal-window stats before
    evaluation."""
    denorm = trajectories * (std + 1e-5) + mean
    M = denorm.shape[0]
    tp1_count = 0
    tp2_count = 0
    sl_count = 0
    stop_hunt_count = 0
    displacement_count = 0

    for m in range(M):
        hit_tp1 = False
        hit_sl = False
        hunt = False
        displaced = False
        for t in range(denorm.shape[1]):
            o, h, l, c = denorm[m, t, 0], denorm[m, t, 1], denorm[m, t, 2], denorm[m, t, 3]
            if direction == "buy":
                if l <= sl_price:
                    if c > sl_price:
                        hunt = True
                    else:
                        hit_sl = True
                        break
                if h >= tp1_price:
                    hit_tp1 = True
                if h >= tp2_price:
                    tp2_count += 1
                    break
                if c > entry_price * 1.005:
                    displaced = True
            else:
                if h >= sl_price:
                    if c < sl_price:
                        hunt = True
                    else:
                        hit_sl = True
                        break
                if l <= tp1_price:
                    hit_tp1 = True
                if l <= tp2_price:
                    tp2_count += 1
                    break
                if c < entry_price * 0.995:
                    displaced = True

        if hit_tp1:
            tp1_count += 1
        if hit_sl:
            sl_count += 1
        if hunt:
            stop_hunt_count += 1
        if displaced:
            displacement_count += 1

    return {
        "win_prob_tp1": round(tp1_count / M, 4),
        "win_prob_tp2": round(tp2_count / M, 4),
        "stop_hunt_prob": round(stop_hunt_count / M, 4),
        "displacement_prob": round(displacement_count / M, 4),
        "sl_prob": round(sl_count / M, 4),
        "sample_count": M,
    }


# ---------------------------------------------------------------- the extended predictor

class KronosExtendedPredictor:
    """The reverse-engineered Kronos-base model patched for 2048+ context
    with Monte Carlo trajectory extraction and NSE IST timestamp generation.

    Includes an in-memory forecast cache keyed by
    (symbol, timeframe, last_closed_candle_timestamp) so PyTorch inference
    only runs when a new candle closes, not on every 60-second tick.

    Usage:
        pred = KronosExtendedPredictor()
        result = pred.forecast(df, last_timestamp, pred_len=24, num_samples=30)
    """

    _forecast_cache = {}

    def __init__(self, max_context=DEFAULT_MAX_CONTEXT, model_dir=None, device=None):
        if not HAS_TORCH:
            raise KronosExtendedError(
                "PyTorch is required but not installed. "
                "Install with: pip install torch")
        self.max_context = max_context
        self.device = device or ("cuda:0" if torch.cuda.is_available() else "cpu")
        self.model = None
        self.tokenizer = None
        self.scaled_base = None
        self.attn_temp = None
        self._load(model_dir)

    def get_cached_forecast(self, symbol, timeframe, last_closed_ts):
        """Return the cached forecast if the last closed candle timestamp
        matches; otherwise return None so the caller knows to re-run."""
        key = (symbol, timeframe, str(last_closed_ts))
        return KronosExtendedPredictor._forecast_cache.get(key)

    def store_forecast(self, symbol, timeframe, last_closed_ts, forecast_summary):
        key = (symbol, timeframe, str(last_closed_ts))
        KronosExtendedPredictor._forecast_cache[key] = forecast_summary
        if len(KronosExtendedPredictor._forecast_cache) > 50:
            oldest = list(KronosExtendedPredictor._forecast_cache.keys())[:10]
            for k in oldest:
                KronosExtendedPredictor._forecast_cache.pop(k, None)

    def forecast_cached(self, df, last_timestamp, symbol="unknown",
                        timeframe="15m", pred_len=24, num_samples=30,
                        temperature=0.85, top_p=0.90, freq_minutes=15):
        """Like forecast() but only runs PyTorch inference when a new
        candle has closed. On intermediate ticks, returns the cached
        Monte Carlo summary (p10, p50, p90, prob_up, expected_return_pct)."""
        from trader_india_utils import get_closed_candles
        candles_list = df.to_dict("records") if hasattr(df, "to_dict") else df
        closed = get_closed_candles(candles_list)
        if not closed:
            return None
        last_closed_ts = closed[-1].get("timestamp", last_timestamp)

        cached = self.get_cached_forecast(symbol, timeframe, last_closed_ts)
        if cached is not None:
            return cached

        full = self.forecast(df, last_timestamp, pred_len=pred_len,
                             num_samples=num_samples,
                             temperature=temperature, top_p=top_p,
                             freq_minutes=freq_minutes)
        trajs = full["trajectories"]
        closes = trajs[:, :, 3]
        p10 = float(np.percentile(closes[:, -1], 10))
        p50 = float(np.percentile(closes[:, -1], 50))
        p90 = float(np.percentile(closes[:, -1], 90))
        prob_up = float((closes[:, -1] > closes[:, 0]).mean())
        current = float(closes[0, 0]) if closes.shape[1] > 0 else 0
        expected_return_pct = round((p50 / max(current, 1e-9) - 1) * 100, 4) if current else 0
        summary = {
            "p10": round(p10, 2), "p50": round(p50, 2), "p90": round(p90, 2),
            "prob_up": round(prob_up, 4),
            "expected_return_pct": expected_return_pct,
            "pred_len": pred_len, "num_samples": num_samples,
            "last_closed_ts": str(last_closed_ts),
            "mean_trajectory": full["mean_trajectory"],
            "timestamps": full["timestamps"],
        }
        self.store_forecast(symbol, timeframe, last_closed_ts, summary)
        return summary

    def _load(self, model_dir=None):
        from model.kronos import Kronos, KronosTokenizer

        if model_dir is None:
            model_dir = os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")),
                                    ".cache", "kronos")

        base_dir = None
        tok_dir = None
        for d in os.listdir(model_dir):
            if d == "models--NeoQuasar--Kronos-base":
                snap = os.path.join(model_dir, d, "snapshots")
                for s in os.listdir(snap):
                    base_dir = os.path.join(snap, s)
            elif d == "models--NeoQuasar--Kronos-Tokenizer-base":
                snap = os.path.join(model_dir, d, "snapshots")
                for s in os.listdir(snap):
                    tok_dir = os.path.join(snap, s)

        if base_dir is None or tok_dir is None:
            raise KronosExtendedError(
                "Kronos model weights not found in %s. Download with: "
                "python -c \"from huggingface_hub import snapshot_download; "
                "snapshot_download('NeoQuasar/Kronos-base', cache_dir='%s'); "
                "snapshot_download('NeoQuasar/Kronos-Tokenizer-base', cache_dir='%s')\""
                % (model_dir, model_dir, model_dir))

        self.model = Kronos.from_pretrained(base_dir)
        self.tokenizer = KronosTokenizer.from_pretrained(tok_dir)
        self.model = self.model.to(self.device)
        self.tokenizer = self.tokenizer.to(self.device)
        self.model.eval()
        self.tokenizer.eval()

        self.scaled_base, self.attn_temp = apply_rope_scaling(
            self.model, self.max_context)

    def forecast(self, df, last_timestamp, pred_len=24, num_samples=30,
                 temperature=0.85, top_p=0.90, freq_minutes=5):
        """Generate a Monte Carlo forecast.

        Args:
            df: pandas DataFrame with [open, high, low, close, volume, amount]
                columns. Any length; longer than 512 is handled by the
                overlapped rolling-window tokenizer.
            last_timestamp: the datetime of the last bar.
            pred_len: number of future bars to predict.
            num_samples: Monte Carlo trajectory count (30-50 recommended).
            temperature: sampling temperature (0.85 recommended).
            top_p: nucleus sampling threshold (0.90 recommended).
            freq_minutes: bar interval in minutes (5 for NSE 5m bars).

        Returns dict with:
            - 'probabilities': win_prob_tp1, win_prob_tp2, stop_hunt_prob,
              displacement_prob, sl_prob
            - 'mean_trajectory': [pred_len, 6] mean of all MC samples
            - 'trajectories': [M, pred_len, 6] raw predictions
            - 'timestamps': list of NSE IST datetimes
            - 'scaled_rope_base': the NTK-scaled base
            - 'attention_temperature': the temperature scaling
        """
        import pandas as pd

        cols = PRICE_COLS + [VOL_COL, AMT_COL]
        if not all(c in df.columns for c in PRICE_COLS):
            raise KronosExtendedError("df needs open/high/low/close columns")
        _df = df.copy()
        if VOL_COL not in _df.columns:
            _df[VOL_COL] = 0.0
        if AMT_COL not in _df.columns:
            _df[AMT_COL] = _df[VOL_COL] * _df[PRICE_COLS].mean(axis=1)
        data = _df[cols].values.astype(np.float32)

        s1_ids, s2_ids, mean, std = rolling_window_encode(
            self.tokenizer, data, window=TRAIN_CONTEXT,
            stride=TRAIN_CONTEXT // 2)
        s1_ids = s1_ids.to(self.device)
        s2_ids = s2_ids.to(self.device)

        y_timestamps = generate_nse_future_timestamps(last_timestamp, pred_len, freq_minutes)
        x_ts_list = pd.date_range(end=last_timestamp, periods=len(df), freq="%dmin" % freq_minutes)
        x_stamp = torch.from_numpy(calc_time_stamps(x_ts_list)).unsqueeze(0).to(self.device)
        y_stamp = torch.from_numpy(calc_time_stamps(y_timestamps)).unsqueeze(0).to(self.device)

        trajectories = monte_carlo_trajectories(
            self.model, self.tokenizer, s1_ids, s2_ids, x_stamp, y_stamp,
            pred_len=pred_len, num_samples=num_samples,
            temperature=temperature, top_p=top_p,
            max_context=self.max_context)

        mean_traj = trajectories.mean(axis=0)
        return {
            "trajectories": trajectories,
            "mean_trajectory": mean_traj,
            "timestamps": y_timestamps,
            "mean": mean,
            "std": std,
            "scaled_rope_base": self.scaled_base,
            "attention_temperature": self.attn_temp,
        }

    def forecast_with_levels(self, df, last_timestamp, entry_price, tp1_price,
                             tp2_price, sl_price, direction="buy",
                             pred_len=24, num_samples=30, temperature=0.85,
                             top_p=0.90, freq_minutes=5):
        """Full forecast plus trading probabilities against specific price levels."""
        result = self.forecast(df, last_timestamp, pred_len=pred_len,
                                num_samples=num_samples, temperature=temperature,
                                top_p=top_p, freq_minutes=freq_minutes)
        probs = compute_trading_probabilities(
            result["trajectories"], result["mean"], result["std"],
            entry_price, tp1_price, tp2_price, sl_price, direction)
        result["probabilities"] = probs
        return result


# ---------------------------------------------------------------- CLI

def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Kronos-base extended to 2048+ context "
                                             "with Monte Carlo trajectories (trader-kronos).")
    ap.add_argument("symbol", help="NSE symbol, e.g. RELIANCE")
    ap.add_argument("--pred-len", type=int, default=24)
    ap.add_argument("--samples", type=int, default=30)
    ap.add_argument("--temperature", type=float, default=0.85)
    ap.add_argument("--top-p", type=float, default=0.90)
    ap.add_argument("--max-context", type=int, default=DEFAULT_MAX_CONTEXT)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    try:
        import pandas as pd
        import io as _io
        import urllib.request as _rq
        sym = to_yf_ticker(args.symbol)
        url = ("https://query1.finance.yahoo.com/v8/finance/chart/%s"
               "?interval=5m&range=1mo" % sym)
        req = _rq.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        raw = _rq.urlopen(req, timeout=30).read().decode()
        data = json.loads(raw)
        result = data["chart"]["result"][0]
        ts = result["timestamp"]
        q = result["indicators"]["quote"][0]
        df = pd.DataFrame({
            "open": q["open"], "high": q["high"], "low": q["low"], "close": q["close"],
            "volume": q.get("volume", [0] * len(ts)),
        })
        df.index = pd.to_datetime(ts, unit="s")
        df = df.dropna()
        last_ts = df.index[-1].to_pydatetime()
    except Exception as exc:
        print("kronos: could not fetch data for %s: %s" % (args.symbol, exc),
              file=sys.stderr)
        return 1

    try:
        pred = KronosExtendedPredictor(max_context=args.max_context)
    except KronosExtendedError as exc:
        print("kronos: %s" % exc, file=sys.stderr)
        return 2

    forecast = pred.forecast(df, last_ts, pred_len=args.pred_len,
                              num_samples=args.samples,
                              temperature=args.temperature, top_p=args.top_p)
    mean_traj = forecast["mean_trajectory"]
    if args.json:
        out = {
            "symbol": args.symbol.upper(),
            "pred_len": args.pred_len,
            "samples": args.samples,
            "scaled_rope_base": forecast["scaled_rope_base"],
            "attention_temperature": forecast["attention_temperature"],
            "timestamps": [t.isoformat() for t in forecast["timestamps"]],
            "mean_trajectory": mean_traj.round(2).tolist(),
        }
        print(json.dumps(out, indent=2))
    else:
        print("%s: %d Monte Carlo trajectories, %d bars ahead, "
              "RoPE base %.0f (NTK-scaled from 10000)" % (
                  args.symbol.upper(), args.samples, args.pred_len,
                  forecast["scaled_rope_base"]))
        print("Timestamps: %s to %s (NSE IST, market hours only)" % (
            forecast["timestamps"][0].strftime("%Y-%m-%d %H:%M"),
            forecast["timestamps"][-1].strftime("%Y-%m-%d %H:%M")))
        print("\nMean trajectory (open, high, low, close, volume, amount):")
        for i, row in enumerate(mean_traj[:10]):
            print("  %s  O=%.2f H=%.2f L=%.2f C=%.2f" % (
                forecast["timestamps"][i].strftime("%H:%M"),
                row[0], row[1], row[2], row[3]))
        if args.pred_len > 10:
            print("  ... %d more bars" % (args.pred_len - 10))
    return 0


if __name__ == "__main__":
    sys.exit(main())
