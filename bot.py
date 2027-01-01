 import datetime
import json
import math
import os
import threading
import time
from zoneinfo import ZoneInfo
import requests

TELEGRAM_TOKEN = os.environ.get(
    "TELEGRAM_TOKEN", "9014995941:AAEKy6vOvAPyck1Oomx7I33fNTZaL5x-gSk"
).strip()

_raw_chat_id = os.environ.get("CHAT_ID", "9286773718").strip()
ALLOWED_CHAT_ID = int(_raw_chat_id) if _raw_chat_id.lstrip("-").isdigit() else 9286773718

OKX_BASES = [
    u.strip().rstrip("/")
    for u in os.environ.get(
        "OKX_BASES", "https://tr.okx.com,https://www.okx.com"
    ).split(",")
    if u.strip()
]

AUTO_QUOTE = os.environ.get("AUTO_QUOTE", "USDT").strip().upper()
if AUTO_QUOTE not in {"USDT", "TRY"}:
    AUTO_QUOTE = "USDT"

AUTO_TF = os.environ.get("AUTO_TF", "1h").strip().lower()
if AUTO_TF not in {"1h", "1d"}:
    AUTO_TF = "1h"

SCAN_INTERVAL_SEC = max(60, int(os.environ.get("SCAN_INTERVAL_SEC", "300")))
MIN_CANDLES = 220

ASIA_FILTER_ENABLED = os.environ.get("ASIA_FILTER_ENABLED", "1").strip().lower() in {
    "1", "true", "yes", "on",
}
ASIA_START_HOUR_TSI = int(os.environ.get("ASIA_START_HOUR_TSI", "3"))
ASIA_END_HOUR_TSI = int(os.environ.get("ASIA_END_HOUR_TSI", "9"))

TARGET_GAIN_PCT = float(os.environ.get("TARGET_GAIN_PCT", "6.0"))
MIN_STOP_PCT = float(os.environ.get("MIN_STOP_PCT", "2.5"))
MAX_STOP_PCT = float(os.environ.get("MAX_STOP_PCT", "8.0"))
ATR_STOP_MULT = float(os.environ.get("ATR_STOP_MULT", "2.0"))
STATE_FILE = os.environ.get("STATE_FILE", "positions_state.json")

COINS = ["NEAR", "AVAX", "LINK", "LTC", "ADA", "SOL"]
SPOT_PAIRS = [f"{c}-{AUTO_QUOTE}" for c in COINS]

STATE_LOCK = threading.Lock()
ACTIVE_POSITIONS: dict[str, dict] = {}
LAST_ALERT_CANDLE_TS: dict[str, int] = {}
HTTP = requests.Session()


def load_positions() -> None:
    global ACTIVE_POSITIONS
    try:
        if os.path.exists(STATE_FILE):
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    ACTIVE_POSITIONS = data
    except Exception as exc:
        print("State load error:", exc)
        ACTIVE_POSITIONS = {}


def save_positions() -> None:
    try:
        parent = os.path.dirname(STATE_FILE)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = f"{STATE_FILE}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(ACTIVE_POSITIONS, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, STATE_FILE)
    except Exception as exc:
        print("State save error:", exc)


def now_tsi() -> datetime.datetime:
    try:
        return datetime.datetime.now(ZoneInfo("Europe/Istanbul"))
    except Exception:
        return datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=3)


def is_asia_session_tsi() -> bool:
    if not ASIA_FILTER_ENABLED:
        return False
    h = now_tsi().hour
    if ASIA_START_HOUR_TSI <= ASIA_END_HOUR_TSI:
        return ASIA_START_HOUR_TSI <= h < ASIA_END_HOUR_TSI
    return h >= ASIA_START_HOUR_TSI or h < ASIA_END_HOUR_TSI


def tg_request(method: str, payload: dict) -> dict:
    if not TELEGRAM_TOKEN:
        raise RuntimeError("TELEGRAM_TOKEN boş")
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{method}"
    r = HTTP.post(url, json=payload, timeout=35)
    r.raise_for_status()
    return r.json()


