import sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import po_prices_api
from po_header_api import identity
from supplier_portal_api import _PURCHASE_TABLE
r={'record_id':'recPurchase','fields':{'订单号':'00000277-PO'}}
with patch('supplier_portal_api._feishu_token',return_value='test'), patch('supplier_portal_api._list_records',return_value=[r]) as read:
 assert identity('order:00000277-PO')==('legacy','recPurchase')
 read.assert_called_once_with(_PURCHASE_TABLE,'test')
for records in ([],[r,r]):
 with patch('supplier_portal_api._feishu_token',return_value='test'),patch('supplier_portal_api._list_records',return_value=records):
  try:identity('order:00000277-PO');raise AssertionError('ambiguous lookup accepted')
  except ValueError:pass
print('3 purchase record mapping checks passed')
