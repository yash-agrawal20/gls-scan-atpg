#!/usr/bin/env bash
set -uo pipefail
source "$1"
cd "$HOME/tools/s27"
fault tap --clock CK --reset reset --bypassing VDD --bypassing GND -l Tech/osu035/osu035_stdcells.lib -c Tech/osu035/osu035_stdcells.v Netlists/s27.chained.v 2>&1 | grep -v -E "LALR|shift/reduce" | tail -8
echo "--- tv.json summary"
python3 - <<'EOF'
import json
d = json.load(open("Netlists/s27.tv.json"))
if isinstance(d, dict):
    for k, v in d.items():
        print(k, (type(v).__name__ + "[" + str(len(v)) + "]") if isinstance(v, (list, dict)) else v)
    for k, v in d.items():
        if isinstance(v, list) and v:
            print("first", k, json.dumps(v[0])[:400])
EOF
echo "--- compact help"; fault compact --help 2>&1 | grep -v -E "LALR|shift/reduce" | head -25
echo "--- subcommands"; fault --help 2>&1 | grep -v -E "LALR|shift/reduce" | sed -n '1,30p'
ls Netlists