def send_msg(chat_id: int, text: str) -> None:
    try:
        tg_request("sendMessage", {"chat_id": chat_id, "text": text})
    except requests.RequestException as exc:
        print("TG send error:", exc)


def ema_series(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    k = 2.0 / (period + 1.0)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1.0 - k))
    return out


def rsi_wilder(closes: list[float], period: int = 14) -> float:
    if len(closes) <= period:
        return 50.0
    gains, losses = [], []
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))
    avg_g = sum(gains[:period]) / period
    avg_l = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_g = (avg_g * (period - 1) + gains[i]) / period
        avg_l = (avg_l * (period - 1) + losses[i]) / period
    if avg_l == 0:
        return 100.0
    return 100.0 - (100.0 / (1.0 + (avg_g / avg_l)))


def atr_series(candles: list[dict], period: int = 14) -> list[float]:
    if len(candles) < period + 1:
        return [0.0]
    trs = [
        max(
            candles[i]["high"] - candles[i]["low"],
            abs(candles[i]["high"] - candles[i - 1]["close"]),
            abs(candles[i]["low"] - candles[i - 1]["close"]),
        )
        for i in range(1, len(candles))
    ]
    out = [sum(trs[:period]) / period]
    for tr in trs[period:]:
        out.append((out[-1] * (period - 1) + tr) / period)
    return out


def fetch_okx_candles(inst_id: str, tf: str) -> tuple[list[dict], str]:
    bar = "1D" if tf == "1d" else "1H"
    for base in OKX_BASES:
        try:
            r = HTTP.get(
                f"{base}/api/v5/market/candles",
                params={"instId": inst_id, "bar": bar, "limit": "300"},
                timeout=15,
            )
            r.raise_for_status()
            payload = r.json()
            if not isinstance(payload, dict) or str(payload.get("code", "")) != "0":
                continue
            rows = payload.get("data")
            if not isinstance(rows, list) or not rows:
                continue
            rows = list(reversed(rows))
            candles = []
            for row in rows:
                if not isinstance(row, list) or len(row) < 5:
                    continue
                ts = int(row[0])
                o = float(row[1])
                h = float(row[2])
                l = float(row[3])
                c = float(row[4])
                if all(math.isfinite(x) for x in (o, h, l, c)) and h >= l:
                    candles.append({"ts": ts, "open": o, "high": h, "low": l, "close": c})
            if len(candles) >= MIN_CANDLES:
                tag = "OKX_TR" if "tr.okx.com" in base else "OKX_GLOBAL"
                return candles, tag
        except Exception as exc:
            print(f"Fetch error {inst_id} ({base}):", exc)
    return [], ""


def format_price(v: float) -> str:
    if AUTO_QUOTE == "TRY":
        if v >= 100:
            return f"{v:,.2f} TL"
        if v >= 1:
            return f"{v:.4f} TL"
        return f"{v:.6f} TL"
    if v >= 100:
        return f"{v:,.2f} USDT"
    if v >= 1:
        return f"{v:.4f} USDT"
    return f"{v:.6f} USDT"


def normalize_inst_id(raw: str) -> str:
    s = raw.strip().upper().replace("/", "-").replace("_", "-")
    if "-" in s:
        return s
    for q in ("USDT", "TRY"):
        if s.endswith(q) and len(s) > len(q):
            return f"{s[:-len(q)]}-{q}"
    return f"{s}-{AUTO_QUOTE}"


def compute_market_stop(candles: list[dict], last_close: float, atr_val: float) -> tuple[float, float]:
    swing_low = min(c["low"] for c in candles[-12:])
    atr_stop = last_close - atr_val * ATR_STOP_MULT
    structure_stop = swing_low * 0.995

    raw_stop = min(atr_stop, structure_stop) if structure_stop < last_close else atr_stop
    raw_stop = max(0.0, raw_stop)

    stop_dist_pct = ((last_close - raw_stop) / max(last_close, 1e-9)) * 100.0
    low_bound = max(0.0, min(MIN_STOP_PCT, MAX_STOP_PCT))
    high_bound = max(low_bound, MAX_STOP_PCT)
    clamped_pct = max(low_bound, min(high_bound, stop_dist_pct))

    final_stop = last_close * (1.0 - clamped_pct / 100.0)
    return max(0.0, final_stop), clamped_pct


