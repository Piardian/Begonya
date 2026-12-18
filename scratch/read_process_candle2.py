with open('smc_engine/server/paperOutcomeTracker.ts', 'r', encoding='utf-8') as f:
    text = f.read()

idx = text.find('if (signal.direction === \'long\' ? entryPrice <= stopLoss')
if idx == -1:
    idx = text.find('stopLoss = signal.plannedStopLoss')
print(text[idx:idx+3000])
