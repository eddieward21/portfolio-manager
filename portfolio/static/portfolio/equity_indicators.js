// Five-minute candles use the exchange session date, independent of the viewer's timezone.
const equitySeries = (() => {
    const clock = new Intl.DateTimeFormat("en-US", {
        timeZone: "America/New_York", hourCycle: "h23", hour: "2-digit", minute: "2-digit",
        timeZoneName: "short",
    });

    function merge(history, stream) {
        if (!stream?.bars?.length || history?.last_date > stream.session ||
            (history?.currency && history.currency !== "USD")) return history;
        const sameDay = history?.last_date === stream.session;
        const useStored = stream.previous_close > 0 && !(sameDay && history.previous_close > 0);
        const prior = useStored ? stream.previous_close : sameDay ? history.previous_close : history?.latest;
        const warmup = [...(history?.warmup ?? [])];
        if (history && !sameDay) warmup.push(...history.points.map(point => point.price));
        const byTime = new Map();
        if (sameDay) {
            for (const bar of history.bars ?? []) byTime.set(bar.time, bar);
        }
        for (const bar of stream.bars) {
            const old = byTime.get(bar.time);
            // A completed historical candle supersedes a partial opening subscription.
            if (old && bar.time < history.points.at(-1).time) continue;
            byTime.set(bar.time, old ? {
                ...bar, open: old.open, high: Math.max(old.high, bar.high), low: Math.min(old.low, bar.low),
                // The feeds overlap. Never add cumulative volumes together.
                volume: Math.max(old.volume ?? 0, bar.volume),
            } : bar);
        }
        const bars = [...byTime.values()].sort((a, b) => a.time - b.time);
        // Historical timestamps mark five-minute opens. Use the finer feed inside each live bucket.
        const ticks = stream.points ?? [];
        const covered = new Set(ticks.map(([t]) => Math.floor(t / 300000) * 300000));
        const points = bars.filter(bar => !covered.has(bar.time)).map(bar => ({time: bar.time, price: bar.close}));
        for (const [time, price] of ticks) points.push({time, price});
        points.sort((a, b) => a.time - b.time);
        const latest = points.at(-1).price;
        const change = prior > 0 ? latest - prior : null;
        return {
            symbol: stream.symbol, range: "1D", currency: "USD", last_date: stream.session,
            baseline_date: useStored ? stream.baseline_date : sameDay ? history.baseline_date : history?.last_date,
            latest, change, change_percent: change == null ? null : change / prior,
            first_label: clock.format(bars[0].time), last_label: clock.format(stream.as_of),
            warmup: warmup.slice(-199), bars,
            points,
        };
    }

    function indicators(bars, warmup = []) {
        const closes = warmup.slice(-199);
        let volume = 0, turnover = 0;
        const average = n => closes.length < n ? null :
            closes.slice(-n).reduce((sum, value) => sum + value, 0) / n;
        return bars.map(bar => {
            closes.push(bar.close);
            if (bar.volume == null) volume = NaN;
            volume += bar.volume;
            turnover += (bar.high + bar.low + bar.close) / 3 * bar.volume;
            return {sma50: average(50), sma200: average(200), vwap: volume ? turnover / volume : null};
        });
    }
    return {merge, indicators};
})();
if (typeof module !== "undefined") module.exports = equitySeries;