def evaluate_pair(inst_id: str) -> str | None:
    candles, status = fetch_okx_candles(inst_id, AUTO_TF)
    if not candles:
        return None

    closes = [c["close"] for c in candles]
    last_candle = candles[-1]
    prev_candle = candles[-2]
    candle_ts = last_candle["ts"]
    last_close = closes[-1]

    with STATE_LOCK:
        pos = ACTIVE_POSITIONS.get(inst_id)
        if pos:
            entry_ref = float(pos.get("entry", last_close))
            target_pct = float(pos.get("target_pct", TARGET_GAIN_PCT))
            target_price = entry_ref * (1.0 + target_pct / 100.0)
            stop_price = float(pos.get("stop", 0.0))
            gain_pct = ((last_close - entry_ref) / max(entry_ref, 1e-9)) * 100.0

            if last_close >= target_price:
                del ACTIVE_POSITIONS[inst_id]
                save_positions()
                return (
                    f"🔴 HEDEF SAT — {inst_id} ({AUTO_TF}) [{status}]\n"
                    f"Giriş: {format_price(entry_ref)} | Güncel: {format_price(last_close)} (+%{gain_pct:.2f})\n"
                    f"Durum: +%{target_pct:.1f} hedefe ulaşıldı."
                )
            if stop_price > 0 and last_close <= stop_price:
                del ACTIVE_POSITIONS[inst_id]
                save_positions()
                return (
                    f"🛑 STOP ÇIKIŞ — {inst_id} ({AUTO_TF}) [{status}]\n"
                    f"Giriş: {format_price(entry_ref)} | Güncel: {format_price(last_close)} (%{gain_pct:.2f})\n"
                    f"Durum: Piyasa/grafik stopu ({format_price(stop_price)}) tetiklendi."
                )
            return None

        if LAST_ALERT_CANDLE_TS.get(inst_id) == candle_ts:
            return None

    if is_asia_session_tsi():
        return None

    ema20 = ema_series(closes, 20)[-1]
    ema50 = ema_series(closes, 50)[-1]
    ema200 = ema_series(closes, 200)[-1]
    r_val = rsi_wilder(closes, 14)
    atr_val = atr_series(candles, 14)[-1]
    atr_pct = (atr_val / max(last_close, 1e-9)) * 100.0

    prev_red = prev_candle["close"] < prev_candle["open"]
    curr_green = last_close > last_candle["open"]

    score = 0
    if prev_red and curr_green:
        score += 2
    if r_val < 55:
        score += 1
    if last_close >= ema200 * 0.94 or ema20 >= ema50:
        score += 1

    if score >= 3 and curr_green:
        target_pct = max(
            TARGET_GAIN_PCT, min(10.0, round(max(atr_pct * 1.4, TARGET_GAIN_PCT), 1))
        )
        target_price = last_close * (1.0 + target_pct / 100.0)
        stop_price, stop_pct = compute_market_stop(candles, last_close, atr_val)
        guven = min(88, 55 + score * 8)

        with STATE_LOCK:
            ACTIVE_POSITIONS[inst_id] = {
                "entry": last_close,
                "target_pct": target_pct,
                "stop": stop_price,
                "stop_pct": stop_pct,
                "tf": AUTO_TF,
                "ts": int(time.time()),
            }
            LAST_ALERT_CANDLE_TS[inst_id] = candle_ts
            save_positions()

        return (
            f"🟢 AL (DÜŞÜŞ DÖNÜŞÜ) — {inst_id} ({AUTO_TF}) [{status}]\n"
            f"Giriş: {format_price(last_close)} | Güven: %{guven} | RSI(14): {r_val:.1f}\n"
            f"EMA 20/50/200: {format_price(ema20)} / {format_price(ema50)} / {format_price(ema200)}\n"
            f"Hedef Satış (+%{target_pct:.1f}): {format_price(target_price)}\n"
            f"Grafik Stop (-%{stop_pct:.1f}): {format_price(stop_price)}"
        )

    return None


