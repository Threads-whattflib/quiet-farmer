"""
MAX 每日純刷發票機器人. 支援多帳戶.
同 BitoPro 版模式: 每帳戶每天一筆 USDT/TWD taker 市價單, 奇偶配對(奇買偶賣), USDT 部位長期歸零.

發票規則: 當日手續費加總 >= 0.5 TWD 四捨五入開 1 元可兌獎發票.
費率: MAX taker 0.16%. 買 325 TWD fee = 325*0.0016 = 0.52 TWD, 與價格無關(quote 計價換算成 base 下單, fee 抵銷價格項).
賣 10 USDT(現價 ~32 TWD, ~320 TWD)fee ~0.512 TWD ✓ — 與 BitoPro (260 TWD / 8 USDT, taker 0.2%) 同一套安全邊際, 依 MAX 費率較低等比放大.
同 BitoPro 邏輯: 下單後輪詢 /api/v2/trades/my 讀真實成交 fee+滑點(fetch_fill), TAKER 只作下單前估算/查無成交時的頂替值.

用法:
  max_daily_invoice.py           # dry-run, 只印不下單, 不寫 state
  max_daily_invoice.py --live    # 真下單

max.env 格式 (同目錄):
  MAX_API_KEY=xxx             # 帳戶 "main"
  MAX_API_SECRET=xxx
  MAX_API_KEY_ALICE=yyy       # 額外帳戶, 名字任取
  MAX_API_SECRET_ALICE=yyy
  TG_BOT_TOKEN=... TG_CHAT_ID=... DISCORD_BOT_TOKEN=... DISCORD_CHAN_ID=... 可留空

每帳戶獨立: 各自奇偶計數、各自 dedup; 單帳戶失敗不影響其他帳戶.
排程: cron 每日 23:02 UTC+8 (錯開 bitopro_daily_invoice.py 23:05)
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
import sys
import time
from datetime import datetime, timezone, timedelta

import requests

BASE = "https://max-api.maicoin.com"
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "invoice_state.json")

PAIR = "usdttwd"
BUY_TWD = 325           # quote(TWD) 換算下單, fee = BUY_TWD*TAKER 與價格無關, 恆 0.52
SELL_USDT = 10           # base(USDT), fee 隨價格浮動, 現價 ~32 時 ~0.512
THRESHOLD_TWD = 0.5
TAKER = 0.0016           # MAX taker 費率(BitoPro 0.002 的 0.8 倍, 上面兩個量已等比放大 1.25x 對齊)
LOW_TWD_DAYS = 5


def _load_env_file():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "max.env")
    if not os.path.exists(p):
        return
    with open(p) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


_load_env_file()

TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "")
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "")
DISCORD_BOT_TOKEN = os.environ.get("DISCORD_BOT_TOKEN", "")
DISCORD_CHAN_ID = os.environ.get("DISCORD_CHAN_ID", "")

TZ8 = timezone(timedelta(hours=8))


def _log(msg):
    print(f"[{datetime.now(TZ8).strftime('%H:%M:%S')}] {msg}")


def send_telegram(msg):
    if not (TG_BOT_TOKEN and TG_CHAT_ID):
        return
    for attempt in (1, 2):
        try:
            requests.post(
                f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage",
                json={"chat_id": TG_CHAT_ID, "text": msg}, timeout=10,
            ).raise_for_status()
            return
        except Exception as e:
            _log(f"[WARN] TG 推播 attempt{attempt} fail: {e}")
            if attempt == 1:
                time.sleep(2)


def send_discord(msg):
    if not (DISCORD_BOT_TOKEN and DISCORD_CHAN_ID):
        return
    for attempt in (1, 2):
        try:
            requests.post(
                f"https://discord.com/api/v10/channels/{DISCORD_CHAN_ID}/messages",
                headers={"Authorization": f"Bot {DISCORD_BOT_TOKEN}"},
                json={"content": msg}, timeout=10,
            ).raise_for_status()
            return
        except Exception as e:
            _log(f"[WARN] DC 推播 attempt{attempt} fail: {e}")
            if attempt == 1:
                time.sleep(2)


def load_accounts():
    """裸 MAX_API_KEY = 帳戶 main; MAX_API_KEY_<NAME> = 額外帳戶."""
    env = os.environ
    accts = []
    if env.get("MAX_API_KEY") and env.get("MAX_API_SECRET"):
        accts.append({"name": "main", "key": env["MAX_API_KEY"], "secret": env["MAX_API_SECRET"]})
    for k in sorted(env):
        if k.startswith("MAX_API_KEY_") and env.get(f"MAX_API_SECRET_{k[12:]}"):
            name = k[12:]
            accts.append({"name": name.lower(), "key": env[k],
                          "secret": env[f"MAX_API_SECRET_{name}"]})
    return accts


def today_key():
    return datetime.now(TZ8).strftime("%Y-%m-%d")


def load_state():
    if not os.path.exists(STATE_FILE):
        return {"accounts": {}}
    with open(STATE_FILE) as f:
        s = json.load(f)
    if "accounts" not in s:
        s = {"accounts": {"main": s}}  # 舊單帳戶格式自動搬移
    return s


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)


# ---------------- MAX API ----------------

def _private(acct, method, path, params=None):
    params = dict(params or {})
    payload = {"path": path, "nonce": int(time.time() * 1000), **params}
    encoded = base64.b64encode(json.dumps(payload).encode()).decode()
    sig = hmac.new(acct["secret"].encode(), encoded.encode(), hashlib.sha256).hexdigest()
    headers = {
        "X-MAX-ACCESSKEY": acct["key"],
        "X-MAX-PAYLOAD": encoded,
        "X-MAX-SIGNATURE": sig,
    }
    attempts = 2 if method == "GET" else 1
    for attempt in range(1, attempts + 1):
        try:
            if method == "GET":
                r = requests.get(BASE + path, headers=headers, params=payload, timeout=10)
            else:
                r = requests.post(BASE + path, headers=headers, json=payload, timeout=10)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            _log(f"[WARN] {method} {path} attempt{attempt} fail: {e}")
            if attempt == attempts:
                raise
            time.sleep(2)


def ticker_last(market):
    r = requests.get(f"{BASE}/api/v2/tickers/{market}", timeout=10)
    r.raise_for_status()
    return float(r.json()["last"])


def market_order(acct, market, side, volume, live):
    """market 市價單. volume = base currency 數量(MAX 市價單固定用 volume, 非 funds). 回完整 order dict(含 id)."""
    if not live:
        _log(f"[DRY] [{acct['name']}] {market} {side} market volume={volume}")
        return {"dry": True}
    return _private(acct, "POST", "/api/v2/orders", {
        "market": market, "side": side, "volume": str(volume), "ord_type": "market",
    })


def fetch_fill(acct, order_id, mid_before):
    """
    抓成交回報: 實際 fee(換算 TWD) + 滑點. 輪詢最多 10s.
    /api/v2/trades/my 的 order_id 查詢參數不保證伺服器端過濾, 一律客端比對 order_id.
    單已成交, 這裡任何失敗都不能拖垮流程 -> 回 (None, None) 用估算頂替.
    """
    try:
        matched = []
        for _ in range(5):
            trades = _private(acct, "GET", "/api/v2/trades/my", {"market": PAIR, "limit": 20})
            matched = [t for t in trades if t.get("order_id") == order_id]
            if matched:
                break
            time.sleep(2)
        if not matched:
            return None, None
        fee_twd = funds = volume = 0.0
        for t in matched:
            fee, price = float(t.get("fee", 0)), float(t.get("price", 0))
            cur = (t.get("fee_currency") or "twd").lower()
            fee_twd += fee if cur == "twd" else fee * price
            funds += float(t.get("funds", 0))
            volume += float(t.get("volume", 0))
        avg_px = funds / volume if volume else None
        slip_pct = (avg_px - mid_before) / mid_before * 100 if (avg_px and mid_before) else None
        return fee_twd, slip_pct
    except Exception as e:
        _log(f"[{acct['name']}] [WARN] 抓成交回報失敗(不影響已成交): {e}")
        return None, None


def _is_balance_error(text):
    text = (text or "").lower()
    return "insufficient" in text or "balance" in text or "餘額不足" in text


def _get_balance(acct, currency):
    try:
        r = _private(acct, "GET", f"/api/v2/members/accounts/{currency}")
        return float(r.get("balance", 0))
    except Exception as e:
        _log(f"[{acct['name']}] [WARN] 查 {currency.upper()} 餘額失敗(不影響下單): {e}")
        return None


def get_twd_balance(acct):
    return _get_balance(acct, "twd")


def get_usdt_balance(acct):
    return _get_balance(acct, "usdt")


# ---------------- 狀態機(同 BitoPro 版, 奇偶配對) ----------------

def run_account(acct, ast, live):
    tag = f"[{acct['name']}]"
    count = ast.get("trade_count", 0) + 1
    action = "buy" if count % 2 == 1 else "sell"

    if action == "sell":
        usdt = get_usdt_balance(acct)
        if usdt is None or usdt < SELL_USDT:
            action = "buy"
            _log(f"{tag} USDT 餘額不足 {SELL_USDT} (有 {usdt}), 本次改 buy")
    elif action == "buy":
        twd = get_twd_balance(acct)
        if twd is not None and twd < BUY_TWD:
            usdt = get_usdt_balance(acct)
            if usdt is not None and usdt >= SELL_USDT:
                action = "sell"
                _log(f"{tag} TWD 餘額不足 {BUY_TWD} (有 {twd}), 本次改 sell")

    price = None
    try:
        price = ticker_last(PAIR)
    except Exception as e:
        _log(f"{tag} [WARN] 查現價失敗(不影響下單, 只影響 fee 估算): {e}")

    if action == "buy":
        volume = round(BUY_TWD / price, 4) if price else round(BUY_TWD / 32, 4)
        est_fee = BUY_TWD * TAKER
    else:
        volume = SELL_USDT
        est_fee = SELL_USDT * (price or 32) * TAKER

    ok, err, fee_real, slip = False, None, None, None
    try:
        resp = market_order(acct, PAIR, action, volume, live)
        ok = True
        order_id = resp.get("id") if live else None
        if live and order_id:
            fee_real, slip = fetch_fill(acct, order_id, price)
    except requests.HTTPError as e:
        try:
            err = e.response.json().get("error", {}).get("message") or e.response.text
        except Exception:
            err = str(e)
    except Exception as e:
        err = str(e)

    fee = fee_real if fee_real is not None else (est_fee if ok else 0.0)
    passed = fee >= THRESHOLD_TWD
    if passed and live:
        ast["invoices"] = ast.get("invoices", 0) + 1

    if ok:
        slip_txt = f", slip {slip:+.3f}%" if slip is not None else ""
        _log(f"{tag} {action} {volume}{'USDT' if action=='sell' else ' (~'+str(BUY_TWD)+'TWD)'} "
             f"fee~{fee:.3f} TWD{slip_txt} -> {'PASS' if passed else 'FAIL'}")
        ast["trade_count"] = count
    else:
        _log(f"{tag} [ERR] 下單失敗{'(疑似餘額不足)' if _is_balance_error(err) else ''}: {err}")

    twd_balance = get_twd_balance(acct)
    low_twd = twd_balance is not None and twd_balance < BUY_TWD * LOW_TWD_DAYS

    return {
        "name": acct["name"], "action": action, "volume": volume,
        "ok": ok, "err": err, "fee": fee, "slip": slip, "passed": passed,
        "twd_balance": twd_balance, "low_twd": low_twd,
    }


def _balance_note(err):
    return "（疑似餘額不足）" if _is_balance_error(err) else f"（{err[:60]}）" if err else ""


def build_summary_message(today, results, live):
    prefix = "" if live else "[測試模式,未真下單] "
    lines = [f"📋 {prefix}MAX 每日發票摘要 {today}", ""]
    for r in results:
        lines.append(f"👤 帳戶：{r['name']}")
        amt = f"{BUY_TWD} TWD" if r["action"] == "buy" else f"{SELL_USDT} USDT"
        slip_txt = f", 滑點 {r['slip']:+.3f}%" if r.get("slip") is not None else ""
        lines.append(f"  🔄 USDT/TWD {r['action']} {amt}, fee~{r['fee']:.3f} TWD{slip_txt}")
        if r["passed"]:
            lines.append("  ✅ 今天發票條件達成")
        elif r["ok"]:
            lines.append("  ❌ 手續費不足 0.5, 請手動補一筆")
        else:
            lines.append(f"  ❌ 下單失敗{_balance_note(r['err'])}")
        if r["low_twd"]:
            lines.append(f"  ⚠️ TWD 餘額剩 {r['twd_balance']:.0f}, 不夠 {LOW_TWD_DAYS} 天, 請補入金")
        lines.append("")
    return "\n".join(lines).strip()


def run(live, send=True):
    """send=False 時不自己推播, 回傳摘要字串給合併 runner (daily_invoice_run.py) 統一發."""
    accounts = load_accounts()
    if not accounts:
        sys.exit("[ERR] max.env 無任何帳戶 (MAX_API_KEY / MAX_API_KEY_<NAME>)")

    state = load_state()
    today = today_key()
    _log(f"帳戶: {', '.join(a['name'] for a in accounts)}")

    results = []
    for acct in accounts:
        ast = state["accounts"].setdefault(acct["name"], {"last_run_day": None, "trade_count": 0})
        if ast.get("last_run_day") == today:
            _log(f"[{acct['name']}] SKIP: {today} 已跑過")
            continue
        results.append(run_account(acct, ast, live))
        ast["last_run_day"] = today
        if live:
            save_state(state)

    if not results:
        return None
    msg = build_summary_message(today, results, live)
    if send:
        send_telegram(msg)
        send_discord(msg)
    return msg


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="真下單 (預設 dry-run)")
    args = ap.parse_args()
    run(args.live)
