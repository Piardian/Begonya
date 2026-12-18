with open('smc_engine/server/paperOutcomeTracker.ts', 'r', encoding='utf-8') as f:
    text = f.read()

idx = text.find('private processCandle(')
print(text[idx:idx+4000])
