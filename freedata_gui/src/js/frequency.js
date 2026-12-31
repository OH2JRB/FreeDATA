// The server sends "---" and 0 when the radio gives no frequency; dividing
// those showed "NaN kHz" and "0 kHz".
export function toKHz(hz) {
  const value = Number(hz);
  return value > 0 ? value / 1000 : "---";
}
