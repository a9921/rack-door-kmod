import json
import time
import gpiod
import pytest
from gpiod.line import Direction, Value

OUT_PIN = 27

def read_door():
    with open("/dev/rack_door1") as f:
        text = f.read()
    return json.loads(text)

def read_debounce_ms():
    with open("/sys/module/rack_door/parameters/debounce_ms") as f:
        debounce = f.read()
    return int(debounce)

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

def settle():
    time.sleep(2 * read_debounce_ms() / 1000)

@pytest.fixture
def gpio():
    req = gpiod.request_lines(
        "/dev/gpiochip0",
        consumer="rack-test",
        config={OUT_PIN: gpiod.LineSettings(direction=Direction.OUTPUT,
                                            output_value=Value.INACTIVE)}
    )

    settle()
    assert read_door()["door_state"] == "closed", "起始狀態不是closed"
    yield req

    req.set_value(OUT_PIN,Value.INACTIVE)
    settle()
    req.release()

def run_case(req, n, gap_ms):
    before = read_door()
    irq_before = read_irq_total()
    make_edges(req, n, gap_ms)
    settle()
    after = read_door()
    irq_after = read_irq_total()
    return {
        "irq" : irq_after - irq_before,
        "event" : after["event_count"] - before["event_count"],
        "bounce" : after["bounce_count"] - before["bounce_count"],
        "state" : after["door_state"]
    }