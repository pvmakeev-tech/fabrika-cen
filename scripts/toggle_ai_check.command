#!/bin/bash
# Double-click to switch the AI double-check on/off (each run toggles). One-off off: FABRIKA_VLM=0
cd "$(dirname "$0")/.." || exit 1
python -W ignore -c "
from fabrika import vlmcheck as V
c = V.set_enabled(not V.cfg().get('enabled', True))
print('AI double-check is now', 'ON' if c['enabled'] else 'OFF', '(applies from the next recognition run)')"
read -n1 -r -p "Press any key to close…"
