import asyncio
import xml.etree.ElementTree as ET
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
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
    return FileResponse(ROOT / "index.html")

@app.get("/manifest.webmanifest")
async def manifest():
    return FileResponse(ROOT / "manifest.webmanifest", media_type="application/manifest+json")

@app.get("/sw.js")
async def sw():
    return FileResponse(ROOT / "sw.js", media_type="application/javascript")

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
        r = await app.state.http.get(BASE+"/v2/tickers", params={"symbol":symbol} if symbol else {})
        r.raise_for_status()
        return r.json()
    except httpx.HTTPError as e:
        raise HTTPException(502, f"Delta ticker API unavailable: {str(e)[:200]}")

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
