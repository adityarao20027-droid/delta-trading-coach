import asyncio
import xml.etree.ElementTree as ET
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import httpx
import sqlite3
import os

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


# Internal paper trading only. SQLite is runtime-local on Render's ephemeral filesystem.
PAPER_DB = os.getenv("PAPER_DB_PATH", "/tmp/mayank_paper_trades.sqlite3")

def paper_conn():
    conn = sqlite3.connect(PAPER_DB)
    conn.row_factory = sqlite3.Row
    return conn

def init_paper_db():
    with paper_conn() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS paper_trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL,
            side TEXT NOT NULL, entry REAL NOT NULL, stop REAL NOT NULL,
            target REAL NOT NULL, quantity REAL NOT NULL DEFAULT 1,
            entry_time TEXT NOT NULL, exit_price REAL, exit_time TEXT,
            status TEXT NOT NULL DEFAULT 'OPEN', pnl REAL, reason TEXT,
            signal_candle INTEGER, created_at TEXT NOT NULL)""")
init_paper_db()

@app.post("/api/paper/trades")
async def create_paper_trade(payload: dict):
    symbol = str(payload.get("symbol", "")).upper().strip()
    side = str(payload.get("side", "")).upper()
    try:
        entry, stop, target = float(payload["entry"]), float(payload["stop"]), float(payload["target"])
        quantity = float(payload.get("quantity", 1))
    except (KeyError, TypeError, ValueError):
        raise HTTPException(400, "Valid entry, stop and target are required.")
    if not symbol or len(symbol) > 40 or side not in {"BUY", "SELL"}:
        raise HTTPException(400, "Invalid symbol or side.")
    if not all(map(lambda x: x > 0 and x < 1e12, [entry, stop, target, quantity])) or quantity > 100:
        raise HTTPException(400, "Invalid price or quantity. Paper quantity cap is 100.")
    if (side == "BUY" and not stop < entry < target) or (side == "SELL" and not target < entry < stop):
        raise HTTPException(400, "Entry, stop and target are not valid for this side.")
    candle = int(payload.get("signal_candle", 0) or 0)
    with paper_conn() as conn:
        existing = conn.execute("SELECT * FROM paper_trades WHERE symbol=? AND status='OPEN'", (symbol,)).fetchone()
        if existing:
            return {"created": False, "duplicate": True, "trade": dict(existing)}
        now = datetime.now(timezone.utc).isoformat()
        cur = conn.execute("""INSERT INTO paper_trades
            (symbol,side,entry,stop,target,quantity,entry_time,status,signal_candle,created_at)
            VALUES (?,?,?,?,?,?,?,'OPEN',?,?)""",
            (symbol,side,entry,stop,target,quantity,now,candle,now))
        row = conn.execute("SELECT * FROM paper_trades WHERE id=?", (cur.lastrowid,)).fetchone()
        return {"created": True, "trade": dict(row)}

@app.get("/api/paper/trades")
async def list_paper_trades():
    with paper_conn() as conn:
        rows = conn.execute("SELECT * FROM paper_trades ORDER BY id DESC LIMIT 200").fetchall()
        return {"trades": [dict(x) for x in rows]}

@app.post("/api/paper/monitor")
async def monitor_paper_trades(payload: dict):
    symbol = str(payload.get("symbol", "")).upper().strip()
    try: price = float(payload.get("price"))
    except (TypeError, ValueError): raise HTTPException(400, "Valid live price required.")
    if not symbol or not (price > 0 and price < 1e12): raise HTTPException(400, "Invalid symbol or price.")
    closed = []
    with paper_conn() as conn:
        rows = conn.execute("SELECT * FROM paper_trades WHERE symbol=? AND status='OPEN'", (symbol,)).fetchall()
        for t in rows:
            reason = "STOP_LOSS" if (t["side"]=="BUY" and price <= t["stop"]) or (t["side"]=="SELL" and price >= t["stop"]) else "TAKE_PROFIT" if (t["side"]=="BUY" and price >= t["target"]) or (t["side"]=="SELL" and price <= t["target"]) else None
            if reason:
                exit_price = t["stop"] if reason=="STOP_LOSS" else t["target"]
                gross = (exit_price-t["entry"])*t["quantity"]*(1 if t["side"]=="BUY" else -1)
                fees = (t["entry"]+exit_price)*t["quantity"]*0.0006
                pnl = gross-fees
                now=datetime.now(timezone.utc).isoformat()
                conn.execute("UPDATE paper_trades SET status='CLOSED',exit_price=?,exit_time=?,pnl=?,reason=? WHERE id=?",
                             (exit_price,now,pnl,reason,t["id"]))
                closed.append({"id":t["id"],"reason":reason,"exit_price":exit_price,"pnl":pnl})
        return {"checked":len(rows),"closed":closed}

@app.get("/api/paper/stats")
async def paper_stats():
    with paper_conn() as conn:
        rows=conn.execute("SELECT * FROM paper_trades ORDER BY id DESC").fetchall()
    closed=[dict(x) for x in rows if x["status"]=="CLOSED"]
    wins=sum(1 for x in closed if (x["pnl"] or 0)>0)
    losses=sum(1 for x in closed if (x["pnl"] or 0)<=0)
    pnl=sum((x["pnl"] or 0) for x in closed)
    return {"total":len(rows),"open":sum(1 for x in rows if x["status"]=="OPEN"),"closed":len(closed),"wins":wins,"losses":losses,"win_rate":round(wins/len(closed)*100,2) if closed else None,"net_pnl":round(pnl,8),"trades":[dict(x) for x in rows[:100]]}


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
