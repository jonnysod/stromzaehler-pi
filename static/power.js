// Power from meter readings: pure functions, no DOM, no Chart.js.
//
// An entry is {timestamp, value} with value in Wh (the meter reading). Two
// consecutive entries give an interval: the energy between them, spread evenly
// over the time between them, i.e. an average power. All times are epoch ms.
//
//   interval = {start, end, wh, watts, gap}
//
// gap: the interval is longer than one quarter hour, because an entry is
// missing (no entry or not plausible). Its watts is the correct average over
// the whole gap, but it says nothing about the quarter hours inside it.

export const QUARTER_MS = 15 * 60 * 1000;
const HOUR_MS = 60 * 60 * 1000;

// Entries (sorted by time, plausible only) -> intervals between them.
export function toIntervals(entries) {
  const intervals = [];
  for (let i = 1; i < entries.length; i++) {
    const start = Date.parse(entries[i - 1].timestamp);
    const end = Date.parse(entries[i].timestamp);
    if (!(end > start)) continue;
    const wh = entries[i].value - entries[i - 1].value;
    intervals.push(makeInterval(start, end, wh, end - start > QUARTER_MS));
  }
  return intervals;
}

function makeInterval(start, end, wh, gap) {
  return { start, end, wh, watts: wh / ((end - start) / HOUR_MS), gap };
}

// The part of an interval inside [from, to], with the energy in proportion to
// the time (the power is taken as constant within an interval). null if the
// interval lies outside.
function cut(interval, from, to) {
  const start = Math.max(interval.start, from);
  const end = Math.min(interval.end, to);
  if (!(end > start)) return null;
  if (start === interval.start && end === interval.end) return interval;
  const share = (end - start) / (interval.end - interval.start);
  return { start, end, wh: interval.wh * share, watts: interval.watts, gap: interval.gap };
}

// Intervals clipped to the window [from, to].
export function clip(intervals, from, to) {
  const out = [];
  for (const interval of intervals) {
    if (interval.end <= from) continue;
    if (interval.start >= to) break;
    const part = cut(interval, from, to);
    if (part) out.push(part);
  }
  return out;
}

// Intervals -> one interval per bucket. Bucket boundaries come from the caller
// (local calendar time, see time_axis.js): bucketStart(t) is the start of the
// bucket containing t, nextBucket(b) the start of the following one.
// Average per bucket = sum of energy / sum of covered time, not an average of
// averages. An interval crossing a bucket boundary is split by time.
// A bucket counts as gap only if it holds part of an interval longer than the
// bucket itself: one missing quarter hour leaves an hourly average intact,
// a three-hour outage does not.
export function aggregate(intervals, bucketStart, nextBucket) {
  const buckets = [];
  let current = null;
  for (const interval of intervals) {
    let t = interval.start;
    while (t < interval.end) {
      const b = bucketStart(t);
      const bEnd = nextBucket(b);
      // Guard against an endless loop if the bucket functions disagree.
      if (!(b <= t && bEnd > t)) throw new Error(`bucket ${b}..${bEnd} does not contain ${t}`);
      const part = cut(interval, t, bEnd);
      if (!current || current.bucket !== b) {
        current = { bucket: b, start: part.start, end: part.end, wh: 0, ms: 0, gap: false };
        buckets.push(current);
      }
      current.end = part.end;
      current.wh += part.wh;
      current.ms += part.end - part.start;
      current.gap = current.gap || interval.end - interval.start > bEnd - b;
      t = part.end;
    }
  }
  return buckets.map(b => ({
    start: b.start, end: b.end, wh: b.wh, watts: b.wh / (b.ms / HOUR_MS), gap: b.gap,
  }));
}

// Energy in Wh since the start of the given intervals, at the end of each.
export function cumulativeWh(intervals) {
  let sum = 0;
  return intervals.map(interval => (sum += interval.wh));
}
