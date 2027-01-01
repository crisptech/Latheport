"""Dynamics for the sound editor's effects rack: compressor, limiter, noise gate. numpy only.

    gain_computer(x_db, threshold, ratio, knee) -> y_db       the static curve of the paper, vectorised
    Compressor(rate, ...)   feed-forward, soft knee, log domain smoothing, stereo link; process(x)
    Limiter(rate, ...)      infinite ratio with look-ahead; process(x) is delayed by .latency frames, flush() the tail
    Gate(rate, ...)         threshold, hysteresis, attack, hold, release; process(x, return_mask=False)

x is shaped (frames, channels), float32 or float64. Every processor keeps its state, so blocks of any sizes give the
same samples as one call.

Where each number comes from:
  * Compressor: D. Giannoulis, M. Massberg, J. D. Reiss, "Digital Dynamic Range Compressor Design: A Tutorial and
    Analysis", JAES 60(6), 2012. Equations as the paper gives them (typed from the paper, which is not freely
    reachable here; the equations are the standard published ones):
      static curve, threshold T, ratio R, knee width W, input level x_G in dB
        y_G = x_G                                           2 (x_G - T) < -W
        y_G = x_G + (1/R - 1) (x_G - T + W/2)^2 / (2 W)     2 |x_G - T| <= W
        y_G = T + (x_G - T) / R                             2 (x_G - T) > W
      gain reduction x_L = x_G - y_G (dB, >= 0), smoothed in the log domain with a_A = exp(-1/(tau_A fs)),
      a_R = exp(-1/(tau_R fs)):
        decoupled ("smooth, decoupled peak detector"):
          y1[n] = max(x_L[n], a_R y1[n-1] + (1 - a_R) x_L[n]);  y_L[n] = a_A y_L[n-1] + (1 - a_A) y1[n]
        branching ("smooth, branching peak detector"):
          y_L[n] = a_A y_L[n-1] + (1 - a_A) x_L[n]  if x_L[n] > y_L[n-1]  else  a_R y_L[n-1] + (1 - a_R) x_L[n]
      gain = 10^((M - y_L) / 20) with make-up gain M in dB.
    The level detector is the absolute sample value in dB (floor -160 dB). Stereo link blends each channel's level with
    the loudest channel's: level_c = link * max_c' + (1 - link) * own_c.
    With the decoupled detector the attack is exactly the attack time constant; the release is the release time
    constant stretched a little by the attack stage that follows it (as the paper describes). The branching detector
    has both exactly as set.
  * Limiter: the same curve with R = infinity and no knee, but the one pole attack is replaced by a look-ahead of N
    frames: the gain reduction is held at its maximum over the last N + 1 frames, then averaged over N + 1 frames (a
    linear ramp in dB), then released with the decoupled release stage above. The audio is delayed N frames, and
    every averaged value is at least the reduction the delayed sample needs, so a sample never exceeds the ceiling
    (sample peak, not true peak).
  * Gate: peak follower (fast attack, decay time constant detector_ms), opens when it passes the threshold, closes
    when it has stayed under (threshold - hysteresis) for hold_ms, one pole gain smoothing between 0 dB and the
    range (attack when opening, release when closing).
"""
import numpy as np

FLOOR_DB = -160.0


def _db(x):
    return 20.0 * np.log10(np.maximum(np.abs(x), 1e-8))


def _coef(ms, rate):
    return 0.0 if ms <= 0 else float(np.exp(-1.0 / (ms / 1000.0 * rate)))


def gain_computer(x_db, threshold, ratio, knee):
    """The paper's static curve: output level in dB for input level in dB (soft knee of width `knee` dB)."""
    x = np.asarray(x_db, dtype=np.float64)
    slope = 0.0 if np.isinf(ratio) else 1.0 / ratio
    d = x - threshold
    if knee > 0:
        soft = x + (slope - 1.0) * (d + knee / 2.0) ** 2 / (2.0 * knee)
    else:
        soft = x
    above = threshold + d * slope
    return np.where(2.0 * d < -knee, x, np.where(2.0 * np.abs(d) <= knee, soft, above))


