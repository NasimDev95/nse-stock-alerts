# Stock Market Telegram Alert System — Setup Guide

Yeh system 2 kaam automatic karta hai:
1. **New Gainers Scanner:** NSE ke saare stocks check karta hai jo **₹500 se kam** hain, **+3% ya zyada up** hain, aur **last 1 year me profitable** rahe hain (TTM / Annual Net Income > 0).
2. **Existing Portfolio Monitor:** Aapke existing shares me se koi bhi **-2% ya zyada down** jaye to turant Telegram alert bhejta hai.

---

## Step 1: Apna Free Telegram Bot Banayein (2 Minutes)

1. Telegram app open karein aur **`@BotFather`** search karke open karein.
2. **`/newbot`** likh kar bhejein.
3. Bot ka naam dein (e.g. `My Stock Alert Bot`) aur username dein jo `bot` par end ho (e.g. `my_nse_alert_bot`).
4. `@BotFather` aapko ek **Bot Token** dega (jaise `123456789:ABCdef...`). Isse save kar lein.
5. Ab apne naye bot ko Telegram par open karke **`Start`** dabayein (ya `Hi` bhejein).
6. Apna **Chat ID** nikalne ke liye `@userinfobot` par jaakar `Start` dabayein — wo aapka numeric **Id** bata dega (e.g. `987654321`).

---

## Step 2: Free 24/7 Cloud Setup (GitHub Actions — Laptop Band Ho Tab Bhi Chalega)

1. [GitHub.com](https://github.com/) par ek free **Private Repository** banayein (e.g. `nse-stock-alerts`).
2. Us repo me `stock_alert_bot.py` upload karein.
3. Repo me ek folder path banayein `.github/workflows/stock_alert.yml` aur usme `stock_alert_workflow.yml` ka content paste karke commit kar dein.
4. Repo ke **Settings → Secrets and variables → Actions → New repository secret** me jaakar yeh 3 secrets add karein:
   - `TELEGRAM_BOT_TOKEN` → Aapka BotFather token
   - `TELEGRAM_CHAT_ID` → Aapka numeric Chat ID
   - `PORTFOLIO_STOCKS` → Aapke existing shares comma-separated `.NS` format me, jaise: `RELIANCE.NS,TCS.NS,TATAMOTORS.NS`
5. **Actions** tab me jaakar **NSE Stock Alert Bot → Run workflow** par click karke ek baar test kar lein!

*(Note: GitHub Actions market hours me har 15 minute me automatic chalega aur ek hi din me same stock ka duplicate alert nahi bhejega.)*

---

## Option B: Apne Laptop / PC par Chalana Ho To

```bash
pip install yfinance pandas requests pytz

export TELEGRAM_BOT_TOKEN="YOUR_BOT_TOKEN"
export TELEGRAM_CHAT_ID="YOUR_CHAT_ID"
export PORTFOLIO_STOCKS="RELIANCE.NS,TCS.NS,INFY.NS"

# Telegram connection test karne ke liye:
python stock_alert_bot.py --test-telegram

# Market hours ke baad bhi scan test karne ke liye:
python stock_alert_bot.py --force
```
