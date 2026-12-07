export function outboundBatchNumberError(value: string, expected: string | undefined, required = true): string | null {
  if (expected) return value.trim() === expected ? null : '批号与所选库存不一致'
  return batchNumberError(value, required)
}

export function batchNumberError(value: string, required = true): string | null {
  const number = value.trim()
  if (!number && !required) return null
  if (!/^[0-9]{8}$/.test(number) || number.slice(6) === '00') {
    return '入库批号须为8位：YYMMDD加流水号01–99，例如26091901'
  }
  const year = 2000 + Number(number.slice(0, 2))
  const month = Number(number.slice(2, 4))
  const day = Number(number.slice(4, 6))
  const date = new Date(Date.UTC(year, month - 1, day))
  return date.getUTCFullYear() === year && date.getUTCMonth() === month - 1 && date.getUTCDate() === day
    ? null : '入库批号中的年月日无效'
}