def _check(x):
    x = np.asarray(x)
    if x.ndim != 2:
        raise ValueError("samples must be shaped (frames, channels)")
    return x


def _back(y, x):
    return y.astype(x.dtype) if x.dtype in (np.float32, np.float64) else y


def _decoupled(xl, state, a_a, a_r):
    """y1 = max(x, a_r y1 + (1 - a_r) x); y = a_a y + (1 - a_a) y1. state = [y1, y]."""
    y1, y = state
    out = [0.0] * len(xl)
    ra = 1.0 - a_a
    rr = 1.0 - a_r
    for i, v in enumerate(xl):
        r = a_r * y1 + rr * v
        y1 = max(r, v)
        y = a_a * y + ra * y1
        out[i] = y
    state[0], state[1] = y1, y
    return out


def _branching(xl, state, a_a, a_r):
    y = state[1]
    out = [0.0] * len(xl)
    ra = 1.0 - a_a
    rr = 1.0 - a_r
    for i, v in enumerate(xl):
        y = a_a * y + ra * v if v > y else a_r * y + rr * v
        out[i] = y
    state[1] = y
    return out


class Compressor:
    def __init__(self, rate, threshold_db=-18.0, ratio=4.0, knee_db=6.0, attack_ms=10.0, release_ms=100.0,
                 makeup_db=0.0, link=1.0, mode="decoupled"):
        if mode not in ("decoupled", "branching"):
            raise ValueError("mode is 'decoupled' or 'branching'")
        if ratio < 1.0 or knee_db < 0 or not 0.0 <= link <= 1.0:
            raise ValueError("ratio >= 1, knee >= 0, 0 <= link <= 1")
        self.rate, self.threshold_db, self.ratio, self.knee_db = rate, threshold_db, ratio, knee_db
        self.attack_ms, self.release_ms, self.makeup_db, self.link, self.mode = (attack_ms, release_ms, makeup_db,
                                                                                  link, mode)
        self._state = None

    def reset(self):
        self._state = None

    def gain_reduction(self, x):
        """Smoothed gain reduction in dB (>= 0), shaped (frames, streams): 1 stream when link is 1, else one per
        channel. Advances the state like process()."""
        x = _check(x)
        n = x.shape[0]
        lv = _db(x.astype(np.float64, copy=False))
        if self.link >= 1.0:
            lv = lv.max(axis=1, keepdims=True)
        elif self.link > 0.0:
            lv = self.link * lv.max(axis=1, keepdims=True) + (1.0 - self.link) * lv
        streams = lv.shape[1]
        if self._state is None or len(self._state) != streams:
            self._state = [[0.0, 0.0] for _ in range(streams)]
        xl = lv - gain_computer(lv, self.threshold_db, self.ratio, self.knee_db)
        a_a, a_r = _coef(self.attack_ms, self.rate), _coef(self.release_ms, self.rate)
        run = _decoupled if self.mode == "decoupled" else _branching
        cols = [run(xl[:, s].tolist(), self._state[s], a_a, a_r) for s in range(streams)]
        return np.array(cols, dtype=np.float64).T.reshape(n, streams)

    def process(self, x):
        x = _check(x)
        yl = self.gain_reduction(x)
        gain = 10.0 ** ((self.makeup_db - yl) / 20.0)
        return _back(x * gain, x)


def _sliding_max(a, w):
    """out[j] = max(a[j : j + w]), length len(a) - w + 1."""
    m, cur = a, 1
    while cur * 2 <= w:
        m = np.maximum(m[:-cur], m[cur:])
        cur *= 2
    if cur == w:
        return m
    k = len(a) - w + 1
    return np.maximum(m[:k], m[w - cur:w - cur + k])


