import math
import os
import time
import requests

TELEGRAM_TOKEN = os.environ.get(
    "TELEGRAM_TOKEN", "9052128310:AAGDtXjDn7gJyYY7MikMJo2qLNo2UXh6lOU"
).strip()
_raw_chat_id = os.environ.get("CHAT_ID", "9286773718").strip()
ALLOWED_CHAT_ID = int(_raw_chat_id) if _raw_chat_id.lstrip("-").isdigit() else 9286773718
OTC_FEED_URL = os.environ.get("OTC_FEED_URL", "").strip()

SUPPORTED_TF = {
    "15s": 15,
    "30s": 30,
    "1m": 60,
    "2m": 120,
    "3m": 180,
    "5m": 300,
}
TF_ORDER = ["15s", "30s", "1m", "2m", "3m", "5m"]
DEFAULT_TF = "1m"
COOLDOWN_SEC = int(os.environ.get("SIGNAL_COOLDOWN_SEC", "90"))
MIN_CANDLES = 60
PAIRS_PER_PAGE = 8

OTC_PAIRS = [
    # Majörler
    "EURUSD-OTC", "GBPUSD-OTC", "USDJPY-OTC", "USDCHF-OTC",
    "USDCAD-OTC", "AUDUSD-OTC", "NZDUSD-OTC",
    # EUR çaprazları
    "EURGBP-OTC", "EURJPY-OTC", "EURCHF-OTC", "EURCAD-OTC",
    "EURAUD-OTC", "EURNZD-OTC",
    # GBP çaprazları
    "GBPJPY-OTC", "GBPCHF-OTC", "GBPCAD-OTC", "GBPAUD-OTC", "GBPNZD-OTC",
    # JPY / CHF / AUD / CAD / NZD çaprazları
    "AUDJPY-OTC", "CADJPY-OTC", "CHFJPY-OTC", "NZDJPY-OTC",
    "AUDCAD-OTC", "AUDCHF-OTC", "AUDNZD-OTC",
    "CADCHF-OTC", "NZDCAD-OTC", "NZDCHF-OTC",
    # Egzotik / bölgesel OTC'ler
    "USDTRY-OTC", "EURTRY-OTC", "USDZAR-OTC", "USDMXN-OTC",
    "USDSGD-OTC", "USDHKD-OTC", "USDNOK-OTC", "USDSEK-OTC",
    "USDPLN-OTC", "USDINR-OTC", "USDBRL-OTC", "USDCNH-OTC",
]
OTC_PAIR_SET = set(OTC_PAIRS)

LAST_SIGNAL_AT: dict[tuple[str, str], float] = {}


def tg_request(method: str, payload: dict) -> dict:
    if not TELEGRAM_TOKEN:
        raise RuntimeError("TELEGRAM_TOKEN boş")
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{method}"
    r = requests.post(url, json=payload, timeout=35)
    r.raise_for_status()
    return r.json()


def send_msg(chat_id: int, text: str, reply_markup: dict | None = None) -> None:
    payload = {"chat_id": chat_id, "text": text}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    try:
        tg_request("sendMessage", payload)
    except requests.RequestException as exc:
        print("TG send error:", exc)


def edit_msg(chat_id: int, message_id: int, text: str, reply_markup: dict | None = None) -> None:
    payload = {"chat_id": chat_id, "message_id": message_id, "text": text}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    try:
        tg_request("editMessageText", payload)
    except requests.RequestException as exc:
        print("TG edit error:", exc)


def answer_callback(callback_query_id: str, text: str = "") -> None:
    try:
        tg_request(
            "answerCallbackQuery",
            {"callback_query_id": callback_query_id, "text": text[:180]},
        )
    except requests.RequestException as exc:
        print("TG callback error:", exc)


def build_pairs_keyboard(page: int = 0) -> dict:
    total_pages = max(1, math.ceil(len(OTC_PAIRS) / PAIRS_PER_PAGE))
    page = max(0, min(page, total_pages - 1))
    start = page * PAIRS_PER_PAGE
    chunk = OTC_PAIRS[start : start + PAIRS_PER_PAGE]

    rows = []
    for i in range(0, len(chunk), 2):
        row = []
        for pair in chunk[i : i + 2]:
            row.append({"text": pair, "callback_data": f"p:{pair}:{page}"})
        rows.append(row)

    nav = []
    if page > 0:
        nav.append({"text": "« Önceki", "callback_data": f"page:{page - 1}"})
    nav.append({"text": f"{page + 1}/{total_pages}", "callback_data": "noop"})
    if page < total_pages - 1:
        nav.append({"text": "Sonraki »", "callback_data": f"page:{page + 1}"})
    rows.append(nav)

    return {"inline_keyboard": rows}


def build_tf_keyboard(pair: str, page: int = 0) -> dict:
    rows = [
        [
            {"text": tf, "callback_data": f"tf:{pair}:{tf}"}
            for tf in TF_ORDER[:3]
        ],
        [
            {"text": tf, "callback_data": f"tf:{pair}:{tf}"}
            for tf in TF_ORDER[3:]
        ],
        [
            {"text": "« Paritelere Dön", "callback_data": f"page:{page}"},
        ],
    ]
    return {"inline_keyboard": rows}


