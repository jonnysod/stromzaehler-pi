// Select a time range in a Chart.js chart by dragging across it.
//
// Knows only the chart and its x axis. What a selection means (a new window,
// leaving live mode) is up to the caller: onSelect(fromValue, toValue) gets
// the two x values, smaller first. A drag shorter than MIN_SELECTION_PX is a
// tap; the optional onTap(value) gets its x value. Both decisions live here,
// so a drag never also counts as a tap.
//
// The canvas must sit in a positioned element (e.g. position: relative) that
// contains nothing else; the selection is drawn as an absolutely positioned
// div over it, so the chart does not have to be redrawn while dragging.
// Pointer events cover mouse, pen and touch. On touch, the canvas keeps
// vertical scrolling for the page (touch-action: pan-y) and a horizontal swipe
// selects.

// Below this width a drag counts as a tap, so the tooltip stays usable.
const MIN_SELECTION_PX = 5;

export function attachDragZoom(chart, onSelect, onTap = null) {
  const canvas = chart.canvas;
  canvas.style.touchAction = "pan-y";

  const overlay = document.createElement("div");
  Object.assign(overlay.style, {
    position: "absolute",
    display: "none",
    pointerEvents: "none",
    background: "rgba(99, 102, 241, 0.15)",
    borderLeft: "1px solid rgba(99, 102, 241, 0.6)",
    borderRight: "1px solid rgba(99, 102, 241, 0.6)",
  });
  canvas.parentNode.appendChild(overlay);

  let startX = null;

  // Pointer position in chart pixels, limited to the plot area.
  function chartX(event) {
    const rect = canvas.getBoundingClientRect();
    const area = chart.chartArea;
    return Math.min(area.right, Math.max(area.left, event.clientX - rect.left));
  }

  function draw(x1, x2) {
    const area = chart.chartArea;
    Object.assign(overlay.style, {
      display: "block",
      left: `${canvas.offsetLeft + Math.min(x1, x2)}px`,
      width: `${Math.abs(x2 - x1)}px`,
      top: `${canvas.offsetTop + area.top}px`,
      height: `${area.bottom - area.top}px`,
    });
  }

  function end() {
    startX = null;
    overlay.style.display = "none";
  }

  function onDown(event) {
    if (event.button !== 0) return;
    const rect = canvas.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const area = chart.chartArea;
    if (x < area.left || x > area.right) return;
    startX = x;
    canvas.setPointerCapture(event.pointerId);
  }

  function onMove(event) {
    if (startX === null) return;
    draw(startX, chartX(event));
  }

  function onUp(event) {
    if (startX === null) return;
    const x1 = startX;
    const x2 = chartX(event);
    end();
    const scale = chart.scales.x;
    if (Math.abs(x2 - x1) < MIN_SELECTION_PX) {
      if (onTap) onTap(scale.getValueForPixel(x1));
      return;
    }
    const a = scale.getValueForPixel(x1);
    const b = scale.getValueForPixel(x2);
    onSelect(Math.min(a, b), Math.max(a, b));
  }

  canvas.addEventListener("pointerdown", onDown);
  canvas.addEventListener("pointermove", onMove);
  canvas.addEventListener("pointerup", onUp);
  canvas.addEventListener("pointercancel", end);

  return function detach() {
    canvas.removeEventListener("pointerdown", onDown);
    canvas.removeEventListener("pointermove", onMove);
    canvas.removeEventListener("pointerup", onUp);
    canvas.removeEventListener("pointercancel", end);
    overlay.remove();
  };
}
