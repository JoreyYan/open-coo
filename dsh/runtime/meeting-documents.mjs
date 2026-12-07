import {isLiveReply} from './quiet-hours.mjs'

function documentUri(raw) {
  try {
    const url = new URL(raw)
    if (url.protocol !== 'https:' || url.username || url.password || url.port ||
        !/\.(?:feishu\.cn|larksuite\.com)$/.test(url.hostname) ||
        !/^\/(?:docx|docs|wiki)\/[A-Za-z0-9]+\/?$/.test(url.pathname)) return null
    return url.origin + url.pathname.replace(/\/$/, '')
  } catch { return null }
}

export class MeetingDocuments {
  #jobs = new Map()

  remember(job, url, result) {
    const uri = documentUri(url)
    if (!['erp','feishu'].includes(job.source) || !isLiveReply(job) || !uri ||
        result.success !== true || result.complete !== true || !['doc','docx'].includes(result.kind) ||
        typeof result.text !== 'string') return
    if (!this.#jobs.has(job.id)) this.#jobs.set(job.id, new Map())
    this.#jobs.get(job.id).set(uri, result.text)
    if (result.text.length>1800) {
      const {text,content,raw,...metadata}=result
      return {...metadata,...this.page(job,url,0),complete:false,
        guidance:'全文已取回。这是第一页；用 read_document_section 按 next_offset 续读，或用时间戳定位。'}
    }
  }

  page(job,url,offset=0,anchor=null) {
    const text=this.#jobs.get(job.id)?.get(documentUri(url))
    if (text===undefined) throw Error('本轮文档缓存不可用，请重新读取原文档')
    if (!Number.isSafeInteger(offset) || offset<0 || offset>text.length) throw Error('文档偏移超出范围')
    if (anchor) {
      offset=text.indexOf(anchor,offset)
      if (offset<0) return {found:false,total:text.length}
    }
    const end=Math.min(offset+1800,text.length)
    return {offset,next_offset:end<text.length?end:null,total:text.length,text:text.slice(offset,end)}
  }

  passage(job, url, quote) {
    const uri = documentUri(url)
    const text = this.#jobs.get(job.id)?.get(uri)
    if (!text || !quote.trim()) return null
    const lines = text.split(/\r?\n/).filter(line => line.includes(quote.trim()))
    return lines.length === 1 ? {uri, text:lines[0].trim()} : null
  }

  forget(job) { this.#jobs.delete(job.id) }
}
