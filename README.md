# OKX TR Otomatik Spot Sinyal Botu

`NEAR`, `AVAX`, `LINK`, `LTC`, `ADA` ve `SOL` paritelerini OKX TR (`tr.okx.com`, yedek `www.okx.com`) mum verileriyle otomatik tarayan, EMA + Wilder RSI + ATR mantığıyla `AL`, `HEDEF SAT` ve `STOP ÇIKIŞ` Telegram bildirimleri gönderen worker bot.

## Railway Ortam Değişkenleri (Variables)
- `TELEGRAM_TOKEN`: BotFather token
- `CHAT_ID`: `9286773718`
- `AUTO_QUOTE`: `TRY` (veya `USDT`)
- `AUTO_TF`: `1h` (veya `1d`)
- `SCAN_INTERVAL_SEC`: `300`
- `TARGET_GAIN_PCT`: `6.0`
- `MIN_STOP_PCT`: `2.5`
- `MAX_STOP_PCT`: `8.0`
- `ATR_STOP_MULT`: `2.0`
