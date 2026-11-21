import re
import json
from collections import Counter

# 1. Pipeline Rejections
with open("smc_engine/server/pipeline.ts", "r", encoding="utf-8") as f:
    text = f.read()

reasons = re.findall(r"reject\('([^']+)'\)", text)
counts = Counter(reasons)
print(f"Total reject filter definitions in pipeline.ts: {len(reasons)}")
for r, c in counts.most_common():
    print(f"  {r}: {c} places in code")

# 2. Check active POI watchlist rejections / live candidates
if False:
    pass