def ema(values: list[float], period: int) -> list[float]:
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
    rs = avg_g / avg_l
    return 100.0 - (100.0 / (1.0 + rs))


def bollinger(
    closes: list[float], period: int = 20, mult: float = 2.0
) -> tuple[float, float, float]:
    window = closes[-period:]
    mid = sum(window) / len(window)
    var = sum((x - mid) ** 2 for x in window) / len(window)
    std = math.sqrt(var)
    return mid + mult * std, mid, mid - mult * std


def atr(candles: list[dict], period: int = 14) -> float:
    if len(candles) < period + 1:
        return 0.0
    trs = []
    for i in range(1, len(candles)):
        c, prev = candles[i], candles[i - 1]
        tr = max(
            c["high"] - c["low"],
            abs(c["high"] - prev["close"]),
            abs(c["low"] - prev["close"]),
        )
        trs.append(tr)
    return sum(trs[-period:]) / period


def normalize_candles(raw_candles: list) -> list[dict]:
    cleaned = []
    for item in raw_candles:
        if not isinstance(item, dict):
            continue
        try:
            o = float(item["open"])
            h = float(item["high"])
            l = float(item["low"])
            c = float(item["close"])
        except (KeyError, TypeError, ValueError):
            continue
        if all(math.isfinite(x) for x in (o, h, l, c)) and h >= l:
            cleaned.append({"open": o, "high": h, "low": l, "close": c})
    return cleaned


def fetch_live_candles(symbol: str, tf: str) -> tuple[list[dict], str]:
    if not OTC_FEED_URL:
        return [], "OTC_FEED_URL tanımlı değil"
    try:
        r = requests.get(
            OTC_FEED_URL,
            params={"symbol": symbol, "tf": tf, "limit": 120},
            timeout=12,
        )
        r.raise_for_status()
        data = r.json()
        candles = normalize_candles(data.get("candles", []))
        if len(candles) < MIN_CANDLES:
            return [], f"Yetersiz mum ({len(candles)}/{MIN_CANDLES})"
        return candles, "CANLI"
    except Exception as exc:
        return [], f"Bağlantı hatası ({type(exc).__name__})"


def recommended_expiry(tf: str, atr_ratio: float) -> str:
    if tf == "15s":
        return "30s" if atr_ratio > 1.35 else "15s"
    if tf == "30s":
        return "1m" if atr_ratio > 1.35 else "30s"
    if tf == "1m":
        return "2m" if atr_ratio > 1.4 else "1m"
    if tf == "2m":
        return "3m" if atr_ratio > 1.45 else "2m"
    if tf == "3m":
        return "5m" if atr_ratio > 1.5 else "3m"
    return "5m"


def normalize_pair(raw: str) -> str:
    s = raw.strip().upper().replace("/", "").replace("_", "").replace("-", "")
    if s.endswith("OTC"):
        return s[:-3] + "-OTC"
    return s + "-OTC"


def parse_query(text: str) -> tuple[str, str] | None:
    parts = text.strip().upper().split()
    if not parts or parts[0].startswith("/"):
        return None

    pair = normalize_pair(parts[0])
    tf = DEFAULT_TF

    for p in parts[1:]:
        p_norm = p.lower().replace("sn", "s").replace("dk", "m")
        if p_norm in {"1h", "60m", "1sa", "saat"}:
            return ("__HOUR_BLOCKED__", tf)
        if p_norm in SUPPORTED_TF:
            tf = p_norm

    return pair, tf


