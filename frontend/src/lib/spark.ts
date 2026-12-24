/** SVG path for a small line graph. `max` fixes the top; otherwise it fits. */
export function spark(
  values: Array<number | null>, width: number, height: number, max?: number,
): string {
  const top = max ?? Math.max(1, ...values.map((v) => v ?? 0))
  const step = values.length > 1 ? width / (values.length - 1) : 0
  return values.flatMap((v, i) => v === null ? [] : [
    `${(i * step).toFixed(1)} ${(height - (Math.min(v, top) / top) * height).toFixed(1)}`,
  ]).map((point, i) => (i ? 'L' : 'M') + point).join(' ')
}
