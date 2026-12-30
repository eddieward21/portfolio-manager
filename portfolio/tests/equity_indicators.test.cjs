const test = require("node:test");
const assert = require("node:assert/strict");
const {merge, indicators} = require("../static/portfolio/equity_indicators.js");

const time = Date.parse("2026-12-11T14:30:00Z");
const bar = {time, open: 100, high: 102, low: 98, close: 100, volume: 100};
const history = {
    bars: [bar], points: [{time, price: 100}], currency: "USD", latest: 100,
    last_date: "2026-12-11", previous_close: 96, baseline_date: "2026-12-10",
};
const live = {
    symbol: "JPM", session: history.last_date, as_of: time + 20000,
    bars: [{...bar, open: 101, high: 105, close: 104, volume: 30}],
};

test("overlap retains the open and previous close without summing provider volumes", () => {
    const result = merge(history, live);
    assert.equal(result.bars.length, 1);
    assert.equal(result.bars[0].open, 100);
    assert.equal(result.bars[0].volume, 100);
    assert.equal(result.latest, 104);
    assert.equal(result.change, 8);
    assert.equal(history.bars[0].close, 100);
    assert.equal(merge(history, null), history);
});

test("a new session starts a new series with the preceding session in the warmup", () => {
    const next = time + 3 * 86400000;
    const result = merge(history, {...live, session: "2026-12-14", as_of: next, bars: [{...bar, time: next}]});
    assert.deepEqual(result.warmup, [100]);
    assert.equal(result.bars.length, 1);
    assert.equal(result.change, 0);
    assert.equal(merge(history, {...live, session: "2026-12-10"}), history);
});

test("moving averages require a full window and VWAP excludes earlier sessions", () => {
    const bars = [bar, {...bar, high: 110, low: 110, close: 110, volume: 300}];
    const [first, second] = indicators(bars, Array(199).fill(90));
    assert.equal(first.sma50, 90.2);
    assert.equal(first.sma200, 90.05);
    assert.equal(second.vwap, 107.5);
    assert.equal(indicators(bars)[1].sma50, null);
    assert.equal(indicators([{...bar, volume: 0}])[0].vwap, null);
});

test("five-second prices replace overlapping price points without changing candle count", () => {
    const points = [[time + 15000, 102], [time + 20000, 104]];
    const result = merge(history, {...live, points});
    assert.deepEqual(result.points.map(p => p.price), [102, 104]);
    assert.equal(result.bars.length, 1);
    assert.equal(result.change, 8);
});

test("stored close supplies the live baseline before history arrives", () => {
    const result = merge(null, {...live, previous_close: 100, baseline_date: "2026-12-10"});
    assert.equal(result.change, 4);
    assert.equal(result.change_percent, .04);
    assert.equal(result.baseline_date, "2026-12-10");
});
