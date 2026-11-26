"""
BitoPro 每日純刷發票機器人
支援多帳戶. 每帳戶每天一筆 USDT/TWD taker 市價單, 奇偶配對(奇買偶賣),
USDT 部位長期歸零. 發票規則: 當日手續費加總 >= 0.5 TWD -> 四捨五入開 1 元可兌獎發票.
費率: taker 0.2% (BITO 折抵必須關閉, 否則 0.16% 會低於門檻).
買 260 TWD -> fee ~0.52 ✓ ; 賣 8 USDT (~258 TWD) -> fee ~0.52 ✓

用法:
  bitopro_daily_invoice.py          # dry-run, 只印不下單, 不寫 state
  bitopro_daily_invoice.py --live   # 真下單

bitopro.env 格式 (同目錄):
  # 帳戶 main
  BITOPRO_API_KEY=xxx
  BITOPRO_API_SECRET=xxx
  BITOPRO_EMAIL=xxx                 # GET 認證的 identity 欄位, 必填
  # 額外帳戶, 名字任取
  BITOPRO_API_KEY_ALICE=yyy
  BITOPRO_API_SECRET_ALICE=yyy
  BITOPRO_EMAIL_ALICE=yyy
  TG_BOT_TOKEN=... TG_CHAT_ID=... DISCORD_BOT_TOKEN=... DISCORD_CHAN_ID=...  # 可留空

每帳戶獨立: 各自奇偶計數、各自 dedup; 單帳戶失敗不影響其他帳戶.
排程: cron 每日 23:05 UTC+8 (錯開 max_daily_invoice.py 的 23:02)
"""
import base64
import hashlib
import hmac
import json
import os
import sys
import time
from datetime import datetime, timezone, timedelta

import requests

BASE = "https://api.bitopro.com/v3"
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bitopro_state.json")

PAIR = "usdt_twd"
BUY_TWD = 260                # 市價買: amount = quote(TWD). fee 0.52 >= 0.5
SELL_USDT = 8                # 市價賣: amount = base(USDT). ~258 TWD, fee ~0.52
THRESHOLD_TWD = 0.5          # 當日 fee >= 0.5 -> 四捨五入開 1 元發票
TAKER = 0.002                # BITO 折抵關閉時的 taker 費率, 僅估算用; 實際 fee 讀訂單回報
LOW_TWD_DAYS = 5             # TWD 剩不到這幾天的買單額度就提醒

# ---------------- env ----------------
_env = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bitopro.env")
if os.path.exists(_env):
    for line in open(_env):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "")
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "")
DISCORD_BOT_TOKEN = os.environ.get("DISCORD_BOT_TOKEN", "")
DISCORD_CHAN_ID = os.environ.get("DISCORD_CHAN_ID", "")

TZ8 = timezone(timedelta(hours=8))


def _log(msg):
    print(f"[{datetime.now(TZ8).strftime('%H:%M:%S')}] {msg}")


def load_accounts():
    """裸 BITOPRO_API_KEY = 帳戶 main; BITOPRO_API_KEY_<NAME> = 額外帳戶.
    每帳戶需 KEY + SECRET + EMAIL 三件齊全才收."""
    env = os.environ
    accts = []
    if env.get("BITOPRO_API_KEY") and env.get("BITOPRO_API_SECRET") and env.get("BITOPRO_EMAIL"):
        accts.append({"name": "main", "key": env["BITOPRO_API_KEY"],
                      "secret": env["BITOPRO_API_SECRET"], "email": env["BITOPRO_EMAIL"]})
    for k in sorted(env):
        if k.startswith("BITOPRO_API_KEY_"):
            name = k[16:]
            if env.get(f"BITOPRO_API_SECRET_{name}") and env.get(f"BITOPRO_EMAIL_{name}"):
                accts.append({"name": name.lower(), "key": env[k],
                              "secret": env[f"BITOPRO_API_SECRET_{name}"],
                              "email": env[f"BITOPRO_EMAIL_{name}"]})
    return accts


# ---------------- 通知 (同 max 版 pattern: 重試一次, 失敗只記 log) ----------------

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


# ---------------- state ----------------

def today_key():
    return datetime.now(TZ8).strftime("%Y-%m-%d")


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE) as f:
            s = json.load(f)
        if "accounts" not in s:  # 舊單帳戶格式遷移 -> main
            s = {"accounts": {"main": {"last_run_day": s.get("last_run_day"),
                                       "trade_count": s.get("trade_count", 0)}}}
        return s
    return {"accounts": {}}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)


