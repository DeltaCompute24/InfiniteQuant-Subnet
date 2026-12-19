"""SN89 Agent competition v2: agent BOOKS scored as weekly high-water-mark payouts.

STAGED, NOT LIVE. Nothing in the validator, the miner, the multiplexer or competitions.py
imports this module. It is a pure replay:

    (target receipts, ticks, rules_as_of) -> per-book equity series -> weekly payouts

Deterministic: no network, no wall clock, no globals mutated, stdlib only. Every input is
an argument, so two validators fed the same receipts and the same anchored ticks compute
the same numbers.

THE BOOK
--------
A hosted algo emits a receipt `{account, seq, t_recv_ms, targets: {PAIR: signed_lev}}`.
A pair omitted from `targets` HOLDS (its quantity is untouched, so its leverage drifts with
price, as a venue position would). A target of 0 closes the pair. The book starts at equity
1.0 and every money figure below is in units of that starting equity.

ACCEPTANCE (at t_recv_ms, before any price is known)
  * every pair must be in the caller-supplied universe and not in an excluded class (FX),
    except that from FOREX_BOOKS_FROM_S (2026-11-30 00:00 UTC, keyed on the receipt's own
    t_recv_ms) the five FOREX_BOOK_PAIRS are allowed; see class_allowed();
  * every |target| <= per_pair_max_lev (0.25), else the WHOLE receipt is refused; a
    FOREX_BOOK_PAIRS pair on a receipt at or after FOREX_BOOKS_FROM_S is capped at
    FOREX_BOOK_MAX_LEV (1.0) instead; see pair_cap_at();
  * gross Σ|declared target| after merging the receipt into the book's declared targets
    <= gross_max_lev (1.0), else the WHOLE receipt is refused;
  * at most max_changes_per_day (48) accepted receipts that change at least one declared
    target per UTC day; a receipt over the cap is refused whole. A receipt that changes
    nothing is a no-op: neither refused nor counted.
  * from EXIT_RESERVE_FROM_S, a receipt that only moves pairs toward zero (every changed
    pair ends smaller and on the same side, or closed) may also use EXIT_RESERVE_PER_DAY
    further slots that day, so a book at the cap can still get out. See change_allowed().
  Refusing is chosen over clamping or scaling. A scaled vector is a position the algo
  never asked for, and its author cannot tell from its own fills that it was resized; a
  refusal is loud, leaves the previous book intact, and is the same rule a venue applies
  (PTN refuses an order over its leverage cap, it does not trim it).

  Gross is measured on DECLARED targets (the last accepted target per pair), not on the
  drifted mark-to-market leverage. That makes acceptance a function of the receipt stream
  alone, so it can be decided at ingest before any tick exists. Drift can take realised
  gross slightly above the cap between rebalances; the cap is on what the algo asks for.

FILL
  A pair's pending target fills at the FIRST tick of that pair with t >= t_recv_ms + 3000.
  The book is resized to `target × equity / mid` (equity marked at the latest mids of every
  pair at that tick), buying at the ask (`k`) and selling at the bid (`b`). Published SN89
  tick shards carry `b`, `k` and `p` on every row (Hyperliquid for crypto/metals/equities,
  Polygon quotes for FX), so the bid/ask path is the normal one. A tick without a usable
  quote (missing, non-positive, or crossed) falls back to `p ± half_spread_bps[pair]`.
  From QUOTE_SANITY_FROM_MS a quote whose bid or ask is more than QUOTE_MAX_DEV from `p` is
  also unusable. A stock split in SPLITS rescales a held position at its effective instant.
  If two accepted receipts for one pair are both eligible at the same tick, the later one
  wins and the pair fills once.

FEES AND CARRY
  fee = fee_bps[class] / 1e4 × |Δqty| × fill_price, charged at the fill (= |Δlev| × equity).
  Crypto is 2.9 bps per leg (PTN). Forex is 0 (Vanta charges no fee on forex). Other
  classes default to the crypto rate until pinned from PTN source (FEE_TODO). Carry is not modelled in v1; `carry_fn` is the hook.

EQUITY
  balance = 1 + realised P&L − fees − carry; unrealised = Σ qty × (mid − avg_entry);
  equity = balance + unrealised. Spread is paid through the fill price, so it lands in
  realised P&L on exit and in unrealised (marked at mid) while open.

ELIMINATION
  At every UTC day end, if EOD equity < (1 − 0.08) × max(1.0, all prior EOD equities) the
  book is eliminated at that instant: everything closes at the day-end mid (fee charged),
  no further fills, and no payout for the week in which it happened or any later week.
  Exactly an 8% drawdown survives (the rule is strict `<`).
  From ELIM_DD_V2_FROM_S (2026-11-16 00:00 UTC, Whit 2026-11-10) the wall is 3%: a day end
  at or after that instant eliminates when EOD equity < 0.97 × the same all-time EOD high
  (the high is NOT reset at the cutover). Keyed on each day end's own time, so a replay that
  starts before the date applies it from the date on. elim_dd_at() is the one statement.
  From ELIM_DD_V3_FROM_S (2026-12-07 00:00 UTC, Whit 2026-11-29) the wall is 4%: a day end
  at or after that instant eliminates when EOD equity < 0.96 × the same all-time EOD high
  (the high is NOT reset at this cutover either). Day ends before it keep 3%.

ACTIVITY
  A week (Monday 00:00 UTC to the next Monday) is ACTIVE when the book had at least one
  FILL in >= 4 distinct 12-hour buckets (00:00–12:00, 12:00–24:00 UTC; 14 per week). A
  refused or no-op receipt is not a fill. A tick at exactly 12:00:00.000 is in the second
  bucket.

WEEKLY PAYOUT (SN8 weekly-HWM)
  week_gain = max(0, eow_X − prev_hwm + min(0, eow_unrealised)),  hwm = max(prev_hwm, eow_X)
  paid = week_gain if active else 0. HWM starts at 1.0 and updates on EVERY week, active or
  not, so sitting out a losing week cannot preserve an old high.
  X is `hwm_basis`: "balance" (default) or "equity". SN8 runs this formula on the BALANCE
  (realised) — see ~/IQ/SN8-WEEKLY-HWM-PAYOUT.md — which is why the min(0, unrealised) term
  exists: it charges open losses against realised gains. On EQUITY the open loss would be
  counted twice (it is already inside equity) and an open gain would be paid and lift the
  HWM before it is ever realised.

POOL
  weekly_weights() pays each ACCOUNT its paid gain / Σ paid over every account of every
  eligible entity. An entity's weight is the sum of its accounts' shares; one account's
  loss never nets against another's gain (the gain floor is per account, like SN8 entity
  subaccounts). Σ paid == 0 -> {} and the share burns. An entity whose bond is below
  ENTITY_MIN_ALPHA at the weekly snapshot is paid nothing that week.
  From RULES_V2 (weeks starting 2026-11-23) that is the SHORT-TERM half only: half the pool
  pays 90-day performance weighted by track length, see RULES_V2 and blended_weights().
"""
from __future__ import annotations