def scanner_loop() -> None:
    send_msg(
        ALLOWED_CHAT_ID,
        f"📡 OKX TR otomatik tarama başladı ({AUTO_TF}, her {SCAN_INTERVAL_SEC} sn).\n"
        f"Pariteler: {', '.join(SPOT_PAIRS)}\n"
        f"Asya Filtresi: {ASIA_START_HOUR_TSI:02d}:00–{ASIA_END_HOUR_TSI:02d}:00 TSİ | Fırsat çıkınca yazar.",
    )
    while True:
        try:
            for inst_id in SPOT_PAIRS:
                alert = evaluate_pair(inst_id)
                if alert:
                    send_msg(ALLOWED_CHAT_ID, alert)
        except Exception as exc:
            print("Scanner error:", exc)
        time.sleep(SCAN_INTERVAL_SEC)


def command_loop() -> None:
    offset = None
    backoff = 5
    while True:
        try:
            res = tg_request(
                "getUpdates",
                {"timeout": 25, "offset": offset, "allowed_updates": ["message"]},
            )
            backoff = 5
            for upd in res.get("result", []):
                offset = upd["update_id"] + 1
                msg = upd.get("message") or {}
                chat_id = (msg.get("chat") or {}).get("id")
                text = (msg.get("text") or "").strip()
                if chat_id != ALLOWED_CHAT_ID or not text:
                    continue
                low = text.lower()
                if low == "/durum":
                    asia_txt = "AÇIK" if is_asia_session_tsi() else "KAPALI"
                    with STATE_LOCK:
                        pos_count = len(ACTIVE_POSITIONS)
                    send_msg(
                        chat_id,
                        f"⚙️ Durum: {AUTO_TF} | {AUTO_QUOTE} | {SCAN_INTERVAL_SEC} sn\n"
                        f"Asya Filtresi: {asia_txt} | Açık Pozisyon: {pos_count}",
                    )
                elif low == "/pozisyonlar":
                    with STATE_LOCK:
                        if not ACTIVE_POSITIONS:
                            send_msg(chat_id, "Açık pozisyon kaydı yok.")
                        else:
                            lines = [
                                f"• {k}: giriş {format_price(v['entry'])} | hedef +%{v['target_pct']:.1f} | stop {format_price(v['stop'])}"
                                for k, v in ACTIVE_POSITIONS.items()
                            ]
                            send_msg(chat_id, "📌 Açık Pozisyonlar:\n" + "\n".join(lines))
                elif low.startswith("/kapat ") or low.startswith("kapat "):
                    parts = low.split()
                    inst_id = normalize_inst_id(parts[1]) if len(parts) >= 2 else ""
                    with STATE_LOCK:
                        if inst_id in ACTIVE_POSITIONS:
                            del ACTIVE_POSITIONS[inst_id]
                            save_positions()
                            send_msg(chat_id, f"✅ {inst_id} kaydı kapatıldı.")
                        else:
                            send_msg(chat_id, f"ℹ️ {inst_id} için açık kayıt yok.")
        except Exception as exc:
            print("Command loop error:", exc)
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)


def main() -> None:
    if not TELEGRAM_TOKEN:
        raise RuntimeError("TELEGRAM_TOKEN tanımlı değil")
    if not ALLOWED_CHAT_ID:
        raise RuntimeError("CHAT_ID tanımlı değil")

    with STATE_LOCK:
        load_positions()

    t = threading.Thread(target=scanner_loop, daemon=True)
    t.start()
    command_loop()


if __name__ == "__main__":
    main()