# ---------------- BitoPro API ----------------
# auth: payload = base64(json body); GET/DELETE 的 body 固定 {identity: email, nonce: ms}
# signature = HMAC-SHA384(payload, secret).hexdigest()

def _headers(acct, payload_b64):
    sig = hmac.new(acct["secret"].encode(), payload_b64.encode(), hashlib.sha384).hexdigest()
    return {"X-BITOPRO-APIKEY": acct["key"], "X-BITOPRO-PAYLOAD": payload_b64,
            "X-BITOPRO-SIGNATURE": sig}


def _private_get(acct, path):
    body = {"identity": acct["email"], "nonce": int(time.time() * 1000)}
    payload = base64.b64encode(json.dumps(body).encode()).decode()
    r = requests.get(f"{BASE}{path}", headers=_headers(acct, payload), timeout=15)
    r.raise_for_status()
    return r.json()


def _private_post(acct, path, body):
    payload = base64.b64encode(json.dumps(body).encode()).decode()
    r = requests.post(f"{BASE}{path}", headers=_headers(acct, payload),
                      json=body, timeout=15)
    r.raise_for_status()
    return r.json()


def get_balance(acct, currency):
    """可用餘額; 查不到回 None (只影響提醒, 不影響下單)."""
    try:
        data = _private_get(acct, "/accounts/balance")
        for b in data.get("data", []):
            if b.get("currency", "").lower() == currency.lower():
                return float(b.get("available", 0))
        return 0.0
    except Exception as e:
        _log(f"[{acct['name']}] [WARN] 查 {currency} 餘額失敗(不影響下單): {e}")
        return None


def get_mid():
    """下單前 order book 中價, 記滑點用. 失敗回 None."""
    try:
        r = requests.get(f"{BASE}/order-book/{PAIR}", timeout=10)
        r.raise_for_status()
        d = r.json()
        return (float(d["asks"][0]["price"]) + float(d["bids"][0]["price"])) / 2
    except Exception as e:
        _log(f"[WARN] 查 order book 失敗: {e}")
        return None


def market_order(acct, action, amount, live):
    """市價單. BUY 的 amount = TWD(quote), SELL 的 amount = USDT(base). 回 orderId."""
    if not live:
        _log(f"[DRY] [{acct['name']}] {PAIR} {action} MARKET amount={amount}")
        return None
    body = {"action": action, "amount": str(amount), "type": "MARKET",
            "timestamp": int(time.time() * 1000)}
    r = _private_post(acct, f"/orders/{PAIR}", body)
    return r.get("orderId")


def fetch_fill(acct, order_id, mid_before):
    """
    抓成交回報: 實際 fee(換算 TWD) + 滑點. 輪詢最多 10s.
    單已成交, 這裡任何失敗都不能拖垮流程 -> 回 (None, None) 用估算頂替.
    """
    try:
        for _ in range(5):
            o = _private_get(acct, f"/orders/{PAIR}/{order_id}")
            if float(o.get("executedAmount", 0)) > 0 and int(o.get("status", 0)) == 2:  # 2=完全成交
                break
            time.sleep(2)
        avg_px = float(o.get("avgExecutionPrice", 0))
        fee = float(o.get("fee", 0))
        fee_sym = (o.get("feeSymbol") or "").lower()
        # fee 以收到的幣計價: 買 -> USDT, 賣 -> TWD; 統一換算 TWD
        fee_twd = fee if fee_sym == "twd" else fee * (avg_px or mid_before or 0)
        slip_pct = None
        if avg_px and mid_before:
            slip_pct = (avg_px - mid_before) / mid_before * 100
        return fee_twd, slip_pct
    except Exception as e:
        _log(f"[{acct['name']}] [WARN] 抓成交回報失敗(不影響已成交): {e}")
        return None, None


# ---------------- 每帳戶流程 ----------------

