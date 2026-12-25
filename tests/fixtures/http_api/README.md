# HTTP_API time-series fixtures (#1616)

| File | Source |
|---|---|
| `bkw_tariffs.json` | Recorded 2026-12-25 from `https://api.bkw.ch/api/dyntariffs/v1/tariffs` (public, no account). |
| `forecast_solar_estimate.json` | Recorded 2026-12-25 from `https://api.forecast.solar/estimate/52/12/37/0/5.67` (public, the documented example location). The rate-limit zone's IP address is replaced with a documentation address (192.0.2.1). |
| `solcast_forecasts.json` | Not recorded (needs an account): built in the shape of Solcast's rooftop `forecasts` answer, with `period_end` in UTC with seven fraction digits and `period` `PT30M`. |
| `tibber_price_info.json` | Not recorded (needs an account): built in the shape of Tibber's GraphQL `priceInfo` with `current`, `today[]` and `tomorrow[]`, each entry hourly with `startsAt` and offset. |
