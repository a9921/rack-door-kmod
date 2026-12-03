import json
import time
import gpiod
from gpiod.line import Direction, Value

OUT_PIN = 27

def read_door():
    with open("/dev/rack_door1") as f:
        text = f.read()
    return json.loads(text)

def read_irq_total():
    with open("/proc/interrupts") as f:
        for line in f:
            if "rack_door1" in line:
                total = 0
                parts = line.split()
                for p in parts[1:]:
                    if p.isdigit():
                        total += int(p)
                    else:
                        break
                return total
    raise RuntimeError("找不到 rack_door1，模組有載入嗎？")

def make_edges(req, n, gap_ms):
    for i in range(n):
        v = req.get_value(OUT_PIN)  # 讀一次，避免第一次拉高時被忽略
        if v == Value.ACTIVE:
            req.set_value(OUT_PIN, Value.INACTIVE)
        else:
            req.set_value(OUT_PIN, Value.ACTIVE)
        if i < n - 1:
            time.sleep(gap_ms / 1000)