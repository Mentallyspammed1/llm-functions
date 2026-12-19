#!/usr/bin/env bash
set -euo pipefail
# @describe Send a notification via Telegram.
# @arg title The message title/category.
# @arg message The message content.
: "${TELEGRAM_BOT_TOKEN:?Set TELEGRAM_BOT_TOKEN in the environment}"
: "${TELEGRAM_CHAT_ID:?Set TELEGRAM_CHAT_ID in the environment}"
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
"$script_dir/send_telegram.sh" --token "$TELEGRAM_BOT_TOKEN" --chat-id "$TELEGRAM_CHAT_ID" --message "$2"
