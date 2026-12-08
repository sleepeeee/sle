#!/bin/bash
# usage: cl.sh <plugin-dir> <model> <max-turns> <outfile> <prompt>
pd="$1"; model="$2"; mt="$3"; out="$4"; shift 4
env -u CLAUDECODE -u CLAUDE_CODE_ENTRYPOINT -u CLAUDE_CODE_HOST_SESSION_ID -u CLAUDE_CODE_HOST_AUTH_ENV_VAR -u CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST -u CLAUDE_AGENT_SDK_VERSION -u CLAUDE_CODE_CHILD_SESSION -u CLAUDE_CODE_MESSAGING_TOKEN -u CLAUDE_CODE_MESSAGING_SOCKET \
 claude -p "$*" --plugin-dir "$pd" --model "$model" --output-format json --max-turns "$mt" --no-session-persistence --permission-mode bypassPermissions < /dev/null > "$out" 2>&1
python "$(dirname "$0")/parse.py" "$out"
