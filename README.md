# quiet-farmer — 交易所每日發票自動化

這是一支自動幫你在 MAX、BitoPro 兩個交易所「刷發票」的小程式:每天各下一筆最低成本的
USDT/TWD 買賣單,讓當天手續費加總超過 0.5 元,就能開出一張可對獎的統一發票。不用你手動點,
放著讓它每天固定時間自己跑就好。

> 這份文件假設你**沒有工程背景**,會把每一步寫清楚。

> ⚠️ **風險聲明(使用前請看完)**
> - 這支程式會用**你自己的錢**在交易所**真的下單**(加 `--live` 才會)。每天兩邊手續費合計約 1 元,
>   換幣時也可能有一點滑點;發票是否中獎、交易所規則或費率哪天改變,都不保證。
> - API Key **只開「交易」權限,絕對不要開「提領」**;金鑰檔(`max.env`、`bitopro.env`)不要外流或 commit。
> - 本專案跟 MAX、BitoPro 及財政部都沒有關係,不是官方工具。程式依現狀提供、不保證正確,
>   使用造成的任何損失由使用者自行負責。先用不加 `--live` 的試跑模式確認輸出正常再上線。

---

## 這東西大概怎麼運作(不想懂細節可以跳過)

- 兩個交易所各自維護一個「奇偶配對」:第 1 天用 TWD 買 USDT,第 2 天把那筆 USDT 賣回 TWD,
  第 3 天再買……如此循環。等於你的錢在 TWD 跟 USDT 之間左手換右手,**幣本身不會越換越少**,
  只是每次交易都會被收一點點手續費。
- 手續費加總超過 0.5 元,就算當天達標,晚上兌獎系統會自動開發票給你(這是交易所的機制,
  不是這支程式做的,程式只負責讓手續費超過門檻)。
- 兩邊金額不同是因為費率不同(MAX 0.16%、BitoPro 0.2%),已經算好比例讓兩邊手續費都是
  約 0.5~0.52 元,**不用你自己算**。
- 如果哪天某一邊的幣不夠(例如你手動把 USDT 領走了),程式會自動改用另一個方向補上,
  兩邊都沒錢才會失敗並通知你。

---

## 你需要準備的東西(總覽)

| 項目 | 說明 |
|---|---|
| MAX 帳戶 | 完成實名認證(KYC),可以交易 |
| BitoPro 帳戶 | 完成實名認證(KYC),可以交易,且**關閉 BITO 折抵** |
| 兩邊各存一筆錢 | 見下方「要充值多少錢」 |
| 一台會 24 小時開機的機器 | 見下方「Step 4」,沒有的話用便宜 VPS 也可以 |
| （選用)Telegram 或 Discord | 收每日結果通知,不設也能跑,只是出問題你不會馬上知道 |

---

## 要充值多少錢?

你**不需要**額外去買 USDT,只要把 TWD 存進交易所就好 —— 程式第一次一定是先用 TWD 買
USDT,USDT 自己就會生出來,之後就是左手換右手,自動循環。

| 交易所 | 每次買進金額 | 建議至少存入 | 為什麼 |
|---|---|---|---|
| MAX | 325 TWD | **2,000 TWD** | 夠撐 6 次以上買進循環,留緩衝不用天天補錢 |
| BitoPro | 260 TWD | **1,600 TWD** | 同上 |
| **合計** | | **約 3,600 TWD** | |

這筆錢**不是花掉,是「停在你自己的帳戶裡」**,只是在 TWD/USDT 之間輪流放。真正花掉的只有
手續費,兩邊加起來大約 **一個月 30 元、一年 350~400 元台幣**左右(換來一年 700+ 張發票的
對獎機會)。

當某一邊 TWD 存款低於「5 天份買進金額」時(MAX < 1,625 TWD、BitoPro < 1,300 TWD),程式
每天都會在通知訊息裡提醒你「⚠️ TWD 餘額不夠」,那時候再手動加值就好,不用預先算得很精準。

---

## Step 1:交易所開戶