class Limiter:
    def __init__(self, rate, ceiling_db=-1.0, lookahead_ms=2.0, release_ms=50.0):
        self.rate, self.ceiling_db, self.release_ms = rate, ceiling_db, release_ms
        self.latency = max(0, round(lookahead_ms / 1000.0 * rate))
        self._channels = None
        self.reset()

    def reset(self):
        n = self.latency
        self._hist = np.zeros(2 * n)
        self._delay = None
        self._r = 0.0

    def process(self, x):
        x = _check(x)
        n, ch = x.shape
        if n == 0:
            return x.copy()
        big = self.latency
        x64 = x.astype(np.float64, copy=False)
        if self._delay is None or self._delay.shape[1] != ch:
            self._delay = np.zeros((big, ch))
        # a margin of a millionth of a dB keeps rounding in the averaging from ever touching the ceiling
        xl = np.maximum(0.0, _db(np.abs(x64).max(axis=1)) - (self.ceiling_db - 1e-6))
        ext = np.concatenate([self._hist, xl])
        self._hist = ext[len(ext) - 2 * big:]
        hold = _sliding_max(ext, big + 1)
        g = np.convolve(hold, np.full(big + 1, 1.0 / (big + 1)), mode="valid")
        a_r = _coef(self.release_ms, self.rate)
        rr = 1.0 - a_r
        r = self._r
        out = [0.0] * n
        for i, v in enumerate(g.tolist()):
            s = a_r * r + rr * v
            r = max(s, v)
            out[i] = r
        self._r = r
        gain = 10.0 ** (-np.array(out) / 20.0)
        joined = np.concatenate([self._delay, x64])
        self._delay = joined[len(joined) - big:]
        return _back(joined[:n] * gain[:, None], x)

    def flush(self, channels=None):
        """The last `latency` frames still inside the delay."""
        ch = channels or (self._delay.shape[1] if self._delay is not None else 1)
        return self.process(np.zeros((self.latency, ch)))


class Gate:
    def __init__(self, rate, threshold_db=-50.0, hysteresis_db=6.0, attack_ms=1.0, hold_ms=50.0, release_ms=100.0,
                 range_db=-80.0, detector_ms=10.0):
        if hysteresis_db < 0:
            raise ValueError("hysteresis must be >= 0")
        self.rate, self.threshold_db, self.hysteresis_db = rate, threshold_db, hysteresis_db
        self.attack_ms, self.hold_ms, self.release_ms = attack_ms, hold_ms, release_ms
        self.range_db, self.detector_ms = range_db, detector_ms
        self.reset()

    def reset(self):
        self._env, self._open, self._below = 0.0, False, 0
        self._g = 10.0 ** (self.range_db / 20.0)

    def numbers(self):
        """What the loop runs on, from the settings now: open and close levels (linear), hold (frames), the follower's
        decay, the gain's attack and release factors, the closed gain (linear). fast.Gate runs the same loop."""
        return (10.0 ** (self.threshold_db / 20.0), 10.0 ** ((self.threshold_db - self.hysteresis_db) / 20.0),
                round(self.hold_ms / 1000.0 * self.rate), _coef(self.detector_ms, self.rate),
                _coef(self.attack_ms, self.rate), _coef(self.release_ms, self.rate), 10.0 ** (self.range_db / 20.0))

    def process(self, x, return_mask=False):
        x = _check(x)
        n = x.shape[0]
        peak = np.abs(x.astype(np.float64, copy=False)).max(axis=1).tolist() if n else []
        open_thr, close_thr, hold_n, decay, c_att, c_rel, floor = self.numbers()
        env, is_open, below, g = self._env, self._open, self._below, self._g
        gains = [0.0] * n
        mask = [False] * n
        for i, p in enumerate(peak):
            d = env * decay
            env = max(d, p)
            if is_open:
                if env < close_thr:
                    below += 1
                    if below > hold_n:
                        is_open = False
                else:
                    below = 0
            elif env > open_thr:
                is_open, below = True, 0
            if is_open:
                g = 1.0 + (g - 1.0) * c_att
            else:
                g = floor + (g - floor) * c_rel
            gains[i] = g
            mask[i] = is_open
        self._env, self._open, self._below, self._g = env, is_open, below, g
        y = _back(x * np.array(gains)[:, None], x)
        return (y, np.array(mask, dtype=bool)) if return_mask else y
