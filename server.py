import asyncio
import xml.etree.ElementTree as ET
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
import httpx

BASE = "https://api.india.delta.exchange"
ROOT = Path(__file__).resolve().parent
NEWS_FEEDS = [
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("Cointelegraph", "https://cointelegraph.com/rss"),
]

@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.http = httpx.AsyncClient(timeout=22, headers={"Accept":"application/json, application/rss+xml, application/xml, text/xml", "User-Agent":"DeltaTradingCoach/1.0"})
    yield
    await app.state.http.aclose()

app = FastAPI(title="Delta Exchange Trading Coach", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(ROOT / "static")), name="static")

@app.get("/")
async def home():
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    script = '<script src="/static/mayank-management.js?v=1"></script><script src="/static/mayank-footprint.js?v=2"></script>'
    html = html.replace("</body>", script + "</body>")
    return HTMLResponse(html)

@app.get("/manifest.webmanifest")
async def manifest():
    return FileResponse(ROOT / "manifest.webmanifest", media_type="application/manifest+json")

@app.get("/sw.js")
async def sw():
    return FileResponse(ROOT / "sw.js", media_type="application/javascript")

@app.get("/healthz")
async def healthz():
    # Liveness endpoint: deliberately independent of Delta Exchange so Render can
    # verify the web process even when an upstream market-data provider is down.
    return {"status": "ok", "service": "delta-trading-coach", "timestamp": datetime.now(timezone.utc).isoformat()}

@app.get("/api/products")
async def products(contract_types: str = "perpetual_futures,call_options,put_options", states: str = "live", page_size: int = 100):
    try:
        r = await app.state.http.get(BASE+"/v2/products", params={"contract_types":contract_types,"states":states,"page_size":min(max(page_size,1),200)})
        r.raise_for_status()
        return r.json()
    except httpx.HTTPError as e:
        raise HTTPException(502, f"Delta products API unavailable: {str(e)[:200]}")

@app.get("/api/tickers")
async def tickers(symbol: str | None = None):
    try:
        url = BASE+"/v2/tickers/"+symbol if symbol else BASE+"/v2/tickers"
        r = await app.state.http.get(url)
        r.raise_for_status()
        return r.json()
    except httpx.HTTPError as e:
        raise HTTPException(502, f"Delta ticker API unavailable: {str(e)[:200]}")

@app.get("/api/trades")
async def public_trades(symbol: str = "BTCUSD"):
    # Public recent executions only; no account-specific/user trade data.
    symbol = symbol.upper().strip()
    if not symbol or len(symbol) > 40 or not symbol.replace("-", "").isalnum():
        raise HTTPException(400, "Invalid contract symbol.")
    try:
        r = await app.state.http.get(BASE + "/v2/trades/" + symbol)
        r.raise_for_status()
        return r.json()
    except httpx.HTTPStatusError as e:
        raise HTTPException(502, f"Delta public trades API error: HTTP {e.response.status_code}")
    except httpx.HTTPError as e:
        raise HTTPException(502, f"Delta public trades API unavailable: {str(e)[:180]}")


@app.get("/api/candles")
async def candles(symbol: str, resolution: str = "5m", start: int | None = None, end: int | None = None):
    if resolution not in {"1m","3m","5m","15m","30m","1h","2h","4h","6h","12h","1d","1w"}:
        raise HTTPException(400, "Unsupported candle resolution")
    if not start or not end or end <= start:
        raise HTTPException(400, "Valid start and end Unix timestamps are required")
    try:
        r = await app.state.http.get(BASE+"/v2/history/candles", params={"symbol":symbol,"resolution":resolution,"start":start,"end":end})
        r.raise_for_status()
        return r.json()
    except httpx.HTTPError as e:
        raise HTTPException(502, f"Delta candles API unavailable: {str(e)[:200]}")

@app.get("/api/yearly")
async def yearly(symbol: str = "BTCUSD", days: int = 365):
    days = min(max(days, 30), 365)
    end = int(datetime.now(timezone.utc).timestamp())
    start = end - days * 86400
    try:
        r = await app.state.http.get(BASE+"/v2/history/candles", params={"symbol":symbol,"resolution":"1d","start":start,"end":end})
        r.raise_for_status()
        payload = r.json()
        rows = payload.get("result", payload.get("candles", [])) if isinstance(payload, dict) else []
        if not rows:
            raise HTTPException(502, "Delta returned no daily candles for this symbol and period.")
        return {"symbol":symbol,"resolution":"1d","days_requested":days,"from":start,"to":end,"count":len(rows),"result":rows,"source":"Delta Exchange India public historical candles"}
    except httpx.HTTPStatusError as e:
        raise HTTPException(502, f"Delta historical data error: HTTP {e.response.status_code}")
    except httpx.HTTPError as e:
        raise HTTPException(502, f"Delta historical data unavailable: {str(e)[:200]}")


