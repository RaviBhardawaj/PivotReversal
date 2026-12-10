"""Backfill candles: Angel One 1-minute bars first, Dhan as backup."""
import importlib.util, os, sys, types
from datetime import datetime

if "tkinter" not in sys.modules:
    try:
        import tkinter  # noqa: F401
    except ImportError:          # headless CI: stub tkinter the same way the other tests do
        tk = types.ModuleType("tkinter")
        class _W:
            def __init__(s, *a, **k): pass
            def __getattr__(s, n): return lambda *a, **k: None
        for n in ["Tk", "Label", "Frame", "Button", "StringVar", "BooleanVar", "IntVar", "Radiobutton",
                  "Checkbutton", "Toplevel", "Entry", "Canvas", "Scrollbar", "Text", "Menu", "OptionMenu",
                  "Spinbox", "PhotoImage", "Listbox"]:
            setattr(tk, n, _W)
        ttk = types.ModuleType("tkinter.ttk")
        for n in ["Combobox", "Treeview", "Style", "Scrollbar", "Notebook", "Progressbar"]:
            setattr(ttk, n, _W)
        mb = types.ModuleType("tkinter.messagebox"); tk.ttk = ttk; tk.messagebox = mb
        sys.modules.update({"tkinter": tk, "tkinter.ttk": ttk, "tkinter.messagebox": mb})

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
spec = importlib.util.spec_from_file_location("opt_mb", os.path.join(HERE, "Options-angel_live-ok.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def test_angel_bars_parsed_and_filtered(monkeypatch):
    rows = [("2026-12-10T09:14:00+05:30", 1, 1, 1, 1),
            ("2026-12-10T09:16:00+05:30", 10, 12, 9, 11),
            ("2026-12-10T09:15:00+05:30", 9, 10, 8, 10),
            ("2026-12-10T15:30:00+05:30", 5, 5, 5, 5)]
    monkeypatch.setattr(m, "_angel_candle_rows", lambda p: rows)
    bars = m.angel_minute_bars("NFO", "123", "2026-12-10")
    assert [b[0] for b in bars] == [datetime(2026, 12, 10, 9, 15), datetime(2026, 12, 10, 9, 16)]
    assert bars[0][1:] == (9, 10, 8, 10)


def test_falls_back_to_dhan_when_angel_fails(monkeypatch):
    def boom(p):
        raise RuntimeError("AG8004")
    monkeypatch.setattr(m, "_angel_candle_rows", boom)
    monkeypatch.setattr(m, "dhan_minute_bars", lambda *a: [(datetime(2026, 12, 10, 9, 15), 1, 2, 1, 2)])
    assert len(m.option_minute_bars("NIFTY", "16DEC2026", 26000, "CE", "2026-12-10", token="1")) == 1


def test_both_fail_reports_both(monkeypatch):
    monkeypatch.setattr(m, "_angel_candle_rows", lambda p: [])
    def nodhan(*a):
        raise RuntimeError("DH-902")
    monkeypatch.setattr(m, "dhan_minute_bars", nodhan)
    try:
        m.option_minute_bars("NIFTY", "16DEC2026", 26000, "CE", "2026-12-10", token="1")
        assert False
    except RuntimeError as e:
        assert "Angel" in str(e) and "DH-902" in str(e)
