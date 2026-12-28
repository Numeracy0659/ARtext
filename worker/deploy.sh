#!/usr/bin/env bash
# Deploy worker/worker.mjs to Cloudflare. Needs CLOUDFLARE_API_TOKEN,
# CLOUDFLARE_ACCOUNT_ID, PROXY_KEY and FLEET_KV_ID in the environment.
set -euo pipefail

: "${CLOUDFLARE_API_TOKEN:?}" "${CLOUDFLARE_ACCOUNT_ID:?}" "${PROXY_KEY:?}" "${FLEET_KV_ID:?}"
here=$(cd "$(dirname "$0")" && pwd)
meta=$(mktemp)
trap 'rm -f "$meta"' EXIT

python3 - "$meta" <<'PY'
import json, os, sys
json.dump({
    "main_module": "worker.mjs",
    "bindings": [
        {"type": "secret_text", "name": "PROXY_KEY", "text": os.environ["PROXY_KEY"]},
        {"type": "kv_namespace", "name": "FLEET", "namespace_id": os.environ["FLEET_KV_ID"]},
    ],
}, open(sys.argv[1], "w"))
PY

curl -fsS -X PUT \
  "https://api.cloudflare.com/client/v4/accounts/$CLOUDFLARE_ACCOUNT_ID/workers/scripts/mmcp" \
  -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" \
  -F "metadata=<$meta;type=application/json" \
  -F "worker.mjs=@$here/worker.mjs;type=application/javascript+module" |
  python3 -c 'import json,sys; d=json.load(sys.stdin); print("deploy ok" if d.get("success") else d); sys.exit(0 if d.get("success") else 1)'
