import os
import sys
import json
import time
import argparse
from datetime import datetime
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
# Ya environment variable PORTFOLIO_STOCKS="RELIANCE.NS,TCS.NS" set karein
DEFAULT_HOLDINGS = [
    # "RELIANCE.NS",
    # "TCS.NS",
    # "INFY.NS",
    # "HDFCBANK.NS",
]

MAX_PRICE_LIMIT = 500.0          # Share price ₹500 se kam hona chahiye
MIN_GAIN_PCT = 3.0               # Kam se kam +3% up hona chahiye
HOLDING_DROP_PCT = -2.0          # Existing share -2% ya usse zyada down ho
BATCH_SIZE = 150                 # Ek baar me kitne stocks fetch karne hain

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
    if now.weekday() >= 5:  # Saturday = 5, Sunday = 6
        return False
    market_start = now.replace(hour=9, minute=15, second=0, microsecond=0)
    market_end = now.replace(hour=15, minute=35, second=0, microsecond=0)
    return market_start <= now <= market_end


def send_telegram_message(message: str) -> bool:
    """Send a formatted message to Telegram."""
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
        from io import StringIO
        df = pd.read_csv(StringIO(resp.text))
        # Filter only EQ series (regular equities)
        if " SERIES" in df.columns:
            df.columns = [c.strip() for c in df.columns]
        if "SERIES" in df.columns:
            df = df[df["SERIES"].astype(str).str.strip() == "EQ"]
        symbols = [f"{str(sym).strip()}.NS" for sym in df["SYMBOL"].dropna().unique()]
        print(f"[INFO] Loaded {len(symbols)} NSE equity symbols.")
        return symbols
    except Exception as e:
        print(f"[ERROR] Failed to fetch NSE equity list: {e}")
        return []


def is_profitable_last_1y(symbol: str) -> tuple[bool, str]:
    """
    Check if the company was profitable in the last 1 year.
    Priority 1: Sum of last 4 quarters Net Income (TTM).
    Priority 2: Latest Annual Net Income.
    """
    try:
        ticker = yf.Ticker(symbol)

        # 1. Try Quarterly Income Statement (TTM = last 4 quarters)
        q_stmt = ticker.quarterly_income_stmt
        if q_stmt is not None and not q_stmt.empty:
            for row_name in ["Net Income", "Net Income Common Stockholders", "Net Income Continuous Operations"]:
                if row_name in q_stmt.index:
                    vals = q_stmt.loc[row_name].dropna().iloc[:4]
                    if len(vals) >= 2:
                        ttm_profit = float(vals.sum())
                        return ttm_profit > 0, f"TTM Net Profit: ₹{ttm_profit / 1e7:.2f} Cr"

        # 2. Fallback to Annual Income Statement
        a_stmt = ticker.income_stmt
        if a_stmt is not None and not a_stmt.empty:
            for row_name in ["Net Income", "Net Income Common Stockholders", "Net Income Continuous Operations"]:
                if row_name in a_stmt.index:
                    vals = a_stmt.loc[row_name].dropna()
                    if len(vals) >= 1:
                        annual_profit = float(vals.iloc[0])
                        return annual_profit > 0, f"Annual Net Profit: ₹{annual_profit / 1e7:.2f} Cr"

        return False, "Financials unavailable"
    except Exception as e:
        return False, f"Error checking profit: {e}"


def extract_price_and_change(df_ticker: pd.DataFrame) -> tuple[float | None, float | None]:
    """Extract latest price and daily % change from a 5d yfinance DataFrame."""
    if df_ticker is None or df_ticker.empty or "Close" not in df_ticker.columns:
        return None, None
    closes = df_ticker["Close"].dropna()
    if len(closes) < 2:
        return None, None
    prev_close = float(closes.iloc[-2])
    curr_price = float(closes.iloc[-1])
    if prev_close <= 0:
        return None, None
    pct_change = ((curr_price - prev_close) / prev_close) * 100.0
    return curr_price, pct_change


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
        curr_price, pct_change = extract_price_and_change(df_sym)
        if curr_price is None:
            continue

        if pct_change <= HOLDING_DROP_PCT:
            clean_name = sym.replace(".NS", "")
            alerts.append(
                f"• <b>{clean_name}</b>: ₹{curr_price:.2f} (<b>{pct_change:.2f}%</b>)"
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
    """Rule 1: Find NSE stocks < ₹500, >= +3% up, and profitable in last 1 year."""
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
                curr_price, pct_change = extract_price_and_change(df_sym)
                if curr_price is None:
                    continue
                if curr_price < MAX_PRICE_LIMIT and pct_change >= MIN_GAIN_PCT:
                    candidates.append((sym, curr_price, pct_change))
        except Exception as e:
            print(f"[WARN] Batch {i}-{i+BATCH_SIZE} error: {e}")
        time.sleep(0.5)

    print(f"[INFO] Found {len(candidates)} price/gain candidates. Checking 1-year profitability...")

    profitable_alerts = []
    for sym, curr_price, pct_change in candidates:
        profitable, profit_note = is_profitable_last_1y(sym)
        if profitable:
            clean_name = sym.replace(".NS", "")
            profitable_alerts.append(
                f"• <b>{clean_name}</b>: ₹{curr_price:.2f} (<b>+{pct_change:.2f}%</b>)\n"
                f"  └ <i>{profit_note}</i>"
            )
            history["gainers"].append(sym)
        else:
            print(f"[SKIP] {sym} (+{pct_change:.2f}%, ₹{curr_price:.2f}) -> Not profitable ({profit_note})")

    if profitable_alerts:
        # Telegram message length limit ~4096 chars; split if needed
        now_str = datetime.now(IST).strftime("%d %b %Y, %I:%M %p IST")
        chunk_size = 15
        for idx in range(0, len(profitable_alerts), chunk_size):
            chunk = profitable_alerts[idx : idx + chunk_size]
            msg = (
                f"📈 <b>STOCK GAINER ALERT (&lt; ₹{int(MAX_PRICE_LIMIT)}, +{int(MIN_GAIN_PCT)}%+, 1Y Profitable)</b>\n"
                f"🕒 {now_str}\n\n"
                + "\n".join(chunk)
            )
            send_telegram_message(msg)


def main():
    parser = argparse.ArgumentParser(description="NSE Stock Alert Bot with Telegram Notifications")
    parser.add_argument("--force", action="store_true", help="Market hours check bypass karein (testing ke liye)")
    parser.add_argument("--test-telegram", action="store_true", help="Sirf Telegram test message bhejein")
    args = parser.parse_args()

    if args.test_telegram:
        ok = send_telegram_message("✅ <b>Test Successful!</b> Aapka Stock Alert Bot Telegram se connect ho gaya hai.")
        sys.exit(0 if ok else 1)

    if not args.force and not is_market_open():
        print("[INFO] Abhi Indian stock market band hai (9:15 AM - 3:35 PM IST, Mon-Fri). Exiting.")
        print("       Testing ke liye '--force' flag use karein.")
        return

    history = load_alert_history()
    holdings = get_holdings()

    # 1. Existing shares (-2% down) check
    check_holdings(holdings, history)

    # 2. All NSE stocks (< ₹500, +3% up, 1Y profitable) check
    symbols = fetch_nse_symbols()
    scan_market_gainers(symbols, history)

    save_alert_history(history)
    print("[DONE] Scan complete.")


if __name__ == "__main__":
    main()