def run_account(acct, ast, live):
    tag = f"[{acct['name']}]"

    # 奇偶配對: 奇數次買(TWD->USDT), 偶數次賣(USDT->TWD), 部位長期歸零.
    # 雙向餘額保護: 該邊錢不夠就換邊, 哪邊有錢刷哪邊, 兩邊都乾才失敗
    count = ast["trade_count"] + 1
    action = "BUY" if count % 2 == 1 else "SELL"
    if action == "SELL":
        usdt = get_balance(acct, "usdt")
        if usdt is None or usdt < SELL_USDT:
            action = "BUY"
            _log(f"{tag} USDT 餘額不足 {SELL_USDT} (有 {usdt}), 本次改 BUY")
    elif action == "BUY":
        twd = get_balance(acct, "twd")
        if twd is not None and twd < BUY_TWD:
            usdt = get_balance(acct, "usdt")
            if usdt is not None and usdt >= SELL_USDT:
                action = "SELL"
                _log(f"{tag} TWD 餘額不足 {BUY_TWD} (有 {twd}), 本次改 SELL")

    amount = BUY_TWD if action == "BUY" else SELL_USDT
    mid = get_mid()
    est_fee = (BUY_TWD if action == "BUY" else SELL_USDT * (mid or 32)) * TAKER

    ok, err, fee_twd, slip = False, None, None, None
    try:
        order_id = market_order(acct, action, amount, live)
        ok = True
        if live and order_id:
            fee_twd, slip = fetch_fill(acct, order_id, mid)
    except requests.HTTPError as e:
        try:
            err = e.response.json().get("error") or e.response.text
        except Exception:
            err = str(e)
    except Exception as e:
        err = str(e)

    fee_final = fee_twd if fee_twd is not None else (est_fee if ok else 0.0)
    passed = fee_final >= THRESHOLD_TWD
    if passed and live:
        ast["invoices"] = ast.get("invoices", 0) + 1

    if ok:
        slip_txt = f", slip {slip:+.3f}%" if slip is not None else ""
        _log(f"{tag} {action} {amount}{'TWD' if action == 'BUY' else 'U'} fee~{fee_final:.3f} TWD{slip_txt} -> {'PASS' if passed else 'FAIL'}")
        ast["trade_count"] = count
    else:
        _log(f"{tag} [ERR] 下單失敗: {err}")

    twd = get_balance(acct, "twd") if live else None
    low_twd = twd is not None and twd < BUY_TWD * LOW_TWD_DAYS

    return {"name": acct["name"], "ok": ok, "err": err, "action": action,
            "count": count, "fee": fee_final, "slip": slip, "passed": passed,
            "twd": twd, "low_twd": low_twd}


def build_summary(today, results, live):
    prefix = "" if live else "[測試模式,未真下單] "
    lines = [f"🧾 {prefix}BitoPro 刷發票 {today}", ""]
    for r in results:
        lines.append(f"👤 帳戶:{r['name']}")
        if r["ok"]:
            act_txt = f"買進 {BUY_TWD} TWD" if r["action"] == "BUY" else f"賣出 {SELL_USDT} USDT"
            lines.append(f"  🔄 USDT/TWD {act_txt}(第 {r['count']} 次)")
            lines.append(f"  💸 手續費 {r['fee']:.2f} TWD" + (f",滑點 {r['slip']:+.3f}%" if r["slip"] is not None else ""))
            lines.append("  ✅ 今天發票條件達成" if r["passed"] else "  ❌ 手續費不足 0.5,請手動補一筆")
        else:
            lines.append(f"  ❌ 下單失敗({str(r['err'])[:80]})")
            lines.append(f"  ❌ 帳戶【{r['name']}】今天沒有發票,請手動下一筆 USDT 買單(>= {BUY_TWD} TWD)")
        if r["low_twd"]:
            lines.append(f"  ⚠️ TWD 餘額剩 {r['twd']:.0f},不夠 {LOW_TWD_DAYS} 天,請補入金")
        lines.append("")
    return "\n".join(lines).strip()


def run(live, send=True):
    """send=False 時不自己推播, 回傳摘要字串給合併 runner (daily_invoice_run.py) 統一發."""
    accounts = load_accounts()
    if not accounts:
        sys.exit("[ERR] bitopro.env 無任何帳戶 (需 BITOPRO_API_KEY + SECRET + EMAIL 三件齊全)")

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
        ast["last_run_day"] = today  # 下單失敗也標記: 一天一次, 失敗靠通知人工補, 不自動重試

    if live:
        save_state(state)
    if not results:
        return None
    msg = build_summary(today, results, live)
    if send and live:
        send_telegram(msg)
        send_discord(msg)
    elif not live:
        _log("摘要預覽:\n" + msg)
    return msg


if __name__ == "__main__":
    run(live="--live" in sys.argv)
