"""
合併 runner: 跑 MAX + BitoPro 兩支發票機器人(皆純刷 USDT/TWD 奇偶配對模式), 摘要合成一則訊息推 TG/DC.
單邊炸掉不影響另一邊 (照跑 + 訊息標註錯誤).

用法:
  daily_invoice_run.py          # dry-run
  daily_invoice_run.py --live   # 真下單

cron:
  2 23 * * * cd ~/quiet-farmer && /usr/bin/python3 daily_invoice_run.py --live >> run.log 2>&1
"""
import json
import os
import sys

import max_daily_invoice as mx
import bitopro_daily_invoice as bito

_DIR = os.path.dirname(os.path.abspath(__file__))


def _invoice_count(fname):
    """累計發票張數 — 檔案不存在或壞掉回零, 不影響主流程."""
    try:
        s = json.load(open(os.path.join(_DIR, fname)))
        return sum(a.get("invoices", 0) for a in s.get("accounts", {}).values())
    except Exception:
        return 0


def stats_header():
    max_inv = _invoice_count("invoice_state.json")
    bito_inv = _invoice_count("bitopro_state.json")
    return f"📊 累計發票 {max_inv + bito_inv} 張(MAX {max_inv}・BitoPro {bito_inv})"


def main(live):
    parts = []
    for name, mod in (("MAX", mx), ("BitoPro", bito)):
        try:
            msg = mod.run(live, send=False)
            if msg:
                parts.append(msg)
        except SystemExit as e:  # 單邊 env 缺帳戶等 sys.exit 不拖垮另一邊
            parts.append(f"❌ {name} 執行失敗: {e}")
        except Exception as e:
            parts.append(f"❌ {name} 執行失敗: {e}")
    if not parts:
        mx._log("兩邊今天都已跑過, 無事可做")
        return
    combined = stats_header() + "\n\n———\n\n" + "\n\n———\n\n".join(parts)
    if live:
        mx.send_telegram(combined)
        mx.send_discord(combined)
    else:
        mx._log("合併摘要預覽:\n" + combined)


if __name__ == "__main__":
    main(live="--live" in sys.argv)
