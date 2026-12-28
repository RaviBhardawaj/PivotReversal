"""Placeholder for the old Railway service (web version removed on 28 Dec).

Railway still builds this repository on each merge and runs main.py. Without it the new builds
failed and Railway kept an older copy running, which can log in to Dhan and sign the local app out.
This file only waits: no Dhan, Angel or database connection. Delete the Railway service, then this
file can go too. On your computer nothing runs it.
"""
import time

print("Pivot Reversal: the web version was removed; this server does nothing.", flush=True)
while True:
    time.sleep(3600)
