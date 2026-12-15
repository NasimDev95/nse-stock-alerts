import os
import sys
import json
import time
import argparse
from datetime import datetime
from io import StringIO
import pytz
import requests
import pandas as pd
import yfinance as yf

# ==============================================================================
# CONFIGURATION
# ==============================================================================
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

# Apne existing shares yahan add karein (NSE symbols ke aage '.NS' lagayein)
# Ya GitHub Secret / env var PORTFOLIO_STOCKS="DHAMPURSUG.NS,JPL.NS,PCJEWELLER.NS" set karein
DEFAULT_HOLDINGS = []

MAX_PRICE_LIMIT = 500.0            # Share price ₹500 se kam hona chahiye
MIN_GAIN_PCT = 3.0                 # Kam se kam +3% up hona chahiye
HOLDING_DROP_PCT = -2.0            # Existing share -2% ya usse zyada down ho

# Established & High-Growth Quality Filters
MIN_MARKET_CAP_INR = 1_000 * 1e7   # Minimum ₹1,000 Crore Market Cap
MIN_AVG_VOLUME = 50_000            # Minimum 50,000 daily volume
MAX_PE_RATIO = 30.0                # PE Ratio < 30
MIN_ROE = 0.25                     # ROE > 25% (0.25)
MIN_PROFIT_GROWTH = 0.50           # Profit Growth > 50% (0.50)
MIN_SALES_GROWTH = 0.50            # Sales Growth > 50% (0.50)

BATCH_SIZE = 150
IST = pytz.timezone("Asia/Kolkata")
NSE_EQUITY_CSV = "https://archives.nseindia.com/content/equities/EQUITY_L.csv"


