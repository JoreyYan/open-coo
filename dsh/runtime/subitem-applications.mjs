/** Complete identity reads reconcile a submitted application without a second creation request. */
const fields=['product_code','name','category','maker','maker_part_no','specification','apply_type',
  'industry_name','ul_cert_no','other_cert_no']

/** ERP owns identity normalization and key calculation; no source or actor comes from model JSON here. */
export function subitemReadArgs(args) {
  return {lookup:{...Object.fromEntries(fields.map(key=>[key,String(args[key]??'').trim()])),
    ...(args.product_id?{product_id:String(args.product_id).trim()}:{})},
    ...(args.source_files?.length?{source_files:args.source_files}:{} )}
}

/** Accept only a verified application returned by the exact lookup performed for this operation. */
export function subitemReceipt(value,args) {
  if (value?.success!==true || value.verified!==true || value.found!==true || value.state!=='confirmed'
    || !value.application?.id || !value.application.status || !value.request_key) return null
  const expected=subitemReadArgs(args).lookup
  if (!value.lookup || fields.some(key=>value.lookup[key]!==expected[key])) return null
  if (expected.product_id && (value.lookup.product_id!==expected.product_id
    || value.requested_product_id!==expected.product_id)) return null
  if (args.source_files?.length && (value.attachments_complete!==true || value.attachments_verified!==true
    || args.source_files.some(file=>!value.application.files?.some(row=>row.kind==='soai_subitem_attachment'
      && row.title===file.file_name && row.source_message_id===file.source_message_id && row.doc_type===file.doc_type
      && row.file_url && row.sha256)))) return null
  return value
}
