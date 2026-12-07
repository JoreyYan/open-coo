// 成品条码号码规则(「明码编号规范」):9 位 = 年 2 + 代次 2 字母 + 流水 4 + Damm 校验 1。
// 与后端 backend/ww_order_api.py 的 check_digit / make_code 必须逐位一致,要改两边一起改。
// 字母表和 Damm 表来自穷举验证过的版本:单字符刻错 0 漏检、相邻两位刻反 0 漏检。

// 代次可用字母:剔除 O I B S Z G D Q 等在铝壳上与数字易混的形状
export const LETTERS = 'ACFHKLRTWY'

// Damm 算法准乘表:十进制单校验位,不跳号、不产生断号
const DAMM = [
  [0, 3, 1, 7, 5, 9, 8, 6, 4, 2],
  [7, 0, 9, 2, 1, 5, 4, 8, 6, 3],
  [4, 2, 0, 6, 8, 7, 1, 3, 5, 9],
  [1, 7, 5, 0, 9, 8, 3, 4, 2, 6],
  [6, 1, 2, 3, 0, 4, 5, 9, 7, 8],
  [3, 6, 7, 4, 2, 0, 9, 5, 8, 1],
  [5, 8, 6, 9, 7, 2, 0, 1, 3, 4],
  [8, 9, 4, 5, 3, 6, 2, 0, 1, 7],
  [9, 4, 3, 8, 6, 1, 7, 2, 0, 5],
  [2, 5, 8, 1, 4, 3, 6, 7, 9, 0],
]

/** 前 8 位(年 2 + 代次 2 + 流水 4)算出校验位。代次字母按 LETTERS 的位序换成 0-9。 */
export function checkDigit(payload: string): string {
  let i = 0
  for (let pos = 0; pos < payload.length; pos++) {
    const ch = payload[pos]
    const d = pos === 2 || pos === 3 ? LETTERS.indexOf(ch) : Number(ch)
    i = DAMM[i][d]
  }
  return String(i)
}

export function makeCode(year: string, gen: string, seq: number): string {
  const payload = `${year}${gen}${String(seq).padStart(4, '0')}`
  return payload + checkDigit(payload)
}

export interface CodeRow {
  code: string
  url: string
}

/** 一批号码。纯函数:同样的入参永远得到同样的行,所以任意次重下文件字节一致。 */
export function buildRows(year: string, gen: string, seqStart: number, qty: number, prefix: string): CodeRow[] {
  return Array.from({ length: qty }, (_, k) => {
    const code = makeCode(year, gen, seqStart + k)
    return { code, url: prefix + code }
  })
}

// 三件套:CRLF 换行(镭射机软件多为 Windows);CSV 带 BOM,Excel 打开不乱码
export function csvContent(rows: CodeRow[]): string {
  return '﻿网址,序号\r\n' + rows.map((r) => `${r.url},${r.code}`).join('\r\n') + '\r\n'
}

export function urlTxtContent(rows: CodeRow[]): string {
  return rows.map((r) => r.url).join('\r\n') + '\r\n'
}

export function codeTxtContent(rows: CodeRow[]): string {
  return rows.map((r) => r.code).join('\r\n') + '\r\n'
}

export function downloadFile(content: string, filename: string, type: string) {
  const blob = new Blob([content], { type })
  const url = window.URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  window.URL.revokeObjectURL(url)
}

/** 一张委外单的号段。内部批次条码页和供应商门户共用。 */
export interface CodeBatch {
  ww_no: string
  year: string
  gen: string
  seq_start: number
  qty: number
  url_prefix: string
  first_code: string
  last_code: string
}

// 文件名带委外单号和号段,和交接单一一对得上;不带下载日期,同一批重下连文件名都一致
export function batchFileTag(r: CodeBatch): string {
  const s = String(r.seq_start).padStart(4, '0')
  const e = String(r.seq_start + r.qty - 1).padStart(4, '0')
  return `${r.ww_no}_${r.year}${r.gen}${s}-${e}`
}

// 自检:页面算出的首末号必须和后端一致。两边算法哪天只改了一边就拦下下载,不把算错的号送去镭射
export function batchConsistent(r: CodeBatch): boolean {
  return makeCode(r.year, r.gen, r.seq_start) === r.first_code
    && makeCode(r.year, r.gen, r.seq_start + r.qty - 1) === r.last_code
}

export function downloadBatch(r: CodeBatch, kind: 'csv' | 'url' | 'code') {
  const rows = buildRows(r.year, r.gen, r.seq_start, r.qty, r.url_prefix)
  const tag = batchFileTag(r)
  if (kind === 'csv') downloadFile(csvContent(rows), `序号_${tag}.csv`, 'text/csv;charset=utf-8')
  else if (kind === 'url') downloadFile(urlTxtContent(rows), `网址_${tag}.txt`, 'text/plain;charset=utf-8')
  else downloadFile(codeTxtContent(rows), `序号_${tag}.txt`, 'text/plain;charset=utf-8')
}
