with open('smc_engine/server/paperOutcomeTracker.ts', 'r', encoding='utf-8') as f:
    text = f.read()

idx = text.find('function evaluateOpenCandle(')
print(text[idx:idx+2000])