INDIA_MARKETS = {
    "NIFTY": {"ticker":"%5ENSEI", "name":"NIFTY 50", "source_name":"Yahoo Finance · NSE index"},
    "SENSEX": {"ticker":"%5EBSESN", "name":"BSE Sensex", "source_name":"Yahoo Finance · BSE index"},
    # Yahoo Finance's COMEX gold futures is used as an explicitly labelled global gold benchmark proxy.
    "GOLD": {"ticker":"GC=F", "name":"Gold (COMEX benchmark)", "source_name":"Yahoo Finance · COMEX gold futures proxy"},
}

@app.get("/api/india-candles")
async def india_candles(market: str = "NIFTY", interval: str = "5m", range: str | None = None):
    market = market.upper()
    if market not in INDIA_MARKETS:
        raise HTTPException(400, "Choose GOLD, NIFTY or SENSEX.")
    interval_map = {"1m":"1m", "5m":"5m", "15m":"15m", "1h":"60m", "4h":"60m", "1d":"1d", "1w":"1wk"}
    if interval not in interval_map:
        raise HTTPException(400, "Unsupported interval. Use 1m, 5m, 15m, 1h, 4h, 1d or 1w.")
    period = range or ("7d" if interval == "1m" else "60d" if interval in {"5m","15m"} else "730d" if interval in {"1h","4h"} else "5y")
    if period not in {"7d","60d","730d","5y","10y"}:
        raise HTTPException(400, "Unsupported history range.")
    meta = INDIA_MARKETS[market]
    try:
        url = "https://query1.finance.yahoo.com/v8/finance/chart/" + meta["ticker"]
        params = {"range":period, "interval":interval_map[interval], "events":"history"}
        response = await app.state.http.get(url, params=params, headers={"User-Agent":"Mozilla/5.0"})
        response.raise_for_status()
        payload = response.json()
        result = (payload.get("chart") or {}).get("result") or []
        if not result:
            error = (payload.get("chart") or {}).get("error") or {}
            raise HTTPException(502, "Market data provider returned no candles: " + str(error.get("description") or "symbol unavailable"))
        item = result[0]
        timestamps = item.get("timestamp") or []
        quote = ((item.get("indicators") or {}).get("quote") or [{}])[0]
        rows = []
        for i, stamp in enumerate(timestamps):
            try:
                vals = [quote.get(k, [])[i] for k in ("open","high","low","close")]
                if any(v is None for v in vals):
                    continue
                volume = (quote.get("volume") or [None] * len(timestamps))[i]
                rows.append({"time":int(stamp), "open":vals[0], "high":vals[1], "low":vals[2], "close":vals[3], "volume":volume or 0})
            except (IndexError, TypeError):
                continue
        if not rows:
            raise HTTPException(502, "No usable OHLC candles were returned for this interval.")
        return {"market":market, "name":meta["name"], "symbol":meta["ticker"], "interval":interval, "count":len(rows), "result":rows, "source":meta["source_name"], "note":"Provider data may be delayed, incomplete or subject to exchange permissions. Gold is a COMEX benchmark proxy, not an MCX contract quote."}
    except HTTPException:
        raise
    except httpx.HTTPStatusError as e:
        raise HTTPException(502, f"Market data provider returned HTTP {e.response.status_code}.")
    except (httpx.HTTPError, ValueError) as e:
        raise HTTPException(502, f"India market data unavailable: {str(e)[:180]}")

@app.get("/api/news")
async def news():
    async def fetch_feed(name, url):
        try:
            r = await app.state.http.get(url)
            r.raise_for_status()
            root = ET.fromstring(r.text)
            items = root.findall(".//item")
            out = []
            for item in items[:12]:
                title = item.findtext("title") or ""
                link = item.findtext("link") or ""
                pub = item.findtext("pubDate") or ""
                desc = item.findtext("description") or ""
                if title and link:
                    out.append({"source":name,"title":ET.fromstring("<root>"+desc+"</root>").itertext().__next__() if False else title,"url":link,"published":pub})
            return out
        except Exception:
            return []
    batches = await asyncio.gather(*(fetch_feed(name,url) for name,url in NEWS_FEEDS))
    items = [item for batch in batches for item in batch]
    return {"items":items[:20],"sources":[name for name,_ in NEWS_FEEDS],"fetched_at":datetime.now(timezone.utc).isoformat(),"note":"Headlines are supplied by external publishers. Read the linked article and verify the date/context; headlines alone are not a trade signal."}
