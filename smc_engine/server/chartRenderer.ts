import { createCanvas } from 'canvas';
import { StoredCandle, Symbol } from './candleStore';
import { NotificationCandidate } from './pipeline';
import { OrderBlock, FVG } from '../src/types';
import { formatPrice } from '../src/assetMetrics';

export function renderCandidateChart(
  candles: StoredCandle[],
  candidate: NotificationCandidate,
  timeframe = '15m'
): Buffer {
  const width = 1000;
  const height = 600;
  const canvas = createCanvas(width, height);
  const ctx = canvas.getContext('2d');

  // Dark background matching Lightweight Charts
  ctx.fillStyle = '#131722';
  ctx.fillRect(0, 0, width, height);

  if (!candles || candles.length === 0) {
    ctx.fillStyle = '#ffffff';
    ctx.font = '20px sans-serif';
    ctx.fillText('No candle data available', width / 2 - 100, height / 2);
    return canvas.toBuffer('image/png');
  }

  // Focus on the most recent 90 candles to ensure clear, readable bars
  const visibleCount = Math.min(candles.length, 90);
  const visibleCandles = candles.slice(-visibleCount);

  const { symbol, tradeDirection, poiType, poi, gradeResult, poiFormedTimestamp, poiTestCount, currentPrice } = candidate;

  // Zone levels
  const zoneHigh = poiType === 'OB' ? (poi as OrderBlock).high : (poi as FVG).gapHigh;
  const zoneLow = poiType === 'OB' ? (poi as OrderBlock).low : (poi as FVG).gapLow;

  // Determine min and max price for scaling strictly from visible candles and zone levels
  let minPrice = Math.min(...visibleCandles.map(c => c.low), zoneLow, currentPrice ?? zoneLow);
  let maxPrice = Math.max(...visibleCandles.map(c => c.high), zoneHigh, currentPrice ?? zoneHigh);
  const priceRange = maxPrice - minPrice;

  // Add 8% padding
  minPrice -= priceRange * 0.08;
  maxPrice += priceRange * 0.08;

  // Chart Layout Margins
  const marginLeft = 60;
  const marginRight = 95;
  const marginTop = 65;
  const marginBottom = 45;

  const chartWidth = width - marginLeft - marginRight;
  const chartHeight = height - marginTop - marginBottom;

  // Scaling helpers
  function getX(index: number): number {
    if (visibleCandles.length <= 1) return marginLeft + chartWidth / 2;
    return marginLeft + (index / (visibleCandles.length - 1)) * chartWidth;
  }

  function getY(price: number): number {
    return marginTop + chartHeight - ((price - minPrice) / (maxPrice - minPrice)) * chartHeight;
  }

  // Draw Horizontal Gridlines and Price Labels
  ctx.strokeStyle = '#2b2e3a';
  ctx.lineWidth = 1;
  ctx.fillStyle = '#8e8e93';
  ctx.font = '11px sans-serif';

  const gridLineCount = 5;
  for (let i = 0; i <= gridLineCount; i++) {
    const priceVal = minPrice + (i / gridLineCount) * (maxPrice - minPrice);
    const yVal = getY(priceVal);

    ctx.beginPath();
    ctx.moveTo(marginLeft, yVal);
    ctx.lineTo(marginLeft + chartWidth, yVal);
    ctx.stroke();

    ctx.fillText(formatPrice(priceVal, symbol), marginLeft + chartWidth + 8, yVal + 4);
  }

  // Draw Equilibrium (DENGE) Line
  const eqPrice = (minPrice + maxPrice) / 2;
  const eqY = getY(eqPrice);
  ctx.strokeStyle = '#383b48';
  ctx.lineWidth = 1;
  ctx.setLineDash([4, 4]);
  ctx.beginPath();
  ctx.moveTo(marginLeft, eqY);
  ctx.lineTo(marginLeft + chartWidth, eqY);
  ctx.stroke();
  ctx.setLineDash([]);
  ctx.fillStyle = '#787b86';
  ctx.fillText('DENGE', marginLeft + 8, eqY - 4);

  // Draw POI Zone Box
  const rawFormedIndex = visibleCandles.findIndex(c => c.timestamp === poiFormedTimestamp);
  const boxStartX = rawFormedIndex !== -1 ? getX(rawFormedIndex) : marginLeft;

  let boxEndX = getX(visibleCandles.length - 1);
  if (poiTestCount > 0 && rawFormedIndex !== -1) {
    for (let i = rawFormedIndex + 1; i < visibleCandles.length; i++) {
      const c = visibleCandles[i];
      if (c.low <= zoneHigh && c.high >= zoneLow) {
        boxEndX = getX(i);
        break;
      }
    }
  }

  const boxYHigh = getY(zoneHigh);
  const boxYLow = getY(zoneLow);
  const isOb = poiType === 'OB';
  const zoneColor = isOb ? 'rgba(66, 165, 245, 0.18)' : 'rgba(171, 71, 188, 0.18)';
  const zoneBorder = isOb ? '#42a5f5' : '#ab47bc';

  ctx.fillStyle = zoneColor;
  ctx.fillRect(boxStartX, boxYHigh, boxEndX - boxStartX, boxYLow - boxYHigh);
  ctx.strokeStyle = zoneBorder;
  ctx.lineWidth = 1.5;
  ctx.strokeRect(boxStartX, boxYHigh, boxEndX - boxStartX, boxYLow - boxYHigh);

  // Label POI Box
  ctx.fillStyle = zoneBorder;
  ctx.font = 'bold 11px sans-serif';
  ctx.fillText(`${poiType} [${formatPrice(zoneLow, symbol)} - ${formatPrice(zoneHigh, symbol)}]`, boxStartX + 5, boxYHigh - 6);

  // Draw Entry Upper and Lower Lines
  ctx.strokeStyle = '#42a5f5';
  ctx.lineWidth = 1.2;
  ctx.setLineDash([4, 3]);
  ctx.beginPath();
  ctx.moveTo(marginLeft, boxYHigh);
  ctx.lineTo(marginLeft + chartWidth, boxYHigh);
  ctx.stroke();
  ctx.fillText('GİRİŞ ÜST', marginLeft + chartWidth + 5, boxYHigh - 3);

  ctx.beginPath();
  ctx.moveTo(marginLeft, boxYLow);
  ctx.lineTo(marginLeft + chartWidth, boxYLow);
  ctx.stroke();
  ctx.fillText('GİRİŞ ALT', marginLeft + chartWidth + 5, boxYLow + 12);
  ctx.setLineDash([]);

  // Draw BOS/CHoCH Line
  const breakIndex = visibleCandles.findIndex(c => c.timestamp === poi.relatedEvent.breakTimestamp);
  if (breakIndex !== -1) {
    const breakX = getX(breakIndex);
    ctx.strokeStyle = '#f1c40f';
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(breakX, marginTop);
    ctx.lineTo(breakX, marginTop + chartHeight);
    ctx.stroke();
    ctx.setLineDash([]);

    ctx.fillStyle = '#f1c40f';
    ctx.font = 'bold 11px sans-serif';
    ctx.fillText(poi.relatedEvent.type, breakX - 15, marginTop - 10);
  }

  // Draw Current Price Line
  if (currentPrice !== undefined && currentPrice > 0) {
    const cpY = getY(currentPrice);
    ctx.strokeStyle = '#26a69a';
    ctx.lineWidth = 1.2;
    ctx.setLineDash([5, 3]);
    ctx.beginPath();
    ctx.moveTo(marginLeft, cpY);
    ctx.lineTo(marginLeft + chartWidth, cpY);
    ctx.stroke();
    ctx.setLineDash([]);

    ctx.fillStyle = '#26a69a';
    ctx.fillText(`ANLIK: ${formatPrice(currentPrice, symbol)}`, marginLeft + 8, cpY - 4);
  }

  // Draw Candlesticks with wide, readable bodies
  const candleSpacing = chartWidth / visibleCandles.length;
  const candleBodyWidth = Math.max(3, candleSpacing * 0.65);

  for (let i = 0; i < visibleCandles.length; i++) {
    const c = visibleCandles[i];
    const x = getX(i);
    const yOpen = getY(c.open);
    const yClose = getY(c.close);
    const yHigh = getY(c.high);
    const yLow = getY(c.low);

    const isBullish = c.close >= c.open;
    const candleColor = isBullish ? '#26a69a' : '#ef5350';

    ctx.strokeStyle = candleColor;
    ctx.lineWidth = 1.2;

    // Wick
    ctx.beginPath();
    ctx.moveTo(x, yHigh);
    ctx.lineTo(x, yLow);
    ctx.stroke();

    // Body
    ctx.fillStyle = candleColor;
    const bodyHeight = Math.max(1, Math.abs(yClose - yOpen));
    ctx.fillRect(x - candleBodyWidth / 2, Math.min(yOpen, yClose), candleBodyWidth, bodyHeight);
  }

  // Header Box
  ctx.fillStyle = '#1e222d';
  ctx.fillRect(marginLeft, 15, 360, 36);
  ctx.strokeStyle = '#2b2e3a';
  ctx.lineWidth = 1;
  ctx.strokeRect(marginLeft, 15, 360, 36);

  ctx.fillStyle = '#ffffff';
  ctx.font = 'bold 14px sans-serif';
  ctx.fillText(`${timeframe.toUpperCase()} • ${symbol} • ${tradeDirection.toUpperCase()} • Grade ${gradeResult.grade}`, marginLeft + 12, 38);

  // Action Decision Badge
  const inZone = currentPrice >= zoneLow && currentPrice <= zoneHigh;
  const badgeText = inZone
    ? 'AKTİF BÖLGEDE — 1M ONAY'
    : 'BEKLEMEDE — RETEST BEKLE';
  const badgeBg = inZone ? '#2e7d32' : '#1565c0';

  ctx.font = 'bold 12px sans-serif';
  const badgeWidth = ctx.measureText(badgeText).width + 20;
  const badgeX = marginLeft + chartWidth - badgeWidth;
  const badgeY = 20;

  ctx.fillStyle = badgeBg;
  ctx.fillRect(badgeX, badgeY, badgeWidth, 26);

  ctx.fillStyle = '#ffffff';
  ctx.fillText(badgeText, badgeX + 10, badgeY + 17);

  return canvas.toBuffer('image/png');
}
