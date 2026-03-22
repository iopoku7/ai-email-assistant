#!/bin/bash
set -e

cd "$(dirname "$0")"

if [ ! -f ".venv/bin/python" ]; then
  echo "Virtual environment not found."
  echo "Create it first with: python3 -m venv .venv"
  exit 1
fi

source .venv/bin/activate
python assistant.py
