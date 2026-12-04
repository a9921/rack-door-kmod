# rack-door-kmod

用在 Raspberry Pi 5 機櫃門磁簧開關上的 Linux kernel module。GPIO 中斷交給 workqueue 做軟體去彈跳，結果經字元裝置 `/dev/rack_door1` 提供給 user space，支援 `read()`、`poll()`、`lseek()`。

它是團隊專題「智慧機房與環境控管預警系統」中機櫃安全模組的核心層。上層 agent、systemd／udev 部署設定放在 [Seminar_RPi5](https://github.com/a9921/Seminar_RPi5)。

## 重點

- **硬體去彈跳不可用，改走軟體**：RP1 上 `gpiod_set_debounce()` 回傳 −524（`-ENOTSUPP`），所以改用 `mod_delayed_work()` 在 process context 做去彈跳，預設 50 ms。
- **實測收斂**：開一次門會產生 5～118 個中斷邊緣，去彈跳後收斂成 1 次狀態變更。
- **事件通知**：每個 `open()` 各自記住讀到第幾個事件（generation counter），`poll()` 只在有新事件時回報可讀。
- **實機驗證**：在自行裁剪的核心 `6.18.48-v8-16k+` 上交叉編譯、載入，搭配 systemd 自動拉起上層 agent。

## 資料路徑

```mermaid
flowchart LR
    SW["MC-38 磁簧開關"] -->|"GPIO 17"| RP1["RP1 pinctrl"]
    RP1 -->|"上升緣／下降緣 IRQ"| ISR["door_isr()<br/>hardirq context"]
    ISR -->|"mod_delayed_work()<br/>每個邊緣都重設 50 ms"| WK["door_work_fn()<br/>process context"]
    WK -->|"重讀電位、與上次比較"| ST[("door_state<br/>event / bounce 計數")]
    WK -->|"atomic_inc(door_gen)<br/>wake_up_interruptible()"| WQ["wait queue"]
    WQ --> DEV["/dev/rack_door1<br/>read · poll · llseek"]
    DEV --> AG["rack_agent.py"]
```

## 去彈跳設計

機械接點在閉合或斷開的瞬間會彈跳好幾次，每一次都是真實的電位邊緣，硬體會全部送出中斷。

| 版本 | 做法 | 問題 |
|---|---|---|
| v0.3（`example/door_irq.c`） | ISR 內用時間窗過濾，通過後**立刻**讀電位 | 讀到的可能還是彈跳中的值 |
| v0.9 起（`rack_door.c`） | ISR 只呼叫 `mod_delayed_work()`，由 work function 讀電位 | — |

`mod_delayed_work()` 的特性是：work 還在排隊時，再呼叫一次會**重設**計時器。所以只要邊緣持續出現，work 就不會執行；直到訊號安靜滿 `debounce_ms`，work 才讀一次電位。讀到的是穩定後的值，ISR 本身也只做一件事就返回。

work function 讀到的電位若和上次相同，就記為 bounce（彈跳後回到原狀態），不產生事件。

Linux 的 GPIO character device（`drivers/gpio/gpiolib-cdev.c`）在硬體不支援 debounce 時，也是在 IRQ handler 裡呼叫 `mod_delayed_work(system_wq, ...)`、再由 work function 讀電位比對，和本模組是同一個模式。

### 實測數據（2026/09/01，`debounce_ms=50`）

| 計數 | 意義 | 數值 |
|---|---|---|
| `irq_count` | 硬體中斷邊緣 | 66 |
| `work_count` | 去彈跳後實際執行的 work | 31（合併掉 35 個邊緣） |
| `event_count` | 真正的狀態變更 | 22 |
| `bounce_count` | work 執行時電位與上次相同 | 9 |
| `err_count` | 電位讀取失敗 | 0 |

- `event + bounce + err = 22 + 9 + 0 = 31`，與 `work_count` 相符
- `irq_count` 與 `/proc/interrupts` 的計數差值為 0
- 66 個邊緣中約 67% 不對應真正的狀態變更

`rmmod` 時模組會把這幾個計數印到 `dmesg`，方便核對。

## 裝置介面

`/dev/rack_door1` 的權限由 [Seminar_RPi5](https://github.com/a9921/Seminar_RPi5) 的 udev 規則設為 `0444`。

`read()` 回傳一行 JSON（數值為示意）：

```json
{"door_state": "open", "door_state_num": 1, "event_count": 22, "bounce_count": 9, "since_ms": 1532}
```

| 欄位 | 說明 |
|---|---|
| `door_state` | `"open"`／`"closed"`／`"unknown"` |
| `door_state_num` | `1` 開、`0` 關、`-1` 未知 |
| `event_count` | 載入後累計的狀態變更次數 |
| `bounce_count` | 載入後累計的彈跳次數 |
| `since_ms` | 目前狀態已維持的毫秒數 |

讀取語意：

- 每次 `open()` 都會配置一份自己的 context（`filp->private_data`），記住這個 fd 讀到的 generation。
- 同一個 fd 的第一次 `read()` 一定回傳目前狀態；之後若沒有新事件就回傳 0（EOF），所以 `cat /dev/rack_door1` 印一行就結束。
- 有新事件時 generation 會變，`poll()`／`select()` 回報 `EPOLLIN`，下一次 `read()` 回傳新狀態。
- `lseek(fd, 0, SEEK_SET)` 之後再讀，可以不等事件、直接重讀目前狀態。
- 使用者緩衝區小於一行 JSON 時回傳 `-EINVAL`。

## 模組參數

| 參數 | 預設 | 權限 | 說明 |
|---|---|---|---|
| `door_gpio` | `17` | `0444` | `pinctrl-rp1` 上的線號（排針實體第 11 腳），載入時指定 |
| `debounce_ms` | `50` | `0644` | 去彈跳時間窗（毫秒），執行中可調整，下一個邊緣起生效 |

```sh
sudo modprobe rack_door debounce_ms=30
echo 80 | sudo tee /sys/module/rack_door/parameters/debounce_ms
```

## 建置與安裝

### 在 Pi 上直接編譯（需要與執行中核心相符的 headers）

```sh
make            # 產生 rack_door.ko
make install    # 安裝到 /lib/modules/$(uname -r)/extra/ 並執行 depmod
make reload     # 重新載入已安裝的模組（不編譯）；上層 service 會自動重啟
```

### 在 WSL2 交叉編譯（自行編譯的核心）

自行裁剪的核心在 Pi 上的 `/lib/modules/<版本>/build` 是斷掉的符號連結，樹外模組只能對著編譯核心時的原始碼樹交叉編譯：

```sh
make KDIR=<核心原始碼樹> ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu-
```

把 `rack_door.ko` 傳到 Pi，放到 `/lib/modules/$(uname -r)/extra/` 後執行 `sudo depmod -a && sudo modprobe rack_door`。

模組的 `vermagic` 必須與執行中的核心一致，否則核心會拒絕載入。這是保護機制，不是錯誤。

### 驗證

```sh
lsmod | grep rack_door
ls -l /dev/rack_door1
cat /dev/rack_door1
grep rack_door /proc/interrupts
sudo dmesg -w          # 開關門觀察事件
```

## 自動化測試

驅動每次修改後，以 pytest 自動產生門磁訊號並驗證計數結果，不需要人工開關門。

### 測試環境

以 Pi 5 另一支 GPIO 作為訊號源，經限流電阻接到門偵測腳，由程式產生輸入訊號：

```
GPIO27（實體腳位 13）──[ 220Ω × 4 串聯 = 880Ω ]── GPIO17（實體腳位 11）
```

| 項目 | 設定 |
|---|---|
| 訊號源 | GPIO27，輸出 |
| 門偵測腳 | GPIO17，輸入，晶片內建下拉（約 50kΩ） |
| 限流電阻 | 880Ω（4 × 220Ω ±1%，色環判讀，待電表複驗） |

測試前需移除：

- **MC-38 磁簧開關**：避免實體開關的訊號干擾測試
- **外接 220Ω 上拉電阻**：GPIO27 輸出 lo 時，GPIO17 會被分壓到約 2.64 V，仍被判讀為 hi，測試訊號無法生效

**為什麼需要限流電阻**：GPIO17 未被驅動登記佔用（見〈已知限制〉），user space 可以把它設成輸出。萬一兩支腳同時輸出、一高一低，等於電源直接短路到地。串聯 880Ω 後，最壞情況的電流為 3.3V ÷ 880Ω ≈ 3.75 mA。

**阻值範圍**：

- 下限 330 Ω：最壞情況電流不超過 10 mA
- 上限 32.5 kΩ：GPIO27 輸出 hi 時，經內建下拉分壓後，GPIO17 仍需高於 2V
- 採用 880Ω：GPIO17 實際電壓約 3.24 V

### 測試計畫

共通條件：

- 每個案例開始前，fixture 將 GPIO27 設為 lo，等待 2 × `debounce_ms` 後確認狀態為 `closed`
- 表中數值皆為**增量**（結束值 − 起始值），不依賴計數器的絕對值
- 產生最後一個邊緣後，等待 2 × `debounce_ms` 再讀取結果

| 案例 | pytest 函式 | 操作 | 中斷 | event | bounce | 結束狀態 | 驗證重點 |
|---|---|---|---|---|---|---|---|
| 單次開門 | `test_open_once` | 1 個邊緣 | 1 | 1 | 0 | open | 產生邊緣時門的狀態會改變，event增加 |
| 單次關門 | `test_close_once` | 2 個邊緣，間隔 100 ms | 2 | 2 | 0 | closed | 若要將開關視為獨立事件，間隔要超過`debounce_ms` |
| 彈跳 5 次 | `test_bounce_5` | 5 個邊緣，間隔 1 ms | 5 | 1 | 0 | open | 邊緣次數為奇數時與上次狀態不同，電位改變，event只增加1 |
| 彈跳 50 次 | `test_bounce_50` | 50 個邊緣，間隔 1 ms | 50 | 0 | 1 | closed | 邊緣次數為偶數時與上次狀態相同，電位跟event不變，bounce增加1 |
| 彈跳 118 次 | `test_bounce_118` | 118 個邊緣，間隔 1 ms| 118 | 0 | 1 | closed | 總時長超過 `debounce_ms`，間隔短仍只判讀一次 |
| 快速連續開關 | `test_rapid_open_close` | 20 個邊緣，間隔 100 ms | 20 | 20 | 0 | closed | 間隔大於`debounce_ms`，每個邊緣都是一次event，沒有合併缺漏 |

### 執行方式

```sh
./run_tests.sh
```

腳本依序執行：

1. `make reload`：重新載入已安裝的模組
2. 停止 `rack-monitor.service`：測試產生的開關門事件會被 agent 當成真實事件送到 MQTT，布防時還會觸發警報。模組重新載入後 udev 會自動啟動 service，因此要在 reload 之後才停止
3. `pytest -v tests/`
4. 不論測試成功或失敗，都重新啟動 `rack-monitor.service`，並以 pytest 的結束碼作為腳本的結束碼

### 觀察

- **間隔剛好等於 `debounce_ms` 時，兩個邊緣會被合併**
  - 現象：`test_close_once` 初版以 50 ms 間隔產生 2 個邊緣，結果 event 增量為 0、bounce 增量為 1，兩個邊緣被合併成一次判讀
  - 原因：核心的計時器單位是`jiffy`，`msecs_to_jiffies(50)`會無條件進位成整數，且計時器要等下一個時鐘刻度才觸發，所以實際等待時間會比 50 ms再長一點。Python的`sleep(0.05)`比 50 ms多一點，因此第 2 個邊緣總是搶在計時器前到達
  - 對策：需要獨立判讀的案例，改用 2 × `debounce_ms`（預設 100 ms）作為間隔，避免結果取決於幾毫秒的差距

- **間隔為 0 時，RP1 仍捕捉到每一個邊緣**
  - 現象：彈跳案例初版以間隔 0 連續切換，5／50／118 個邊緣的中斷增量都和邊緣數一致
  - 對策：正式案例改用 1 ms 間隔，比較接近實際接點彈跳的時間尺度

- **測試結果穩定**
  - 連續執行 5 輪、共 30 次測試全部通過，每輪約 4 秒

## 已驗證環境

| 項目 | 版本 |
|---|---|
| 硬體 | Raspberry Pi 5（RP1 I/O 晶片）＋ MC-38 乾接點磁簧開關 |
| 作業系統 | Raspberry Pi OS（Debian 13 trixie，2026-06-18 映像） |
| 核心 | `6.18.48-v8-16k+`（rpi-6.18.y，以 `localmodconfig` 裁剪） |
| 交叉編譯器 | `aarch64-linux-gnu-gcc` 15.2.0、GNU ld 2.46 |
| Python | 3.13.5 |
| pytest | 8.3.5 |
| python3-libgpiod | 2.2.0 |

## 目錄結構

```
rack_door.c              正式版 v1.0：IRQ + delayed work 去彈跳 + chardev + poll
Makefile                 編譯、install、reload、uninstall
example/hello_rack.c     不碰硬體的最小模組，用來先確認編譯環境
example/door_irq.c       v0.3 早期版本：ISR 內時間窗去彈跳
tests/conftest.py        pytest fixture 與輔助函式：讀取裝置 JSON、加總 /proc/interrupts、產生邊緣
tests/test_rack_door.py  6 個測試案例（見〈測試計畫〉）
run_tests.sh             重新載入模組 → 停止 agent → 執行 pytest → 重啟 agent
```

## 已知限制

- 以 `gpio_device_find_by_label("pinctrl-rp1")` 直接取得 GPIO，綁定 Pi 5 的 RP1，尚未改寫成 Device Tree overlay ＋ platform driver。
- 一個模組只監控一個門（一條 GPIO、一個裝置節點）。
- GPIO17 以上述方式直接取得描述子，沒有向核心登記佔用，`gpioinfo` 看不到 `consumer`。其他 user space 程式仍可把 GPIO17 設成輸出；若與測試用的 GPIO27 同時輸出且電位相反，會形成短路。測試環境串聯 880Ω 限流，最大電流約 3.75 mA。
