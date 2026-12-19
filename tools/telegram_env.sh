#!/usr/bin/env bash
# Load Telegram credentials only from the caller environment.
: "${TELEGRAM_BOT_TOKEN:?Set TELEGRAM_BOT_TOKEN in the environment}"
export TELEGRAM_BOT_TOKEN
