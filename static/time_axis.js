// Time axis for Chart.js without a date adapter.
//
// The x axis is a plain linear axis in epoch ms. A linear axis would put its
// ticks on round numbers of milliseconds, so timeScale() replaces them with
// ticks on round local times and labels them itself.
//
// A step is a unit of local calendar time, {unit, n}. Steps of days and months
// are counted on the calendar (setDate, setMonth), never as fixed numbers of
// milliseconds: around a change to or from daylight saving time a day has 23 or
// 25 hours. The same steps serve as bucket sizes for power.aggregate().

const MINUTE_MS = 60 * 1000;
const APPROX_MS = {
  minute: MINUTE_MS,
  hour: 60 * MINUTE_MS,
  day: 24 * 60 * MINUTE_MS,
  month: 30.44 * 24 * 60 * MINUTE_MS,
};

const step = (unit, n) => ({ unit, n });

// Candidates for tick spacing, finest first.
export const TICK_STEPS = [
  step("minute", 15), step("minute", 30),
  step("hour", 1), step("hour", 2), step("hour", 3), step("hour", 6), step("hour", 12),
  step("day", 1), step("day", 2), step("day", 7),
  step("month", 1), step("month", 3), step("month", 6), step("month", 12),
];

// Candidates for aggregating power over longer windows, finest first.
export const BUCKET_STEPS = [
  step("hour", 1), step("hour", 3), step("hour", 6), step("day", 1), step("day", 7),
];

// Smallest label distance in px; decides how many ticks fit.
const MIN_TICK_SPACING_PX = 80;

const WEEKDAYS = ["So", "Mo", "Di", "Mi", "Do", "Fr", "Sa"];
const MONTHS = ["Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez"];

export function approxMs(s) {
  return s.n * APPROX_MS[s.unit];
}

// First step whose count over the span stays within maxCount; the coarsest
// step if none does.
export function chooseStep(spanMs, maxCount, steps) {
  return steps.find(s => spanMs / approxMs(s) <= maxCount) || steps[steps.length - 1];
}

const mod = (a, n) => ((a % n) + n) % n;

// Start of the step containing ms, in local time. Days are aligned so that
// 7-day steps start on Mondays; months so that 3, 6, 12 start in January.
export function floorTo(ms, s) {
  const d = new Date(ms);
  switch (s.unit) {
    case "minute":
      d.setSeconds(0, 0);
      d.setMinutes(d.getMinutes() - mod(d.getMinutes(), s.n));
      break;
    case "hour":
      d.setMinutes(0, 0, 0);
      d.setHours(d.getHours() - mod(d.getHours(), s.n));
      break;
    case "day": {
      d.setHours(0, 0, 0, 0);
      // Calendar day number, independent of daylight saving time.
      // Day 4 since the epoch (1970-01-05) was a Monday.
      const dayNumber = Math.round(Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()) / APPROX_MS.day);
      d.setDate(d.getDate() - mod(dayNumber - 4, s.n));
      break;
    }
    case "month":
      d.setHours(0, 0, 0, 0);
      d.setDate(1);
      d.setMonth(d.getMonth() - mod(d.getFullYear() * 12 + d.getMonth(), s.n));
      break;
  }
  return d.getTime();
}

// The step after ms (ms being a step start from floorTo).
export function addStep(ms, s) {
  const d = new Date(ms);
  switch (s.unit) {
    case "minute": d.setTime(ms + s.n * MINUTE_MS); break;
    case "hour": {
      const target = d.getHours() + s.n;
      d.setHours(target);
      // The target hour does not exist (clock moved forward): take the next
      // aligned one, so 2-hour steps stay on even hours.
      if (d.getHours() !== mod(target, 24)) d.setHours(target + s.n);
      break;
    }
    case "day": d.setDate(d.getDate() + s.n); break;
    case "month": d.setMonth(d.getMonth() + s.n); break;
  }
  const next = d.getTime();
  // Local time can stand still across a clock change; never return ms itself.
  return next > ms ? next : ms + approxMs(s);
}

export function buildTicks(min, max, s) {
  const ticks = [];
  let t = floorTo(min, s);
  if (t < min) t = addStep(t, s);
  while (t <= max && ticks.length < 1000) {
    ticks.push(t);
    t = addStep(t, s);
  }
  return ticks;
}

function isMidnight(ms) {
  const d = new Date(ms);
  return d.getHours() === 0 && d.getMinutes() === 0;
}

const pad = n => String(n).padStart(2, "0");

export function formatTime(ms) {
  const d = new Date(ms);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function formatDay(ms) {
  const d = new Date(ms);
  return `${WEEKDAYS[d.getDay()]} ${pad(d.getDate())}.${pad(d.getMonth() + 1)}.`;
}

export function formatDateTime(ms) {
  return `${formatDay(ms)} ${formatTime(ms)}`;
}

// "Do 03.12. 14:00–14:15", or both ends in full if they are on different days.
export function formatRange(start, end) {
  if (formatDay(start) === formatDay(end)) return `${formatDateTime(start)}–${formatTime(end)}`;
  return `${formatDateTime(start)} – ${formatDateTime(end)}`;
}

function formatTick(ms, s) {
  if (s.unit === "month") {
    const d = new Date(ms);
    return `${MONTHS[d.getMonth()]} ${d.getFullYear()}`;
  }
  if (s.unit === "day" || isMidnight(ms)) return formatDay(ms);
  return formatTime(ms);
}

// Options for a Chart.js x axis. Set min and max on it as usual.
export function timeScale(extraTickOptions = {}) {
  let current = TICK_STEPS[0];
  return {
    type: "linear",
    afterBuildTicks(axis) {
      const width = (axis.chart.chartArea && axis.chart.chartArea.width) || axis.chart.width;
      const maxCount = Math.max(2, Math.floor(width / MIN_TICK_SPACING_PX));
      current = chooseStep(axis.max - axis.min, maxCount, TICK_STEPS);
      axis.ticks = buildTicks(axis.min, axis.max, current).map(value => ({ value }));
    },
    ticks: {
      autoSkip: false,
      maxRotation: 0,
      ...extraTickOptions,
      callback: value => formatTick(value, current),
      // Day changes in bold when the ticks are times of day.
      font: ctx => {
        const base = extraTickOptions.font || {};
        const dayChange = ctx.tick && (current.unit === "minute" || current.unit === "hour")
          && isMidnight(ctx.tick.value);
        return dayChange ? { ...base, weight: "bold" } : base;
      },
    },
  };
}
