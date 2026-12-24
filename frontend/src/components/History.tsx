import { spark } from '../lib/spark'

/** A quiet line under a metric: how it went over the last hours. */
export function History({ values, max, label }: {
  values: Array<number | null>; max?: number; label: string
}) {
  if (values.length < 2) return null
  const line = spark(values, 240, 34, max)
  return (
    <svg className="history" viewBox="0 0 240 34" preserveAspectRatio="none"
         role="img" aria-label={label}>
      <title>{label}</title>
      <path d={line} />
    </svg>
  )
}
