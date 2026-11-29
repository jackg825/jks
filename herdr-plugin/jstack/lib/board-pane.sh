#!/usr/bin/env bash
python3 "$(dirname "$0")/jstack_state.py" board
printf '\nPress any key to close.'
read -r -n 1 _
