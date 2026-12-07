export interface FullCheck {
  item: string; category?: string; pin?: string; condition?: string; unit?: string
  standard?: string; note?: string; judge?: string; tol_type?: string
  lower?: number | null; upper?: number | null; samples?: string[]
  sample_sources?: ({ kind: string; record_id?: string; actor?: string; standard_review_required?: boolean; file_operation_id?: string; file_name?: string } | null)[]
}
export interface FullProgress {
  registered: number; accepted: number; rejected: number; pending: number; unregistered: number
  rows: { serial: string; values: string[]; states: string[]; state: string }[]
}
export interface FullInspection {
  id: string; iqc_no: string; asn_no: string; asn_id: string; po_no: string
  material: string; material_code: string; supplier_name: string; qty: number; status: string
  standard_version?: string; spec_refs?: string[]; standard_changed?: boolean; latest_version?: string
  last_result_at?: string
  checks: FullCheck[]; serial_numbers: string[]; full_revision: number; progress: FullProgress
  claim_info?: { actor: string; quantity: number; claimed_at: string }
  inspector?: string; completed_at?: string; issue_no?: string; created_at: string
}
export type FullInspectionSummary = Pick<FullInspection, 'id' | 'iqc_no' | 'asn_no' | 'po_no' | 'material' | 'material_code' | 'supplier_name' | 'qty' | 'status' | 'claim_info' | 'created_at'> & { progress: Omit<FullProgress, 'rows'> }