import hashlib
import math
from types import MappingProxyType

from . import hf

# ── rules (CONSENSUS) ────────────────────────────────────────────────────────
DAY_MS = 86_400_000
WEEK_MS = 7 * DAY_MS
BUCKET_MS = 12 * 3_600_000
# 1970-01-01 was a Thursday; the first Monday 00:00 UTC is 4 days later.
_MONDAY_OFFSET_MS = 4 * DAY_MS

CRYPTO_FEE_BPS = 2.9
# TODO pin from PTN source: per-class fee for equities / indices / commodities / metals.
FEE_TODO = CRYPTO_FEE_BPS
FOREX_FEE_BPS = 0.0           # Vanta charges no fee on forex (Whit 2026-11-29)

ENTITY_MIN_ALPHA = 40_000.0   # Whit 2026-11-03: raised from 10,000
ENTITY_COMMIT_PREFIX = "sn89entity:"

RULES_V1 = MappingProxyType({
    "v": 1,
    "fill_delay_ms": 3000,
    "per_pair_max_lev": 0.25,
    "gross_max_lev": 1.0,
    "max_changes_per_day": 48,
    "excluded_classes": frozenset({"forex"}),
    # forex 0.0 (2026-11-29): no forex fill existed before FOREX_BOOKS_FROM_S, so adding the
    # key changes no earlier result.
    "fee_bps": MappingProxyType({"crypto": CRYPTO_FEE_BPS, "forex": FOREX_FEE_BPS}),
    "fee_bps_default": FEE_TODO,
    "half_spread_bps_default": 0.0,
    "elim_dd": 0.08,
    "elim_eps": 1e-12,          # float guard so an exact 8.00% lands on the survive side
    "active_min_buckets": 4,
    "hwm_basis": "balance",
    "entity_min_alpha": ENTITY_MIN_ALPHA,
})

BOOK_RULES_HISTORY: tuple = ((0, RULES_V1),)

# ── RULES_V2: short-term + long-term pool (Whit 2026-11-20) ──────────────────
# Half the pool pays last week's HWM gain exactly as V1. The other half pays 90-day
# performance, scaled by how long the account has traded, so one lucky week no longer
# earns what three steady months earn and a new account cannot take the long-term half.
#   R      = EOD equity at week end / EOD equity at the window start - 1
#            (window = the LT_WINDOW_DAYS before week end, or from the first fill if later)
#   DD     = max peak-to-trough drop of daily EOD equity over the same window
#   score  = max(0, R) x min(R / max(DD, LT_DD_FLOOR), LT_CALMAR_CAP)
#   w      = clamp((days since first fill - LT_RAMP_FREE_DAYS) /
#                  (LT_RAMP_FULL_DAYS - LT_RAMP_FREE_DAYS), 0, 1)
# An account must also have been ACTIVE in at least LT_MIN_ACTIVE_FRAC of its weeks in the
# window, and not be eliminated. Long-term slice of account i = LT_SHARE x w_i x score_i /
# sum(score). The unearned rest, LT_SHARE x sum((1 - w) x score) / sum(score), is added to the
# short-term pool (never burned). See blended_weights().
# In force for every week that starts at or after V2_FROM_S (Monday 2026-11-23 00:00 UTC). The
# first V2 week is frozen and paid from Monday 2026-11-30.
RULES_V2 = MappingProxyType({**RULES_V1, "v": 2,
    "lt_share": 0.5,
    "lt_window_days": 90,
    "lt_dd_floor": 0.01,
    "lt_calmar_cap": 10.0,
    "lt_ramp_free_days": 7,
    "lt_ramp_full_days": 90,
    "lt_min_active_frac": 0.5,
})
V2_FROM_S = 1795392000              # 2026-11-23 00:00 UTC (Whit 2026-11-20)
if V2_FROM_S is not None:
    BOOK_RULES_HISTORY = BOOK_RULES_HISTORY + ((V2_FROM_S, RULES_V2),)


