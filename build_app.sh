#!/bin/zsh
set -euo pipefail
cd "$(dirname "$0")"
python3 -m PyInstaller --noconfirm --windowed --name "寰宇GPT做图工具" gpt_image_tool.py
printf '\n已生成：%s\n' "$(pwd)/dist/寰宇GPT做图工具.app"
