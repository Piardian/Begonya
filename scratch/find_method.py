with open('smc_engine/server/paperOutcomeTracker.ts', 'r', encoding='utf-8') as f:
    text = f.read()

idx = text.find('processCandle(')
if idx != -1:
    print('Found processCandle:')
    print(text[idx:idx+2000])
else:
    idx2 = text.find('update(')
    print('Found update:')
    print(text[idx2:idx2+2000])