# 3% drawdown wall (Whit 2026-11-10): what an algo has to hold to on an IQ account it is
# copied onto at full size. Keyed on the day end's own time (same reason as the exit reserve
# below), measured from the unchanged all-time EOD high.
ELIM_DD_V2 = 0.03
ELIM_DD_V2_FROM_S = 1794787200        # 2026-11-16 00:00 UTC
# 4% wall (Whit 2026-11-29), same keying and same unchanged all-time EOD high. Books are copied
# onto Instant Funded accounts (3% limit) at 0.75 size from the same instant, so a 4% book
# drawdown is 3% on the copy. Never edit V2: day ends before V3 keep 3%.
ELIM_DD_V3 = 0.04
ELIM_DD_V3_FROM_S = 1796601600        # 2026-12-07 00:00 UTC


def elim_dd_at(t_ms: int, rules) -> float:
    """The elimination drawdown in force at the day end t_ms."""
    if int(t_ms) >= ELIM_DD_V3_FROM_S * 1000:
        return ELIM_DD_V3
    if int(t_ms) >= ELIM_DD_V2_FROM_S * 1000:
        return ELIM_DD_V2
    return float(rules["elim_dd"])


# Corporate actions (Whit 2026-11-20). Sandisk split 8-for-1; Hyperliquid repriced SNDK from
# ~753 to ~92 between its last pre-split tick (2026-11-19 21:02:55 UTC) and its first
# split-adjusted tick (2026-11-20 01:07:25 UTC), and the replay read that as an 88% move.
# At the effective instant a held position's quantity is multiplied by the ratio and its entry
# and mark divided by it, so its value is unchanged. The instant must sit where the pair has
# no ticks. {pair: ((effective_ms, ratio), ...)} in time order.
SPLITS = {
    "SNDKUSD": ((1795132800000, 8.0),),         # 2026-11-20 00:00 UTC, 8-for-1
}

# Quote sanity (Whit 2026-11-20): a tick's bid/ask is used only when both sit within
# QUOTE_MAX_DEV of its `p`; otherwise the fill falls back to p +/- half-spread. The first
# split-adjusted SNDK tick carried the pre-split book (753.23/753.25) beside p 92.58.
# Keyed on the tick's own time.
QUOTE_SANITY_FROM_MS = 1794787200000          # 2026-11-16 00:00 UTC
QUOTE_MAX_DEV = 0.02


# Exit reserve (Whit 2026-11-06, Mahmoud's feedback): a book at the daily cap could not close a
# position until 00:00 UTC. Keyed on the receipt's own time, not the replay's start, so a replay
# that starts before the date still applies it from the date on. Reductions are bounded by the
# entries that made them possible, and the reserve bounds them again per day.
EXIT_RESERVE_FROM_S = 1794009600      # 2026-11-07 00:00 UTC
EXIT_RESERVE_PER_DAY = 16


def reduces_only(changed: dict, declared: dict) -> bool:
    """True when every changed pair moves toward zero without crossing it. `changed` is
    {pair: new target}; `declared` holds the targets before this receipt."""
    if not changed:
        return False
    for pair, new in changed.items():
        old = float(declared.get(pair, 0.0))
        new = float(new)
        if old == 0.0 or new * old < 0.0 or abs(new) >= abs(old):
            return False
    return True


def change_allowed(used: int, changed: dict, declared: dict, t_recv_ms: int, rules) -> bool:
    """Whether a target-changing receipt fits the day, `used` receipts already accepted. The one
    statement of the rule: the replay, the intake and the backtest all call this."""
    cap = int(rules["max_changes_per_day"])
    if used < cap:
        return True
    if int(t_recv_ms) < EXIT_RESERVE_FROM_S * 1000:
        return False
    return used < cap + EXIT_RESERVE_PER_DAY and reduces_only(changed, declared)


# Forex books (Whit 2026-11-29): five majors open to books from FOREX_BOOKS_FROM_S, at up to
# FOREX_BOOK_MAX_LEV per pair (the gross cap is unchanged), fee FOREX_FEE_BPS. Keyed on each
# receipt's own t_recv_ms (same reason as the exit reserve): a weekly replay picks its rule set
# once, at its start, so a new rule set would not reach a week already under way. The pairs
# tick continuously as Polygon quotes (b/k) in the anchored HF shards, so they fill at b/k.
# Never delete this once forex receipts exist; to close forex again add FOREX_BOOKS_UNTIL_S,
# also keyed on t_recv_ms.
FOREX_BOOKS_FROM_S = 1795996800       # 2026-11-30 00:00 UTC
FOREX_BOOK_PAIRS = frozenset({"EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD"})
FOREX_BOOK_MAX_LEV = 1.0


def forex_book_pair(pair: str, cls, t_recv_ms: int) -> bool:
    """True when `pair` is a forex book pair and the receipt is at or after the arm time."""
    return (cls == "forex" and pair in FOREX_BOOK_PAIRS
            and int(t_recv_ms) >= FOREX_BOOKS_FROM_S * 1000)


def class_allowed(pair: str, cls, t_recv_ms: int, rules) -> bool:
    """Whether a receipt at t_recv_ms may target `pair` of class `cls`. The one statement of the
    class rule: the replay, the intake and the backtest all call this."""
    if cls not in rules["excluded_classes"]:
        return True
    return forex_book_pair(pair, cls, t_recv_ms)


def pair_cap_at(pair: str, cls, t_recv_ms: int, rules) -> float:
    """The per-pair |target| cap for `pair` on a receipt at t_recv_ms."""
    if forex_book_pair(pair, cls, t_recv_ms):
        return FOREX_BOOK_MAX_LEV
    return float(rules["per_pair_max_lev"])


def book_rules_as_of(t_unix: float):
    """The rule set in force at t (same as-of shape as the band and share histories)."""
    out = BOOK_RULES_HISTORY[0][1]
    for eff, rules in BOOK_RULES_HISTORY:
        if t_unix >= eff:
            out = rules
    return out


