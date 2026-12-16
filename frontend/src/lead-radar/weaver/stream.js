// Geometry and animation timing only. There are no sample comments.
export const period = 0.85,
  capture = 0.49,
  flight = 2.63;
export const colors = ["#56ffcf", "#ff9288", "#ffe770"];
export const pink = "#ff327d";
export const clamp = (x, a = 0, b = 1) => Math.max(a, Math.min(b, x));
export const smooth = (x) => ((x = clamp(x)), x * x * (3 - 2 * x));
export const mix = (a, b, t) => a + (b - a) * t;
export const timecode = (t) => "00:" + String(Math.floor(Math.max(t, 0))).padStart(2, "0");
export function seed(n) {
  return () => {
    n = (Math.imul(n, 1664525) + 1013904223) >>> 0;
    return n / 4294967296;
  };
}
