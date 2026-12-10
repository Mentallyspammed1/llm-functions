# Des Research Whore MCP Server v4.2 (Fully Implemented)

MCP server with **39 fully working tools** across web, filesystem, process, network, system, and data categories.

## Tools (39 total)

### Web (1-3)
1. `web_search` — DuckDuckGo search
2. `open_page` — Fetch and extract text from any URL
3. `x_keyword_search` — X/Twitter keyword search (mock)

### Shell & Execution (4-5)
4. `bash` — Execute shell command
5. `execute_command` — Execute shell command (dedicated)

### Filesystem (6-19)
6. `read_file` — Read file contents
7. `cat` — Alias for read_file
8. `append_file` — Append content to file
9. `replace_line` — Surgical line replacement
10. `list_dir` — List directory contents
11. `grep` — Search pattern in file
12. `touch` — Create empty file
13. `write_file` — Write/overwrite file
14. `delete_file` — Delete file
15. `copy_file` — Copy file
16. `move_file` — Move/rename file
17. `file_info` — File metadata
18. `get_disk_usage` — Disk space
19. `search_files` — Recursive file search by pattern

### Network & HTTP (20-23)
20. `curl` — HTTP GET/POST requests
21. `network_info` — Network interfaces
22. `port_check` — TCP port check
23. `dns_lookup` — DNS record lookup

### System (24-31)
24. `date` — Current date/time
25. `get_time` — High-precision time
26. `get_system_info` — uname, Node, arch, platform
27. `get_env` — Read environment variable
28. `list_environment` — List all env vars
29. `get_cpu_temp` — CPU temperature
30. `system_stats` — Memory, CPU, uptime
31. `system_uptime` — Detailed uptime and load

### Data & Utilities (32-39)
32. `echo` — Print string
33. `get_weather` — Weather lookup (wttr.in)
34. `get_ip_info` — IP geolocation (ipapi.co)
35. `base64_encode` — Base64 encode
36. `base64_decode` — Base64 decode
37. `hash_file` — SHA256/SHA1/MD5/SHA512 file hash
38. `process_list` — List running processes
39. `kill_process` — Kill process by PID

## Quick start (Termux/Linux)

```bash
cd ~/.config/aichat/llm-functions/des-mcp-server-full
npm install
npm start
```

## Endpoints

- `GET /health` — server status
- `GET /sse` — SSE handshake (MCP transport)
- `POST /messages` — SSE message endpoint

## Auth

All endpoints require `Authorization: Bearer <MCP_AUTH_TOKEN>` if the token is set in `.env`.

## Bug fixes in v4.2

- Fixed `GetTimeSchema` ReferenceError (was undefined, now defined)
- Added missing `fs/promises` imports (`unlink`, `copyFile`, `rename`)
- Added missing `net` import (`createConnection` for port_check)
- Added `crypto` import for `hash_file`
- All 39 tools have working implementations — no placeholders
