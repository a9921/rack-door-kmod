from conftest import read_debounce_ms, run_case

def test_open_once(gpio):
    r = run_case(gpio, 1, 0)

    assert r["irq"] == 1
    assert r["event"] == 1
    assert r["bounce"] == 0
    assert r["state"] == "open"

def test_close_once(gpio):
    r = run_case(gpio, 2, 2*read_debounce_ms())

    assert r["irq"] == 2
    assert r["event"] == 2
    assert r["bounce"] == 0
    assert r["state"] == "closed"
  
def test_bounce_5(gpio):
    r = run_case(gpio, 5, 1)

    assert r["irq"] == 5
    assert r["event"] == 1
    assert r["bounce"] == 0
    assert r["state"] == "open"

def test_bounce_50(gpio):
    r = run_case(gpio, 50, 1)

    assert r["irq"] == 50
    assert r["event"] == 0
    assert r["bounce"] == 1
    assert r["state"] == "closed"

def test_bounce_118(gpio):
    r = run_case(gpio, 118, 1)

    assert r["irq"] == 118
    assert r["event"] == 0
    assert r["bounce"] == 1
    assert r["state"] == "closed"

def test_rapid_open_close(gpio):
    r = run_case(gpio, 20, 2*read_debounce_ms())

    assert r["irq"] == 20
    assert r["event"] == 20
    assert r["bounce"] == 0
    assert r["state"] == "closed"