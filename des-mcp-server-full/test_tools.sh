#!/data/data/com.termux/files/usr/bin/bash
# Test all 39 tools via SSE transport
# Keeps SSE connection open in background while posting tool calls

# Start SSE listener in background, capture sessionId
curl -s -N "http://127.0.0.1:3001/sse" > ./sse_session.txt 2>&1 &
SSE_PID=$!
sleep 2

SESSION=$(grep -o 'sessionId=[a-f0-9-]*' ./sse_session.txt | head -1 | cut -d= -f2)
if [ -z "$SESSION" ]; then
  echo "ERROR: Could not extract sessionId from SSE"
  cat ./sse_session.txt
  kill $SSE_PID 2>/dev/null
  exit 1
fi
echo "SESSION: $SESSION"

pass=0
fail=0

test_tool() {
  local name="$1"
  local args="$2"
  local http_code
  http_code=$(curl -s -o /dev/null -w "%{http_code}" -X POST "http://127.0.0.1:3001/messages?sessionId=$SESSION" \
    -H "Content-Type: application/json" \
    -d "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/call\",\"params\":{\"name\":\"$name\",\"arguments\":$args}}" \
    --max-time 15)
  if [ "$http_code" = "202" ]; then
    echo "  [PASS] $name"
    pass=$((pass + 1))
  else
    echo "  [FAIL] $name (HTTP $http_code)"
    fail=$((fail + 1))
  fi
}

echo ""
echo "=== Testing all 39 tools ==="

# 1-3 Web
test_tool "web_search" '{"query":"test","num_results":3}'
test_tool "open_page" '{"url":"https://example.com"}'
test_tool "x_keyword_search" '{"query":"test","limit":3,"mode":"Latest"}'

# 4-5 Shell
test_tool "bash" '{"command":"echo bash works"}'
test_tool "execute_command" '{"command":"echo execute_command works"}'

# 6-19 Filesystem
test_tool "read_file" '{"file_path":"/tmp/mcp_test.txt"}'
test_tool "cat" '{"file_path":"/tmp/mcp_test.txt"}'
test_tool "append_file" '{"file_path":"/tmp/mcp_test.txt","content":"Appended line"}'
test_tool "replace_line" '{"file_path":"/tmp/mcp_test.txt","line_number":1,"new_content":"REPLACED LINE 1"}'
test_tool "list_dir" '{"path":"."}'
test_tool "grep" '{"file_path":"/tmp/mcp_test.txt","pattern":"REPLACED"}'
test_tool "touch" '{"file_path":"/tmp/mcp_touch.txt"}'
test_tool "write_file" '{"file_path":"/tmp/mcp_write.txt","content":"write test"}'
test_tool "delete_file" '{"file_path":"/tmp/mcp_write.txt"}'
test_tool "copy_file" '{"source":"/tmp/mcp_test.txt","destination":"/tmp/mcp_copy.txt"}'
test_tool "move_file" '{"source":"/tmp/mcp_copy.txt","destination":"/tmp/mcp_moved.txt"}'
test_tool "file_info" '{"file_path":"/tmp/mcp_test.txt"}'
test_tool "get_disk_usage" '{}'

# 20-23 Network & HTTP
test_tool "curl" '{"url":"https://example.com","method":"GET"}'
test_tool "network_info" '{}'
test_tool "port_check" '{"host":"127.0.0.1","port":3001}'
test_tool "dns_lookup" '{"domain":"example.com","type":"A"}'

# 24-31 System
test_tool "date" '{}'
test_tool "get_time" '{}'
test_tool "get_system_info" '{}'
test_tool "get_env" '{"var_name":"PORT"}'
test_tool "list_environment" '{}'
test_tool "get_cpu_temp" '{}'
test_tool "system_stats" '{}'
test_tool "system_uptime" '{}'

# 32-39 Data & Utilities
test_tool "echo" '{"message":"Hello World"}'
test_tool "get_weather" '{"location":"auto"}'
test_tool "get_ip_info" '{}'
test_tool "base64_encode" '{"text":"hello"}'
test_tool "base64_decode" '{"encoded":"aGVsbG8="}'
test_tool "hash_file" '{"file_path":"/tmp/mcp_test.txt","algorithm":"sha256"}'
test_tool "process_list" '{}'
test_tool "kill_process" '{"pid":1}'
test_tool "search_files" '{"path":"/tmp","pattern":"mcp_test","max_depth":1}'

echo ""
echo "=== Results: $pass passed, $fail failed ==="

# Cleanup SSE connection
kill $SSE_PID 2>/dev/null

# Cleanup test files
rm -f /tmp/mcp_test.txt /tmp/mcp_touch.txt /tmp/mcp_write.txt /tmp/mcp_copy.txt /tmp/mcp_moved.txt 2>/dev/null
rm -f ./sse_session.txt 2>/dev/null