def analyze_trade(pair: str, tf: str) -> str:
    if pair not in OTC_PAIR_SET:
        return (
            f"⚠️ Tanımsız döviz OTC paritesi: {pair}\n"
            f"Listeyi görmek için /pariteler yazın."
        )

    now = time.time()
    key = (pair, tf)
    last_t = LAST_SIGNAL_AT.get(key, 0.0)
    if now - last_t < COOLDOWN_SEC:
        kalan = int(COOLDOWN_SEC - (now - last_t))
        return f"⏳ {pair} ({tf}) için bekleme süresi aktif ({kalan} sn kaldı)."

    candles, status = fetch_live_candles(pair, tf)
    if not candles:
        return (
            f"⛔ VERİ YOK — {pair} ({tf})\n"
            f"Durum: {status}\n"
            f"Canlı OTC veri köprüsü bağlanmadan işlem sinyali verilmez."
        )

    closes = [x["close"] for x in candles]
    ema9 = ema(closes, 9)[-1]
    ema21 = ema(closes, 21)[-1]
    ema50 = ema(closes, 50)[-1]
    r_val = rsi_wilder(closes, 14)
    upper, mid, lower = bollinger(closes, 20, 2.0)
    atr_val = atr(candles, 14)
    last_close = closes[-1]

    band_width = max(upper - lower, 1e-9)
    atr_ratio = (atr_val * 2.0) / band_width

    if atr_val == 0 or (upper - lower) < atr_val * 0.65:
        return (
            f"⏸ NÖTR / BEKLE — {pair} ({tf}) [{status}]\n"
            f"Sebep: Düşük volatilite / bant sıkışması (işlem açma)."
        )

    score_buy = 0
    score_sell = 0

    if ema9 > ema21 > ema50:
        score_buy += 2
    elif ema9 < ema21 < ema50:
        score_sell += 2

    if r_val < 35:
        score_buy += 1
    elif r_val > 65:
        score_sell += 1

    if last_close <= mid and ema9 > ema21:
        score_buy += 1
    elif last_close >= mid and ema9 < ema21:
        score_sell += 1

    expiry = recommended_expiry(tf, atr_ratio)

    if score_buy >= 3 and score_buy > score_sell:
        karar = "🟢 AL (CALL)"
        guven = min(85, 56 + score_buy * 7)
    elif score_sell >= 3 and score_sell > score_buy:
        karar = "🔴 SAT (PUT)"
        guven = min(85, 56 + score_sell * 7)
    else:
        return (
            f"⏸ NÖTR / BEKLE — {pair} ({tf}) [{status}]\n"
            f"EMA9/21/50: {ema9:.5f} / {ema21:.5f} / {ema50:.5f}\n"
            f"RSI(14): {r_val:.1f} | İşlem açma (sinyal net değil)."
        )

    LAST_SIGNAL_AT[key] = now
    return (
        f"{karar} — {pair} [{status}]\n"
        f"Mum: {tf} | Önerilen Vade: {expiry}\n"
        f"Güven: %{guven} | RSI(14): {r_val:.1f}\n"
        f"EMA 9/21/50: {ema9:.5f} / {ema21:.5f} / {ema50:.5f}\n"
        f"Kural: Mum kapanışında giriş, sabit tutar."
    )


def main() -> None:
    offset = None
    backoff = 5
    send_msg(
        ALLOWED_CHAT_ID,
        "🤖 OTC İşlem Sinyal Botu aktif (CANLI-ONLY).\n"
        "Parite seçmek için aşağıdaki butonları kullanın veya EURUSD-OTC 1m yazın.",
        reply_markup=build_pairs_keyboard(0),
    )

    while True:
        try:
            res = tg_request(
                "getUpdates",
                {
                    "timeout": 25,
                    "offset": offset,
                    "allowed_updates": ["message", "callback_query"],
                },
            )
            backoff = 5
            for upd in res.get("result", []):
                offset = upd["update_id"] + 1

                cb = upd.get("callback_query")
                if cb:
                    msg = cb.get("message") or {}
                    chat = msg.get("chat") or {}
                    chat_id = chat.get("id")
                    message_id = msg.get("message_id")
                    data = cb.get("data") or ""
                    if chat_id != ALLOWED_CHAT_ID:
                        continue

                    if data == "noop":
                        answer_callback(cb["id"])
                    elif data.startswith("page:"):
                        page = int(data.split(":", 1)[1])
                        answer_callback(cb["id"])
                        if message_id:
                            edit_msg(
                                chat_id,
                                message_id,
                                "Döviz OTC Pariteleri (butona basın):",
                                reply_markup=build_pairs_keyboard(page),
                            )
                    elif data.startswith("p:"):
                        _, pair, page_s = data.split(":", 2)
                        page = int(page_s)
                        answer_callback(cb["id"], f"{pair} seçildi")
                        if message_id:
                            edit_msg(
                                chat_id,
                                message_id,
                                f"Parite: {pair}\nSüre seçin (saatlik kapalı):",
                                reply_markup=build_tf_keyboard(pair, page),
                            )
                    elif data.startswith("tf:"):
                        _, pair, tf = data.split(":", 2)
                        answer_callback(cb["id"], f"{pair} {tf} analiz ediliyor")
                        result_text = analyze_trade(pair, tf)
                        send_msg(
                            chat_id,
                            result_text,
                            reply_markup=build_pairs_keyboard(0),
                        )
                    continue

                msg = upd.get("message") or {}
                chat = msg.get("chat") or {}
                chat_id = chat.get("id")
                text = (msg.get("text") or "").strip()

                if chat_id != ALLOWED_CHAT_ID or not text:
                    continue

                low = text.lower()
                if low in {"/start", "/help", "/yardim", "/pariteler"}:
                    send_msg(
                        chat_id,
                        "Döviz OTC Pariteleri (butona basın veya EURUSD-OTC 1m yazın):\n"
                        "Süreler: 15s, 30s, 1m, 2m, 3m, 5m",
                        reply_markup=build_pairs_keyboard(0),
                    )
                    continue

                parsed = parse_query(text)
                if not parsed:
                    continue

                pair, tf = parsed
                if pair == "__HOUR_BLOCKED__":
                    send_msg(
                        chat_id,
                        "⛔ Saatlik vade kapalı. Şunlardan birini seçin: 15s, 30s, 1m, 2m, 3m, 5m",
                    )
                    continue

                send_msg(
                    chat_id,
                    analyze_trade(pair, tf),
                    reply_markup=build_pairs_keyboard(0),
                )
        except Exception as exc:
            print("Loop error:", exc)
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)


if __name__ == "__main__":
    main()
