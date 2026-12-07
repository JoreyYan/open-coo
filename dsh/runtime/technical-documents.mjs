/** Reconcile only the exact source file and document revision independently verified by the ERP provider. */
export function technicalReceipt(value,args) {
  const receipt=value.verification
  if (receipt?.state!=='confirmed' || receipt.verified!==true || !receipt.sha256 || !receipt.document?.id) return null
  for (const key of ['product_code','doc_type','file_name','source_message_id']) if (receipt[key]!==args[key]) return null
  if ((receipt.zb_code??null)!==(args.zb_code??null) || receipt.rev!==(args.rev??'').trim()) return null
  return receipt
}

/** Write-only change explanations do not participate in a read-back request. */
export function technicalReadArgs(args) {
  const {note:_note,report_date:_date,...input}=args
  return input
}