1. 到 MAX([max.maicoin.com](https://max.maicoin.com))、BitoPro([bitopro.com](https://www.bitopro.com))
   各自註冊帳號,完成實名認證(需要身分證件,審核通常 1~2 天)。
2. 完成認證後,把上面表格建議的金額用轉帳或超商儲值等方式存入 TWD 帳戶。

## Step 2:建立 API Key(讓程式可以幫你下單)

**這一步最重要:API 權限只勾「交易」,絕對不要勾「提領/出金」。** 這樣就算金鑰外流,
別人也只能幫你買賣,拿不走你的錢。

- **MAX**:網頁右上角頭像 → 帳戶 → API 管理 → 新增,勾選「交易」權限,建立後會拿到
  一組 `Access Key` 和 `Secret Key`(Secret 只會顯示一次,先存起來)。
- **BitoPro**:網頁右上角頭像 → API 管理 → 新增,一樣只勾「交易」權限,拿到
  `Access Key` 和 `Secret Key`。
- **BitoPro 額外一步(容易漏掉)**:打開 BitoPro App → 帳戶 → 把「BITO 折抵」關掉。
  這個折抵會讓手續費打折,打折後就不到 0.5 元門檻,當天會刷不到發票。

## Step 3:準備一台會 24 小時開機的機器

程式需要每天固定時間自動執行一次,所以不能放在你會關機的電腦上。三選一:

- **已經有 NAS、常年開機的舊電腦、樹莓派**:直接用,不用多花錢。
- **租一台最便宜的雲端主機(VPS)**:例如 AWS Lightsail、DigitalOcean、Vultr,
  最低規格月費約 US$5(約台幣 150~160 元),申請後會給你一台可以用密碼或金鑰登入的
  Linux 主機。
- **自己的電腦但幾乎不關機**:堪用,但斷電/重開機那天就會漏跑一次,程式會在通知裡告訴你
  當天沒有發票、要手動補一筆。

以下步驟都是在這台機器上,透過終端機(terminal / SSH)操作。

## Step 4:安裝環境

在這台機器的終端機依序執行(Ubuntu/Debian 系統範例,其他系統套件名稱可能略有不同):

```bash
sudo apt update
sudo apt install -y python3 python3-pip git
pip3 install requests
```

確認安裝成功:

```bash
python3 --version   # 有印出版本號就對了,例如 Python 3.10.12
```

## Step 5:下載程式碼

```bash
cd ~
git clone https://github.com/Threads-whattflib/quiet-farmer.git
cd quiet-farmer
```

（如果你不熟 git,也可以到 GitHub 頁面右上角綠色 Code 按鈕 → Download ZIP,下載後解壓縮
放到機器上任一個資料夾即可,效果一樣。)

## Step 6:填 API 金鑰

```bash
cp max.env.example max.env
cp bitopro.env.example bitopro.env
```

用任何文字編輯器打開 `max.env`、`bitopro.env`(例如 `nano max.env`),把 Step 2 拿到的
Key/Secret 貼進對應欄位存檔。**這兩個檔案有你的金鑰,不要傳給別人、不要上傳到公開的地方**
(git 已經設定好會自動忽略這兩個檔,不會被誤傳到 GitHub)。

## Step 7:先跑一次測試(不會真的下單)

```bash
python3 daily_invoice_run.py
```

不加任何參數就是「乾跑」模式,只會印出「等一下真的執行時會做什麼」,不會真的花錢下單。
看到類似下面的輸出,兩邊都出現 `PASS`,就代表金鑰、網路都設定對了:

```
[DRY] [main] usdttwd buy market volume=10.13
[main] buy 10.13 (~325TWD) fee~0.520 TWD -> PASS
...
📊 累計發票 0 張(MAX 0・BitoPro 0)
```

如果印出 `[ERR]` 或看不到 `PASS`,通常是金鑰貼錯或多貼了空白,回 Step 6 檢查。

## Step 8:（建議)設定通知

想在每天執行完收到訊息通知,才需要這步,跳過也不影響下單。

- **Telegram**:跟 [@BotFather](https://t.me/BotFather) 建一支機器人拿到 `TG_BOT_TOKEN`,
  跟你要收訊息的對話拿到 `TG_CHAT_ID`(網路搜尋「telegram bot token chat id 教學」有很多
  圖文步驟)。
- **Discord**:到你的 Discord 伺服器設定 → 整合 → Webhook/Bot,拿到 `DISCORD_BOT_TOKEN`
  跟頻道 ID `DISCORD_CHAN_ID`。

拿到後填進 `max.env` 跟 `bitopro.env` 最下面那四行(兩邊填一樣的值,結果會合併成一則
訊息一起發)。

## Step 9:真的下單試一次

確認 Step 7 的乾跑沒問題後,手動跑一次真實下單,確認整條路都通:

```bash
python3 daily_invoice_run.py --live
```

這次會真的花你帳戶裡的錢下單。跑完去 MAX、BitoPro 網頁的「歷史委託/成交紀錄」確認有
出現一筆小額買單,金額跟上面表格一致。

## Step 10:排程 —— 讓它每天自動跑

Linux 上用 `cron` 排定時任務,輸入:

```bash
crontab -e
```

（第一次會問你要用哪個文字編輯器,選 `nano` 最簡單)。在打開的檔案最後一行加上:

```
2 23 * * * cd ~/quiet-farmer && /usr/bin/python3 daily_invoice_run.py --live >> run.log 2>&1
```

存檔離開(nano 按 `Ctrl+O` 存檔、`Ctrl+X` 離開)。這行的意思是「每天 23:02 自動跑一次
真實下單,並把過程記錄寫進 run.log」。如果你的機器路徑跟 `~/quiet-farmer` 不同,把路徑
換成你實際存放的位置(用 `pwd` 指令可以看到目前路徑)。

## Step 11:驗收

- 隔天檢查有沒有收到通知(如果有設 Step 8),或直接看 `run.log`:
  ```bash
  cat ~/quiet-farmer/run.log
  ```
- 去 MAX / BitoPro 帳戶確認多了一筆小額成交紀錄。
- 到「發票兌獎」相關頁面(通常隔天或當週對獎後才看得到)確認有出現發票。

跑順了之後就不用再管它,它會每天自動執行、自動記錄累計發票張數,只有在「餘額不足」或
「下單失敗」時才會在通知裡提醒你需要處理。

---

## 安全須知(務必看)

- API Key **只給交易權限,絕對不要勾提領/出金權限**。
- `max.env`、`bitopro.env` 裡是你的金鑰,不要截圖分享、不要傳給任何人、不要貼到聊天室
  問問題。
- 如果懷疑金鑰外流,立刻回交易所 API 管理頁面刪除那組 Key 重建一組,並更新 `.env` 檔。
- 這支程式**不會、也沒有權限**把你的錢轉出交易所,金鑰外流最壞情況也只是被拿去亂下單,
  不會被領走本金(前提是你真的只勾了「交易」權限)。

## 常見問題

**Q:一定要兩個交易所都做嗎?**
不用,只跑 MAX 或只跑 BitoPro 都可以,直接 `python3 max_daily_invoice.py --live` 或
`python3 bitopro_daily_invoice.py --live` 單獨排程即可,不透過 `daily_invoice_run.py`
合併也沒問題。

**Q:某天沒開機/機器當掉,那天的發票會補跑嗎?**
不會自動補,程式只認「今天有沒有跑過」,漏掉的那天就是沒有那張發票,不影響隔天繼續正常跑。

**Q:錢會越用越少嗎?**
本金幾乎不會少(左手換右手),只有手續費是真的成本,一年兩邊加起來大約 350~400 元台幣,
換來一整年天天對獎的機會。

**Q:可以同時幫家人朋友的帳戶跑嗎?**
可以,`.env.example` 裡有註解教你怎麼加第二組帳戶(`_ALICE` 那幾行取消註解、換自己的名字),
每個帳戶各自獨立記錄、各自通知。

---

## 依賴

僅 `requests`(`pip3 install requests`)。

## 檔案

| 檔案 | 用途 |
|---|---|
| `max_daily_invoice.py` | MAX 純刷版(奇偶配對) |
| `max.env.example` / `max.env` | MAX API 金鑰範例 / 你自己的實際金鑰檔(**勿 commit、勿外流**) |
| `bitopro_daily_invoice.py` | BitoPro 純刷版(奇偶配對) |
| `bitopro.env.example` / `bitopro.env` | BitoPro API 金鑰 + `BITOPRO_EMAIL`(GET 認證用)範例 / 實際金鑰檔(**勿 commit**) |
| `daily_invoice_run.py` | 合併 runner:跑兩邊 + 累計統計 header + 一則訊息(cron 進入點) |
| `invoice_state.json` / `bitopro_state.json` | 執行狀態(dedup 日期 + 奇偶計數 + 累計發票張數),自動生成 |
| `run.log` | cron 執行紀錄,自動生成 |

## 備註

- 發票門檻:當日 fee ≥ 0.5 → 四捨五入開 1 元可兌獎發票(官方:金額不足 1 元開零元發票不予給獎)
- 雙向餘額保護:該賣沒 USDT 改買、該買沒 TWD 改賣;支援純該幣入金冷啟動
- 通知失敗不拖垮下單流程,重試一次後只記 log
- 下單失敗不自動重試,標記當日完成,通知人工補單
- 真實成交 fee/滑點:兩支程式下單後都會輪詢交易所 API 讀真實成交手續費,查不到才退回估算值

## 授權

MIT — 見 `LICENSE`。