# ── time helpers ─────────────────────────────────────────────────────────────
def week_start_ms(t_ms: int) -> int:
    """Monday 00:00 UTC at or before t."""
    return ((int(t_ms) - _MONDAY_OFFSET_MS) // WEEK_MS) * WEEK_MS + _MONDAY_OFFSET_MS


def day_start_ms(t_ms: int) -> int:
    return (int(t_ms) // DAY_MS) * DAY_MS


def next_day_end_ms(t_ms: int) -> int:
    """The next UTC day end after t: the day end at which the floor is next checked."""
    return day_start_ms(t_ms) + DAY_MS


def bucket_of(t_ms: int) -> int:
    return int(t_ms) // BUCKET_MS


# ── receipts ─────────────────────────────────────────────────────────────────
AGENT_RECEIPT_DOMAIN = b"SN89-AGENT-RCPT-v1|"


def receipt_signing_bytes(receipt: dict) -> bytes:
    return (AGENT_RECEIPT_DOMAIN
            + f"{receipt['account']}|{int(receipt['seq'])}|{int(receipt['t_recv_ms'])}|".encode()
            + hf.canonical_json(receipt.get("targets") or {}).encode())


AGENT_RUNNER_DOMAIN = b"SN89-AGENT-RUNNER-v1|"


def runner_signing_bytes(receipt: dict, c: dict) -> bytes:
    """What the book runner countersigns: the receipt's signing bytes plus the run's commitment
    (algorithm hash, data watermark, book-state hash). Same bytes as the intake signer."""
    return (AGENT_RUNNER_DOMAIN + receipt_signing_bytes(receipt)
            + f"|{c['algo_sha256']}|{int(c['watermark_ms'])}|{c['state_hash']}".encode())


def receipt_order_key(r: dict):
    return (int(r["t_recv_ms"]), str(r["account"]), int(r["seq"]))


def verify_receipt(receipt: dict, verify_fn) -> bool:
    """`verify_fn(message: bytes, signature_hex: str) -> bool` checks the entity hotkey's
    signature (injected, so this module stays free of chain/crypto deps)."""
    sig = receipt.get("sig")
    if not sig:
        return False
    try:
        return bool(verify_fn(receipt_signing_bytes(receipt), str(sig)))
    except Exception:  # noqa: BLE001 — a verifier that raises is a failed verification
        return False


def receipts_root(receipts: list) -> str:
    """Merkle root over the receipts' signing bytes in (t_recv_ms, account, seq) order; the
    bytes themselves break a tie (two different receipts under one key), so the root never
    depends on input order."""
    leaves = sorted((receipt_order_key(r), receipt_signing_bytes(r)) for r in receipts)
    return hf.merkle_root([hf.leaf(b) for _k, b in leaves])


# ── entities ─────────────────────────────────────────────────────────────────
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_IDX = {c: i for i, c in enumerate(_B58)}


def _b58decode(s: str) -> bytes | None:
    n = 0
    for c in s:
        i = _B58_IDX.get(c)
        if i is None:
            return None
        n = n * 58 + i
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    pad = len(s) - len(s.lstrip("1"))
    return b"\x00" * pad + raw


def is_ss58(addr: str, prefix: int = 42) -> bool:
    """Strict generic-substrate SS58 check: base58, 35 bytes (1 prefix + 32 key + 2
    checksum), the expected prefix, and the blake2b-512 'SS58PRE' checksum."""
    if not isinstance(addr, str) or not 47 <= len(addr) <= 48:
        return False
    raw = _b58decode(addr)
    if raw is None or len(raw) != 35 or raw[0] != prefix:
        return False
    chk = hashlib.blake2b(b"SS58PRE" + raw[:33], digest_size=64).digest()[:2]
    return chk == raw[33:]


def parse_entity_commit(s) -> str | None:
    """`sn89entity:<bond_coldkey_ss58>` -> the coldkey, or None if malformed."""
    if not isinstance(s, str) or not s.startswith(ENTITY_COMMIT_PREFIX):
        return None
    ck = s[len(ENTITY_COMMIT_PREFIX):]
    return ck if is_ss58(ck) else None


def entity_eligible(bond_alpha, rules=None) -> bool:
    rules = rules or RULES_V1
    try:
        a = float(bond_alpha)
    except (TypeError, ValueError):
        return False
    return math.isfinite(a) and a >= float(rules["entity_min_alpha"])


# ── replay ───────────────────────────────────────────────────────────────────
def _sorted_ticks(ticks) -> list:
    return sorted(ticks, key=hf.tick_order_key)


def _quote_sane(tick: dict) -> bool:
    """False when the tick carries a bid or ask more than QUOTE_MAX_DEV from its `p` (from
    QUOTE_SANITY_FROM_MS). Such a tick's `p` can be the mid of an empty book: right after the SNDK
    split it printed 193 between a 92.58 bid and a 294.23 ask."""
    b, k = tick.get("b"), tick.get("k")
    if b is None or k is None or int(tick.get("t", 0)) < QUOTE_SANITY_FROM_MS:
        return True
    p = float(tick["p"])
    return abs(float(b) - p) <= QUOTE_MAX_DEV * p and abs(float(k) - p) <= QUOTE_MAX_DEV * p


def _quote(tick: dict, half_spread_bps: float):
    """(bid, ask, mid) for a tick. Real quote when it is usable, else mid ± half-spread."""
    p = float(tick["p"])
    b, k = tick.get("b"), tick.get("k")
    if b is not None and k is not None:
        b, k = float(b), float(k)
        if b > 0 and k > 0 and b <= k:
            if (int(tick.get("t", 0)) < QUOTE_SANITY_FROM_MS
                    or (abs(b - p) <= QUOTE_MAX_DEV * p and abs(k - p) <= QUOTE_MAX_DEV * p)):
                return b, k, p
    h = p * float(half_spread_bps) / 1e4
    return p - h, p + h, p


class _Book:
    __slots__ = ("qty", "avg", "realised", "fees", "carry", "marks")

    def __init__(self):
        self.qty: dict = {}
        self.avg: dict = {}
        self.realised = 0.0
        self.fees = 0.0
        self.carry = 0.0
        self.marks: dict = {}

    def balance(self) -> float:
        return 1.0 + self.realised - self.fees - self.carry

    def unrealised(self) -> float:
        u = 0.0
        for pair in sorted(self.qty):
            q = self.qty[pair]
            if q:
                u += q * (self.marks[pair] - self.avg[pair])
        return u

    def equity(self) -> float:
        return self.balance() + self.unrealised()

    def trade(self, pair: str, dq: float, px: float, fee_rate: float) -> None:
        if dq == 0:
            return
        q = self.qty.get(pair, 0.0)
        a = self.avg.get(pair, 0.0)
        self.fees += fee_rate * abs(dq) * px
        if q == 0 or (q > 0) == (dq > 0):
            nq = q + dq
            self.avg[pair] = (q * a + dq * px) / nq
            self.qty[pair] = nq
            return
        close = min(abs(dq), abs(q))
        sign = 1.0 if q > 0 else -1.0
        self.realised += close * sign * (px - a)
        rest = abs(dq) - close
        if rest > 0:                                  # flip: remainder opens at px
            self.qty[pair] = -sign * rest
            self.avg[pair] = px
        else:
            nq = q + dq
            if abs(close - abs(q)) == 0 or nq == 0:
                self.qty[pair] = 0.0
                self.avg[pair] = 0.0
            else:
                self.qty[pair] = nq


def _check_receipt(r: dict, declared: dict, universe: dict, rules) -> str | None:
    targets = r.get("targets")
    if not isinstance(targets, dict):
        return "bad_targets"
    t_recv = int(r.get("t_recv_ms", 0))
    merged = dict(declared)
    for pair, lev in targets.items():
        cls = universe.get(pair)
        if cls is None:
            return f"unknown_pair:{pair}"
        if not class_allowed(pair, cls, t_recv, rules):
            return f"excluded_class:{pair}"
        cap = pair_cap_at(pair, cls, t_recv, rules)
        if isinstance(lev, bool) or not isinstance(lev, (int, float)):
            return f"bad_lev:{pair}"
        lev = float(lev)
        if not math.isfinite(lev):
            return f"bad_lev:{pair}"
        if abs(lev) > cap:
            return f"pair_cap:{pair}"
        merged[pair] = lev
    if sum(abs(v) for v in merged.values()) > float(rules["gross_max_lev"]) + 1e-12:
        return "gross_cap"
    return None


# One-time operator credits to a book's balance, in equity units, applied at t_ms (2026-12-19).
# Each row restores a loss our own runner caused, never a trading loss. Dated and keyed on the
# account, so a replay before t_ms is unchanged. Never edit or delete a row once committed.
#
# _100000114 (web:395): on 2026-12-16 19:01:22 UTC the book switched algo (funding-proxy-4h -> mom4)
# and the runner did not close the previous algo's KPEPEUSD / ARBUSD / HYPEUSD shorts (0.1 each).
# They ran until the 2026-12-19 08:02:58 close. Credit = qty x (close px - px at the switch) per
# pair, switch px = Hyperliquid 1m close: KPEPE 30.84065 x (0.004259 - 0.003637) = 0.019183,
# ARB 1.105503 x (0.1122 - 0.09902) = 0.014571, HYPE 0.00182024 x (66.334 - 63.319) = 0.005488.
BOOK_CREDITS: dict = {
    "5Hdvy1Msc9Su6U7kcJQRFnc39NNVumAcPnqFLoHqZ4Uix6g3_100000114": (
        (1797668178578, 0.039242, "stranded shorts after algo switch 2026-12-16"),
    ),
}


def replay_book(account: str, receipts: list, ticks: list, universe: dict, *,
                start_ms: int, end_ms: int, rules=None, half_spread_bps: dict | None = None,
                carry_fn=None, ticks_sorted: bool = False, dd_seed: tuple | None = None,
                dd_mark_ms: int | None = None) -> dict:
    """Replay one book over [start_ms, end_ms].

    receipts: this account's receipts (others are ignored).
    ticks: tick dicts {a, t, p[, b, k]} for any pairs, any order (pass ticks_sorted=True to
           skip the sort when the caller already ordered them by hf.tick_order_key).
    universe: {PAIR: asset_class}.
    carry_fn(pair, signed_notional, day_end_ms) -> cost in equity units, called at each
           day end for each open pair (v1: None, carry not modelled).
    Returns a dict with fills, refusals, no-ops, daily EOD rows, weekly rows, the equity
    series (one point per fill and per day end) and eliminated_at_ms.

    dd_seed=(c_ms, peak, max) / dd_mark_ms: incremental display-only max drawdown (2026-11-27).
    With a seed, the drawdown is not tracked on ticks at or before c_ms; it starts from the
    seeded peak/max, which a previous run computed over every tick through c_ms. The caller
    then only needs every tick of the book's pairs AFTER c_ms (plus the last ticks before it,
    so the display marks match). dd_mark_ms records {"peak","max"} after the last tick at or
    before it, as "dd_mark", for the next run to seed from. Neither changes fills, equity,
    day ends, weeks or elimination; both default off.
    """
    rules = rules or book_rules_as_of(start_ms / 1000)
    hs = half_spread_bps or {}
    hs_default = float(rules["half_spread_bps_default"])
    fee_tbl = rules["fee_bps"]
    fee_default = float(rules["fee_bps_default"])
    delay = int(rules["fill_delay_ms"])
    eps = float(rules["elim_eps"])
    basis = rules["hwm_basis"]
    if basis not in ("balance", "equity"):
        raise ValueError(f"hwm_basis {basis!r}")

    rs = sorted((r for r in receipts if r.get("account") == account), key=receipt_order_key)
    tk = ticks if ticks_sorted else _sorted_ticks(ticks)

    book = _Book()
    declared: dict = {}
    pending: dict = {}           # pair -> list[(eligible_ms, target, seq)]
    changes_by_day: dict = {}
    last_seq = None
    fills, refused, noops, daily, weeks, series = [], [], [], [], [], []
    ath = 1.0
    hwm = 1.0
    week_fill_buckets: set = set()
    eliminated_at = None
    elim_week = None

    def fee_rate(pair):
        return float(fee_tbl.get(universe.get(pair), fee_default)) / 1e4

    def close_all(t_ms):
        for pair in sorted(book.qty):
            q = book.qty[pair]
            if q:
                book.trade(pair, -q, book.marks[pair], fee_rate(pair))
        pending.clear()

    def boundary(b_ms):
        nonlocal ath, hwm, eliminated_at, elim_week, week_fill_buckets
        if eliminated_at is None:
            if carry_fn is not None:
                for pair in sorted(book.qty):
                    q = book.qty[pair]
                    if q:
                        book.carry += float(carry_fn(pair, q * book.marks[pair], b_ms))
            eod = book.equity()
            elim = eod < ath * (1.0 - elim_dd_at(b_ms, rules)) - eps
            daily.append({"t_ms": b_ms, "eod_equity": eod, "ath": ath, "eliminated": elim})
            series.append((b_ms, eod))
            if elim:
                close_all(b_ms)
                eliminated_at = b_ms
                elim_week = week_start_ms(b_ms - 1)
            else:
                ath = max(ath, eod)
        if (b_ms - _MONDAY_OFFSET_MS) % WEEK_MS == 0:
            ws = b_ms - WEEK_MS
            bal = book.balance()
            unr = book.unrealised()
            x = bal + unr if basis == "equity" else bal
            gain = max(0.0, x - hwm + min(0.0, unr))
            active = len(week_fill_buckets) >= int(rules["active_min_buckets"])
            dead = eliminated_at is not None and (elim_week is None or ws >= elim_week)
            paid = gain if (active and not dead) else 0.0
            weeks.append({"week_start_ms": ws, "eow_balance": bal, "eow_unrealised": unr,
                          "eow_equity": bal + unr, "prev_hwm": hwm, "gain": gain,
                          "active": active, "buckets": len(week_fill_buckets),
                          "eliminated": dead, "partial": ws < start_ms, "paid": paid})
            hwm = max(hwm, x)
            week_fill_buckets = set()

    def accept(r):
        nonlocal last_seq
        if eliminated_at is not None:
            refused.append((r, "eliminated"))
            return
        seq = int(r["seq"])
        if last_seq is not None and seq <= last_seq:
            refused.append((r, "stale_seq"))
            return
        reason = _check_receipt(r, declared, universe, rules)
        if reason:
            refused.append((r, reason))
            return
        changed = {p: float(v) for p, v in r["targets"].items()
                   if float(v) != declared.get(p, 0.0)}
        last_seq = seq
        if not changed:
            noops.append(r)
            return
        day = day_start_ms(r["t_recv_ms"])
        if not change_allowed(changes_by_day.get(day, 0), changed, declared, r["t_recv_ms"], rules):
            refused.append((r, "day_cap"))
            return
        changes_by_day[day] = changes_by_day.get(day, 0) + 1
        for p, v in changed.items():
            if v == 0.0:
                declared.pop(p, None)
            else:
                declared[p] = v
            pending.setdefault(p, []).append((int(r["t_recv_ms"]) + delay, v, seq))

    # Lifetime max drawdown, display only (2026-11-12): deepest fall of mark-to-market equity below
    # its running peak (the start counts as 1.0), checked on every tick of a held pair and every fill.
    # From QUOTE_SANITY_FROM_MS a tick that fails _quote_sane() is not checked and does not set
    # the marks the check uses (2026-11-20); the book's own marks (equity, fills, EOD) are unchanged.
    # Nothing scores or pays from it; elimination stays on day-end equity.
    dd = {"peak": 1.0, "max": 0.0}
    dd_on = [dd_seed is None]
    dd_mark = None
    dmarks: dict = {}            # display-only marks: set only from ticks that pass _quote_sane()

    def dd_equity():
        u = 0.0
        for pair in sorted(book.qty):
            q = book.qty[pair]
            if q:
                u += q * (dmarks.get(pair, book.marks[pair]) - book.avg[pair])
        return book.balance() + u

    split_i: dict = {}

    credits = sorted(BOOK_CREDITS.get(account, ()))
    credit_i = [0]
    credited: list = []

    def apply_credits(tms):
        # Book state only changes on ticks and day ends, so applying a credit at the first of
        # either at or after its t_ms is exact for every EOD, fill size and weekly figure.
        while credit_i[0] < len(credits) and credits[credit_i[0]][0] <= tms:
            c_ms, amt, note = credits[credit_i[0]]
            credit_i[0] += 1
            if c_ms < start_ms or eliminated_at is not None:
                continue
            book.realised += float(amt)
            credited.append({"t_ms": c_ms, "amount": float(amt), "note": note})
            series.append((c_ms, book.equity()))

    def apply_splits(pair, tms):
        acts = SPLITS.get(pair)
        if not acts:
            return
        i = split_i.get(pair, 0)
        while i < len(acts) and acts[i][0] <= tms:
            r = float(acts[i][1])
            if book.qty.get(pair):
                book.qty[pair] = book.qty[pair] * r
                book.avg[pair] = book.avg[pair] / r
            if pair in book.marks:
                book.marks[pair] = book.marks[pair] / r
            if pair in dmarks:
                dmarks[pair] = dmarks[pair] / r
            i += 1
        split_i[pair] = i

    def track(e):
        if not dd_on[0]:
            return
        if e > dd["peak"]:
            dd["peak"] = e
        elif dd["peak"] > 0:
            dd["max"] = max(dd["max"], 1.0 - e / dd["peak"])

    def on_tick(t):
        pair = t["a"]
        if pair not in universe:
            return
        tms = int(t["t"])
        apply_splits(pair, tms)
        bid, ask, mid = _quote(t, hs.get(pair, hs_default))
        book.marks[pair] = mid
        sane = _quote_sane(t)
        if sane:
            dmarks[pair] = mid
        if eliminated_at is not None:
            return
        if book.qty.get(pair) and sane:     # display-only drawdown skips broken quotes
            track(dd_equity())
        q = pending.get(pair)
        if not q or q[0][0] > tms:
            return
        target = seq = None
        while q and q[0][0] <= tms:
            _, target, seq = q.pop(0)
        if not q:
            pending.pop(pair, None)
        eq = book.equity()
        cur = book.qty.get(pair, 0.0)
        desired = 0.0 if target == 0.0 else target * eq / mid
        dq = desired - cur
        if dq == 0:
            return
        px = ask if dq > 0 else bid
        book.trade(pair, dq, px, fee_rate(pair))
        if target == 0.0:
            book.qty[pair] = 0.0
        week_fill_buckets.add(bucket_of(tms))
        e_after = book.equity()
        track(dd_equity())
        fills.append({"t_ms": tms, "pair": pair, "dq": dq, "px": px, "target": target,
                      "equity": e_after, "seq": seq})
        series.append((tms, e_after))

    def dd_gates(tms):
        nonlocal dd_mark
        if not dd_on[0] and tms > int(dd_seed[0]):
            dd["peak"] = max(dd["peak"], float(dd_seed[1]))
            dd["max"] = max(dd["max"], float(dd_seed[2]))
            dd_on[0] = True
        if dd_mark_ms is not None and dd_mark is None and tms > dd_mark_ms:
            dd_mark = dict(dd)

    next_b = day_start_ms(start_ms) + DAY_MS
    ri = 0
    for t in tk:
        tms = int(t["t"])
        if tms > end_ms:
            break
        if dd_seed is not None or dd_mark_ms is not None:
            dd_gates(tms)
        while next_b <= tms and next_b <= end_ms:
            while ri < len(rs) and int(rs[ri]["t_recv_ms"]) < next_b:
                accept(rs[ri])
                ri += 1
            apply_credits(next_b)
            boundary(next_b)
            next_b += DAY_MS
        while ri < len(rs) and int(rs[ri]["t_recv_ms"]) <= tms:
            accept(rs[ri])
            ri += 1
        if tms >= start_ms:
            apply_credits(tms)
            on_tick(t)
        elif t["a"] in universe:
            apply_splits(t["a"], tms)
            book.marks[t["a"]] = _quote(t, hs.get(t["a"], hs_default))[2]
            if _quote_sane(t):
                dmarks[t["a"]] = book.marks[t["a"]]
    while next_b <= end_ms:
        while ri < len(rs) and int(rs[ri]["t_recv_ms"]) < next_b:
            accept(rs[ri])
            ri += 1
        apply_credits(next_b)
        boundary(next_b)
        next_b += DAY_MS
    while ri < len(rs) and int(rs[ri]["t_recv_ms"]) <= end_ms:
        accept(rs[ri])
        ri += 1

    if dd_seed is not None or dd_mark_ms is not None:
        dd_gates(2 ** 62)
    positions = {p: {"qty": book.qty[p], "avg": book.avg[p], "mark": book.marks[p]}
                 for p in sorted(book.qty) if book.qty[p]}
    extra = {"dd_mark": dd_mark} if dd_mark_ms is not None else {}
    return {**extra, "account": account, "fills": fills, "refused": refused, "noops": noops,
            "daily": daily, "weeks": weeks, "series": series,
            "eliminated_at_ms": eliminated_at, "hwm": hwm,
            "equity": book.equity(), "balance": book.balance(),
            "unrealised": book.unrealised(), "ath": ath, "positions": positions,
            "declared": dict(sorted(declared.items())),
            "open_week_buckets": len(week_fill_buckets), "max_dd": dd["max"],
            **({"credits": credited} if credited else {})}


def replay_books(receipts: list, ticks: list, universe: dict, *, start_ms: int,
                 end_ms: int, rules=None, half_spread_bps=None, carry_fn=None) -> dict:
    """Every account present in `receipts`, against one shared (sorted once) tick series."""
    tk = _sorted_ticks(ticks)
    accounts = sorted({str(r["account"]) for r in receipts})
    return {a: replay_book(a, receipts, tk, universe, start_ms=start_ms, end_ms=end_ms,
                           rules=rules, half_spread_bps=half_spread_bps, carry_fn=carry_fn,
                           ticks_sorted=True)
            for a in accounts}


def paid_for_week(result: dict, week_start: int) -> float:
    for w in result["weeks"]:
        if w["week_start_ms"] == week_start:
            return w["paid"]
    return 0.0


# ── pool split ───────────────────────────────────────────────────────────────
def weekly_weights(books_by_entity: dict, entity_bond_alpha: dict | None,
                   rules=None) -> dict:
    """{entity: {account: paid}} -> {account: share of the pool}.

    `entity_bond_alpha` = {entity: alpha bonded on netuid 89 at the weekly snapshot};
    an entity missing from it or below ENTITY_MIN_ALPHA is paid 0. Pass None only to
    skip the bond gate (tests, simulation). Each account's paid gain is floored at 0 on
    its own, so a losing account never nets against a sibling. Σ paid == 0 -> {}.
    """
    rules = rules or RULES_V1
    paid: dict = {}
    for ent in sorted(books_by_entity):
        if entity_bond_alpha is not None and not entity_eligible(
                entity_bond_alpha.get(ent, 0.0), rules):
            continue
        for acct in sorted(books_by_entity[ent]):
            v = float(books_by_entity[ent][acct])
            if math.isfinite(v) and v > 0:
                paid[acct] = paid.get(acct, 0.0) + v
    total = sum(paid[a] for a in sorted(paid))
    if total <= 0:
        return {}
    return {a: paid[a] / total for a in sorted(paid)}


def entity_weights(books_by_entity: dict, shares: dict) -> dict:
    """Σ of each entity's accounts' shares."""
    out: dict = {}
    for ent in sorted(books_by_entity):
        s = sum(shares.get(a, 0.0) for a in sorted(books_by_entity[ent]))
        if s > 0:
            out[ent] = s
    return out

def long_term_inputs(result: dict, week_start: int, rules) -> dict:
    """{"score", "w", "R", "dd", "days", "active_frac"} for one replay_book result at the end of
    the week starting week_start. score/w are 0 when the account is not eligible."""
    end = int(week_start) + WEEK_MS
    out = {"score": 0.0, "w": 0.0, "R": 0.0, "dd": 0.0, "days": 0.0, "active_frac": 0.0}
    fills = result.get("fills") or []
    if not fills:
        return out
    first = int(fills[0]["t_ms"])
    if first >= end:
        return out
    elim = result.get("eliminated_at_ms")
    if elim is not None and int(elim) <= end:
        return out
    days = (end - first) / DAY_MS
    out["days"] = days
    lo = max(end - int(rules["lt_window_days"]) * DAY_MS, day_start_ms(first))
    eod = [(int(d["t_ms"]), float(d["eod_equity"])) for d in result.get("daily") or []
           if lo <= int(d["t_ms"]) <= end]
    if len(eod) < 2:
        return out
    base = eod[0][1]
    if base <= 0:
        return out
    R = eod[-1][1] / base - 1.0
    peak, dd = eod[0][1], 0.0
    for _, e in eod:
        peak = max(peak, e)
        if peak > 0:
            dd = max(dd, 1.0 - e / peak)
    wk = [x for x in result.get("weeks") or []
          if int(x["week_start_ms"]) + WEEK_MS > lo and int(x["week_start_ms"]) < end
          and int(x["week_start_ms"]) + WEEK_MS > first]
    frac = (sum(1 for x in wk if x["active"]) / len(wk)) if wk else 0.0
    span = float(rules["lt_ramp_full_days"]) - float(rules["lt_ramp_free_days"])
    w = min(1.0, max(0.0, (days - float(rules["lt_ramp_free_days"])) / span))
    out.update({"R": R, "dd": dd, "active_frac": frac, "w": w})
    if R > 0 and frac >= float(rules["lt_min_active_frac"]):
        calmar = min(R / max(dd, float(rules["lt_dd_floor"])), float(rules["lt_calmar_cap"]))
        out["score"] = R * calmar
    if not all(math.isfinite(out[k]) for k in out):
        return {k: 0.0 for k in out}
    return out


def blended_weights(paid_by_entity: dict, lt_by_entity: dict, entity_bond_alpha: dict | None,
                    rules) -> dict:
    """RULES_V2 pool split. paid_by_entity = {entity: {account: weekly paid}} (as V1);
    lt_by_entity = {entity: {account: long_term_inputs()}}. -> {account: share}, sum 1.

    Short-term pool = (1 - lt_share) + the unearned long-term part, split pro rata on paid.
    Long-term slice of an account = lt_share x w x score / sum(score).
    No paid gain anywhere: the whole pool goes to the long-term earners, pro rata.
    Nothing earned at all: {} and the share burns, as in V1."""
    st = weekly_weights(paid_by_entity, entity_bond_alpha, rules)
    elig = set()
    for ent in sorted(set(paid_by_entity) | set(lt_by_entity)):
        if entity_bond_alpha is None or entity_eligible(entity_bond_alpha.get(ent, 0.0), rules):
            elig.add(ent)
    sc: dict = {}
    for ent in sorted(lt_by_entity):
        if ent not in elig:
            continue
        for acct in sorted(lt_by_entity[ent]):
            x = lt_by_entity[ent][acct]
            s, w = float(x.get("score", 0.0)), float(x.get("w", 0.0))
            if math.isfinite(s) and s > 0 and math.isfinite(w):
                sc[acct] = (s, min(1.0, max(0.0, w)))
    tot = sum(sc[a][0] for a in sorted(sc))
    L = float(rules["lt_share"])
    lt = {a: L * sc[a][1] * sc[a][0] / tot for a in sorted(sc)} if tot > 0 else {}
    lt = {a: v for a, v in lt.items() if v > 0}
    if not st:
        s = sum(lt[a] for a in sorted(lt))
        return {a: lt[a] / s for a in sorted(lt)} if s > 0 else {}
    st_pool = 1.0 - sum(lt[a] for a in sorted(lt))
    out = {a: st_pool * st[a] for a in sorted(st)}
    for a in sorted(lt):
        out[a] = out.get(a, 0.0) + lt[a]
    return {a: out[a] for a in sorted(out) if out[a] > 0}

