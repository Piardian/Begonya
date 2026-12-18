with open('smc_engine/server/paperOutcomeTracker.ts', 'r', encoding='utf-8') as f:
    text = f.read()

import re
matches = [m.start() for m in re.finditer(r"status\s*===\s*['\"]OPEN['\"]", text)]
print('Matches count:', len(matches))
for m in matches:
    print('--- MATCH AT', m, '---')
    print(text[m-20:m+400])