def get_holdings() -> list[str]:
    """Load user's existing shares from portfolio.json, env var, or DEFAULT_HOLDINGS."""
    if os.path.exists("portfolio.json"):
        try:
            with open("portfolio.json", "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list) and data:
                    return [s.strip().upper() for s in data if s.strip()]
        except Exception as e:
            print(f"[WARN] Could not read portfolio.json: {e}")

    env_stocks = os.getenv("PORTFOLIO_STOCKS", "").strip()
    if env_stocks:
        return [s.strip().upper() for s in env_stocks.split(",") if s.strip()]

    return DEFAULT_HOLDINGS


def is_market_open() -> bool:
    """Check if current IST time is within Indian stock market hours (Mon-Fri, 9:15 - 15:35)."""
    now = datetime.now(IST)
    if now.weekday() >= 5:
        return False
    market_start = now.replace(hour=9, minute=15, second=0, microsecond=0)
    market_end = now.replace(hour=15, minute=35, second=0, microsecond=0)
    return market_start <= now <= market_end


def send_telegram_message(message: str) -> bool:
    """Send a formatted HTML message to Telegram."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("[WARN] TELEGRAM_BOT_TOKEN ya TELEGRAM_CHAT_ID set nahi hai. Console output:")
        print(message)
        return False

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        resp = requests.post(url, json=payload, timeout=15)
        if resp.status_code == 200:
            return True
        print(f"[ERROR] Telegram API error {resp.status_code}: {resp.text}")
        return False
    except Exception as e:
        print(f"[ERROR] Telegram request failed: {e}")
        return False


def load_alert_history() -> dict:
    """Load today's sent alerts to avoid duplicate spam."""
    today_str = datetime.now(IST).strftime("%Y-%m-%d")
    history_file = "alert_history.json"
    if os.path.exists(history_file):
        try:
            with open(history_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                if data.get("date") == today_str:
                    return data
        except Exception:
            pass
    return {"date": today_str, "gainers": [], "holdings_down": []}


def save_alert_history(history: dict) -> None:
    """Save today's sent alerts."""
    try:
        with open("alert_history.json", "w", encoding="utf-8") as f:
            json.dump(history, f, indent=2)
    except Exception as e:
        print(f"[WARN] Could not save alert_history.json: {e}")


def fetch_nse_symbols() -> list[str]:
    """Fetch all active NSE equity symbols with .NS suffix."""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    }
    try:
        resp = requests.get(NSE_EQUITY_CSV, headers=headers, timeout=20)
        resp.raise_for_status()
        df = pd.read_csv(StringIO(resp.text))
        df.columns = [c.strip() for c in df.columns]
        if "SERIES" in df.columns:
            df = df[df["SERIES"].astype(str).str.strip() == "EQ"]
        symbols = [f"{str(sym).strip()}.NS" for sym in df["SYMBOL"].dropna().unique()]
        print(f"[INFO] Loaded {len(symbols)} NSE equity symbols.")
        return symbols
    except Exception as e:
        print(f"[ERROR] Failed to fetch NSE equity list: {e}")
        return []


def extract_price_volume_change(df_ticker: pd.DataFrame) -> tuple[float | None, float | None, float]:
    """Extract latest price, daily % change, and latest volume from a 5d yfinance DataFrame."""
    if df_ticker is None or df_ticker.empty or "Close" not in df_ticker.columns:
        return None, None, 0.0
    closes = df_ticker["Close"].dropna()
    if len(closes) < 2:
        return None, None, 0.0
    prev_close = float(closes.iloc[-2])
    curr_price = float(closes.iloc[-1])
    if prev_close <= 0:
        return None, None, 0.0
    pct_change = ((curr_price - prev_close) / prev_close) * 100.0
    vol = 0.0
    if "Volume" in df_ticker.columns:
        vols = df_ticker["Volume"].dropna()
        if len(vols) >= 1:
            vol = float(vols.iloc[-1])
    return curr_price, pct_change, vol


def compute_yoy_growth(stmt: pd.DataFrame | None, row_names: list[str]) -> float | None:
    """Compute YoY growth ratio (e.g. 0.55 for +55%) from annual income statement."""
    if stmt is None or stmt.empty:
        return None
    for row_name in row_names:
        if row_name in stmt.index:
            vals = stmt.loc[row_name].dropna()
            if len(vals) >= 2:
                curr_val = float(vals.iloc[0])
                prev_val = float(vals.iloc[1])
                if prev_val > 0:
                    return (curr_val - prev_val) / prev_val
    return None


def evaluate_trusty_stock(symbol: str) -> tuple[bool, dict]:
    """
    Check all established + high-growth quality filters:
      1. Market Cap >= ₹1,000 Cr
      2. Average Volume >= 50,000
      3. Last 1 Year Profitable (TTM or Annual Net Income > 0)
      4. PE Ratio < 30 (0 < PE < 30)
      5. ROE > 25%
      6. EPS > 0 (Positive)
      7. Profit Growth > 50%
      8. Sales Growth > 50%
    """
    try:
        ticker = yf.Ticker(symbol)
        info = ticker.info or {}

        # 1. Market Cap filter
        mcap = info.get("marketCap") or 0
        if mcap < MIN_MARKET_CAP_INR:
            return False, {"reason": f"Low Market Cap (₹{mcap / 1e7:.0f} Cr)"}

        # 2. Liquidity / Volume filter
        avg_vol = info.get("averageVolume") or info.get("volume") or 0
        if avg_vol < MIN_AVG_VOLUME:
            return False, {"reason": f"Low Volume ({avg_vol})"}

        # 3. PE Ratio < 30
        pe = info.get("trailingPE")
        if not isinstance(pe, (int, float)) or pe <= 0 or pe >= MAX_PE_RATIO:
            return False, {"reason": f"PE Ratio ({pe}) not in (0, {MAX_PE_RATIO})"}

        # 4. ROE > 25%
        roe = info.get("returnOnEquity")
        if not isinstance(roe, (int, float)) or roe <= MIN_ROE:
            roe_disp = f"{roe * 100:.1f}%" if isinstance(roe, (int, float)) else "N/A"
            return False, {"reason": f"ROE ({roe_disp}) <= 25%"}

        # 5. EPS > 0 (Positive)
        eps = info.get("trailingEps")
        if not isinstance(eps, (int, float)) or eps <= 0:
            return False, {"reason": f"EPS ({eps}) not positive"}

        # 6. 1-Year Profitability check (TTM preferred, fallback to Annual)
        net_profit_cr = None
        profit_label = "1Y Profit"
        q_stmt = ticker.quarterly_income_stmt
        a_stmt = ticker.income_stmt

        profit_rows = ["Net Income", "Net Income Common Stockholders", "Net Income Continuous Operations"]
        if q_stmt is not None and not q_stmt.empty:
            for row_name in profit_rows:
                if row_name in q_stmt.index:
                    vals = q_stmt.loc[row_name].dropna().iloc[:4]
                    if len(vals) >= 2:
                        net_profit_cr = float(vals.sum()) / 1e7
                        profit_label = "TTM Profit"
                        break

        if net_profit_cr is None and a_stmt is not None and not a_stmt.empty:
            for row_name in profit_rows:
                if row_name in a_stmt.index:
                    vals = a_stmt.loc[row_name].dropna()
                    if len(vals) >= 1:
                        net_profit_cr = float(vals.iloc[0]) / 1e7
                        profit_label = "Annual Profit"
                        break

        if net_profit_cr is None or net_profit_cr <= 0:
            return False, {"reason": "Not profitable in last 1Y"}

        # 7. Profit Growth > 50%
        profit_growth = info.get("earningsGrowth")
        if not isinstance(profit_growth, (int, float)):
            profit_growth = info.get("earningsQuarterlyGrowth")
        if not isinstance(profit_growth, (int, float)):
            profit_growth = compute_yoy_growth(a_stmt, profit_rows)

        if not isinstance(profit_growth, (int, float)) or profit_growth <= MIN_PROFIT_GROWTH:
            pg_disp = f"{profit_growth * 100:.1f}%" if isinstance(profit_growth, (int, float)) else "N/A"
            return False, {"reason": f"Profit Growth ({pg_disp}) <= 50%"}

        # 8. Sales Growth > 50%
        sales_growth = info.get("revenueGrowth")
        if not isinstance(sales_growth, (int, float)):
            sales_growth = compute_yoy_growth(a_stmt, ["Total Revenue", "Operating Revenue", "Revenue"])

        if not isinstance(sales_growth, (int, float)) or sales_growth <= MIN_SALES_GROWTH:
            sg_disp = f"{sales_growth * 100:.1f}%" if isinstance(sales_growth, (int, float)) else "N/A"
            return False, {"reason": f"Sales Growth ({sg_disp}) <= 50%"}

        high_52 = info.get("fiftyTwoWeekHigh")
        low_52 = info.get("fiftyTwoWeekLow")
        range_52 = (
            f"₹{low_52:.1f} - ₹{high_52:.1f}"
            if isinstance(low_52, (int, float)) and isinstance(high_52, (int, float))
            else "N/A"
        )

        details = {
            "name": info.get("shortName") or symbol.replace(".NS", ""),
            "sector": info.get("sector") or "N/A",
            "mcap_cr": mcap / 1e7,
            "profit_label": profit_label,
            "profit_cr": net_profit_cr,
            "pe": f"{pe:.1f}",
            "roe": f"{roe * 100:.1f}%",
            "eps": f"₹{eps:.2f}",
            "profit_growth": f"+{profit_growth * 100:.1f}%",
            "sales_growth": f"+{sales_growth * 100:.1f}%",
            "range_52": range_52,
        }
        return True, details
    except Exception as e:
        return False, {"reason": f"Error: {e}"}


def check_holdings(holdings: list[str], history: dict) -> None:
    """Rule 2: Alert if any existing share is down by >= 2%."""
    if not holdings:
        print("[INFO] Koi existing shares configured nahi hain. Portfolio check skipped.")
        return

    print(f"[INFO] Checking {len(holdings)} existing holdings...")
    try:
        data = yf.download(
            holdings,
            period="5d",
            interval="1d",
            group_by="ticker",
            progress=False,
            threads=True,
        )
    except Exception as e:
        print(f"[ERROR] Failed to download holdings data: {e}")
        return

    alerts = []
    for sym in holdings:
        if sym in history["holdings_down"]:
            continue

        df_sym = data if len(holdings) == 1 else data.get(sym)
        curr_price, pct_change, _ = extract_price_volume_change(df_sym)
        if curr_price is None:
            continue

        if pct_change <= HOLDING_DROP_PCT:
            clean_name = sym.replace(".NS", "").replace(".BO", "")
            alerts.append(
                f"• <b>{clean_name}</b>: ₹{curr_price:.2f} (<b>{pct_change:.2f}%</b>) | "
                f"<a href=\"https://www.screener.in/company/{clean_name}/\">Details</a>"
            )
            history["holdings_down"].append(sym)

    if alerts:
        now_str = datetime.now(IST).strftime("%d %b %Y, %I:%M %p IST")
        msg = (
            f"🚨 <b>PORTFOLIO DOWN ALERT (-2%+)</b>\n"
            f"🕒 {now_str}\n\n"
            + "\n".join(alerts)
        )
        send_telegram_message(msg)


def scan_market_gainers(symbols: list[str], history: dict) -> None:
    """Rule 1: Find trusty high-growth NSE stocks < ₹500, >= +3% up, and 1Y profitable."""
    if not symbols:
        return

    candidates = []
    total = len(symbols)
    print(f"[INFO] Scanning {total} NSE stocks for < ₹{MAX_PRICE_LIMIT} & >= +{MIN_GAIN_PCT}%...")

    for i in range(0, total, BATCH_SIZE):
        batch = symbols[i : i + BATCH_SIZE]
        try:
            data = yf.download(
                batch,
                period="5d",
                interval="1d",
                group_by="ticker",
                progress=False,
                threads=True,
            )
            for sym in batch:
                if sym in history["gainers"]:
                    continue
                df_sym = data if len(batch) == 1 else data.get(sym)
                curr_price, pct_change, vol = extract_price_volume_change(df_sym)
                if curr_price is None:
                    continue
                if curr_price < MAX_PRICE_LIMIT and pct_change >= MIN_GAIN_PCT and vol >= MIN_AVG_VOLUME:
                    candidates.append((sym, curr_price, pct_change))
        except Exception as e:
            print(f"[WARN] Batch {i}-{i+BATCH_SIZE} error: {e}")
        time.sleep(0.3)

    print(f"[INFO] Found {len(candidates)} price/gain/volume candidates. Checking fundamentals...")

    qualified_alerts = []
    for sym, curr_price, pct_change in candidates:
        ok, info = evaluate_trusty_stock(sym)
        if ok:
            clean_name = sym.replace(".NS", "")
            qualified_alerts.append(
                f"📌 <b>{clean_name}</b> ({info['name']})\n"
                f"   • Price: <b>₹{curr_price:.2f}</b> (<b>+{pct_change:.2f}%</b>)\n"
                f"   • Sector: {info['sector']} | MCap: ₹{info['mcap_cr']:,.0f} Cr\n"
                f"   • PE: {info['pe']} | ROE: {info['roe']} | EPS: {info['eps']}\n"
                f"   • Profit Growth: <b>{info['profit_growth']}</b> | Sales Growth: <b>{info['sales_growth']}</b>\n"
                f"   • {info['profit_label']}: ₹{info['profit_cr']:,.1f} Cr | 52W: {info['range_52']}\n"
                f"   • <a href=\"https://www.screener.in/company/{clean_name}/\">View Fundamentals on Screener</a>"
            )
            history["gainers"].append(sym)
        else:
            print(f"[SKIP] {sym} (+{pct_change:.2f}%, ₹{curr_price:.2f}) -> {info.get('reason')}")

    if qualified_alerts:
        now_str = datetime.now(IST).strftime("%d %b %Y, %I:%M %p IST")
        chunk_size = 7
        for idx in range(0, len(qualified_alerts), chunk_size):
            chunk = qualified_alerts[idx : idx + chunk_size]
            msg = (
                f"📈 <b>HIGH-GROWTH TRUSTY GAINER ALERT (&lt; ₹{int(MAX_PRICE_LIMIT)}, +{int(MIN_GAIN_PCT)}%+)</b>\n"
                f"🕒 {now_str}\n\n"
                + "\n\n".join(chunk)
            )
            send_telegram_message(msg)


def main():
    parser = argparse.ArgumentParser(description="NSE Stock Alert Bot with Telegram Notifications")
    parser.add_argument("--force", action="store_true", help="Market hours check bypass karein (testing ke liye)")
    parser.add_argument("--test-telegram", action="store_true", help="Sirf Telegram test message bhejein")
    args = parser.parse_args()

    if args.test_telegram:
        ok = send_telegram_message("✅ <b>Test Successful!</b> Aapka High-Growth Stock Alert Bot Telegram se connect ho gaya hai.")
        sys.exit(0 if ok else 1)

    if not args.force and not is_market_open():
        print("[INFO] Abhi Indian stock market band hai (9:15 AM - 3:35 PM IST, Mon-Fri). Exiting.")
        return

    history = load_alert_history()
    holdings = get_holdings()

    check_holdings(holdings, history)
    symbols = fetch_nse_symbols()
    scan_market_gainers(symbols, history)

    save_alert_history(history)
    print("[DONE] Scan complete.")


if __name__ == "__main__":
    main()
