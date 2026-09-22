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
make reload     # 編譯、安裝、重新載入；上層 service 會自動重啟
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

## 已驗證環境

| 項目 | 版本 |
|---|---|
| 硬體 | Raspberry Pi 5（RP1 I/O 晶片）＋ MC-38 乾接點磁簧開關 |
| 作業系統 | Raspberry Pi OS Bookworm |
| 核心 | `6.18.48-v8-16k+`（rpi-6.18.y，以 `localmodconfig` 裁剪） |
| 交叉編譯器 | `aarch64-linux-gnu-gcc` 15.2.0、GNU ld 2.46 |

## 目錄結構

```
rack_door.c            正式版 v1.0：IRQ + delayed work 去彈跳 + chardev + poll
Makefile               編譯、install、reload、uninstall
example/hello_rack.c   不碰硬體的最小模組，用來先確認編譯環境
example/door_irq.c     v0.3 早期版本：ISR 內時間窗去彈跳
```

## 已知限制

- 以 `gpio_device_find_by_label("pinctrl-rp1")` 直接取得 GPIO，綁定 Pi 5 的 RP1，尚未改寫成 Device Tree overlay ＋ platform driver。
- 一個模組只監控一個門（一條 GPIO、一個裝置節點）。
