#!/bin/bash
cd "$(dirname "$0")"

if ! command -v python3 &> /dev/null; then
    echo "Error: python3 is not installed or not in PATH."
    echo "Press any key to close..."
    read -n 1 -s
    exit 1
fi

python3 compare.py

echo ""
echo "Press any key to close this window..."
read -n 1 -s
