"""Start point on Railway (Railpack runs main.py): the auto mode runner, NIFTY + Crude every trading day.
On a Mac or PC use "Auto Mode On" instead; this file is the same as: python auto_runner.py"""
import os
import runpy

runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_runner.py"), run_name="__main__")
